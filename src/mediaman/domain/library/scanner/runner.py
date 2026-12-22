"""Shared scan execution logic.

Extracts the "build everything from DB settings and run a scan" logic so it
can be called from both the manual trigger route (scan.py) and the scheduled
lifespan job (main.py) without duplication.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, NamedTuple, TypedDict, cast

import requests
from plexapi.exceptions import Unauthorized

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.build import arr_key_unreadable
from mediaman.domain.acquisition.build import (
    build_radarr_from_db as _build_radarr,
)
from mediaman.domain.acquisition.build import (
    build_sonarr_from_db as _build_sonarr,
)
from mediaman.domain.library.metadata.build import build_plex_from_db as _build_plex
from mediaman.domain.library.scanner import repository
from mediaman.domain.library.scanner.repository.scheduled_actions import has_pending_unmonitors
from mediaman.platform.http import SafeHTTPError, SSRFRefused
from mediaman.shared.audit import log_audit
from mediaman.shared.settings_reader import ConfigDecryptError, get_int_setting
from mediaman.shared.time import now_iso

if TYPE_CHECKING:
    from mediaman.domain.acquisition.base import ArrClient
    from mediaman.domain.library.metadata.plex import PlexClient


# Lowest and highest value each cleanup day setting may take. The Settings
# page and its API enforce these on input; readers clamp to them as well, so
# a value stored before the bounds existed cannot drive a scan or a query.
DAY_SETTING_RANGES: dict[str, tuple[int, int]] = {
    "min_age_days": (1, 365),
    "inactivity_days": (1, 365),
    "grace_days": (1, 90),
}

# Value used when a day setting is missing or cannot be read.
DAY_SETTING_DEFAULTS: dict[str, int] = {
    "min_age_days": 30,
    "inactivity_days": 30,
    "grace_days": 14,
}


def get_day_setting(conn: sqlite3.Connection, key: str, *, default: int) -> int:
    """Return a cleanup day setting held to its allowed range.

    The stored row is never changed; only the value handed back is clamped.
    """
    low, high = DAY_SETTING_RANGES[key]
    return max(low, min(high, get_int_setting(conn, key, default=default)))


SCAN_SKIPPED_NO_PLEX = "Plex not configured"
SCAN_SKIPPED_PLEX_UNREACHABLE = "Plex couldn’t be reached"
SCAN_FAILED_NO_LIBRARY = "no library could be read from Plex"
SCAN_FAILED_PLEX_UNREACHABLE = (
    "couldn’t reach Plex — check the Plex URL in Settings and that the server is running"
)
SCAN_FAILED_PLEX_REFUSED = "Plex refused the token — check the Plex token in Settings"
SCAN_FAILED_SETTINGS_UNREADABLE = "saved settings couldn’t be read — check the secret key"
#: What a failed scan may say of itself: each names no address, token or exception text.
SCAN_FAILURE_REASONS = frozenset(
    {
        SCAN_FAILED_NO_LIBRARY,
        SCAN_FAILED_PLEX_UNREACHABLE,
        SCAN_FAILED_PLEX_REFUSED,
        SCAN_FAILED_SETTINGS_UNREADABLE,
    }
)


def plex_failure(exc: BaseException) -> str | None:
    """Return why Plex could not be used, from what building or asking it raised.

    ``"refused"`` for a token Plex turned away, ``"unreadable"`` for a token that could not
    be decrypted, ``"unreachable"`` for no answer, or None for anything else.
    """
    if isinstance(exc, Unauthorized) or (
        isinstance(exc, SafeHTTPError) and exc.status_code in (401, 403)
    ):
        return "refused"
    if isinstance(exc, ConfigDecryptError):
        return "unreadable"
    if isinstance(exc, (requests.RequestException, SafeHTTPError)):
        return "unreachable"
    return None


#: Reasons a scan run stored in earlier wording, as they are said now.
SCAN_EARLIER_REASONS = {
    "couldn't reach Plex — check the Plex URL in Settings and that the server is running": (
        SCAN_FAILED_PLEX_UNREACHABLE
    ),
    "saved settings could not be read — check the secret key": SCAN_FAILED_SETTINGS_UNREADABLE,
}

_PLEX_FAILED_REASONS = {
    "refused": SCAN_FAILED_PLEX_REFUSED,
    "unreadable": SCAN_FAILED_SETTINGS_UNREADABLE,
    "unreachable": SCAN_FAILED_PLEX_UNREACHABLE,
}


class ScanSummary(TypedDict, total=False):
    """Return type for run_scan_from_db and ScanEngine.run_scan.

    All keys are optional (``total=False``) because the type is also used
    for the lightweight mediaman.domain.library.scanner.engine.ScanEngine.sync_library
    return value which only populates a subset.  The canonical full-scan
    keys are:

    * ``scanned`` — total items examined across all libraries.
    * ``errors`` — items that raised an unexpected exception.
    * ``removed`` — orphaned DB rows whose Plex key no longer exists.
    * ``skipped_reason`` — set alone when the scan did not run at all.
    * ``left_out`` — why each library Plex was not read for was left out, by its id;
      absent from what run_scan_from_db returns.
    * ``left_out_notes`` — the same as a sentence each, set by run_scan_from_db.
    * ``failed_reason`` — set when the scan read none of its libraries.

    Do NOT add new keys here without also updating ScanEngine.run_scan
    and any callers that check specific keys — this is the single source of
    truth for the shape of the summary dict.
    """

    scanned: int
    errors: int
    removed: int
    skipped_reason: str
    left_out: dict[str, str]
    left_out_notes: list[str]
    failed_reason: str


def scan_end(summary: ScanSummary) -> tuple[str, str | None]:
    """Return the status a scan run ends with, and what there is to say of it."""
    if reason := summary.get("skipped_reason"):
        return "skipped", reason
    if reason := summary.get("failed_reason"):
        return "error", reason
    return "done", "; ".join(summary.get("left_out_notes", [])) or None


class PlexClientBundle(NamedTuple):
    """Return type for _build_plex_client.

    NamedTuple (not TypedDict) because callers use positional tuple unpacking
    (``plex, lib_ids, lib_types, lib_titles = result[:4]``), which TypedDict
    doesn't support.
    """

    plex: PlexClient
    lib_ids: list[str]
    lib_types: dict[str, str]
    lib_titles: dict[str, str]
    lib_uuids: dict[str, str]


logger = logging.getLogger(__name__)

# Audit rows about a Plex library rather than an item carry this prefix and its id.
_LIBRARY_AUDIT_ID = "_library:"
# Settings key holding which libraries the last scan could not read from Plex: the reason of
# each by its id.
_UNREAD_KEY = "libraries_unread"


# Module-level Plex client cache. Rebuilding PlexClient on every
# ``run_library_sync`` call (every 30 min by default) would re-validate the
# URL via the SSRF guard and decrypt the stored token each time. The
# cache reuses the existing client until the underlying settings change, keyed
# on a hash of (raw plex_url, raw encrypted plex_token row). The hash
# deliberately uses the raw encrypted token so we never need to decrypt just
# to check freshness.
_PLEX_CLIENT_CACHE: dict[str, PlexClient] = {}
_PLEX_CLIENT_CACHE_LOCK = threading.Lock()


def _plex_settings_fingerprint(conn: sqlite3.Connection) -> str | None:
    """Return a stable fingerprint of the Plex-related settings.

    The fingerprint is an SHA-256 hash of the raw stored ``plex_url``
    plus the **raw encrypted** ``plex_token`` row (no decryption
    needed). Returns ``None`` when either setting is missing — callers
    treat that as "Plex not configured" and skip the cache.
    """
    url_row = conn.execute("SELECT value FROM settings WHERE key='plex_url'").fetchone()
    tok_row = conn.execute("SELECT value FROM settings WHERE key='plex_token'").fetchone()
    if not url_row or not url_row["value"] or not tok_row or not tok_row["value"]:
        return None
    h = hashlib.sha256()
    h.update(b"plex_url:")
    h.update(str(url_row["value"]).encode("utf-8"))
    h.update(b"\x00plex_token:")
    h.update(str(tok_row["value"]).encode("utf-8"))
    return h.hexdigest()


def _reset_plex_client_cache() -> None:
    """Clear the cached Plex client. Test helper; safe to call any time."""
    with _PLEX_CLIENT_CACHE_LOCK:
        _PLEX_CLIENT_CACHE.clear()


def _load_library_ids(conn: sqlite3.Connection) -> list[str]:
    """Read plex_libraries from settings, returning [] on missing or corrupt JSON."""
    raw = repository.read_setting(conn, "plex_libraries")
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return [str(v) for v in parsed] if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        logger.warning("plex_libraries setting contains invalid JSON — scanning no libraries")
        return []


class DiskThreshold(NamedTuple):
    path: str
    percent: int


def read_disk_threshold(cfg: object) -> DiskThreshold | None:
    """Return a library's entry of ``disk_thresholds``, or None when it has no limit.

    Raises ValueError when the entry cannot be read.
    """
    if not cfg:
        return None
    if not isinstance(cfg, dict):
        raise ValueError("not an object")
    path, threshold = cfg.get("path"), cfg.get("threshold")
    if not path or not threshold:
        return None
    try:
        percent = int(threshold)
    except (TypeError, OverflowError) as exc:
        raise ValueError("not a percentage") from exc
    if percent <= 0:
        return None
    # No disk has a path with a null byte.
    if not isinstance(path, str) or "\0" in path:
        raise ValueError("not a path")
    return DiskThreshold(path, percent)


def _left_out_note(lib_id: str, reason: str, lib_titles: Mapping[str, str]) -> str:
    return f"Plex library '{lib_titles.get(lib_id, lib_id)}' was not scanned: {reason}"


def _audit_left_out(
    conn: sqlite3.Connection,
    key: str,
    left_out: Mapping[str, str],
    lib_titles: Mapping[str, str],
) -> None:
    """Record in the history each library left out that was not, for the same reason, the last time.

    *left_out* gives the reason of each; the settings row *key* holds those of the last time.
    """
    before = _read_left_out(conn, key)
    for lib_id, reason in left_out.items():
        if before.get(lib_id) != reason:
            log_audit(
                conn,
                _LIBRARY_AUDIT_ID + lib_id,
                "library_left_out",
                _left_out_note(lib_id, reason, lib_titles),
            )
    if left_out != before:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, json.dumps(left_out), now_iso()),
        )
    conn.commit()


def _read_left_out(conn: sqlite3.Connection, key: str) -> dict[str, object]:
    """Return what _audit_left_out stored, nothing when it cannot be read."""
    try:
        stored = json.loads(repository.read_setting(conn, key) or "{}")
    except ValueError:
        return {}
    return stored if isinstance(stored, dict) else {}


def _say_what_was_left_out(
    conn: sqlite3.Connection,
    summary: ScanSummary,
    lib_ids: Collection[str],
    lib_titles: Mapping[str, str],
) -> ScanSummary:
    """Audit the libraries a scan of *lib_ids* could not read from Plex, and name them in its summary.

    The scan failed if it read none.
    """
    left_out = summary.pop("left_out", {})
    _audit_left_out(conn, _UNREAD_KEY, left_out, lib_titles)
    if not left_out:
        return summary
    summary["left_out_notes"] = [
        _left_out_note(lib_id, reason, lib_titles) for lib_id, reason in left_out.items()
    ]
    if left_out.keys() >= set(lib_ids):
        summary["failed_reason"] = SCAN_FAILED_NO_LIBRARY
    return summary


def _get_or_build_plex(conn: sqlite3.Connection, secret_key: str) -> PlexClient | None:
    """Return a cached PlexClient, rebuilding only when settings change.

    Cache key: SHA-256 of (raw ``plex_url`` value, raw encrypted
    ``plex_token`` value). Any settings change invalidates the entry.

    Returns ``None`` when Plex is unconfigured. Re-raises ``SSRFRefused``
    from the SSRF guard to the caller so it can log + skip.

    Avoids the per-invocation cost of SSRF re-validation and token
    decryption on the hot ``run_library_sync`` path.
    """
    fp = _plex_settings_fingerprint(conn)
    if fp is None:
        # No usable settings — also clear any stale cached client.
        with _PLEX_CLIENT_CACHE_LOCK:
            _PLEX_CLIENT_CACHE.clear()
        return None

    with _PLEX_CLIENT_CACHE_LOCK:
        cached = _PLEX_CLIENT_CACHE.get(fp)
    if cached is not None:
        return cached

    plex = _build_plex(conn, secret_key)
    if plex is None:
        return None

    with _PLEX_CLIENT_CACHE_LOCK:
        # Drop other entries: at most one Plex configuration is in
        # use at a time and we don't want to leak old clients.
        _PLEX_CLIENT_CACHE.clear()
        _PLEX_CLIENT_CACHE[fp] = plex
    return plex


def _build_plex_client(conn: sqlite3.Connection, secret_key: str) -> PlexClientBundle | None:
    """Build a PlexClient and resolve library metadata from DB settings.

    Returns a ``(plex, lib_ids, lib_types, lib_titles)`` tuple, or ``None``
    if the required ``plex_url`` / ``plex_token`` settings are absent
    **or** if the configured Plex URL fails the SSRF guard at use-time.

    The caller is responsible for any further configuration (*arr clients,
    etc.) before constructing a ScanEngine.

    PlexClient construction is delegated to
    mediaman.domain.library.metadata.build.build_plex_from_db to avoid
    duplicating the URL/token lookup and decrypt logic. The
    ``PlexClient`` constructor itself revalidates the configured URL,
    so a stored URL that has since started resolving to an internal
    or metadata address is refused here rather than at the first
    network call. The constructed client is cached at module scope
    keyed on the settings fingerprint so subsequent calls with the
    same configuration reuse it.
    """
    try:
        plex = _get_or_build_plex(conn, secret_key)
    except SSRFRefused:
        # PlexClient constructor refused the URL (SSRF guard). Log
        # without surfacing the URL itself — it may carry topology
        # information — and skip the scan rather than crash.
        logger.exception(
            "Plex client build refused by SSRF guard — verify plex_url in settings. Scan skipped."
        )
        return None
    if plex is None:
        return None

    lib_ids = _load_library_ids(conn)
    plex_libs = plex.get_libraries()
    lib_types: dict[str, str] = {lib["id"]: lib["type"] for lib in plex_libs}
    lib_titles: dict[str, str] = {lib["id"]: lib["title"] for lib in plex_libs}
    lib_uuids = {lib["id"]: lib["uuid"] for lib in plex_libs if "uuid" in lib}

    return PlexClientBundle(plex, lib_ids, lib_types, lib_titles, lib_uuids)


def run_scan_from_db(conn: sqlite3.Connection, secret_key: str) -> ScanSummary:
    """Build a ScanEngine from DB settings and execute a full scan.

    Reads all required configuration from the ``settings`` table — Plex URL/
    token, library IDs and optional Sonarr/Radarr URLs — then constructs the
    relevant clients and runs the scan. The scan stores what Plex lists and
    does its weekly follow-ups; it schedules and removes no title.

    Returns the summary dict from ScanEngine.run_scan, or an empty
    dict carrying only ``skipped_reason`` if the minimum required settings
    (plex_url / plex_token) are absent or the Plex client cannot be built.

    Args:
        conn: Open SQLite connection with row_factory set to sqlite3.Row.
        secret_key: Application secret used for decrypting stored tokens.
    """
    from mediaman.domain.library.scanner.engine import ScanEngine

    plex_url = repository.read_setting(conn, "plex_url")
    plex_token = repository.read_setting(conn, "plex_token")
    try:
        result = _build_plex_client(conn, secret_key)
    except (Unauthorized, SafeHTTPError, requests.RequestException, ConfigDecryptError) as exc:
        kind = plex_failure(exc)
        if kind is None:  # pragma: no cover — every type caught has a kind
            raise
        logger.warning("Scan failed — Plex could not be used (%s: %s)", kind, type(exc).__name__)
        return {"failed_reason": _PLEX_FAILED_REASONS[kind]}
    if result is None:
        # A configured but refused or unbuildable client also lands here.
        if not plex_url or not plex_token:
            logger.warning("Scan skipped — plex_url or plex_token not configured")
            return {"skipped_reason": SCAN_SKIPPED_NO_PLEX}
        logger.warning("Scan skipped — Plex client could not be built")
        return {"skipped_reason": SCAN_SKIPPED_PLEX_UNREACHABLE}
    plex, lib_ids, lib_types, lib_titles = result[:4]

    from mediaman.domain.eviction.run import PASS_LOCK

    # The rows it works from are not claimed, so an eviction pass must not work from them too.
    with PASS_LOCK:
        _unmonitor_deleted(conn, secret_key)

    # With the engine on, the dates come from it and no arr is built or asked.
    use_arr = not arr_or_engine.engine_on()
    sonarr_client = _build_sonarr(conn, secret_key) if use_arr else None
    radarr_client = _build_radarr(conn, secret_key) if use_arr else None
    clients = {"Radarr": radarr_client, "Sonarr": sonarr_client}

    engine = ScanEngine(
        conn=conn,
        plex_client=plex,
        library_ids=lib_ids,
        library_types=lib_types,
        library_titles=lib_titles,
        secret_key=secret_key,
        sonarr_client=sonarr_client,
        radarr_client=radarr_client,
        unusable_arrs=_unreadable_keys(conn, secret_key, clients) if use_arr else (),
    )
    return _say_what_was_left_out(conn, engine.run_scan(), lib_ids, lib_titles)


def _unreadable_keys(
    conn: sqlite3.Connection, secret_key: str, clients: dict[str, ArrClient | None]
) -> set[str]:
    """Name each service of *clients* built as not set up whose saved API key cannot be read."""
    unreadable = {
        service
        for service, client in clients.items()
        if client is None and arr_key_unreadable(conn, service.lower(), secret_key)
    }
    for service in unreadable:
        logger.warning(
            "The %s API key cannot be decrypted (was MEDIAMAN_SECRET_KEY changed?) — "
            "%s is not told of deletions until it is saved again",
            service,
            service,
        )
    return unreadable


def _unmonitor_deleted(conn: sqlite3.Connection, secret_key: str) -> None:
    """Tell Radarr/Sonarr of the deletions a run that died did not get to tell them of."""
    if arr_or_engine.engine_on() or not has_pending_unmonitors(conn):
        return
    from mediaman.domain.library.scanner.deletions import ArrTurn, rescan_deleted, unmonitor_deleted

    clients: dict[str, ArrClient | None] = {}
    turn = ArrTurn()
    for service, build in (("Radarr", _build_radarr), ("Sonarr", _build_sonarr)):
        try:
            clients[service] = build(conn, secret_key)
        # rationale: one service's unreadable setting must not stop the other's, nor the sync.
        except Exception:
            logger.exception("Building the %s client failed — sync unaffected", service)
            turn.unusable.add(service)
    turn.unusable |= _unreadable_keys(conn, secret_key, clients)
    radarr, sonarr = clients.get("Radarr"), clients.get("Sonarr")
    try:
        unmonitor_deleted(conn, radarr_client=radarr, sonarr_client=sonarr, turn=turn)
        rescan_deleted(conn, radarr_client=radarr, sonarr_client=sonarr, turn=turn)
    # rationale: an unreadable setting or a payload of the wrong shape must not stop the sync.
    except Exception:
        logger.exception("Unmonitoring deleted titles failed — sync unaffected")


def _link_arr_ids(conn: sqlite3.Connection, secret_key: str) -> None:
    """Keep each title's Radarr/Sonarr link current; a failure leaves the sync alone."""
    if arr_or_engine.engine_on():
        return
    from mediaman.domain.library.scanner.arr_link import link_arr_ids

    clients: dict[str, ArrClient | None] = {}
    for service, build in (("Radarr", _build_radarr), ("Sonarr", _build_sonarr)):
        try:
            clients[service] = build(conn, secret_key)
        # rationale: one service's unreadable setting must not stop the other's, nor the sync.
        except Exception:
            logger.exception("Building the %s client failed — sync unaffected", service)
    try:
        link_arr_ids(conn, radarr_client=clients.get("Radarr"), sonarr_client=clients.get("Sonarr"))
    except sqlite3.Error:
        logger.exception("Linking titles to Radarr/Sonarr failed — sync unaffected")


