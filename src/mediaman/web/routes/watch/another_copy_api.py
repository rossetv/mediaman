"""Another copy of a film or an episode whose file cannot play here, nor be converted: one press
has Radarr or Sonarr, or the download engine where it is on, fetch a copy that plays and swap it
in, with the old file kept until the new one is in (``domain.media_actions.swap``). The press
stands for the later swap too: a title for which no copy was found is looked at again every day.

Anyone signed in may press, for a title they can watch; the copy shows with their downloads.
"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable
from mediaman.domain.library.metadata.plex_watch import PlexItem
from mediaman.domain.media_actions import swap as swaps
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import rate_limited, respond_err, respond_ok
from mediaman.web.routes.search.download import _check_rate_limits
from mediaman.web.routes.watch.languages_api import (
    _ARR_FAILURES,
    ROLLED_BACK,
    _engine_target,
    _Target,
    _target,
)
from mediaman.web.routes.watch.tracks_api import _title, _valid_key

logger = logging.getLogger(__name__)

#: Said where the engine is on and could not be read.
_ENGINE_UNREACHABLE = (
    "The download engine couldn’t be read just now. Nothing changed; try again in a moment."
)

router = APIRouter()

# A press starts a search of every indexer.
_SEARCH_LIMITER = RateLimiter(max_attempts=6, window_seconds=60, max_per_day=200, key="actor")
# Per person: where the swap is asks Plex for a title with none.
_STATE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")


def _height(item: PlexItem) -> int | None:
    """The file's height as Plex classes it: a wide film's own height is under its class's."""
    resolution = item.media.resolution if item.media else ""
    if resolution == "4k":
        return 2160
    # Plex classes anything under 720 lines as "sd".
    if resolution == "sd":
        return 480
    return int(resolution) if resolution.isdecimal() else None


def _is_profile_5(item: PlexItem) -> bool:
    """Whether Plex reads the picture as Dolby Vision Profile 5, which has no HDR10 or SDR base
    for a player without Dolby Vision to show."""
    return item.media is not None and item.media.dovi_profile == 5


def _service(item: PlexItem) -> str:
    return "radarr" if item.type == "movie" else "sonarr"


def _client(request: Request, conn: sqlite3.Connection, item: PlexItem) -> ArrClient | None:
    secret = request.app.state.config.secret_key
    return (build_radarr_from_db if item.type == "movie" else build_sonarr_from_db)(conn, secret)


def _linked(conn: sqlite3.Connection, item: PlexItem) -> bool:
    """Whether mediaman knows the film, or the episode's season, as Radarr's or Sonarr's."""
    if item.type == "movie":
        row = conn.execute(
            "SELECT radarr_id AS arr_id FROM media_items WHERE id = ?", (item.rating_key,)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT sonarr_id AS arr_id FROM media_items WHERE id = ?", (item.parent_rating_key,)
        ).fetchone()
    return bool(row and row["arr_id"])


def _not_in_arr(item: PlexItem, *, set_up: bool = True) -> Response:
    reason = swaps.not_in_arr_reason(_service(item), set_up=set_up)
    return _cannot(reason)


def _cannot(reason: str) -> Response:
    return respond_ok({"step": "not_in_arr", "reason": reason, "tried": False})


def _not_tracked(item: PlexItem) -> Response:
    return _cannot(swaps.not_tracked_reason("movie" if item.type == "movie" else "tv"))


def _plain(said: dict[str, object]) -> dict[str, object]:
    """*said* without a reason that names Radarr or Sonarr, as one kept from before the engine
    does: the page says it in its own words then."""
    reason = said.get("reason")
    if isinstance(reason, str) and ("Radarr" in reason or "Sonarr" in reason):
        return {**said, "reason": None}
    return said


def _engine_state(
    request: Request, conn: sqlite3.Connection, engine: Engine | None, rating_key: str
) -> Response:
    """``another_copy_state`` with the engine on: *engine* None while it is starting, when a
    swap is told as it is kept and none is carried on."""
    if engine is not None and not swaps.engine_ready(conn):
        return _cannot(swaps.NOT_READY)
    swap = swaps.load(conn, rating_key)
    if swap is not None:
        told = swaps.shown(conn, swap)
        if engine is not None and told.step in swaps.UNDER_WAY:
            swaps.start(request.app.state.config.secret_key, told.rating_key)
        return respond_ok(_plain(swaps.told(conn, told)))
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item = title[0]
    try:
        tracked = engine is None or _engine_target(conn, engine, item) is not None
    except EngineError:
        # Told as while the engine starts: a press says why nothing can be done.
        logger.warning("watch.another_copy: the download engine could not be read", exc_info=True)
        tracked = True
    if not tracked:
        return _not_tracked(item)
    return respond_ok({"step": None, "reason": None, "tried": False})


