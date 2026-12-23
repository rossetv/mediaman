"""Make room for a title, from its row of Downloads: show an admin which titles would go, and
have the evictor remove those, once they press."""

from __future__ import annotations

import logging
import sqlite3
import threading

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.downloads import titles
from mediaman.domain.engine.api import EngineError
from mediaman.domain.eviction import press
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.line import Candidate
from mediaman.domain.eviction.orders import read_orders
from mediaman.domain.eviction.playing import plex_sessions
from mediaman.domain.eviction.run import _plex_libraries
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions.deletion import DeleteRefused, spend_allowance
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.downloads_act import _ITEM_ACTION_LIMITER, _STATUS
from mediaman.web.routes.downloads_strip import SMALL_DRAWN_WIDTH, sized_poster
from mediaman.web.routes.poster.title_art import title_art

logger = logging.getLogger(__name__)

router = APIRouter()

# One order at a time, so that a press sent twice orders once.
_ORDER_LOCK = threading.Lock()


class RoomBody(BaseModel):
    #: The ``plan`` of the titles that were shown.
    plan: str = Field(min_length=1, max_length=128)


def _throttled(admin: str) -> JSONResponse | None:
    if _ITEM_ACTION_LIMITER.check(admin):
        return None
    logger.warning("downloads.room_throttled user=%r", admin)
    return respond_err(
        "too_many_requests",
        status=429,
        message=refusal(_ITEM_ACTION_LIMITER, admin),
        retry_after=_ITEM_ACTION_LIMITER.retry_after(admin),
    )


def _refused(refused: press.Refused) -> JSONResponse:
    status = 503 if refused.code == "plex_unread" else 409
    figures = {"need": refused.need, "frees": refused.frees} if refused.need else {}
    return respond_err(refused.code, status=status, message=refused.message, **figures)


def _work_out(conn: sqlite3.Connection, secret_key: str, key: str) -> press.Shown:
    """The titles that would go for the row *key* of a queue built now."""
    row = jobs.find_row(conn, secret_key, key)
    if row.media is None or "room" not in row.item["can"]:
        raise jobs.JobError("not_stuck", "It isn’t waiting for room any more.")
    stuck = [part for part in row.parts if part.stuck == "room"]
    return press.work_out(
        conn,
        row.media,
        {part.download.ref for part in stuck if part.download is not None},
        searched=any(part.search is not None for part in stuck),
        read_sessions=lambda: plex_sessions(conn, secret_key),
        read_libraries=_plex_libraries(conn, secret_key),
    )


def _told(conn: sqlite3.Connection, shown: press.Shown) -> dict[str, object]:
    asks = read_eviction_config(conn).evict_only_recoverable

    def copy(candidate: Candidate) -> str:
        if not asks:
            return "not_asked"
        return "found" if candidate.status == "reclaimable" else "unchecked"

    return {
        "plan": shown.digest,
        "disk": " and ".join(share.disk.name for share in shown.shares),
        "need": shown.need,
        "frees": shown.frees,
        "stops": shown.stops,
        "titles": [
            {
                "id": one.id,
                "title": candidate.show_title or candidate.title,
                "season": candidate.season_number,
                "bytes": one.bytes,
                "poster_url": sized_poster(
                    title_art(candidate.show_rating_key or one.id)["poster_url"],
                    SMALL_DRAWN_WIDTH,
                ),
                "watched_at": candidate.watched_at.isoformat() if candidate.watched_at else None,
                "copy": copy(candidate),
            }
            for share in shown.shares
            for candidate, one in share.titles
        ],
    }


@router.get("/api/downloads/{key}/room")
def downloads_room(
    request: Request, key: str, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """The titles that would go to make room for the row, exactly. Removes nothing."""
    if throttled := _throttled(admin):
        return throttled
    conn = get_db()
    try:
        shown = _work_out(conn, request.app.state.config.secret_key, key)
    except press.Refused as refused:
        return _refused(refused)
    except jobs.JobError as exc:
        return respond_err(exc.code, status=_STATUS[exc.code], message=exc.message)
    except EngineError:
        return _engine_down()
    return respond_ok(_told(conn, shown))


def _engine_down() -> JSONResponse:
    message = "Downloads aren’t answering right now. Try again later."
    return respond_err("unavailable", status=503, message=message)


@router.post("/api/downloads/{key}/room")
def downloads_make_room(
    request: Request,
    key: str,
    body: RoomBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Have the titles removed that were shown as ``plan``, and no other: where they, or anything
    of them, is no longer as shown, nothing goes and the answer holds what would go now."""
    if throttled := _throttled(admin):
        return throttled
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    with _ORDER_LOCK:
        if not any(order.is_open and order.plan == body.plan for order in read_orders(conn)):
            try:
                shown = _work_out(conn, secret_key, key)
                if shown.digest != body.plan:
                    return respond_err(
                        "changed",
                        status=409,
                        message="What would go has changed since you looked. Nothing was removed.",
                        room=_told(conn, shown),
                    )
                ids = [one.id for share in shown.shares for _, one in share.titles]
                if not has_recent_reauth(conn, session_token, admin):
                    spend_allowance(conn, admin, ids, session_key=session_token)
                press.place(conn, shown, by=admin, now=now_utc())
            except press.Refused as refused:
                return _refused(refused)
            except jobs.JobError as exc:
                return respond_err(exc.code, status=_STATUS[exc.code], message=exc.message)
            except DeleteRefused as exc:
                return respond_err(exc.error, status=exc.status, message=exc.message, **exc.extra)
            except EngineError:
                return _engine_down()
            logger.info(
                "downloads.room_ordered user=%s titles=%d", _sanitise_log_field(admin), len(ids)
            )
            titles.forget_built()
    return JSONResponse(titles.answer(conn, secret_key, admin, admin=True))
