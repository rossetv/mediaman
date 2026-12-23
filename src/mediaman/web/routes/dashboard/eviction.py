"""The admin's actions in the storage panel: allow more to be evicted today, have a disk
eviction stopped on checked again, and have read what changed with the upgrade."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.line import GB, limit_stopped
from mediaman.domain.eviction.run import LimitState, allow_more_today, check_again, limit_states
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc
from mediaman.web.middleware.rate_limit import rate_limit
from mediaman.web.repository.dashboard import mark_upgrade_notice_seen
from mediaman.web.responses import respond_err, respond_ok

logger = logging.getLogger(__name__)

router = APIRouter()

# Each press lets a whole daily limit more go, so a stolen session may not repeat it freely.
_ALLOW_LIMITER = RateLimiter(max_attempts=5, window_seconds=60, max_per_day=50, key="actor")


class _DiskBody(BaseModel):
    disk_key: str = Field(min_length=1, max_length=4096)


class _LimitSeen(BaseModel):
    day: str = Field(max_length=10)
    allowed_bytes: int = Field(ge=0, lt=1 << 63)
    allow_gb: int


class _AllowBody(_DiskBody):
    #: The limit notice's own ``seen``; a page that sends none was drawn by an older version.
    seen: _LimitSeen | None = None


@router.post("/api/eviction/allow")
@rate_limit(_ALLOW_LIMITER, key="actor")
def api_eviction_allow(
    request: Request, body: _AllowBody, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Let one more daily limit be evicted from a disk today; the next pass makes the room.

    Allows nothing, and answers with how it stands now, when that is not what the page showed."""
    conn = get_db()
    cfg = read_eviction_config(conn)
    if not cfg.daily_limit_on:
        return respond_err(
            "limit_off", status=409, message="There is no daily limit to allow more of."
        )
    if body.disk_key not in {d.disk_key for d in library_disks(conn)}:
        return respond_err("unknown_disk", status=404, message="No library disk has that path.")
    seen = LimitState(**body.seen.model_dump()) if body.seen else None
    allowed = allow_more_today(conn, body.disk_key, seen=seen, actor=admin) if seen else None
    if allowed is None:
        now = limit_states(conn)[body.disk_key]
        more = seen is not None and seen.day == now.day and now.allowed_bytes > seen.allowed_bytes
        return respond_err(
            "limit_changed",
            status=409,
            message=f"{now.allowed_bytes // GB} GB more was already allowed there today, so nothing was added."
            if more
            else "Nothing was allowed: today’s limit has changed since this page was drawn.",
            seen=now._asdict(),
            held=limit_stopped(conn, body.disk_key, cfg, now_utc()),
        )
    logger.info("eviction.allow user=%s bytes=%d", _sanitise_log_field(admin), allowed)
    return respond_ok(
        {"disk": body.disk_key, "allowed_bytes": allowed, "allowed_gb": cfg.daily_limit_gb}
    )


# Each press sends the next pass back to evicting from a disk whose figures did not add up.
_CHECK_LIMITER = RateLimiter(max_attempts=5, window_seconds=60, max_per_day=50, key="actor")


@router.post("/api/eviction/check-again")
@rate_limit(_CHECK_LIMITER, key="actor")
def api_eviction_check_again(
    request: Request, body: _DiskBody, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Let eviction go on again on a disk it stopped on; the next pass reads the disk afresh."""
    conn = get_db()
    if body.disk_key not in {d.disk_key for d in library_disks(conn)}:
        return respond_err("unknown_disk", status=404, message="No library disk has that path.")
    checked = check_again(conn, body.disk_key, actor=admin)
    if checked is None:
        return respond_err(
            "not_stopped", status=409, message="Eviction has not stopped on that disk."
        )
    logger.info("eviction.check_again user=%s", _sanitise_log_field(admin))
    return respond_ok({"disk": body.disk_key, "rise_bytes": checked.rise_bytes})


@router.post("/api/eviction/upgrade-notice/seen")
def api_eviction_upgrade_notice_seen(admin: str = Depends(get_current_admin)) -> JSONResponse:
    """Mark the notice shown once after the upgrade as read, for every admin."""
    return respond_ok({"seen": mark_upgrade_notice_seen(get_db())})
