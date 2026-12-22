"""The presses on a row of Downloads. Each checks the row in a freshly built queue, never
trusting what a page sends back.
"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads.queue import build_downloads_response
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.media_actions import jobs
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.rate_limit import rate_limit
from mediaman.web.responses import respond_failure

logger = logging.getLogger(__name__)

router = APIRouter()

# One bucket per admin across the presses that act on the download engine.
_ITEM_ACTION_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, max_per_day=300, key="actor")


class AbandonRequest(BaseModel):
    seasons: list[int] = Field(default_factory=list)


_STATUS = {
    "not_allowed": 403,
    "gone": 404,
    "unavailable": 503,
    "invalid": 400,
    "changed": 409,
    "not_cancellable": 409,
    "not_retryable": 409,
    "failed": 502,
}


def _http(exc: jobs.JobError) -> HTTPException:
    return HTTPException(status_code=_STATUS[exc.code], detail=exc.message)


def _lookup_dl_item(conn: sqlite3.Connection, dl_id: str) -> dict[str, object] | None:
    """Find the queue item a page showed as *dl_id* in a freshly built response, never trusting
    stale client-side state. Raises 503 when the queue cannot be read.
    """
    try:
        return jobs.find_item(build_downloads_response(conn, hints=False), dl_id)
    except jobs.JobError as exc:
        raise _http(exc) from exc


@router.post("/api/downloads/{dl_id:path}/abandon")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_abandon(
    request: Request,
    body: AbandonRequest,
    dl_id: str = Path(..., description="dl_id of the item to abandon"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Stop wanting a title stuck searching or not out yet, or a download held for want of room.

    Movies and held downloads ignore seasons; a series searched for needs at least one season
    number. Returns 404 if the item is no longer in the queue (another tab abandoned it, or a
    release was just grabbed), 409 if it no longer offers Abandon (it started downloading, or
    has not searched long enough) and 400 for a malformed request (empty seasons on a series).
    """
    conn = get_db()
    try:
        item = _lookup_dl_item(conn, dl_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        try:
            done = jobs.cancel_item(conn, item, user=admin, via="web", seasons=body.seasons)
        except jobs.JobError as exc:
            raise _http(exc) from exc
    except HTTPException as exc:
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    return JSONResponse({"ok": True, "abandoned": done})


@router.post("/api/downloads/{dl_id:path}/resume")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_resume(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the item to resume"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Resume a download paused by itself. 404 when it is no longer listed, 409 when it is not
    paused by itself."""
    conn = get_db()
    try:
        item = _lookup_dl_item(conn, dl_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        try:
            jobs.resume_item(item)
        except jobs.JobError as exc:
            raise _http(exc) from exc
    except HTTPException as exc:
        forget_built()
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    logger.info("downloads.resumed dl_id=%s by=%s", dl_id, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/clear")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_clear(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the finished row to clear"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Clear the row of a try for another copy that is over. 404 when it is no longer listed."""
    if not jobs.clear_other_copy(get_db(), dl_id):
        words = "It\u2019s no longer listed."
        return respond_failure(words, status=404, detail=words)
    logger.info("downloads.cleared dl_id=%s by=%s", dl_id, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/try-again")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_try_again(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the item to try again"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Drop the download of an item that needs a person, or is held for want of room, and fetch
    another copy. 404 when it is no longer listed, 409 when it is neither."""
    conn = get_db()
    try:
        item = _lookup_dl_item(conn, dl_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        try:
            ref = jobs.retry_item(item)
        except jobs.JobError as exc:
            raise _http(exc) from exc
    except HTTPException as exc:
        forget_built()
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    logger.info("downloads.try_again ref=%s by=%s", ref, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/remove")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_remove(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the kept download to remove"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Remove a failed download kept for a video nobody could place, with its folder, and
    nothing else. 404 when it is no longer listed."""
    try:
        jobs.remove_kept(dl_id)
    except jobs.JobError as exc:
        return respond_failure(exc.message, status=_STATUS[exc.code], detail=exc.message)
    logger.info("downloads.kept_removed dl_id=%s by=%s", dl_id, admin)
    return JSONResponse({"ok": True})
