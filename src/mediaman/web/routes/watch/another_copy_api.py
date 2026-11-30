"""Another copy of a film or an episode whose Dolby Vision picture Plex can neither play here nor
convert: Radarr or Sonarr finds one without Dolby Vision, removes the file there now and downloads
the new one in its place. The file goes first, so that the copy, which may rank below it, is never
held back at import as no upgrade; it is removed through the service alone, never through Plex,
and only once a copy to take its place has been found.

Anyone signed in may ask, for a title they can watch, as they may ask for any download; it is
their request, shown with their downloads.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from mediaman.core.audit import log_audit
from mediaman.core.format import title_from_audit_detail
from mediaman.core.time import now_utc, parse_iso_utc
from mediaman.db import get_db
from mediaman.services import watch_catalog
from mediaman.services.arr.base import ArrClient
from mediaman.services.arr.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.services.arr.releases import without_dolby_vision
from mediaman.services.downloads import requested
from mediaman.services.media_meta.plex_watch import PlexError, PlexItem, PlexItemNotFound
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.middleware.rate_limit import refusal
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
from mediaman.web.routes.watch.stream_api import _open_plex
from mediaman.web.routes.watch.tracks_api import _title, _valid_key

logger = logging.getLogger(__name__)

router = APIRouter()

#: Of History's deletions: the file removed to make way for another copy.
ACTION_REPLACED = "delete_replaced"

# A search asks every indexer.
_SEARCH_LIMITER = RateLimiter(max_attempts=6, window_seconds=60, max_per_day=200, key="actor")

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
    #: Of an episode, every episode its file held, where that is known.
    episode_ids: tuple[int, ...] = ()
    #: Of one whose file was removed here, the service's id of that file.
    removed_file: int | None = None


# Ends the History line of a copy asked for, after its title's rating key, with a short mark of
# each release grabbed: one that came with Dolby Vision all the same is not grabbed again.
_ASKED_MARK = "[dv-copy"
# The service's film, or series and the episodes of the file, follows: what the episodes of one
# file share.
_GRABBED_RE = re.compile(r"\[dv-copy g:([0-9a-f,]*)(?: t:(radarr|sonarr):(\d+):([\d,]+))?\]$")

#: How long the file's removal lets another copy be asked for without the title in Plex, which
#: may let go of it with its file.
_REMOVED_FOR = timedelta(days=14)
#: A copy asked for that is neither downloading nor come by then is no longer said to be coming.
_COMING_FOR = timedelta(days=2)
# The ids a removal's History line ends with, to ask for its copy again from: the service's
# film or series, the season and the episodes the file held, the file's own, and its height.
_REMOVED_RE = re.compile(
    r"\[rk:(\d+)\] \[(radarr|sonarr):(\d+)(?::(\d+):(\d+(?:,\d+)*))?(?: f:(\d+))? h:(\d*)\]$"
)
# How Radarr and Sonarr name a Dolby Vision picture they read from the file.
_DOLBY_VISION_RE = re.compile(r"\b(?:DV|DoVi|Dolby[ ._-]?Vision)\b", re.IGNORECASE)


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
    _, service, arr_id, season, episodes, file_id, height = found.groups()
    name = title_from_audit_detail(row["detail"])
    at = int(height) if height else None
    gone = int(file_id) if file_id else None
    if service == "radarr":
        target = _Target("radarr", int(arr_id))
        return _Copying("movie", name, row["media_item_id"], at, target, removed_file=gone)
    if season is None or episodes is None:
        return None
    ids = tuple(int(e) for e in episodes.split(","))
    target = _Target("sonarr", int(arr_id), int(season), ids[0])
    return _Copying("episode", name, row["media_item_id"], at, target, ids, gone)


def _on_its_way(queue: list[dict[str, Any]] | None, service: str, arr_id: int) -> bool:
    if queue is None:
        return False
    field = "movieId" if service == "radarr" else "episodeId"
    return any(e.get(field) == arr_id and not _failed(e) for e in queue)


def _claim(keys: Sequence[tuple[str, int]]) -> list[tuple[str, int]]:
    """Those of *keys* that are this press's to ask for: none was asked for a moment ago."""
    now = time.monotonic()
    with _asked_lock:
        for old in [k for k, until in _asked.items() if until <= now]:
            del _asked[old]
        free = [k for k in keys if k not in _asked]
        for k in free:
            _asked[k] = now + _ASKED_FOR_S
        return free


