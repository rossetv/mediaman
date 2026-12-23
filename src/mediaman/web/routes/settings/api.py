"""JSON API endpoints for settings: read, write, service tests, Plex libraries and disk usage,
plus their private helpers (write throttling, reauth gating, persistence, tester dispatch,
timeout and caching). The package barrel includes this router; tests patch symbols on the
owning module.
"""

# rationale: not split further. This is one concept — the settings JSON API — and its
# only natural seam, the four-stage tester pipeline (_resolve_tester_dispatch
# → _load_tester_settings → _run_tester_with_timeout → _cache_tester_response),
# is a single sequential chain bound to api_test_service; carving it into a
# sibling would scatter one flow across two files and break the
# ``settings.api`` monkeypatch surface the tests rely on for no navigability
# gain.

from __future__ import annotations

import concurrent.futures
import json
import logging
import shutil
import sqlite3
import threading
from collections.abc import Callable
from typing import Annotated, Any

import requests as _requests
from defusedxml.ElementTree import ParseError
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from plexapi.exceptions import PlexApiException
from pydantic import Field
from starlette.responses import Response

from mediaman.bootstrap.scan_jobs import SCHEDULE_SETTING_KEYS, reschedule_scan_jobs
from mediaman.domain.ai import claude
from mediaman.domain.ai import client as openai_client
from mediaman.domain.ai.call import PROVIDER_NAMES, get_provider
from mediaman.domain.ai.models import current_model
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.engine import current
from mediaman.domain.engine.current import DOWNLOADS_OFF
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.http import SafeHTTPError, SSRFRefused
from mediaman.platform.rate_limit import get_client_ip
from mediaman.platform.rate_limit.instances import (
    SETTINGS_AUTO_TEST_LIMITER as _SETTINGS_AUTO_TEST_LIMITER,
)
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER as _SETTINGS_TEST_LIMITER
from mediaman.platform.rate_limit.instances import (
    SETTINGS_UNTICKETED_LIMITER as _SETTINGS_UNTICKETED_LIMITER,
)
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER as _SETTINGS_WRITE_LIMITER
from mediaman.platform.storage import (
    delete_state,
    disk_usage_allowed_roots,
    resolve_safe_readonly_path,
)
from mediaman.platform.storage.disk_reads import DiskReads, settings_disk_reads
from mediaman.shared.arr_move import ARR_SETTING_KEYS
from mediaman.shared.audit import security_event, security_event_or_raise
from mediaman.shared.settings_reader import ConfigDecryptError, get_setting
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.models import SettingsUpdate
from mediaman.web.repository.settings import (
    fetch_encrypted_key_set as _encrypted_keys,
)
from mediaman.web.repository.settings import (
    load_settings as _load_settings,
)
from mediaman.web.repository.settings import (
    write_settings,
)
from mediaman.web.responses import respond_err, respond_failure, respond_ok
from mediaman.web.routes.settings.core import (
    validate_url_fields as _validate_url_fields,
)
from mediaman.web.routes.settings.secrets import (
    ALL_KEYS as _ALL_KEYS,
)
from mediaman.web.routes.settings.secrets import (
    SECRET_CLEAR_SENTINEL,
    SECRET_FIELDS,
    SECRET_PLACEHOLDER,
    SENSITIVE_KEYS,
)
from mediaman.web.routes.settings.secrets import (
    has_sensitive_key_changes as _touches_sensitive_keys,
)
from mediaman.web.routes.settings.secrets import (
    mask_encrypted_keys as _mask_encrypted_keys,
)
from mediaman.web.routes.settings.testers import (
    _TIMED_OUT,
    _failure,
    is_not_plex_reply,
    plain_text,
)
from mediaman.web.routes.settings.testers import (
    SERVICE_TESTER_KEYS as _SERVICE_TESTER_KEYS,
)
from mediaman.web.routes.settings.testers import (
    TESTER_TIMEOUT_SECONDS as _TESTER_TIMEOUT_SECONDS,
)
from mediaman.web.routes.settings.testers import (
    TESTERS as _SERVICE_TESTERS,
)
from mediaman.web.routes.settings.testers import (
    cache_generation as _cache_generation,
)
from mediaman.web.routes.settings.testers import (
    cache_get as _cache_get,
)
from mediaman.web.routes.settings.testers import (
    cache_put as _cache_put,
)
from mediaman.web.routes.settings.testers import (
    invalidate_test_cache_for_keys as _invalidate_test_cache_for_keys,
)
from mediaman.web.routes.users.rate_limits import too_many

