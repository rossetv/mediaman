"""Another copy of a film or an episode whose Dolby Vision picture Plex can neither play here nor
convert: Radarr or Sonarr finds one without Dolby Vision and downloads it, and replaces the file
once it is in, as it does with an upgrade. mediaman removes no file itself.

Anyone signed in may ask, for a title they can watch, as they may ask for any download; it is
their request, shown with their downloads.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from mediaman.core.audit import log_audit
from mediaman.core.time import now_utc
from mediaman.db import get_db
from mediaman.services import watch_catalog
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

# A search asks every indexer.
_SEARCH_LIMITER = ActionRateLimiter(max_in_window=6, window_seconds=60, max_per_day=200)

# What was just asked for, by where it is in the service, until the service's queue lists it.
_ASKED_FOR_S = requested.LISTED_WITHIN.total_seconds()
_asked: dict[tuple[str, int], float] = {}
_asked_lock = threading.Lock()


def _height(item: PlexItem) -> int | None:
    """The file's height as Plex classes it: a wide film's own height is under its class's."""
    resolution = item.media.resolution if item.media else ""
    if resolution == "4k":
        return 2160
    return int(resolution) if resolution.isdecimal() else None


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


def _record(conn: sqlite3.Connection, username: str, item: PlexItem) -> None:
    movie = item.type == "movie"
    media_id = item.rating_key if movie else item.parent_rating_key or item.rating_key
    try:
        row = conn.execute("SELECT tmdb_id FROM media_items WHERE id = ?", (media_id,)).fetchone()
    except sqlite3.Error:  # what it was asked as is only noted: the copy is asked for
        logger.warning("watch.another_copy: the title's TMDB id could not be read", exc_info=True)
        row = None
    if row and row["tmdb_id"]:
        requested.record(conn, username, "movie" if movie else "tv", row["tmdb_id"], now_utc())
    name = item.grandparent_title or item.title
    with conn:
        log_audit(
            conn,
            media_id,
            "downloaded",
            f"Asked for a copy of '{name}' without Dolby Vision by {username}",
            actor=username,
        )


@router.post("/api/watch/another-copy/{rating_key}")
def get_another_copy(
    request: Request, rating_key: str, username: str = Depends(get_current_user)
) -> Response:
    """Download the best copy of the film or episode without Dolby Vision, to take the place of
    the file there now; ``no_other_copy`` where the service finds none."""
    limited = _check_rate_limits(username, request)
    if limited is not None:
        return limited
    if not _SEARCH_LIMITER.check(username):
        return rate_limited()
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item = title[0]
    if item.media is None or item.media.dovi_profile is None:
        return respond_err("not_dolby_vision", status=409)
    secret = request.app.state.config.secret_key
    client = (build_radarr_from_db if item.type == "movie" else build_sonarr_from_db)(conn, secret)
    if client is None:
        return respond_err("not_set_up", status=503)
    try:
        target = _target(conn, client, item)
    except _ARR_FAILURES:
        logger.warning("watch.another_copy: the service could not be read", exc_info=True)
        return respond_err("unreachable", status=502)
    if target is None:
        return respond_err("not_in_arr", status=404)
    arr_id = target.arr_id if target.service == "radarr" else target.episode_id
    assert arr_id is not None  # an episode is found in Sonarr by its id
    key = (target.service, arr_id)
    if not _claim(key):
        return respond_err("already_asked", status=409)
    if _on_its_way(_queue(client), target):
        _let_go(key)
        return respond_err("already_asked", status=409)
    ids = {"movieId": key[1]} if target.service == "radarr" else {"episodeId": key[1]}
    try:
        found = without_dolby_vision(client.find_releases(**ids), _height(item))
    except _ARR_FAILURES:
        _let_go(key)
        logger.warning("watch.another_copy: the release search failed", exc_info=True)
        return respond_err("unreachable", status=502)
    if found is None:
        _let_go(key)
        return respond_err("no_other_copy", status=404)
    try:
        client.grab_release(found.guid, found.indexer_id)
    except _ARR_FAILURES as exc:
        if _refused(exc):
            _let_go(key)
            logger.warning("watch.another_copy: the copy could not be asked for", exc_info=True)
            return respond_err("unreachable", status=502)
        # The service had the ask but no answer came back in time: kept as asked.
        logger.warning(
            "watch.another_copy: the copy was asked for without an answer", exc_info=True
        )
    _record(conn, username, item)
    watch_catalog.invalidate()
    return respond_ok({"quality": found.quality})
