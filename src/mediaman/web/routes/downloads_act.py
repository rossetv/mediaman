"""The presses on a row of Downloads. Each checks the row in a freshly built queue, never
trusting what a page sends back, and one that worked answers with the list as it then is.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mediaman.domain.auth.middleware import get_current_admin, get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import titles
from mediaman.domain.media_actions import jobs
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_err

logger = logging.getLogger(__name__)

router = APIRouter()

# One bucket per admin across the presses that act on the download engine.
_ITEM_ACTION_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, max_per_day=300, key="actor")
# Taking back a request is anyone's press, so it has a smaller allowance of its own.
_FORGET_LIMITER = RateLimiter(max_attempts=10, window_seconds=60, max_per_day=50, key="actor")

# One press at a time, so that one sent twice is done once: the second reads what the first left.
_PRESS_LOCK = threading.Lock()

# The presses that were done lately, by who pressed, the path and the body, and when.
_done: dict[tuple[str, str, str], float] = {}
_DONE_S = 600.0

_STATUS = {
    "not_allowed": 403,
    "gone": 404,
    "importing": 409,
    "changed": 409,
    "not_stuck": 409,
    "none_smaller": 409,
    "client_paused": 409,
    "unavailable": 503,
    # Never a 502 or a 504: a proxy may put a page of its own in place of the reason.
    "failed": 503,
}


class StopBody(BaseModel):
    seasons: list[int] = Field(default_factory=list, max_length=100)


class AnotherBody(BaseModel):
    smaller: bool = False


def _press(
    request: Request,
    username: str,
    key: str,
    act: Callable[[sqlite3.Connection, titles.Row], None],
    *,
    ahead: Callable[[titles.Row], None] | None = None,
    more: Callable[[], dict[str, object]] = dict,
    body: BaseModel | None = None,
    limiter: RateLimiter = _ITEM_ACTION_LIMITER,
    admin: bool = True,
) -> JSONResponse:
    """Run *act* on the row *key*. *ahead* runs on it first, outside the lock, for what takes
    seconds and changes nothing. *more* is told with the list once it is done. The same press
    again, with the same *body*, is answered as done where the first left nothing to do."""
    if not limiter.check(username):
        logger.warning("downloads.press_throttled user=%r", username)
        return respond_err(
            "too_many_requests",
            status=429,
            message=refusal(limiter, username),
            retry_after=limiter.retry_after(username),
        )
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    press = (username, request.url.path, "" if body is None else body.model_dump_json())
    try:
        if ahead is not None:
            ahead(jobs.find_row(conn, secret_key, key))
        with _PRESS_LOCK:
            act(conn, jobs.find_row(conn, secret_key, key))
            now = time.monotonic()
            for old in [p for p, at in _done.items() if now - at > _DONE_S]:
                del _done[old]
            _done[press] = now
    except jobs.JobError as exc:
        if (
            exc.code in ("gone", "changed", "not_stuck")
            and time.monotonic() - _done.get(press, -_DONE_S) < _DONE_S
        ):
            answer = titles.answer(conn, secret_key, username, admin=admin)
            return JSONResponse({**answer, **more()})
        message = exc.message
        if exc.code == "failed":
            why = str(exc.__cause__ or message)
            logger.warning(
                "downloads.press_failed path=%r by=%r why=%r", request.url.path, username, why
            )
            if admin and exc.__cause__ is not None:
                # Imported here: with the engine off none of it is loaded.
                from mediaman.domain.engine.reasons import plain_reason

                message = f"The download engine didn’t take it: {plain_reason(why).rstrip('.')}."
        return respond_err(exc.code, status=_STATUS[exc.code], message=message, **exc.extra)
    logger.info("downloads.pressed path=%r by=%r", request.url.path, username)
    return JSONResponse({**titles.answer(conn, secret_key, username, admin=admin), **more()})


@router.post("/api/downloads/{key}/stop")
def downloads_stop(
    request: Request, key: str, body: StopBody, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Stop fetching what the row lists and is not here yet, of the seasons given alone."""
    return _press(
        request,
        admin,
        key,
        lambda conn, row: jobs.stop_row(conn, row, frozenset(body.seasons)),
        body=body,
    )


@router.post("/api/downloads/{key}/another")
def downloads_another(
    request: Request, key: str, body: AnotherBody, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Drop a stuck download and fetch another copy. With ``smaller``, only where the indexers
    offer a smaller one, which is asked first; else the held copy stays."""
    found: set[str] = set()
    return _press(
        request,
        admin,
        key,
        lambda _conn, row: jobs.another_copy(row, frozenset(found) if body.smaller else None),
        ahead=(lambda row: found.update(jobs.smaller_copies(row))) if body.smaller else None,
        body=body,
    )


@router.post("/api/downloads/{key}/resume")
def downloads_resume(
    request: Request, key: str, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Resume what was paused by itself."""
    return _press(request, admin, key, lambda _conn, row: jobs.resume_row(row))


@router.post("/api/downloads/{key}/look")
def downloads_look(
    request: Request, key: str, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Search for it now."""
    return _press(request, admin, key, lambda _conn, row: jobs.look_now(row))


@router.post("/api/downloads/{key}/clear")
def downloads_clear(
    request: Request, key: str, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Clear the row of a try for another copy that is over."""
    return _press(request, admin, key, jobs.clear_tried)


@router.post("/api/downloads/{key}/forget")
def downloads_forget(
    request: Request, key: str, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Cancel one's own request. The answer never says whether the title was stopped."""
    return _press(
        request,
        username,
        key,
        lambda conn, row: jobs.cancel_request(conn, row, username),
        limiter=_FORGET_LIMITER,
        admin=get_user_role(get_db(), username) == "admin",
    )
