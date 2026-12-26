"""Library JSON API endpoints (/api/media/...), package root.

This module holds the keep route plus the _KEEP_LIMITER
singleton. The redownload and delete routes live in the .redownload and .delete
submodules, whose sub-routers are mounted here.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Form
from starlette.requests import Request
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.media_actions.keep import KeepRefused, keep_item
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc
from mediaman.web.middleware.admin_touch import touch_refusal
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.models import VALID_KEEP_DURATIONS
from mediaman.web.repository.kept import KeepRow, fetch_keep, same_keep
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.kept_show import cuts_short, keep_changed
from mediaman.web.routes.library_api.delete import router as _delete_router
from mediaman.web.routes.library_api.redownload import router as _redownload_router

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(_redownload_router)
router.include_router(_delete_router)


# Per-admin cap on keep/unkeep toggles.  These are cheap DB writes with no
# downstream round-trip, so a generous burst cap is fine: 60 per minute
# / 500 per day per actor.
_KEEP_LIMITER = RateLimiter(
    max_attempts=60,
    window_seconds=60,
    max_per_day=500,
    key="actor",
)


@router.post("/api/media/{media_id}/keep")
def api_media_keep(
    media_id: str,
    request: Request,
    duration: str = Form(...),
    read_action: str = Form(""),
    read_execute_at: str = Form(""),
    read_kept_at: str = Form(""),
    username: str = Depends(get_current_admin),
) -> Response:
    """Keep an item. With *read_action*, the keep the person read ("none" for no keep), a keep
    that has changed since is left alone. An admin confirms one that makes a keep end sooner."""
    if not _KEEP_LIMITER.check(username):
        logger.warning("media.keep_throttled user=%s", _sanitise_log_field(username))
        return respond_err(
            "too_many_requests", status=429, message=refusal(_KEEP_LIMITER, username)
        )

    conn = get_db()
    keep = fetch_keep(conn, media_id)
    if not read_action:
        read = keep
    elif read_action == "none":
        read = None
    else:
        read = KeepRow(read_action, read_execute_at or None, read_kept_at or None)
    # A keep that is no longer the one read is refused by keep_item, with nothing to confirm.
    if (
        duration in VALID_KEEP_DURATIONS
        and same_keep(read, keep)
        and cuts_short(keep, duration, now_utc())
        and (unconfirmed := touch_refusal(request, username)) is not None
    ):
        return unconfirmed

    try:
        result = keep_item(
            conn,
            media_id,
            duration,
            user=username,
            # get_current_admin has already refused anyone who is not an admin.
            role="admin",
            # So the keep judged above is the one the write replaces.
            guarded=True,
            read=read,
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
