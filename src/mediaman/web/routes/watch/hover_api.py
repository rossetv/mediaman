"""A card's hover: a light stream of the title from the person's place, apart from the player's.

Its routes run on threads of their own, so that hovers never take those real plays use.
"""

from __future__ import annotations

from collections.abc import Callable

import anyio
import anyio.to_thread
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.library.metadata.plex_hover import (
    HOVER_ID_PATTERN,
    START_SECONDS,
    HoverGone,
    HoverStreams,
    HoverTaken,
    TooManyHovers,
    get_hover_streams,
)
from mediaman.domain.library.metadata.plex_stream import TooManyReads
from mediaman.domain.library.metadata.plex_watch import PlexError
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.cookies import read_session_token
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.watch_progress import get_progress
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.watch.pages import open_plex, start_place
from mediaman.web.routes.watch.stream_api import (
    _StreamRoute,
    playable_here,
    playlist_answer,
    plex_failure,
    refuse_another_title,
    stream_gone,
)

router = APIRouter(route_class=_StreamRoute)

_THREADS = anyio.CapacityLimiter(6)
# Apart, so that a stop is never kept waiting by the Plex calls it is there to end.
_SIGN_IN_THREADS = anyio.CapacityLimiter(2)
# Plenty for someone sweeping a row.
_START_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")
# Short, so that the start still ends in time.
_PLEX_TIMEOUT = (2.0, 3.0)


class _HoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=HOVER_ID_PATTERN)
    rating_key: str = Field(pattern=r"^[0-9]{1,18}$")
    resume: bool


async def _run[T](func: Callable[..., T], *args: object) -> T:
    return await anyio.to_thread.run_sync(func, *args, limiter=_THREADS)


async def _username(request: Request) -> str:
    return await anyio.to_thread.run_sync(
        get_current_user, request, read_session_token(request), limiter=_SIGN_IN_THREADS
    )


def _start(
    request: Request, body: _HoverRequest, username: str, hovers: HoverStreams, deadline: float
) -> Response:
    try:
        with hovers.starting(username, body.id) as hover:
            conn = get_db()
            plex = open_plex(request, conn, timeout=_PLEX_TIMEOUT)
            item = plex.get_item(body.rating_key, marks=False)
            if not playable_here(conn, item):
                return respond_err("not_found", status=404)
            refuse_another_title(conn, body.rating_key, item, plex.item_node(body.rating_key))
            progress = get_progress(conn, username, [body.rating_key]).get(body.rating_key)
            film_tmdb_id, show = None, None
            if progress is None:
                libraries = lib.scanned_library_ids(conn)
                if item.type == "movie":
                    movie = lib.find_movie(conn, libraries, body.rating_key)
                    film_tmdb_id = movie.tmdb_id if movie is not None else None
                else:
                    show = lib.find_show(conn, libraries, item.grandparent_rating_key or "")
            start_s = start_place(conn, username, item, film_tmdb_id, show, progress, body.resume)
            hovers.open(hover, body.rating_key, int(start_s), deadline)
    except TooManyHovers:
        return respond_err("rate_limited", status=429)
    except HoverTaken:
        return respond_err("taken", status=409)
    except HoverGone:
        return stream_gone()
    except PlexError as exc:
        return plex_failure(exc)
    return respond_ok({"playlist": f"/api/watch/hover/{body.id}/index.m3u8", "start_s": start_s})


@router.post("/api/watch/hover")
async def start_hover(
    request: Request, body: _HoverRequest, username: str = Depends(_username)
) -> Response:
    if not _START_LIMITER.check(username):
        return respond_err("rate_limited", status=429)
    hovers = get_hover_streams()
    # From here, so that a wait for a thread counts too.
    deadline = hovers.now() + START_SECONDS
    return await _run(_start, request, body, username, hovers, deadline)


@router.get("/api/watch/hover/{hover_id}/index.m3u8")
async def hover_playlist(
    request: Request, hover_id: str, username: str = Depends(_username)
) -> Response:
    try:
        text = get_hover_streams().playlist(username, hover_id)
    except HoverGone:
        return stream_gone()
    return playlist_answer(request, text)


@router.get("/api/watch/hover/{hover_id}/seg/{name}")
async def hover_segment(hover_id: str, name: str, username: str = Depends(_username)) -> Response:
    try:
        body, content_type = await _run(get_hover_streams().segment, username, hover_id, name)
    except ValueError:
        return respond_err("not_found", status=404)
    except HoverGone:
        return stream_gone()
    except TooManyReads:
        return respond_err("rate_limited", status=429)
    except PlexError as exc:
        return plex_failure(exc)
    return Response(body, media_type=content_type)


@router.post("/api/watch/hover/{hover_id}/stop", status_code=204)
async def stop_hover(hover_id: str, username: str = Depends(_username)) -> Response:
    get_hover_streams().stop(username, hover_id)
    return Response(status_code=204)