def _let_go(keys: Sequence[tuple[str, int]]) -> None:
    with _asked_lock:
        for k in keys:
            _asked.pop(k, None)


@dataclass(frozen=True)
class _File:
    id: int
    dolby_vision: bool | None  # as the service read the file; None before it has
    episode_ids: tuple[int, ...] = ()  # of an episode file, every episode it holds


def _reads_dolby_vision(file: Mapping[str, Any]) -> bool | None:
    info = file.get("mediaInfo")
    named = (
        [info.get(k) for k in ("videoDynamicRangeType", "videoDynamicRange")]
        if isinstance(info, Mapping)
        else []
    )
    if not any(isinstance(n, str) for n in named):
        return None
    return any(isinstance(n, str) and _DOLBY_VISION_RE.search(n) for n in named)


def _file_id(found: object) -> int | None:
    return found if isinstance(found, int) and not isinstance(found, bool) and found > 0 else None


def _file(client: ArrClient, target: _Target) -> _File | None:
    """The service's file of the film or episode; None where it has none."""
    if target.service == "radarr":
        movie: Mapping[str, Any] = client.get_movie_by_id(target.arr_id)
        file = movie.get("movieFile")
        if not movie.get("hasFile") or not isinstance(file, Mapping):
            return None
        file_id = _file_id(file.get("id"))
        return None if file_id is None else _File(file_id, _reads_dolby_vision(file))
    episodes: list[Mapping[str, Any]] = list(client.get_episodes(target.arr_id))
    episode = next((e for e in episodes if e.get("id") == target.episode_id), {})
    file_id = _file_id(episode.get("episodeFileId")) if episode.get("hasFile") else None
    if file_id is None:
        return None
    files: list[Mapping[str, Any]] = list(client.get_episode_files(target.arr_id))
    record = next((f for f in files if f.get("id") == file_id), {})
    held = tuple(
        e["id"]
        for e in episodes
        if e.get("hasFile") and e.get("episodeFileId") == file_id and isinstance(e.get("id"), int)
    )
    return _File(file_id, _reads_dolby_vision(record), held)


def _remove(client: ArrClient, target: _Target, file_id: int) -> None:
    if target.service == "radarr":
        client.delete_movie_file(file_id)
    else:
        client.delete_episode_files([file_id])


def _covers(releases: list[dict[str, Any]], guid: str) -> set[int]:
    """The episodes Sonarr maps the release *guid* to."""
    release = next((r for r in releases if r.get("guid") == guid), {})
    mapped = release.get("mappedEpisodeInfo")
    return {
        e["id"]
        for e in (mapped if isinstance(mapped, list) else [])
        if isinstance(e, dict) and isinstance(e.get("id"), int)
    }


def _note_removed(
    conn: sqlite3.Connection, username: str, rating_key: str, copying: _Copying, file_id: int
) -> None:
    t = copying.target
    where = f"{t.service}:{t.arr_id}"
    if t.service == "sonarr":
        where += f":{t.season_number}:" + ",".join(str(e) for e in copying.episode_ids)
    where += f" f:{file_id}"
    with conn:
        log_audit(
            conn,
            copying.media_id,
            ACTION_REPLACED,
            f"Deleted '{copying.name}' by {username} to replace its Dolby Vision copy"
            f" [rk:{rating_key}] [{where} h:{copying.height or ''}]",
            actor=username,
        )


def _guid_mark(guid: str) -> str:
    return hashlib.sha256(guid.encode()).hexdigest()[:16]


def _lately(conn: sqlite3.Connection, action: str, rating_key: str) -> list[str]:
    """The History lines of *action* of the title *rating_key* here lately, newest first."""
    since = (now_utc() - _REMOVED_FOR).isoformat()
    marked = (
        f"%[rk:{rating_key}] {_ASKED_MARK}%" if action == "downloaded" else f"%[rk:{rating_key}]%"
    )
    try:
        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = ? AND created_at >= ? AND detail LIKE ?"
            " ORDER BY id DESC",
            (action, since, marked),
        ).fetchall()
    except sqlite3.Error:
        logger.warning("watch.another_copy: History could not be read", exc_info=True)
        return []
    return [row["detail"] or "" for row in rows]


def _grabbed_here(conn: sqlite3.Connection, rating_key: str) -> set[str]:
    """The marks of the releases grabbed here of the title lately."""
    found: set[str] = set()
    for detail in _lately(conn, "downloaded", rating_key):
        if marks := _GRABBED_RE.search(detail):
            found.update(m for m in marks[1].split(",") if m)
    return found