class SyncBusy(Exception):
    """An eviction pass or a scan holds the library, and the caller would not wait."""


def run_library_sync(
    conn: sqlite3.Connection, secret_key: str, *, wait: bool = True, full: bool = False
) -> ScanSummary:
    """Sync library from Plex without the weekly scan's follow-ups.

    A lightweight operation that updates media_items from Plex. No
    newsletter, no picks. Designed to run
    frequently (every N minutes) to keep the library current.

    It drops titles Plex no longer lists, so it waits for an eviction pass to end, and none
    begins while it runs. With *wait* off it raises `SyncBusy` instead of waiting, for a
    person's press that must answer. With *full* every library is read whole, not just for
    what changed.
    """
    from mediaman.domain.eviction.run import PASS_LOCK
    from mediaman.domain.library.scanner.engine import ScanEngine

    if not PASS_LOCK.acquire(blocking=wait):
        raise SyncBusy
    try:
        _unmonitor_deleted(conn, secret_key)
        bundle = _build_plex_client(conn, secret_key)
        if bundle is None:
            logger.debug("Library sync skipped — Plex not configured")
            return {}
        engine = ScanEngine(
            conn=conn,
            plex_client=bundle.plex,
            library_ids=bundle.lib_ids,
            library_types=bundle.lib_types,
            library_titles=bundle.lib_titles,
            library_uuids=bundle.lib_uuids,
            secret_key=secret_key,
        )
        result = engine.sync_library(full=full)
        _link_arr_ids(conn, secret_key)
    finally:
        PASS_LOCK.release()

    # Check for completed downloads and notify requester by email
    try:
        from mediaman.domain.downloads.notifications import check_download_notifications

        check_download_notifications(conn, secret_key)
    except (sqlite3.Error, requests.RequestException, SafeHTTPError, ArrError):
        logger.exception("Download notification check failed — sync results unaffected")

    return cast(ScanSummary, result)
