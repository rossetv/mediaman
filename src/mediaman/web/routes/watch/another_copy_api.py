"""Another copy of a film or an episode whose Dolby Vision picture Plex can neither play here nor
convert: Radarr or Sonarr finds one without Dolby Vision, removes the file there now and downloads
the new one in its place. The file goes first, so that the copy, which may rank below it, is never
held back at import as no upgrade; it is removed through the service alone, never through Plex,
and only once a copy to take its place has been found.

Anyone signed in may ask, for a title they can watch, as they may ask for any download; it is
their request, shown with their downloads.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from mediaman.core.audit import log_audit
from mediaman.core.format import title_from_audit_detail
from mediaman.core.time import now_utc
from mediaman.db import get_db
from mediaman.services import watch_catalog
from mediaman.services.arr.base import ArrClient
from mediaman.services.arr.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.services.arr.releases import without_dolby_vision
from mediaman.services.downloads import requested
from mediaman.services.media_meta.plex_watch import PlexItem
from mediaman.services.rate_limit import ActionRateLimiter
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.responses import rate_limited, respond_err, respond_ok
from mediaman.web.routes.search.download import _check_rate_limits
from mediaman.web.routes.watch.languages_api import (
    _ARR_FAILURES,
    _failed,
    _queue,
    _refused,
    _Target,
    _target,
)
from mediaman.web.routes.watch.tracks_api import _title, _valid_key

logger = logging.getLogger(__name__)

router = APIRouter()

#: Of History's deletions: the file removed to make way for another copy.
ACTION_REPLACED = "delete_replaced"

# A search asks every indexer.
_SEARCH_LIMITER = ActionRateLimiter(max_in_window=6, window_seconds=60, max_per_day=200)

# What was just asked for, by where it is in the service, until the service's queue lists it.
_ASKED_FOR_S = requested.LISTED_WITHIN.total_seconds()
_asked: dict[tuple[str, int], float] = {}
_asked_lock = threading.Lock()


@dataclass(frozen=True)
class _Copying:
    """What a copy is asked for: the title as Plex has it, or had it before its file went."""

    kind: Literal["movie", "episode"]
    name: str
    media_id: str  # of media_items: the film, or the episode's season
    height: int | None
    target: _Target


#: How long the file's removal lets another copy be asked for without the title in Plex, which
#: may let go of it with its file.
_REMOVED_FOR = timedelta(days=14)
# The ids a removal's History line ends with, to ask for its copy again from: the service's
# film or series, the season and episode, and the file's height.
_REMOVED_RE = re.compile(r"\[rk:(\d+)\] \[(radarr|sonarr):(\d+)(?::(\d+):(\d+))? h:(\d*)\]$")


def _height(item: PlexItem) -> int | None:
    """The file's height as Plex classes it: a wide film's own height is under its class's."""
    resolution = item.media.resolution if item.media else ""
    if resolution == "4k":
        return 2160
    return int(resolution) if resolution.isdecimal() else None


def _is_dolby_vision(item: PlexItem) -> bool:
    return item.media is not None and item.media.dovi_profile is not None


def _copying(item: PlexItem, target: _Target) -> _Copying:
    if item.type == "movie":
        return _Copying("movie", item.title, item.rating_key, _height(item), target)
    name = f"{item.grandparent_title or item.title} S{item.parent_index:02d}E{item.index:02d}"
    return _Copying(
        "episode", name, item.parent_rating_key or item.rating_key, _height(item), target
    )