logger = logging.getLogger(__name__)

router = APIRouter()

#: Whether each AI provider refused the key now saved.
_KEY_REFUSED: dict[str, Callable[[sqlite3.Connection, str], bool]] = {
    "openai": openai_client.key_refused,
    "anthropic": claude.key_refused,
}

#: The model settings, read back as the model that replaced a saved one.
MODEL_KEYS = ("openai_model", "openai_search_model", "anthropic_model", "anthropic_search_model")


@router.get("/api/settings")
def api_get_settings(request: Request, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """Return all settings as JSON with secret fields masked as '****'. Secrets are never
    decrypted: the encrypted=1 flag is enough to mask them, and decrypting would only add an
    exposure window on every settings GET.
    """
    conn = get_db()
    config = request.app.state.config
    enc_keys = _encrypted_keys(conn)
    try:
        plain = _load_settings(
            conn,
            config.secret_key,
            keys=set(_ALL_KEYS) - enc_keys,
        )
    except ConfigDecryptError:
        return respond_err(
            "settings_decrypt_failed",
            status=500,
            message="Saved secrets couldn’t be read. Check the secret key.",
        )
    settings = _mask_encrypted_keys(plain, enc_keys)
    for key in MODEL_KEYS:
        if isinstance(settings.get(key), str):
            settings[key] = current_model(str(settings[key]))
    return JSONResponse(settings)


def _needs_reauth(
    conn: sqlite3.Connection, body_dict: dict[str, object], session_token: str | None, admin: str
) -> bool:
    """Return whether the save changes a sensitive key without a recent reauth ticket. One
    sensitive key is enough, so mixing it with harmless fields cannot get a partial write.
    """
    return _touches_sensitive_keys(body_dict) and not has_recent_reauth(conn, session_token, admin)


def _reserve_settings_write(
    request: Request,
    conn: sqlite3.Connection,
    admin: str,
    body_dict: dict[str, object],
    *,
    needs_reauth: bool,
) -> float | JSONResponse:
    """Count one save against the admin's write budget and return the time it is counted at,
    or a 429 response once that is exhausted. A settings.write.throttled audit event is
    recorded first so a hit cap is visible in the log. A save that *needs_reauth* has a
    budget of its own as well.
    """
    limiter = _SETTINGS_WRITE_LIMITER
    if needs_reauth and not _SETTINGS_UNTICKETED_LIMITER.check(admin):
        limiter = _SETTINGS_UNTICKETED_LIMITER
    else:
        reserved = limiter.reserve(admin)
        if reserved is not None:
            return reserved
    logger.warning("settings.write_throttled user=%s", _sanitise_log_field(admin))
    security_event(
        conn,
        event="settings.write.throttled",
        actor=admin,
        ip=get_client_ip(request),
        detail={"keys": sorted(k for k in body_dict if k in _ALL_KEYS)},
    )
    return too_many(limiter, admin, "Too many settings changes.")


def _settings_reauth_required(admin: str) -> JSONResponse:
    logger.warning(
        "settings.write_rejected user=%s reason=reauth_required", _sanitise_log_field(admin)
    )
    return respond_err(
        "reauth_required",
        status=403,
        message="Recent password re-authentication required for sensitive settings",
        reauth_required=True,
    )


def _read_owed_plex(request: Request, admin: str) -> None:
    """A reading of Plex that waited for TMDB starts now that its token is saved."""
    from mediaman.web.routes import setup_import

    try:
        setup_import.read_if_owed(request.app, admin, get_client_ip(request))
    # rationale: the save is committed, and the reading starts at the next start if not now.
    except Exception:
        logger.warning("settings.plex_reading_not_started", exc_info=True)


def _persist_settings(
    request: Request,
    conn: sqlite3.Connection,
    body_dict: dict[str, object],
    secret_key: str,
    admin: str,
    now: str,
) -> Response:
    """Write the settings rows and audit entry; return the saved/ignored envelope, with the
    libraries and thresholds as they are now stored, which may be more than was sent.
    Encrypt-on-write happens inside the repository so plaintext never escapes it, and the
    audit row shares the BEGIN IMMEDIATE so a failure rolls every mutation back together.
    """
    written = sorted(k for k in body_dict if k in _ALL_KEYS)
    ignored = sorted(k for k in body_dict if k not in _ALL_KEYS)
    sensitive_written = sorted(k for k in written if k in SENSITIVE_KEYS)
    try:
        write_settings(
            conn,
            body_dict=body_dict,
            allowed_keys=_ALL_KEYS,
            secret_key=secret_key,
            now=now,
            audit={
                "event": "settings.write",
                "actor": admin,
                "ip": get_client_ip(request),
                "detail": {"keys": written, "sensitive_keys": sensitive_written},
            },
        )
    except sqlite3.Error:
        logger.exception("settings.write failed user=%s", _sanitise_log_field(admin))
        return respond_err(
            "internal_error", status=500, message="Couldn’t save the settings. Try again."
        )
    _invalidate_test_cache_for_keys(set(written))
    if body_dict.get("tmdb_read_token"):
        _read_owed_plex(request, admin)
    if SCHEDULE_SETTING_KEYS.intersection(written):
        try:
            reschedule_scan_jobs(conn, request.app.state.db_path, secret_key)
        # rationale: the save is already committed and the scheduler reads it at the next restart.
        except Exception:
            logger.warning("settings.reschedule_failed", exc_info=True)
    return respond_ok(
        {
            "status": "saved",
            "written": written,
            "ignored": ignored,
            "plex_libraries": get_setting(conn, "plex_libraries", default=[]),
            "disk_thresholds": get_setting(conn, "disk_thresholds", default={}),
        }
    )


#: Held while the libraries and thresholds are read, merged and written, so two saves cannot undo each other's.
_LIBRARY_MERGE_LOCK = threading.Lock()


class _SettingsPut(SettingsUpdate):
    """A settings save, with the library selection its ``plex_libraries`` was changed from."""

    plex_libraries_base: Annotated[list[str] | None, Field(max_length=128)] = None


def _merge_libraries(conn: sqlite3.Connection, sent: list[str], base: list[str]) -> list[str]:
    """Return the stored selection with what *sent* adds to and takes from *base* done to it.

    A page opened before another one's save still shows the old selection; sent whole, it
    would select again a library someone has since taken out.
    """
    stored = get_setting(conn, "plex_libraries", default=[])
    current = [str(v) for v in stored] if isinstance(stored, list) else []
    kept = [v for v in current if v in sent or v not in base]
    return kept + [v for v in sent if v not in base and v not in kept]


def _merge_disk_thresholds(
    conn: sqlite3.Connection, sent: dict[str, object]
) -> dict[str, object] | None:
    """Return the stored thresholds with *sent* laid over them, or None when nothing was sent.

    A library that was not sent keeps its entry; only one sent with neither a path nor a
    threshold removes it. The threshold is kept as it was stored: nothing reads it.
    """
    if not sent:
        return None
    stored = get_setting(conn, "disk_thresholds", default={})
    merged: dict[str, object] = dict(stored) if isinstance(stored, dict) else {}
    for library, cfg in sent.items():
        if isinstance(cfg, dict) and (cfg.get("path") or cfg.get("threshold")):
            merged[library] = cfg
        else:
            merged.pop(library, None)
    # Stored as something that is no object, no folder is read; clearing nothing must not mend it.
    return merged if merged or isinstance(stored, dict) else None


def _unreadable_paths(sent: dict[str, object]) -> list[dict[str, object]]:
    """Return a refusal of each folder in *sent* that this server finds it cannot read.

    The folder decides which disk eviction works on, so a mistyped one is refused at the save.
    A path this page may not read is let through: eviction may still read it.
    """
    refused: list[dict[str, object]] = []
    for library, cfg in sent.items():
        path = cfg.get("path") if isinstance(cfg, dict) else None
        if not isinstance(path, str) or not path.strip() or "\0" in path:
            continue
        path = path.strip()
        try:
            unread = _read_safe_disk_usage(path) is _MISSING
        except OSError:
            unread = True
        if unread:
            refused.append(
                {
                    "loc": ["body", f"dt-path-{library}"],
                    "msg": "disk could not be read",
                    "text": f"Couldn’t read the disk at {path}. Check the path.",
                }
            )
    return refused


def _set_after(conn: sqlite3.Connection, body_dict: dict[str, object], key: str) -> bool:
    """Whether *key* would hold a value once *body_dict* is saved.

    A secret sent as the mask or empty keeps what is stored, and one sent as the clear
    sentinel is deleted; anything else sent empty is cleared.
    """
    if key not in body_dict:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return bool(row and row["value"])
    value = str(body_dict[key]).strip()
    if key in SECRET_FIELDS:
        if value in (SECRET_PLACEHOLDER, ""):
            return _set_after(conn, {}, key)
        return value != SECRET_CLEAR_SENTINEL
    return bool(value)


def _switch_without_key(conn: sqlite3.Connection, body_dict: dict[str, object]) -> str | None:
    """The provider *body_dict* switches the AI to while that provider would have no key once
    saved, so the AI does not stop answering; None for any other save."""
    provider = body_dict.get("ai_provider")
    if not isinstance(provider, str) or provider == get_provider(conn):
        return None
    return None if _set_after(conn, body_dict, f"{provider}_api_key") else provider


@router.delete("/api/settings/arr")
def api_forget_arrs(
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Remove the saved Sonarr and Radarr addresses and keys, for an install that no longer
    uses them or gives up bringing them in: while a move of theirs is not finished, nothing is
    deleted, and this ends it, saved settings or none. Needs a recent password.
    """
    conn = get_db()
    needs_reauth = not has_recent_reauth(conn, session_token, admin)
    reserved = _reserve_settings_write(request, conn, admin, {}, needs_reauth=needs_reauth)
    if isinstance(reserved, JSONResponse):
        return reserved
    if needs_reauth:
        _SETTINGS_WRITE_LIMITER.release(admin, reserved)
        return _settings_reauth_required(admin)
    from mediaman.domain.engine.migrate import adopt_titles
    from mediaman.web.routes import setup_import

    # A move being applied would carry on with deleting back on, so none is given up meanwhile.
    with setup_import.held_off() as free:
        if not free:
            _SETTINGS_WRITE_LIMITER.release(admin, reserved)
            return respond_err(
                "busy",
                status=409,
                message="The move or a reading from Plex is still running. Wait for it to finish,"
                " then try again.",
            )
        marks = ",".join("?" * len(ARR_SETTING_KEYS))
        with write_transaction(conn):
            # rationale: only "?" placeholders are interpolated; every value is bound
            conn.execute(f"DELETE FROM settings WHERE key IN ({marks})", ARR_SETTING_KEYS)  # nosec B608
            security_event_or_raise(
                conn,
                event="settings.write",
                actor=admin,
                ip=get_client_ip(request),
                detail={"removed": list(ARR_SETTING_KEYS)},
            )
            # Not wanted only while their files might still come with the move.
            adopt_titles.want_left_out(conn)
        # A move waiting to be applied or tried again lets go of its keys.
        setup_import.let_waiting_moves_go()
    current.carry_over()
    return respond_ok()


@router.put("/api/settings")
def api_update_settings(
    request: Request,
    body: _SettingsPut,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Persist settings from the request body.

    Sensitive keys (every secret, URL field, mail address, base_url and deletion setting) need
    a recent-reauth ticket; see SENSITIVE_KEYS and _touches_sensitive_keys. Without it the
    entire PUT is rejected with 403, even if only some keys are sensitive. The write and audit row share
    one BEGIN IMMEDIATE transaction via security_event_or_raise, so a high-impact change
    never lacks an audit trail.
    """
    body_dict: dict[str, object] = body.model_dump(
        exclude_none=True, exclude={"plex_libraries_base"}
    )
    conn = get_db()
    needs_reauth = _needs_reauth(conn, body_dict, session_token, admin)
    reserved = _reserve_settings_write(request, conn, admin, body_dict, needs_reauth=needs_reauth)
    if isinstance(reserved, JSONResponse):
        return reserved

    if needs_reauth:
        # The page asks for the password and sends the save again, which is the one that counts.
        _SETTINGS_WRITE_LIMITER.release(admin, reserved)
        return _settings_reauth_required(admin)

    url_err = _validate_url_fields(body_dict)
    if url_err is not None:
        return url_err

    if body_dict.get("evict_only_recoverable") is True and engine_mode() != "on":
        return respond_err(
            "downloads_off",
            status=422,
            message=DOWNLOADS_OFF,
            detail=[
                {
                    "loc": ["body", "evict_only_recoverable"],
                    "msg": "downloads are switched off",
                    "text": DOWNLOADS_OFF,
                }
            ],
        )

    keyless = _switch_without_key(conn, body_dict)
    if keyless is not None:
        text = f"{PROVIDER_NAMES[keyless]} needs a key before the AI can switch to it."
        return respond_err(
            "ai_key_missing",
            status=422,
            message=text,
            detail=[{"loc": ["body", "ai_provider"], "msg": "no key is set", "text": text}],
        )

    config = request.app.state.config
    with _LIBRARY_MERGE_LOCK:
        if body.plex_libraries is not None and body.plex_libraries_base is not None:
            body_dict["plex_libraries"] = _merge_libraries(
                conn, body.plex_libraries, body.plex_libraries_base
            )
        if body.disk_thresholds is not None:
            refused = _unreadable_paths(body.disk_thresholds)
            if refused:
                return respond_err(
                    "disk_path_unreadable",
                    status=422,
                    message=" ".join(str(r["text"]) for r in refused),
                    detail=refused,
                )
            thresholds = _merge_disk_thresholds(conn, body.disk_thresholds)
            if thresholds is None:
                del body_dict["disk_thresholds"]
            else:
                body_dict["disk_thresholds"] = thresholds
        return _persist_settings(request, conn, body_dict, config.secret_key, admin, now_iso())


def _resolve_tester_dispatch(
    service: str, admin: str, *, auto: bool, cached: bool = True
) -> tuple[Callable[[dict[str, object]], JSONResponse] | None, JSONResponse | None]:
    """Look up service's tester and gate cache and rate-limit replies. Returns (tester, None)
    to proceed with a fresh run, or (None, response) for unknown-service, cache-hit and
    rate-limit replies. Cache hits bypass the limiter so a settings page reload does not eat
    the per-minute budget, and a check the page makes by itself (*auto*) has a budget of its own.
    With *cached* False the cache is not read.
    """
    tester = _SERVICE_TESTERS.get(service)
    if tester is None:
        # Use the canonical envelope: ``error`` is the machine-readable
        # code, the human-readable name of the unknown service goes in
        # ``message`` so a frontend can surface it without parsing the
        # error code.
        return None, respond_err(
            "unknown_service",
            status=400,
            message=f"Unknown service: {service!r}",
        )
    hit = _cache_get(service) if cached else None
    if hit is not None:
        payload, status_code = hit
        return None, JSONResponse(payload, status_code=status_code)
    limiter = _SETTINGS_AUTO_TEST_LIMITER if auto else _SETTINGS_TEST_LIMITER
    if not limiter.check(admin):
        logger.warning("rate_limit.throttled scope=actor actor=%s", _sanitise_log_field(admin))
        return None, too_many(limiter, admin, "Too many tests.")
    return tester, None


def _load_tester_settings(
    service: str, conn: sqlite3.Connection, secret_key: str
) -> tuple[dict[str, object] | None, JSONResponse | None]:
    """Load only the settings keys service's tester needs (see _SERVICE_TESTER_KEYS), so
    testing one service does not decrypt every secret. Returns (settings, None) or (None,
    error_response) when decryption fails.
    """
    needed_keys = _SERVICE_TESTER_KEYS.get(service)
    try:
        return _load_settings(conn, secret_key, keys=needed_keys), None
    except ConfigDecryptError as exc:
        logger.warning("Service test decrypt failed for %s key=%s", service, exc.key)
        return None, _failure(
            f"decrypt_failed: {exc.key}", "The saved key couldn’t be read. Save it again."
        )


def _run_tester_with_timeout(
    service: str,
    tester: Callable[[dict[str, object]], JSONResponse],
    settings: dict[str, object],
) -> JSONResponse:
    """Run tester under a hard _TESTER_TIMEOUT_SECONDS cap: an unreachable Plex once pinned the
    request thread for 35 s through stacked timeouts. The response is returned verbatim so
    the caller can cache the body and keep the original HTTP envelope.
    """
    # No ``with`` block: its exit waits for the hung thread. A thread that outlives the cap
    # ends when the tester's own HTTP timeout fires; the per-admin rate limits on the route
    # bound how many can be started meanwhile.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(tester, settings)
        try:
            return future.result(timeout=_TESTER_TIMEOUT_SECONDS)
        except concurrent.futures.TimeoutError:
            logger.warning(
                "Service test exceeded %.0fs cap for %s — returning timeout",
                _TESTER_TIMEOUT_SECONDS,
                service,
            )
            return _failure("timeout", _TIMED_OUT)
    except Exception:  # rationale: dispatch fanout for arbitrary tester callables; a single broken tester must not surface as a 500 on the settings page.
        logger.exception("Service test failed for %s", service)
        return respond_failure("Service connection test failed", status=200)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _cache_tester_response(service: str, response: JSONResponse, generation: int) -> JSONResponse:
    """Decode the tester response body and cache the JSON payload. A non-JSON body returns the
    raw response unchanged, preserving its status code and headers.
    """
    try:
        payload = json.loads(bytes(response.body).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return response
    if isinstance(payload, dict):
        _cache_put(service, payload, response.status_code, generation=generation)
    return response


def _typed_values(service: str, body: SettingsUpdate | None) -> dict[str, str]:
    """The values typed into service's card that its tester reads; empty for a test of the
    saved settings."""
    if body is None:
        return {}
    keys = _SERVICE_TESTER_KEYS.get(service, set())
    sent = body.model_dump(exclude_none=True)
    return {key: str(value) for key, value in sent.items() if key in keys}


def _is_destination(key: str) -> bool:
    """Whether key names where a tester sends its secret; every other host is fixed."""
    return key.endswith("_url") or key in (
        "smtp_host",
        "smtp_port",
        "smtp_security",
        "ses_region",
    )


def _lay_over_saved(
    typed: dict[str, str], saved: dict[str, object]
) -> tuple[dict[str, object], bool]:
    """Return the saved settings with what was typed laid over them, and whether a saved
    secret goes to a destination other than the saved one. A masked or blank secret keeps
    the saved one; the sentinel that would delete it on a save tests without it."""
    settings = dict(saved)
    for key, value in typed.items():
        if key in SECRET_FIELDS:
            if value == SECRET_CLEAR_SENTINEL:
                settings.pop(key, None)
                continue
            if value.strip() in ("", SECRET_PLACEHOLDER):
                continue
        settings[key] = value
    secrets_reused = any(
        settings.get(key) and settings.get(key) == saved.get(key)
        for key in SECRET_FIELDS & settings.keys()
    )
    moved = any(
        _is_destination(key) and value.strip() not in ("", str(saved.get(key) or "").strip())
        for key, value in typed.items()
    )
    return settings, secrets_reused and moved


def _test_reauth_required(admin: str, service: str) -> JSONResponse:
    logger.warning(
        "settings.test_rejected user=%s service=%s reason=reauth_required",
        _sanitise_log_field(admin),
        service,
    )
    return respond_err(
        "reauth_required",
        status=403,
        message="Enter your password to send a saved key to a new address.",
        reauth_required=True,
    )


@router.post("/api/settings/test/{service}")
def api_test_service(
    service: str,
    request: Request,
    body: SettingsUpdate | None = None,
    auto: bool = False,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Test connectivity for a named service using the stored settings, with any values the
    request body holds laid over them.

    One endpoint dispatches through _SERVICE_TESTERS (service name to tester); unknown names
    return 400. Layered on top:

    * A per-admin rate limit (10/min, 60/day) stops a logged-in attacker chaining tests to
      flood Plex or the mail provider. The page's own checks send ``auto`` and have their own
      (40/min, 400/day). Both guard real invocations only; cache-served replies bypass them.
      Typed values are counted before the save's URL checks, which may look names up.
    * Decryption is limited to the keys the tester needs (see _SERVICE_TESTER_KEYS),
      avoiding a plaintext exposure window for every secret.
    * Each tester runs under a hard _TESTER_TIMEOUT_SECONDS cap.
    * Typed values pass the save's URL checks first. Their result is neither read from nor
      put in the cache, which holds the saved settings' results. A saved secret sent to a
      typed address other than the saved one needs a recent reauth, as saving it would.
    """
    conn = get_db()
    config = request.app.state.config
    refused = _KEY_REFUSED.get(service)
    if refused is not None and refused(conn, config.secret_key):
        # A passing result kept from before the refusal must not hide it.
        _invalidate_test_cache_for_keys({f"{service}_api_key"})
    typed = _typed_values(service, body)
    typed_settings: dict[str, object] | None = None
    if typed:
        tester, short_circuit = _resolve_tester_dispatch(service, admin, auto=auto, cached=False)
        if short_circuit is not None:
            return short_circuit
        url_err = _validate_url_fields(typed)
        if url_err is not None:
            return url_err
        saved, decrypt_err = _load_tester_settings(service, conn, config.secret_key)
        if decrypt_err is not None:
            return decrypt_err
        typed_settings, moved = _lay_over_saved(typed, saved or {})
        if moved and not has_recent_reauth(conn, session_token, admin):
            return _test_reauth_required(admin, service)
    else:
        tester, short_circuit = _resolve_tester_dispatch(service, admin, auto=auto, cached=True)
        if short_circuit is not None:
            return short_circuit
    if tester is None:  # _resolve_tester_dispatch guarantees one or the other
        raise RuntimeError(
            f"tester is None for service={service!r} after dispatch — invariant violated"
        )

    if typed_settings is not None:
        return _run_tester_with_timeout(service, tester, typed_settings)

    generation = _cache_generation(service)
    settings, decrypt_err = _load_tester_settings(service, conn, config.secret_key)
    if decrypt_err is not None:
        return decrypt_err
    if settings is None:  # _load_tester_settings guarantees one or the other
        raise RuntimeError(
            f"settings is None for service={service!r} after decrypt — invariant violated"
        )

    response = _run_tester_with_timeout(service, tester, settings)
    return _cache_tester_response(service, response, generation)


@router.get("/api/plex/libraries")
def api_plex_libraries(
    request: Request, counts: bool = False, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Plex's libraries and the server's name; with ``?counts=1``, how many titles each holds.

    ``folders_here`` is each of a library's ``folders`` where a scan found its files, or as Plex
    names it where that is the same or not known. ``lost`` says that a scan looked for files of
    the library and could not place them; ``found_in`` is the folder they are in after all, null
    where they are in none."""
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.library import plex_folders, plex_paths

    conn = get_db()
    config = request.app.state.config
    try:
        client = build_plex_from_db(conn, config.secret_key)
        if client is None:
            return respond_err(
                "plex_not_configured",
                status=200,
                message="Plex URL and token are not set up.",
                libraries=[],
            )
        decided = plex_paths.in_force(conn)
        libraries: list[dict[str, Any]] = [dict(lib) for lib in client.get_libraries(counts=counts)]
        for lib in libraries:
            if "folders" in lib:
                mapper = plex_folders.mapper_of(decided, lib["id"])
                lib["folders_here"] = [plex_paths.placed(mapper, f) for f in lib["folders"]]
            if (found := decided.get(lib["id"])) and found.lost:
                lib |= {"lost": True, "found_in": found.found_in}
        return JSONResponse(
            {"libraries": libraries, "server": plain_text(client.server.friendlyName, 80)}
        )
    except (
        SafeHTTPError,
        SSRFRefused,
        # rationale: PlexClient uses plexapi which maintains its own requests
        # session; ``get_libraries`` calls ``server.library.sections()``
        # which does not route through SafeHTTPClient, so bare
        # RequestException can escape (confirmed in plex.py:334,368).
        # Removing this catch would surface transport errors as 500s.
        _requests.RequestException,
        ConfigDecryptError,
        # a wrong or expired token surfaces as plexapi's Unauthorized
        PlexApiException,
        ValueError,
        # a reply that is not a Plex server's answer: only that one is handled below
        ParseError,
        TypeError,
        AttributeError,
    ) as exc:
        if isinstance(exc, (ParseError, TypeError, AttributeError)) and not is_not_plex_reply(exc):
            raise
        if isinstance(exc, (SafeHTTPError, _requests.RequestException, PlexApiException)) or (
            is_not_plex_reply(exc)
        ):
            # A wrong address, a refused token or a server that is down is an expected
            # state, not a fault: one line, no traceback.
            logger.warning("Failed to fetch Plex libraries: %s", type(exc).__name__)
        else:
            logger.exception("Failed to fetch Plex libraries")
        return respond_err(
            "fetch_failed",
            status=200,
            message="Couldn’t get the libraries from Plex. Try again.",
            libraries=[],
        )


#: Whether mediaman may delete in each folder; its own reads, as a folder is no disk reading.
_delete_checks: DiskReads[str] = DiskReads(4)

#: The most folders one disk-usage call judges for deletion.
_MAX_FILES_FOLDERS = 16


_MISSING: dict[str, float] = {}
_NOT_ALLOWED: dict[str, float] = {}


def _read_safe_disk_usage(path: str) -> dict[str, float]:
    """Return the usage of *path*'s disk, or ``_NOT_ALLOWED`` or ``_MISSING`` in its place.

    What is not allowed is the same whether or not it exists: only a path under an allowed
    root may be told from a missing one.
    """
    resolved = resolve_safe_readonly_path(path, disk_usage_allowed_roots())
    if resolved is None:
        return _NOT_ALLOWED
    try:
        usage = shutil.disk_usage(str(resolved))
    except FileNotFoundError:
        return _MISSING
    except OSError:
        logger.exception("Failed to read disk usage for %s", resolved)
        raise
    return {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "usage_pct": round(usage.used / usage.total * 100, 1) if usage.total > 0 else 0.0,
    }


@router.get("/api/settings/disk-usage")
def api_disk_usage(
    request: Request,
    path: str = "",
    files: Annotated[list[str] | None, Query()] = None,
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """How full *path*'s disk is, and whether mediaman may delete in each folder of *files*,
    the folders the library's files are in, or in *path* when none are given."""
    if not path:
        return respond_err("path_required", status=400, message="Give a folder to check.")
    files = [f for f in files or [] if f] or [path]
    if len(files) > _MAX_FILES_FOLDERS:
        return respond_err("too_many_folders", status=400)
    if any(len(p) > 4096 for p in files) or len(path) > 4096:
        return respond_err("path_too_long", status=400)

    usage = settings_disk_reads.read(path, _read_safe_disk_usage)
    if usage is None:
        return respond_err("fetch_failed", message="Couldn’t read how full the disk is. Try again.")
    if usage is _NOT_ALLOWED:
        return respond_err("not_allowed", status=403, message="This page may not read this folder.")
    if usage is _MISSING:
        return respond_err("not_found", status=404, message="Folder not found.")
    roots = read_delete_allowed_roots_setting(get_db(), quiet=True)
    states = _delete_checks.read_all(files, lambda folder: delete_state(folder, roots))
    deletable = {folder: state for folder, state in states.items() if state is not None}
    return JSONResponse({**usage, "deletable": deletable})
