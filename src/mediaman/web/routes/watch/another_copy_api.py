"""Another copy of a film or an episode whose file cannot play here, nor be converted: one press
has the download engine fetch a copy that plays and swap it in, with the old file kept until the new one is in (``domain.media_actions.swap``). The press
stands for the later swap too: a title for which no copy was found is looked at again every day,
until as many copies as mediaman tries could not be used.

Anyone signed in may press, for a title they can watch; the copy shows with their downloads.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    UnknownTitle,
)
from mediaman.domain.library.metadata.plex_watch import PlexItem
from mediaman.domain.media_actions import swap as swaps
from mediaman.domain.media_actions.requests import ASKING_OFF, may_ask
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import rate_limited, respond_err, respond_ok
from mediaman.web.routes.search.download import _check_rate_limits
from mediaman.web.routes.watch.languages_api import _engine_target, _Target
from mediaman.web.routes.watch.tracks_api import _title, _valid_key

logger = logging.getLogger(__name__)

#: Said where the engine could not be read.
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


def _file_gone(conn: sqlite3.Connection, target: _Target, item: PlexItem) -> bool:
    """Whether the file is seen to be gone from its disk, so that a copy would bring it back."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.live import lost

    episodes = (
        ()
        if item.type == "movie"
        else (EpisodeRef(cast(int, item.parent_index), cast(int, item.index)),)
    )
    try:
        return bool(lost.gone(conn, target.key, episodes))
    except UnknownTitle:  # the engine let it go since it was found above
        return False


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
    """``another_copy_state``: *engine* None while it is starting or downloads are off, when a
    swap is told as it is kept and none is carried on."""
    swap = swaps.load(conn, rating_key)
    if swap is not None:
        told = swaps.shown(conn, swap)
        if engine is not None and told.step in swaps.UNDER_WAY:
            swaps.start(request.app.state.config.secret_key, told.rating_key)
        return respond_ok(_plain(swaps.state(told)))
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
    waiting, retry or not_in_arr, or null where one may be asked for: none was, a
    person stopped its download, or mediaman gave up on the copies that came (``gave_up``);
    ``reason`` says it in a person's words; ``tried`` whether a swap was asked for. A press that
    waits behind a swap of the same file is told that swap's state. Plex is asked only of a
    title with no swap, as a swap is made only for a title Plex let a person see."""
    if not _STATE_LIMITER.check(username):
        return rate_limited(refusal(_STATE_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    try:
        engine = current.engine()
    except EngineUnavailable:
        engine = None
    return _engine_state(request, get_db(), engine, rating_key)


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
    """Swap the film's or the episode's file for a copy that plays, through the download engine:
    the swap as it is then, as ``another_copy_state`` gives it. Nothing is done while one of the
    title is under way."""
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
    try:
        engine = current.engine()
    except EngineUnavailable as exc:
        return respond_err("engine_starting", status=503, message=str(exc))
    try:
        target = _engine_target(conn, engine, item)
    except EngineError:
        logger.warning("watch.another_copy: the download engine could not be read", exc_info=True)
        return respond_err("unreachable", status=502, message=_ENGINE_UNREACHABLE)
    if target is None:
        return _not_tracked(item)
    # A bad copy of what is there may always be replaced; bringing a title back is asking for it.
    if _file_gone(conn, target, item) and may_ask(conn, username) is None:
        return respond_err(
            "asking_off", status=403, message=ASKING_OFF, reason="asking_off", retry=False
        )
    admin = get_user_role(conn, username) == "admin"
    pressed = {target.episode_id} if target.episode_id else set()
    kind = target.key.kind
    if not admin and swaps.copies_stopped(conn, kind, target.arr_id, pressed):
        return _cannot(swaps.COPIES_STOPPED)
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
        episode = (
            None
            if item.type == "movie"
            else EpisodeRef(cast(int, item.parent_index), cast(int, item.index))
        )
        # A viewer's press never switches a title back on.
        if admin:
            swaps.lift_stop(engine, target.key, episode)
        swaps.start(request.app.state.config.secret_key, rating_key)
    return respond_ok(swaps.state(swap))