def _of_target(conn: sqlite3.Connection, action: str, target: _Target) -> list[str]:
    """The History lines of *action* here lately that name the service's film or series."""
    since = (now_utc() - _REMOVED_FOR).isoformat()
    try:
        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = ? AND created_at >= ? AND detail LIKE ?"
            " ORDER BY id DESC",
            (action, since, f"%{target.service}:{target.arr_id}%"),
        ).fetchall()
    except sqlite3.Error:
        logger.warning("watch.another_copy: History could not be read", exc_info=True)
        return []
    return [row["detail"] or "" for row in rows]


def _shares(
    target: _Target, service: str, arr_id: str, episodes: str | None, ids: set[int]
) -> bool:
    """Whether a mark naming *service*'s *arr_id* and *episodes* is of the same file as *ids*."""
    if service != target.service or int(arr_id) != target.arr_id:
        return False
    return service == "radarr" or bool(ids & {int(e) for e in (episodes or "").split(",") if e})


def _grabbed_for(conn: sqlite3.Connection, target: _Target, ids: set[int]) -> set[str]:
    """The marks of the releases grabbed here lately for the film, or for any episode of the file."""
    found: set[str] = set()
    for detail in _of_target(conn, "downloaded", target):
        marks = _GRABBED_RE.search(detail)
        if marks and marks[2] and _shares(target, marks[2], marks[3], marks[4], ids):
            found.update(m for m in marks[1].split(",") if m)
    return found


def _removals_for(conn: sqlite3.Connection, target: _Target, ids: set[int]) -> int:
    """How many times the film's file, or one holding any of the episodes, was removed lately."""
    count = 0
    for detail in _of_target(conn, ACTION_REPLACED, target):
        found = _REMOVED_RE.search(detail)
        if found and _shares(target, found[2], found[3], found[5], ids):
            count += 1
    return count


def _record(
    conn: sqlite3.Connection,
    username: str,
    rating_key: str,
    copying: _Copying,
    guids: Sequence[str],
) -> None:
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
            f"Asked for a copy of '{copying.name}' without Dolby Vision by {username}"
            f" [rk:{rating_key}] {_ASKED_MARK} g:{','.join(_guid_mark(g) for g in guids)}"
            f" t:{_target_tag(copying)}]",
            actor=username,
        )


def _target_tag(copying: _Copying) -> str:
    t = copying.target
    ids = copying.episode_ids if t.service == "sonarr" else (t.arr_id,)
    return f"{t.service}:{t.arr_id}:{','.join(str(i) for i in ids)}"


def _client(request: Request, conn: sqlite3.Connection, movie: bool) -> ArrClient | None:
    secret = request.app.state.config.secret_key
    return (build_radarr_from_db if movie else build_sonarr_from_db)(conn, secret)


def _gone_from_plex(request: Request, conn: sqlite3.Connection, rating_key: str) -> bool:
    """Whether Plex no longer has the title: as when it let go of it with its file removed here.
    One it has, out of this person's reach, is not gone."""
    try:
        _open_plex(request, conn).get_item(rating_key)
    except PlexItemNotFound:
        return True
    except PlexError:
        return False
    return False


def _what(
    request: Request, conn: sqlite3.Connection, rating_key: str, before: _Copying | None
) -> tuple[_Copying, ArrClient, bool] | Response:
    """What to ask a copy of, its service, and whether Plex reads the file there as Dolby Vision
    Profile 5. A title whose file was removed here *before* is asked for as it was then where
    Plex does not."""
    title = _title(request, conn, rating_key)
    if isinstance(title, Response) and not (
        before is not None and _gone_from_plex(request, conn, rating_key)
    ):
        return title
    item = None if isinstance(title, Response) else title[0]
    if item is None or not _is_profile_5(item):
        if before is None:
            return respond_err("not_dolby_vision", status=409)
        client = _client(request, conn, before.kind == "movie")
        if client is None:
            return respond_err("not_set_up", status=503)
        return before, client, False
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
    copying = _copying(item, target)
    if before is not None:
        copying = replace(copying, removed_file=before.removed_file)
        if target.service == "sonarr":
            copying = replace(copying, episode_ids=before.episode_ids)
    return copying, client, True


