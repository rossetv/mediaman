"""Library JSON API endpoints (/api/library and /api/media/...), package root.

This module holds the keep and library-list routes plus the _KEEP_LIMITER
singleton. The redownload and delete routes live in the .redownload and .delete
submodules, whose sub-routers are mounted here. Delete-intent durability helpers
come from mediaman.web.repository.delete_intents. Names that tests patch
(build_radarr_from_db, build_sonarr_from_db, the *_LIMITER singletons) are
re-exported here so tests can patch them at this path.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import JSONResponse

from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.media_actions.keep import KeepRefused, keep_item
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository.delete_intents import (
    _complete_delete_intent as _complete_delete_intent,
)
from mediaman.web.repository.delete_intents import (
    _fail_delete_intent as _fail_delete_intent,
)
from mediaman.web.repository.delete_intents import (
    _record_delete_intent as _record_delete_intent,
)
from mediaman.web.repository.delete_intents import (
    reconcile_pending_delete_intents,
)
from mediaman.web.repository.kept import KeepRow
from mediaman.web.repository.library_query import (
    VALID_SORTS,
    VALID_TYPES,
    fetch_library,
    fetch_stats,
)
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.kept_show import keep_changed
from mediaman.web.routes.library_api._redownload_match import (
    _redownload_audit_id as _redownload_audit_id,
)
from mediaman.web.routes.library_api.delete import (
    _DELETE_LIMITER as _DELETE_LIMITER,
)
from mediaman.web.routes.library_api.delete import (
    api_media_delete,
)
from mediaman.web.routes.library_api.delete import router as _delete_router
from mediaman.web.routes.library_api.redownload import (
    _REDOWNLOAD_LIMITER as _REDOWNLOAD_LIMITER,
)
from mediaman.web.routes.library_api.redownload import (
    _RedownloadRequest as _RedownloadRequest,
)
from mediaman.web.routes.library_api.redownload import (
    api_media_redownload,
)
from mediaman.web.routes.library_api.redownload import router as _redownload_router

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(_redownload_router)
router.include_router(_delete_router)


# Per-admin cap on keep/unkeep toggles.  These are cheap DB writes with no
# downstream Arr round-trip, so a generous burst cap is fine: 60 per minute
# / 500 per day per actor.
_KEEP_LIMITER = RateLimiter(
    max_attempts=60,
    window_seconds=60,
    max_per_day=500,
    key="actor",
)


@router.get("/api/library")
def api_library(
    q: str = "",
    type: str = "",
    sort: str = "added_desc",
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    conn = get_db()
    sort = sort if sort in VALID_SORTS else "added_desc"
    media_type = type if type in VALID_TYPES else ""

    items, total = fetch_library(
        conn, q=q, media_type=media_type, sort=sort, page=page, per_page=per_page
    )
    total_pages = max(1, (total + per_page - 1) // per_page)

    return JSONResponse(
        {
            "items": items,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
            "stats": fetch_stats(conn),
        }
    )


@router.post("/api/media/{media_id}/keep")
def api_media_keep(
    media_id: str,
    duration: str = Form(...),
    read_action: str = Form(""),
    read_execute_at: str = Form(""),
    read_kept_at: str = Form(""),
    username: str = Depends(get_current_admin),
) -> JSONResponse:
    """Keep an item. With *read_action*, the keep the person read ("none" for no keep), a keep
    that has changed since is left alone."""
    if not _KEEP_LIMITER.check(username):
        logger.warning("media.keep_throttled user=%s", _sanitise_log_field(username))
        return respond_err(
            "too_many_requests", status=429, message=refusal(_KEEP_LIMITER, username)
        )

    try:
        result = keep_item(
            get_db(),
            media_id,
            duration,
            user=username,
            # get_current_admin has already refused anyone who is not an admin.
            role="admin",
            guarded=bool(read_action),
            read=None
            if read_action in ("", "none")
            else KeepRow(read_action, read_execute_at or None, read_kept_at or None),
        )
    except KeepRefused as refused:
        if refused.error == "keep_changed":
            return keep_changed()
        return respond_err(refused.error, status=refused.status)
    deletion_running = result.deletion_running

    body: dict[str, object] = {
        "id": media_id,
        "duration": result.duration,
        "deletion_running": deletion_running,
        "keep": {
            "action": result.action,
            "execute_at": result.execute_at,
            "kept_at": result.kept_at,
        },
    }
    if deletion_running:
        body["message"] = (
            "Kept, but this item was already being deleted. Its files may already "
            "be gone; it stays kept only if that deletion fails."
        )
    return respond_ok(body)


__all__ = [
    "api_library",
    "api_media_delete",
    "api_media_keep",
    "api_media_redownload",
    "build_radarr_from_db",
    "build_sonarr_from_db",
    "reconcile_pending_delete_intents",
    "router",
]