def _removed_here(conn: sqlite3.Connection, rating_key: str) -> _Copying | None:
    """The title *rating_key* whose file was removed here lately, as it was then; None where none
    was."""
    since = (now_utc() - _REMOVED_FOR).isoformat()
    try:
        row = conn.execute(
            "SELECT media_item_id, detail FROM audit_log WHERE action = ? AND created_at >= ?"
            " AND detail LIKE ? ORDER BY id DESC LIMIT 1",
            (ACTION_REPLACED, since, f"%[rk:{rating_key}]%"),
        ).fetchone()
    except sqlite3.Error:
        logger.warning("watch.another_copy: History could not be read", exc_info=True)
        return None
    found = _REMOVED_RE.search(row["detail"] or "") if row else None
    if found is None or found[1] != rating_key:
        return None
    _, service, arr_id, season, episode, height = found.groups()
    name = title_from_audit_detail(row["detail"])
    if service == "radarr":
        target = _Target("radarr", int(arr_id))
    elif season is not None and episode is not None:
        target = _Target("sonarr", int(arr_id), int(season), int(episode))
    else:
        return None
    kind: Literal["movie", "episode"] = "movie" if service == "radarr" else "episode"
    return _Copying(kind, name, row["media_item_id"], int(height) if height else None, target)


def _on_its_way(queue: list[dict[str, Any]] | None, target: _Target) -> bool:
    if queue is None:
        return False
    if target.service == "radarr":
        return any(e.get("movieId") == target.arr_id and not _failed(e) for e in queue)
    return any(e.get("episodeId") == target.episode_id and not _failed(e) for e in queue)


def _claim(key: tuple[str, int]) -> bool:
    """Whether *key* is this press's to ask for: none other was asked for a moment ago."""
    now = time.monotonic()
    with _asked_lock:
        for old in [k for k, until in _asked.items() if until <= now]:
            del _asked[old]
        if key in _asked:
            return False
        _asked[key] = now + _ASKED_FOR_S
        return True


def _let_go(key: tuple[str, int]) -> None:
    with _asked_lock:
        _asked.pop(key, None)


def _file_id(client: ArrClient, target: _Target) -> int | None:
    """The id of the service's file of the film or episode; None where it has none."""
    if target.service == "radarr":
        movie = client.get_movie_by_id(target.arr_id)
        file = movie.get("movieFile")
        found = file.get("id") if movie.get("hasFile") and isinstance(file, dict) else None
    else:
        episode: Mapping[str, Any] = next(
            (e for e in client.get_episodes(target.arr_id) if e.get("id") == target.episode_id),
            {},
        )
        found = episode.get("episodeFileId") if episode.get("hasFile") else None
    return found if isinstance(found, int) and not isinstance(found, bool) and found > 0 else None


def _remove(client: ArrClient, target: _Target, file_id: int) -> None:
    if target.service == "radarr":
        client.delete_movie_file(file_id)
    else:
        client.delete_episode_files([file_id])


def _note_removed(
    conn: sqlite3.Connection, username: str, rating_key: str, copying: _Copying
) -> None:
    t = copying.target
    where = f"{t.service}:{t.arr_id}" + (
        f":{t.season_number}:{t.episode_id}" if t.service == "sonarr" else ""
    )
    with conn:
        log_audit(
            conn,
            copying.media_id,
            ACTION_REPLACED,
            f"Deleted '{copying.name}' by {username} to replace its Dolby Vision copy"
            f" [rk:{rating_key}] [{where} h:{copying.height or ''}]",
            actor=username,
        )


def _record(conn: sqlite3.Connection, username: str, copying: _Copying) -> None:
    try:
        row = conn.execute(
            "SELECT tmdb_id FROM media_items WHERE id = ?", (copying.media_id,)
        ).fetchone()
    except sqlite3.Error:  # what it was asked as is only noted: the copy is asked for
        logger.warning("watch.another_copy: the title's TMDB id could not be read", exc_info=True)
        row = None
    if row and row["tmdb_id"]:
        kind = "movie" if copying.kind == "movie" else "tv"
        requested.record(conn, username, kind, row["tmdb_id"], now_utc())
    with conn:
        log_audit(
            conn,
            copying.media_id,
            "downloaded",
            f"Asked for a copy of '{copying.name}' without Dolby Vision by {username}",
            actor=username,
        )