def _choose(
    client: ArrClient, copying: _Copying, wanted: list[int], grabbed: set[str]
) -> list[tuple[str, int, list[int]]] | None:
    """The releases to grab, as (guid, indexer, the ids they are for), so that every one of
    *wanted* has a copy; None where one of them has none. One *grabbed* before is not."""
    service = copying.target.service
    chosen: list[tuple[str, int, list[int]]] = []
    covered: set[int] = set()
    for arr_id in wanted:
        if arr_id in covered:
            continue
        ids = {"movieId": arr_id} if service == "radarr" else {"episodeId": arr_id}
        releases = [
            r
            for r in client.find_releases(**ids)
            if not (isinstance(r.get("guid"), str) and _guid_mark(r["guid"]) in grabbed)
        ]
        found = without_dolby_vision(releases, copying.height)
        if found is None:
            return None
        mine = sorted(({arr_id} | _covers(releases, found.guid)) & set(wanted))
        if found.guid not in [c[0] for c in chosen]:
            chosen.append((found.guid, found.indexer_id, mine))
        covered.update(mine)
    return chosen


def _asked_at(conn: sqlite3.Connection, rating_key: str) -> datetime | None:
    """When a copy of the title was last asked for here, lately; None where none was."""
    since = (now_utc() - _REMOVED_FOR).isoformat()
    try:
        row = conn.execute(
            "SELECT created_at FROM audit_log WHERE action = 'downloaded' AND created_at >= ?"
            " AND detail LIKE ? ORDER BY id DESC LIMIT 1",
            (since, f"%[rk:{rating_key}] {_ASKED_MARK}%"),
        ).fetchone()
    except sqlite3.Error:
        logger.warning("watch.another_copy: History could not be read", exc_info=True)
        return None
    return parse_iso_utc(row["created_at"]) if row else None


def _coming(
    request: Request, conn: sqlite3.Connection, rating_key: str, item: PlexItem | None, fresh: bool
) -> bool:
    """Whether the copy asked for is on its way: the service downloads it, or it has not come and
    was asked for a short while ago (*fresh*). Where the service cannot be read, *fresh* says."""
    before = _removed_here(conn, rating_key)
    if before is not None:
        target, movie = before.target, before.kind == "movie"
    elif item is not None:
        target, movie = None, item.type == "movie"
    else:
        return fresh
    client = _client(request, conn, movie)
    if client is None:
        return fresh
    try:
        if target is None:
            assert item is not None
            target = _target(conn, client, item)
            if target is None:
                return fresh
        ids = list((before.episode_ids if before else ()) or (target.episode_id,))
        if target.service == "radarr":
            ids = [target.arr_id]
        queue = _queue(client)
        if any(_on_its_way(queue, target.service, i) for i in ids if i is not None):
            return True
        return fresh and _file(client, target) is None
    except _ARR_FAILURES:
        logger.warning("watch.another_copy: the service could not be read", exc_info=True)
        return fresh


@router.get("/api/watch/another-copy/{rating_key}")
def another_copy_state(
    request: Request, rating_key: str, username: str = Depends(get_current_user)
) -> Response:
    """Whether a copy without Dolby Vision asked for of the title is on its way, so that one whose
    picture still cannot play says so rather than offer to remove it again; and whether one was
    asked for that is not, so that asking again is offered as a retry."""
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    title = _title(request, conn, rating_key)
    # Plex may have let go of a title along with the file removed here.
    if isinstance(title, Response) and not (
        _removed_here(conn, rating_key) is not None and _gone_from_plex(request, conn, rating_key)
    ):
        return title
    item = None if isinstance(title, Response) else title[0]
    asked = _asked_at(conn, rating_key)
    if asked is None:
        return respond_ok({"on_its_way": False, "tried": False})
    coming = _coming(request, conn, rating_key, item, now_utc() - asked < _COMING_FOR)
    return respond_ok({"on_its_way": coming, "tried": not coming})


class _Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Asked again once the copy was deleted, with no question: a file found there is not deleted.
    nothing_to_delete: bool = False


