"""The presses on a row of Downloads. Each checks the row in a freshly built queue, never
trusting what a page sends back, and one that worked answers with the list as it then is.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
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

_STATUS = {
    "not_allowed": 403,
    "gone": 404,
    "importing": 409,
    "changed": 409,
    "not_stuck": 409,
    "unavailable": 503,
    "failed": 502,
}


class StopBody(BaseModel):
    seasons: list[int] = Field(default_factory=list, max_length=100)
    #: The episodes the page showed as arriving, as (season, number), to say which came in.
    episodes: list[tuple[int, int]] = Field(default_factory=list, max_length=5000)


def _press(
    request: Request,
    username: str,
    key: str,
    act: Callable[[sqlite3.Connection, titles.Row], None],
    *,
    more: Callable[[], dict[str, object]] = dict,
    limiter: RateLimiter = _ITEM_ACTION_LIMITER,
    admin: bool = True,
) -> JSONResponse:
    """Run *act* on the row *key*. *more* is told with the list once it is done."""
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
    try:
        with _PRESS_LOCK:
            act(conn, jobs.find_row(conn, secret_key, key))
    except jobs.JobError as exc:
        return respond_err(exc.code, status=_STATUS[exc.code], message=exc.message, **exc.extra)
    logger.info("downloads.pressed path=%r by=%r", request.url.path, username)
    return JSONResponse({**titles.answer(conn, secret_key, username, admin=admin), **more()})


@router.post("/api/downloads/{key}/stop")
def downloads_stop(
    request: Request, key: str, body: StopBody, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Stop fetching what the row lists and is not here yet, of the seasons given alone. The
    answer's ``arrived`` says how many of the episodes given are here all the same, ``all``
    whether everything is, and ``again`` what the title's ``wanted`` route is to be sent to ask
    for what was stopped once more: nothing of a copy of what is here."""
    said: dict[str, object] = {}

    def stop(conn: sqlite3.Connection, row: titles.Row) -> None:
        said.update(jobs.cancel_row(conn, row, frozenset(body.seasons), body.episodes))

    return _press(request, admin, key, stop, more=lambda: said)


@router.post("/api/downloads/{key}/another")
def downloads_another(
    request: Request, key: str, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Drop a stuck download and fetch another copy."""
    return _press(request, admin, key, lambda _conn, row: jobs.another_copy(row))


@router.post("/api/downloads/{key}/look")
def downloads_look(
    request: Request, key: str, admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """Search for it now."""
    return _press(request, admin, key, lambda _conn, row: jobs.look_now(row))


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
