"""Download status polling endpoint (GET /api/download/status)."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Literal, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_optional_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads.format import build_item
from mediaman.domain.downloads.format._types import DownloadItem
from mediaman.domain.downloads.strip import WAITING_LINE
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, TitleKey
from mediaman.domain.setup.progress import setup_note
from mediaman.platform.crypto import generate_poll_token, validate_poll_token
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_err
from mediaman.web.routes._ids import TMDB_ID_MAX
from mediaman.web.routes.download._cache_keys import _key_fingerprint
from mediaman.web.routes.download._season import season_of_media_id
from mediaman.web.routes.downloads_strip import library_of, library_title

from ._engine import engine_status

logger = logging.getLogger(__name__)

router = APIRouter()

# Rate-limiter is process-scoped: per-IP counters must persist across requests
# in the same worker to enforce the rolling window correctly.
_DOWNLOAD_STATUS_LIMITER = RateLimiter(max_attempts=120, window_seconds=60)

# Per-title status cache. The confirm page polls every few seconds and a public link can be
# polled by many tabs, so back-to-back polls share one answer. The TTL is half the poll
# interval, so what a poll shows is at most one beat stale.

_STATUS_CACHE_TTL_SECONDS = 2.5
# rationale: bounded to prevent unbounded growth — with many unique
# (service, tmdb_id) pairs under sustained load the dict would otherwise
# grow without limit; max 200 entries with clear-on-overflow is the
# safety net (TTL alone only evicts on hit, not proactively).
_STATUS_CACHE_MAX_ENTRIES = 200
_STATUS_CACHE_LOCK = threading.Lock()
# Per-process per-(service, tmdb_id) status cache; must be in-process state
# so the short TTL reduces outbound amplification for unauthenticated polls
# across requests handled by the same worker.
# (service, tmdb_id, season, secret_key_fingerprint) -> (timestamp, status_dict)
_STATUS_CACHE: dict[tuple[str, int, int | None, str], tuple[float, DownloadItem]] = {}

# A poll token with less than this many seconds left (half its default
# 600-second life) is replaced in the status response, so a page left open
# on a long download keeps polling instead of freezing at the token's expiry.
_POLL_TOKEN_REFRESH_SECONDS = 300

# Renewal stops this long after the first token of a chain was issued, so a
# held token cannot be kept alive forever while a download never finishes.
_POLL_TOKEN_MAX_CHAIN_SECONDS = 24 * 3600

# Life of a poll token issued before tokens carried their first-issue time;
# subtracting it from ``exp`` recovers when such a token was issued.
_LEGACY_POLL_TOKEN_TTL_SECONDS = 600


def _reset_status_cache_for_tests() -> None:
    with _STATUS_CACHE_LOCK:
        _STATUS_CACHE.clear()


_UNKNOWN_ITEM: DownloadItem = build_item(
    dl_id="",
    title="",
    media_type="movie",
    poster_url="",
    state="unknown",
    progress=0,
    eta="",
    size_done="",
    size_total="",
)


def _status(
    conn: sqlite3.Connection,
    secret_key: str,
    service: str,
    tmdb_id: int,
    season_number: int | None,
) -> DownloadItem:
    engine = current.engine()
    if service == "sonarr":
        found = engine_status(
            conn, engine, TitleKey("tv", tmdb_id), season_number, secret_key=secret_key
        )
        return _playable(conn, secret_key, found, "tv", tmdb_id, season=season_number)
    found = engine_status(conn, engine, TitleKey("movie", tmdb_id), None, secret_key=secret_key)
    title = engine.title_for("movie", tmdb_id=tmdb_id)
    year = title.year if title is not None else None
    return _playable(conn, secret_key, found, "movie", tmdb_id, year)


def _playable(
    conn: sqlite3.Connection,
    secret_key: str,
    item: DownloadItem,
    kind: str,
    tmdb_id: int,
    year: int | None = None,
    *,
    season: int | None = None,
) -> DownloadItem:
    """*item*, ready only once the library holds its title, as Downloads and the strip say;
    until then almost ready, and said to be on its way to the library, or why it cannot be
    played."""
    if item["state"] != "ready":
        return item
    if library_title(library_of(conn, secret_key), kind, tmdb_id, item["title"], year) is not None:
        return item
    waiting = cast(
        DownloadItem,
        {**item, "state": "almost_ready", "state_label": WAITING_LINE, "arriving": True},
    )
    # Imported where used: that module's imports lead back to the download routes.
    from mediaman.web.routes.watch.title_now import held_back

    key = TitleKey("movie" if kind == "movie" else "tv", tmdb_id)
    if unplayable := held_back(conn, current.engine(), key, season):
        waiting["state_label"] = unplayable["badge"]
        waiting["unplayable"] = unplayable
    return waiting


def _cached_status(
    *,
    service: str,
    tmdb_id: int,
    season_number: int | None,
    conn: sqlite3.Connection,
    secret_key: str,
) -> DownloadItem:
    key = (service, tmdb_id, season_number, _key_fingerprint(secret_key))
    now = time.monotonic()
    with _STATUS_CACHE_LOCK:
        hit = _STATUS_CACHE.get(key)
        if hit and now - hit[0] < _STATUS_CACHE_TTL_SECONDS:
            return hit[1]
    result = _status(conn, secret_key, service, tmdb_id, season_number)
    with _STATUS_CACHE_LOCK:
        if len(_STATUS_CACHE) >= _STATUS_CACHE_MAX_ENTRIES:
            # Evict expired entries first; if still full, clear wholesale.
            cutoff = now - _STATUS_CACHE_TTL_SECONDS
            stale = [k for k, (ts, _) in _STATUS_CACHE.items() if ts < cutoff]
            for k in stale:
                del _STATUS_CACHE[k]
            if len(_STATUS_CACHE) >= _STATUS_CACHE_MAX_ENTRIES:
                _STATUS_CACHE.clear()
        _STATUS_CACHE[key] = (now, result)
    return result


@router.get("/api/download/status")
def download_status(
    request: Request,
    service: Literal["radarr", "sonarr"],
    tmdb_id: int = Query(..., gt=0, le=TMDB_ID_MAX),
    poll_token: str | None = None,
    username: str | None = Depends(get_optional_user),
) -> JSONResponse:
    """Poll download progress for a recently requested item.

    Unauthenticated callers must supply a poll_token (short-lived, service/tmdb-bound) from
    the submit endpoint; a signed-in user may poll without one. service and tmdb_id are
    constrained so malformed callers get a 422 instead of a placeholder response.
    """
    config = request.app.state.config

    address = get_client_ip(request)
    if not _DOWNLOAD_STATUS_LIMITER.check(address):
        limited = respond_err(
            "too_many_requests", status=429, message=refusal(_DOWNLOAD_STATUS_LIMITER, address)
        )
        limited.headers["Retry-After"] = "60"
        return limited

    poll_payload = None
    if poll_token is not None and len(poll_token) <= 4096:
        poll_payload = validate_poll_token(poll_token, config.secret_key)
        if poll_payload is not None and (
            poll_payload.get("svc") != service or poll_payload.get("tmdb") != tmdb_id
        ):
            poll_payload = None
    poll_media_item_id = poll_payload["mid"] if poll_payload else ""
    season_number = season_of_media_id(poll_media_item_id)

    renewal_due = False
    poll_first_issued = 0
    if not username:
        # Unauthenticated polling must use a short-lived poll_token.  The
        # long-lived download token is not accepted for status polling — it
        # is single-use and only valid for the /download/{token} POST.
        # Clients receive a poll_token in the submit response and must use
        # it exclusively for polling.
        if poll_payload is None:
            return respond_err("not_authenticated", status=401)

        now = time.time()
        if poll_payload["exp"] - now < _POLL_TOKEN_REFRESH_SECONDS:
            poll_first_issued = int(
                poll_payload.get("first", poll_payload["exp"] - _LEGACY_POLL_TOKEN_TTL_SECONDS)
            )
            renewal_due = now - poll_first_issued < _POLL_TOKEN_MAX_CHAIN_SECONDS

    conn = get_db()

    try:
        # The cache bounds what unauthenticated polls cost. A signed-in person is trusted and
        # rate-limited, so gets a fresh answer.
        if username:
            result = _status(conn, config.secret_key, service, tmdb_id, season_number)
        else:
            result = _cached_status(
                service=service,
                tmdb_id=tmdb_id,
                season_number=season_number,
                conn=conn,
                secret_key=config.secret_key,
            )
    except EngineError:
        logger.warning(
            "download_status error (service=%s tmdb_id=%s)", service, tmdb_id, exc_info=True
        )
        result = _UNKNOWN_ITEM
    role = get_user_role(conn, username) if username else None
    if role != "admin":
        # What is wrong with a download is an admin's to read and act on.
        result = {**result, "attention": "", "attention_hint": ""}
    result = cast(DownloadItem, {**result, "setup": setup_note(conn, role or "viewer") or ""})

    # Renew only while the download is unfinished and the chain is under 24
    # hours old, so a held token cannot be kept alive forever; an unknown
    # state (the engine not answering) still renews until the cap.
    if renewal_due and result.get("state") != "ready":
        fresh_poll_token = generate_poll_token(
            media_item_id=poll_media_item_id,
            service=service,
            tmdb_id=tmdb_id,
            secret_key=config.secret_key,
            first_issued=poll_first_issued,
        )
        # A new dict, so the shared cache entry never carries one visitor's
        # token to another.
        return JSONResponse({**result, "poll_token": fresh_poll_token})
    return JSONResponse(result)