def _client(request: Request, conn: sqlite3.Connection, movie: bool) -> ArrClient | None:
    secret = request.app.state.config.secret_key
    return (build_radarr_from_db if movie else build_sonarr_from_db)(conn, secret)


def _what(
    request: Request, conn: sqlite3.Connection, rating_key: str
) -> tuple[_Copying, ArrClient, bool] | Response:
    """What to ask a copy of, its service, and whether its file was removed here before: then
    Plex may no longer have the title, and its file is never removed again."""
    title = _title(request, conn, rating_key)
    item = None if isinstance(title, Response) else title[0]
    if item is None or not _is_dolby_vision(item):
        before = _removed_here(conn, rating_key)
        if before is None:
            if isinstance(title, Response):
                return title
            return respond_err("not_dolby_vision", status=409)
        client = _client(request, conn, before.kind == "movie")
        if client is None:
            return respond_err("not_set_up", status=503)
        return before, client, True
    client = _client(request, conn, item.type == "movie")
    if client is None:
        return respond_err("not_set_up", status=503)
    try:
        target = _target(conn, client, item)
    except _ARR_FAILURES:
        logger.warning("watch.another_copy: the service could not be read", exc_info=True)
        return respond_err("unreachable", status=502)
    if target is None:
        return respond_err("not_in_arr", status=404)
    return _copying(item, target), client, False


@router.post("/api/watch/another-copy/{rating_key}")
def get_another_copy(
    request: Request, rating_key: str, username: str = Depends(get_current_user)
) -> Response:
    """Remove the film's or episode's Dolby Vision file through Radarr or Sonarr and download the
    best copy without Dolby Vision in its place; ``no_other_copy``, with nothing removed, where
    the service finds none."""
    limited = _check_rate_limits(username, request)
    if limited is not None:
        return limited
    if not _SEARCH_LIMITER.check(username):
        return rate_limited()
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    what = _what(request, conn, rating_key)
    if isinstance(what, Response):
        return what
    copying, client, removed_before = what
    target = copying.target
    arr_id = target.arr_id if target.service == "radarr" else target.episode_id
    assert arr_id is not None  # an episode is found in Sonarr by its id
    key = (target.service, arr_id)
    if not _claim(key):
        return respond_err("already_asked", status=409)
    if _on_its_way(_queue(client), target):
        _let_go(key)
        return respond_err("already_asked", status=409)
    ids = {"movieId": arr_id} if target.service == "radarr" else {"episodeId": arr_id}
    try:
        file_id = _file_id(client, target)
        # A file there since the removal is the copy that came: it is not taken away.
        if removed_before and file_id is not None:
            _let_go(key)
            return respond_err("not_dolby_vision", status=409)
        found = without_dolby_vision(client.find_releases(**ids), copying.height)
    except _ARR_FAILURES:
        _let_go(key)
        logger.warning("watch.another_copy: the release search failed", exc_info=True)
        return respond_err("unreachable", status=502)
    if found is None:
        _let_go(key)
        return respond_err("no_other_copy", status=404)
    if file_id is not None:
        try:
            _remove(client, target, file_id)
        except _ARR_FAILURES:
            # Not grabbed, so the file left, if it did, is found gone on the next press.
            _let_go(key)
            logger.warning("watch.another_copy: the file could not be removed", exc_info=True)
            return respond_err("not_removed", status=502)
        _note_removed(conn, username, rating_key, copying)
        watch_catalog.invalidate()
    try:
        client.grab_release(found.guid, found.indexer_id)
    except _ARR_FAILURES as exc:
        if _refused(exc):
            _let_go(key)
            logger.warning("watch.another_copy: the copy could not be asked for", exc_info=True)
            removed = file_id is not None or removed_before
            return respond_err("removed_not_requested" if removed else "unreachable", status=502)
        # The service had the ask but no answer came back in time: kept as asked.
        logger.warning(
            "watch.another_copy: the copy was asked for without an answer", exc_info=True
        )
    _record(conn, username, copying)
    watch_catalog.invalidate()
    return respond_ok({"quality": found.quality})