@router.post("/api/watch/another-copy/{rating_key}")
def get_another_copy(
    request: Request,
    rating_key: str,
    body: _Ask | None = None,
    username: str = Depends(get_current_user),
) -> Response:
    """Remove the film's or episode's Dolby Vision file through Radarr or Sonarr and download the
    best copy without Dolby Vision in its place, of every episode the file holds; nothing is
    removed where the service finds no copy, nor where it does not read the file as Dolby
    Vision."""
    limited = _check_rate_limits(username, request)
    if limited is not None:
        return limited
    if not _SEARCH_LIMITER.check(username):
        return rate_limited(refusal(_SEARCH_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    before = _removed_here(conn, rating_key)
    what = _what(request, conn, rating_key, before)
    if isinstance(what, Response):
        return what
    copying, client, plex_profile_5 = what
    target = copying.target
    service = target.service
    try:
        file = _file(client, target)
    except _ARR_FAILURES:
        logger.warning("watch.another_copy: the service could not be read", exc_info=True)
        return respond_err("unreachable", status=502)
    if file is not None and file.dolby_vision is None:
        return respond_err("dv_unknown", status=409)
    if service == "radarr":
        ids = {target.arr_id}
    else:
        assert target.episode_id is not None  # an episode is found in Sonarr by its id
        ids = set((file.episode_ids if file else ()) or copying.episode_ids or (target.episode_id,))
    # Once more, and no more: two removals of the film's file, or of one holding any of the
    # episodes, here lately are the most.
    if file is not None and _removals_for(conn, target, ids) >= 2:
        return respond_err("already_asked", status=409)
    # A file there since this removed the last one is the copy that came, and stays: unless it is
    # another than the one removed that Plex and the service both read as Profile 5 too.
    if before is not None and file is not None:
        again = plex_profile_5 and file.dolby_vision and file.id != before.removed_file
        if not again or before.removed_file is None:
            return respond_err("already_asked", status=409)
    if file is not None and not file.dolby_vision:
        return respond_err("not_dolby_vision", status=409)
    if service == "radarr":
        wanted = [target.arr_id]
    elif file is not None and file.episode_ids:
        wanted = list(file.episode_ids)
    else:
        assert target.episode_id is not None  # an episode is found in Sonarr by its id
        wanted = list(copying.episode_ids or (target.episode_id,))
    copying = replace(copying, episode_ids=tuple(wanted) if service == "sonarr" else ())
    queue = _queue(client)
    # Unread, a download already on its way would be asked for again and its file removed.
    if queue is None:
        return respond_err("unreachable", status=502)
    keys = _claim([(service, i) for i in wanted if not _on_its_way(queue, service, i)])
    # A file goes only where none of its episodes is already on its way.
    if not keys or (file is not None and len(keys) < len(wanted)):
        _let_go(keys)
        return respond_err("already_asked", status=409)
    wanted = [i for _, i in keys]
    try:
        grabbed = _grabbed_here(conn, rating_key) | _grabbed_for(conn, target, ids)
        chosen = _choose(client, copying, wanted, grabbed)
    except _ARR_FAILURES:
        _let_go(keys)
        logger.warning("watch.another_copy: the release search failed", exc_info=True)
        return respond_err("unreachable", status=502)
    if chosen is None:
        _let_go(keys)
        return respond_err("no_other_copy", status=404)
    # A file came since the person was told there was nothing left to delete: asked first, only
    # where it would be deleted.
    if file is not None and body is not None and body.nothing_to_delete:
        _let_go(keys)
        return respond_err("ask_first", status=409)
    if file is not None:
        try:
            _remove(client, target, file.id)
        except _ARR_FAILURES:
            # Not grabbed, so the file left, if it did, is found gone on the next press.
            _let_go(keys)
            logger.warning("watch.another_copy: the file could not be removed", exc_info=True)
            return respond_err("not_removed", status=502)
        _note_removed(conn, username, rating_key, copying, file.id)
        watch_catalog.invalidate()
    for asked, (guid, indexer_id, _) in enumerate(chosen):
        try:
            client.grab_release(guid, indexer_id)
        except _ARR_FAILURES as exc:
            if _refused(exc):
                logger.warning("watch.another_copy: the copy could not be asked for", exc_info=True)
                _let_go([(service, i) for _, _, rest in chosen[asked:] for i in rest])
                if asked:
                    _record(conn, username, rating_key, copying, [g for g, _, _ in chosen[:asked]])
                removed = file is not None or before is not None
                error = "removed_not_requested" if removed else "unreachable"
                return respond_err(error, status=502)
            # The service had the ask but no answer came back in time: kept as asked.
            logger.warning(
                "watch.another_copy: the copy was asked for without an answer", exc_info=True
            )
    _record(conn, username, rating_key, copying, [g for g, _, _ in chosen])
    watch_catalog.invalidate()
    return respond_ok({"asked": len(chosen)})
