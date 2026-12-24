from __future__ import annotations

import logging
import sqlite3

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from plexapi.exceptions import PlexApiException

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.metadata._plex_session import _scrub_plex_token
from mediaman.domain.library.scanner.runner import plex_failure
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.audit import security_event
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.users.rate_limits import too_many

logger = logging.getLogger(__name__)

# Per actor: 3 syncs a minute, 20 a day.
_LIBRARY_SYNC_LIMITER = RateLimiter(max_attempts=3, window_seconds=60, max_per_day=20, key="actor")

router = APIRouter()


def _sync_failure_message(exc: Exception) -> str:
    """Say what went wrong with a library sync, without echoing the URL or token."""
    kind = plex_failure(exc)
    if kind == "refused":
        return "Plex refused the token — check the Plex token in Settings"
    if kind == "unreadable":
        return "Saved settings could not be read — check the secret key"
    if kind == "unreachable":
        return "Couldn’t reach Plex — check the Plex URL in Settings and that the server is running"
    return "Library sync failed"


@router.post("/api/library/sync")
def api_library_sync(request: Request, admin: str = Depends(get_current_admin)) -> JSONResponse:
    from mediaman.domain.library.scanner.runner import SyncBusy, run_library_sync

    if not _LIBRARY_SYNC_LIMITER.check(admin):
        logger.warning("library.sync_throttled user=%s", _sanitise_log_field(admin))
        return too_many(_LIBRARY_SYNC_LIMITER, admin, "Too many syncs.")

    conn = get_db()
    config = request.app.state.config
    try:
        result = run_library_sync(conn, config.secret_key, wait=False, full=True)
        if not result:
            return respond_err(
                "plex_not_configured",
                status=400,
                message="Plex is not set up or its URL was refused — check the Plex URL and token in Settings",
            )
        if reason := result.get("skipped_reason"):
            return respond_err("other_server", status=409, message=reason)
        counts = {key: result.get(key, 0) for key in ("synced", "errors", "removed")}
        security_event(
            conn,
            event="library.sync",
            actor=admin,
            ip=get_client_ip(request),
            detail=counts,
        )
        left: dict[str, object] = {k: v for k, v in result.items() if k in ("unread", "gone")}
        return respond_ok({**counts, **left})
    except SyncBusy:
        return respond_err(
            "busy",
            status=409,
            message="mediaman is making room on a disk; try again in a minute.",
        )
    except (
        PlexApiException,
        SafeHTTPError,
        requests.RequestException,
        ConfigDecryptError,
        ValueError,
        sqlite3.Error,
    ) as exc:
        logger.exception("Library sync failed")
        security_event(
            conn,
            event="library.sync.failed",
            actor=admin,
            ip=get_client_ip(request),
            detail={"error": _scrub_plex_token(str(exc))[:200]},
        )
        return respond_err("sync_failed", status=502, message=_sync_failure_message(exc))