@router.get("/api/watch/another-copy/{rating_key}")
def another_copy_state(
    request: Request, rating_key: str, username: str = Depends(get_current_user)
) -> Response:
    """Where the swap of the title is: ``step`` is looking, downloading, replacing, done,
    waiting, retry, limit or not_in_arr, or null where none was asked for and one may be; a swap
    that is done of a title that has had the most replacements also has ``spent``;
    ``reason`` says it in a person's words; ``tried`` whether a swap was asked for. A press that
    waits behind a swap of the same file is told that swap's state. Plex is asked only of a
    title with no swap, as a swap is made only for a title Plex let a person see."""
    if not _STATE_LIMITER.check(username):
        return rate_limited(refusal(_STATE_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    if arr_or_engine.engine_on():
        try:
            engine = arr_or_engine.engine_or_none()
        except EngineUnavailable:
            engine = None
        return _engine_state(request, conn, engine, rating_key)
    swap = swaps.load(conn, rating_key)
    if swap is not None:
        told = swaps.shown(conn, swap)
        # One under way that nothing carries on, as after a restart, is carried on from here.
        if told.step in swaps.UNDER_WAY:
            swaps.start(request.app.state.config.secret_key, told.rating_key)
        return respond_ok(swaps.told(conn, told))
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item = title[0]
    if _client(request, conn, item) is None:
        return _not_in_arr(item, set_up=False)
    if not _linked(conn, item):
        return _not_in_arr(item)
    return respond_ok({"step": None, "reason": None, "tried": False})


class _Ask(BaseModel):
    """The press carries nothing; a field an older client still sends is ignored."""

    model_config = ConfigDict(extra="ignore")


@router.post("/api/watch/another-copy/{rating_key}")
def get_another_copy(
    request: Request,
    rating_key: str,
    body: _Ask | None = None,
    username: str = Depends(get_current_user),
) -> Response:
    """Swap the film's or the episode's file for a copy that plays, through Radarr or Sonarr:
    the swap as it is then, as ``another_copy_state`` gives it. Nothing is done while one of the
    title is under way, nor once it has had the most replacements."""
    limited = _check_rate_limits(username, request)
    if limited is not None:
        return limited
    if not _SEARCH_LIMITER.check(username):
        return rate_limited(refusal(_SEARCH_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item = title[0]
    target: _Target | None
    if arr_or_engine.engine_on():
        try:
            engine = arr_or_engine.engine_or_none()
        except EngineUnavailable as exc:
            return respond_err("engine_starting", status=503, message=str(exc))
        assert engine is not None  # on
        if not swaps.engine_ready(conn):
            return _cannot(swaps.NOT_READY)
        try:
            target = _engine_target(conn, engine, item)
        except EngineError:
            logger.warning(
                "watch.another_copy: the download engine could not be read", exc_info=True
            )
            return respond_err("unreachable", status=502, message=_ENGINE_UNREACHABLE)
        if target is None:
            return _not_tracked(item)
    else:
        if swaps.engine_ready(conn):  # rolled back: the swaps still hold the engine's ids
            return _cannot(ROLLED_BACK)
        client = _client(request, conn, item)
        if client is None:
            return _not_in_arr(item, set_up=False)
        try:
            target = _target(conn, client, item)
        except _ARR_FAILURES:
            logger.warning("watch.another_copy: the service could not be read", exc_info=True)
            return respond_err("unreachable", status=502)
        if target is None:
            return _not_in_arr(item)
    if item.type == "movie":
        name, media_id = item.title, item.rating_key
    else:
        show = item.grandparent_title or item.title
        name = f"{show} S{item.parent_index or 0:02d}E{item.index or 0:02d}"
        media_id = item.parent_rating_key or item.rating_key
    swap, started = swaps.press(
        conn,
        swaps.Pressed(
            rating_key=rating_key,
            username=username,
            name=name,
            media_id=media_id,
            section_id=item.library_section_id or None,
            service=target.service,
            arr_id=target.arr_id,
            episode_id=target.episode_id,
            height=_height(item),
            dolby_vision=_is_profile_5(item),
        ),
    )
    if started:
        swaps.start(request.app.state.config.secret_key, rating_key)
    return respond_ok(swaps.state(swap))
