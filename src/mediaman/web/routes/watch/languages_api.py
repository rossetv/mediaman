"""Another language for a title: subtitles Plex finds and adds in seconds, or another copy of the
episode, season or movie with the audio, which Sonarr or Radarr finds and downloads, or the
download engine where it is on.

Anyone signed in may do either, for a title they can watch; a new copy takes the limits of a new
request. What a search found is kept for the person who searched, so only that can be added or
downloaded. Adding subtitles leaves Plex's own selection of tracks as it was: which subtitles play
is each person's own choice, kept by mediaman.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal

import requests
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response
from urllib3.exceptions import NewConnectionError

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import ArrError
from mediaman.domain.acquisition import swap as swaps
from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.fetcher._base import clamp_progress
from mediaman.domain.acquisition.releases import (
    Copy,
    audio_languages,
    copies_with,
    engine_copies_with,
)
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.downloads import requested
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    Evicted,
    GrabRefused,
    QueueStatus,
    Release,
    ReleaseGone,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.engine.decide import search_state
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata.plex_stream import get_stream_manager
from mediaman.domain.library.metadata.plex_watch import PlexError, PlexItem, SubtitleFound
from mediaman.domain.tv.cast.tracks import LANGUAGES, NATIVE_NAMES, Track
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import log_audit
from mediaman.shared.format import timeleft_seconds
from mediaman.shared.time import now_utc
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository import language_copies, track_choices
from mediaman.web.repository.language_copies import Asked
from mediaman.web.responses import rate_limited, respond_err, respond_ok
from mediaman.web.routes.search.download import _check_rate_limits
from mediaman.web.routes.watch.pages import open_plex
from mediaman.web.routes.watch.stream_api import ITEM_TIMEOUT, plex_failure
from mediaman.web.routes.watch.tracks_api import _title, _valid_key

logger = logging.getLogger(__name__)

router = APIRouter()

# Per person, over these routes together: each asks Plex, Sonarr or Radarr.
_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, key="actor")
# A search for copies asks every indexer.
_COPY_SEARCH_LIMITER = RateLimiter(max_attempts=6, window_seconds=60, max_per_day=200, key="actor")

#: Plex's on-demand search takes ISO 639-1 codes alone: it answers a regional tag such as pt-BR as
#: its language (pt), and a three-letter code with an error. A language added to ``LANGUAGES`` with
#: a two-letter code is offered here as it is.
SUBTITLE_LANGUAGES = [code for code in LANGUAGES if len(code) == 2]

#: Subtitle adds one person may have under way: each holds a server thread while Plex adds.
ADDS_AT_ONCE = 2
_adding: dict[str, int] = {}
_adding_lock = threading.Lock()

_FOUND_TTL_S = 30 * 60.0
_FOUND_MAX = 500
#: A copy asked for that has not come by then is no longer waited for.
_GIVEN_UP_AFTER = timedelta(days=7)
#: How long after the engine's grab a copy may be noted.
_NOTED_AFTER = timedelta(minutes=1)

Scope = Literal["episode", "season", "movie"]


class _AddSubtitle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(pattern=r"^[a-z]{2}$")
    index: int = Field(ge=0, le=100)


class _GetCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(pattern=r"^[a-z]{2,3}$")
    scope: Scope
    index: int = Field(ge=0, le=100)


# What a search found, for the person who searched: (username, rating key, what, language,
# scope) -> (when it goes, what was found).
_found: dict[tuple[str, str, str, str, str], tuple[float, list[Any]]] = {}
_found_lock = threading.Lock()


def _keep_found(key: tuple[str, str, str, str, str], found: list[Any]) -> None:
    now = time.monotonic()
    with _found_lock:
        for old in [k for k, (until, _) in _found.items() if until <= now]:
            del _found[old]
        if len(_found) >= _FOUND_MAX:
            del _found[min(_found, key=lambda k: _found[k][0])]
        _found[key] = (now + _FOUND_TTL_S, found)


def _was_found(key: tuple[str, str, str, str, str], index: int) -> Any | None:
    with _found_lock:
        held = _found.get(key)
    if held is None or held[0] <= time.monotonic() or index >= len(held[1]):
        return None
    return held[1][index]


def _take_found(key: tuple[str, str, str, str, str], index: int) -> tuple[Any, list[Any]] | None:
    """What a search found at *index*, with all it found, taken so that it is downloaded once."""
    with _found_lock:
        held = _found.get(key)
        if held is None or held[0] <= time.monotonic() or index >= len(held[1]):
            return None
        del _found[key]
    return held[1][index], held[1]


def _parts(
    request: Request, conn: sqlite3.Connection, item: PlexItem, scope: str
) -> dict[str, str]:
    """The file in Plex of the item, or of each episode of its season, now."""
    if scope == "season" and item.parent_rating_key:
        return open_plex(request, conn, timeout=ITEM_TIMEOUT).episode_parts(item.parent_rating_key)
    part = item.media.part_id if item.media else None
    return {item.rating_key: part} if part else {}


def _scope_of(item: PlexItem, scope: str) -> Scope | None:
    if item.type == "movie":
        return "movie" if scope == "movie" else None
    return scope if scope in ("episode", "season") else None  # type: ignore[return-value]


def _audio_languages(audio: list[Track]) -> list[str]:
    codes: list[str] = []
    for track in audio:
        code = track["language"]
        if code and not track["commentary"] and code not in codes:
            codes.append(code)
    return codes


def _have(item: PlexItem, audio: list[Track]) -> dict[str, object]:
    media = item.media
    size = int(media.part_size) if media and media.part_size.isdigit() else None
    resolution = media.resolution if media else ""
    quality = f"{resolution}p" if resolution.isdigit() else resolution.upper()
    return {"languages": _audio_languages(audio), "quality": quality, "size_bytes": size}


# ── Where a title is in Sonarr or Radarr ──


@dataclass(frozen=True)
class _Target:
    service: Literal["radarr", "sonarr"]
    arr_id: int
    season_number: int | None = None
    episode_id: int | None = None
    #: The download engine's title, where it is on: *arr_id* and *episode_id* are its row ids.
    key: TitleKey | None = None


def _client(request: Request, conn: sqlite3.Connection, item: PlexItem) -> ArrClient | None:
    secret = request.app.state.config.secret_key
    return (build_radarr_from_db if item.type == "movie" else build_sonarr_from_db)(conn, secret)


def _target(conn: sqlite3.Connection, client: ArrClient, item: PlexItem) -> _Target | None:
    """Where *item* is in the service; None where the service does not have it."""
    if item.type == "movie":
        row = conn.execute(
            "SELECT radarr_id FROM media_items WHERE id = ?", (item.rating_key,)
        ).fetchone()
        return _Target("radarr", row["radarr_id"]) if row and row["radarr_id"] else None
    row = conn.execute(
        "SELECT sonarr_id FROM media_items WHERE id = ?", (item.parent_rating_key,)
    ).fetchone()
    if not row or not row["sonarr_id"] or item.parent_index is None or item.index is None:
        return None
    episode = next(
        (
            e
            for e in client.get_episodes(row["sonarr_id"])
            if e.get("seasonNumber") == item.parent_index and e.get("episodeNumber") == item.index
        ),
        None,
    )
    if episode is None or not isinstance(episode.get("id"), int):
        return None
    return _Target("sonarr", row["sonarr_id"], item.parent_index, episode["id"])


def _engine_target(conn: sqlite3.Connection, engine: Engine, item: PlexItem) -> _Target | None:
    """Where *item* is in the download engine; None where the engine does not have it. Raises
    ``EngineError`` where the engine could not be read."""
    movie = item.type == "movie"
    media_id = item.rating_key if movie else item.parent_rating_key
    if not media_id:
        return None
    key = swaps.title_key(conn, engine, media_id, "movie" if movie else "tv")
    if key is None:
        return None
    try:
        ids = engine.ids_of(key)
    except UnknownTitle:
        return None
    if movie:
        return _Target("radarr", ids.title, key=key)
    season, number = item.parent_index, item.index
    episode_id = (
        None if season is None or number is None else ids.episodes.get(EpisodeRef(season, number))
    )
    if episode_id is None:
        return None
    return _Target("sonarr", ids.title, season, episode_id, key=key)


def _search_ids(target: _Target, scope: Scope) -> dict[str, int]:
    if target.service == "radarr":
        return {"movieId": target.arr_id}
    if scope == "season":
        assert target.season_number is not None
        return {"seriesId": target.arr_id, "seasonNumber": target.season_number}
    assert target.episode_id is not None
    return {"episodeId": target.episode_id}


_ARR_FAILURES = (SafeHTTPError, requests.RequestException, ArrError, ValueError)


# ── How copies asked for are getting on ──


def _queue(client: ArrClient | None) -> list[dict[str, Any]] | None:
    """The service's whole queue; None where it could not be read."""
    if client is None:
        return None
    try:
        return [dict(entry) for entry in client.get_queue()]
    except _ARR_FAILURES:
        return None


def _ours(queue: list[dict[str, Any]] | None, copy: Asked) -> list[dict[str, Any]] | None:
    """The copy's downloads in the queue; None where the queue could not be read."""
    if queue is None:
        return None
    out = []
    for entry in queue:
        if copy.service == "radarr":
            ours = entry.get("movieId") == copy.arr_id
        elif copy.scope == "season":
            episode = entry.get("episode") or {}
            ours = (
                entry.get("seriesId") == copy.arr_id
                and episode.get("seasonNumber") == copy.season_number
            )
        else:
            ours = entry.get("episodeId") == copy.episode_id
        if ours:
            out.append(entry)
    return out


#: A download the service gave up on, or one a person told it to leave: it will not come.
_FAILED_STATES = frozenset({"failed", "failedpending", "ignored"})


def _tracked(entry: dict[str, Any]) -> str:
    return str(entry.get("trackedDownloadState") or "").lower()


def _failed(entry: dict[str, Any]) -> bool:
    return _tracked(entry) in _FAILED_STATES


def _stuck(entry: dict[str, Any]) -> bool:
    """Downloaded, but the service will not put it in place by itself."""
    tracked = _tracked(entry)
    warned = str(entry.get("trackedDownloadStatus") or "").lower() in ("warning", "error")
    return tracked == "importblocked" or (tracked.startswith("import") and warned)


def _status(entries: list[dict[str, Any]]) -> str:
    """How the copy's downloads are getting on, the worst that is still coming first: "failed"
    only where none of them is still coming."""
    coming = [e for e in entries if not _failed(e)]
    if not coming:
        return "failed"
    if any(_stuck(e) for e in coming):
        return "stuck"
    if any(_tracked(e).startswith("import") for e in coming):
        return "importing"
    return "downloading"


def _progress(entries: list[dict[str, Any]]) -> int | None:
    size = sum(e.get("size") or 0 for e in entries)
    left = sum(e.get("sizeleft") or 0 for e in entries)
    # Still in the queue, so not yet in place: never 100, even with every byte in.
    return min(99, clamp_progress(size, left)) if size > 0 else None


def _minutes_left(entries: list[dict[str, Any]]) -> int | None:
    """The longest time left the queue gives, in whole minutes; its form is "[d.]hh:mm:ss".

    A zero is Sonarr having no rate to reckon by yet, not a download about to finish.
    """
    longest = None
    for entry in entries:
        left = entry.get("timeleft")
        if not isinstance(left, str):
            continue
        seconds = timeleft_seconds(left)
        if seconds is None or seconds <= 0:
            continue
        longest = seconds if longest is None else max(longest, seconds)
    return None if longest is None else round(longest / 60)


def _asked_at(copy: Asked) -> datetime | None:
    try:
        asked = datetime.fromisoformat(copy.asked_at)
    except ValueError:
        return None
    return asked.replace(tzinfo=UTC) if asked.tzinfo is None else asked


def _asked_long_ago(copy: Asked) -> bool:
    asked = _asked_at(copy)
    return asked is None or datetime.now(UTC) - asked > _GIVEN_UP_AFTER


#: How a copy's downloads are getting on: its status, progress and minutes left; None where
#: none is found, or they could not be read.
_Read = Callable[[Asked], tuple[str, int | None, int | None] | None]


def _nothing_read(copy: Asked) -> None:
    return None


def _arr_read(
    queue: list[dict[str, Any]] | None, copy: Asked
) -> tuple[str, int | None, int | None] | None:
    entries = _ours(queue, copy)
    if not entries:
        return None
    status = _status(entries)
    if status == "failed":
        return status, None, None
    coming = [e for e in entries if not _failed(e)]
    return status, _progress(coming), _minutes_left(coming) if status == "downloading" else None


def _engine_reader(
    conn: sqlite3.Connection, engine: Engine, item: PlexItem, asked: list[Asked]
) -> _Read:
    """How each copy of *asked* is getting on, by the engine's downloads of its title and
    episodes. One whose downloads have all left the queue, the last of them failed or stopped,
    is failed where nothing was put in since the ask: the engine keeps no failed download in
    its queue."""
    try:
        target = _engine_target(conn, engine, item)
        if target is None or target.key is None:
            return _nothing_read
        key = target.key
        ids = engine.ids_of(key)
        # A copy asked for always takes the place of a file: any other download is not one.
        queue = [q for q in engine.queue() if q.key == key and q.replaces_existing]
        since = min((a for a in map(_noted_from, asked) if a is not None), default=None)
        ended = [
            e
            for e in engine.events(
                kinds=(EventKind.IMPORTED, EventKind.FAILED, EventKind.CANCELLED), since=since
            )
            if e.key == key
        ]
    except EngineError:
        logger.warning("watch.languages: the download engine could not be read", exc_info=True)
        return _nothing_read
    episodes = {row_id: ref for ref, row_id in ids.episodes.items()}

    def read(copy: Asked) -> tuple[str, int | None, int | None] | None:
        if copy.arr_id != ids.title:
            return None
        episode = episodes.get(copy.episode_id) if copy.episode_id is not None else None

        def ours(of: tuple[EpisodeRef, ...]) -> bool:
            if copy.scope == "movie":
                return True
            if copy.scope == "season":
                return any(e.season == copy.season_number for e in of)
            return episode in of

        entries = [q for q in queue if ours(q.episodes)]
        if entries:
            if any(q.status is QueueStatus.NEEDS_ATTENTION for q in entries):
                return "stuck", _engine_progress(entries), None
            if any(q.status is QueueStatus.IMPORTING for q in entries):
                return "importing", _engine_progress(entries), None
            left = [q.seconds_left for q in entries if q.seconds_left]
            return "downloading", _engine_progress(entries), round(max(left) / 60) if left else None
        asked = _asked_at(copy)
        if asked is None:
            return None
        noted = asked - _NOTED_AFTER
        mine = [e for e in ended if ours(e.episodes)]
        failed = any(e.kind is not EventKind.IMPORTED and e.at >= noted for e in mine)
        # Anything put in since the ask is for Plex's tracks to judge, whatever failed besides.
        if failed and not any(e.kind is EventKind.IMPORTED and e.at >= asked for e in mine):
            # Another copy asked for on the Downloads page is not in the queue until its search
            # ends. Said outright: with nothing read, a copy asked for long ago is given up.
            looked = search_state.other_copy(conn, key.kind, key.tmdb_id) == "looking"
            return "waiting" if looked else "failed", None, None
        return None

    return read


def _noted_from(copy: Asked) -> datetime | None:
    """From when the engine's events can be the copy's: a little before it was noted, as it is
    noted only once the grab is sent, and a download can end before then."""
    asked = _asked_at(copy)
    return None if asked is None else asked - _NOTED_AFTER


def _engine_progress(entries: list[Any]) -> int | None:
    size = sum(q.size_bytes for q in entries)
    left = sum(q.remaining_bytes for q in entries)
    # Still in the queue, so not yet in place: never 100, even with every byte in.
    return min(99, clamp_progress(size, left)) if size > 0 else None


#: Said where the engine is off but the rows kept from before it still hold its ids, as after a
#: rollback that has not yet been turned back: Sonarr's and Radarr's ids would name other titles.
ROLLED_BACK = (
    "The download list is being moved back to Sonarr and Radarr. Nothing changed. Try again"
    " shortly."
)


def _engine_or_refusal(conn: sqlite3.Connection) -> Engine | Response | None:
    """None: Sonarr or Radarr answer, as before the engine. The engine where it is on; the
    refusal to send while it is starting, while the copies kept from before it are not yet
    moved over to its ids, or while it is off but they still hold its ids."""
    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable as exc:
        return respond_err("engine_starting", status=503, message=str(exc))
    if engine is not None and not swaps.engine_ready(conn):
        return respond_err("not_ready", status=409, message=swaps.NOT_READY)
    if engine is None and swaps.engine_ready(conn):
        return respond_err("not_ready", status=409, message=ROLLED_BACK)
    return engine


def _reader(
    request: Request, conn: sqlite3.Connection, item: PlexItem, asked: list[Asked]
) -> _Read:
    """How each copy of *asked* is getting on, as the side that fetches them says."""
    if not asked:
        return _nothing_read
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return _nothing_read
    if engine is None:
        return partial(_arr_read, _queue(_client(request, conn, item)))
    return _engine_reader(conn, engine, item, asked)


def _copies(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    item: PlexItem,
    audio: list[Track],
) -> list[dict[str, object]]:
    """The copies asked for of the item, as they are getting on; each settled as it is found
    in Plex with its language, or without it. While a rollback has not yet turned the ids back,
    the rows are shown as stored and none is settled: the service that would tell is not asked."""
    asked = language_copies.for_item(conn, item.rating_key, item.parent_rating_key)
    if not asked:
        return []
    held = not arr_or_engine.engine_on() and swaps.engine_ready(conn)
    have = _audio_languages(audio)
    part = item.media.part_id if item.media else None
    minutes: dict[int, int | None] = {}
    # One item, one service: its queue is read once for all the copies asked for.
    read = _reader(request, conn, item, [] if held else [c for c in asked if c.state == "asked"])
    shown: list[dict[str, object]] = []
    for copy in asked:
        status, progress = "lacks", None
        if copy.state == "asked" and held:
            status = "waiting"
        elif copy.state == "asked":
            got = read(copy)
            # Only a file of this item's that changed since the ask tells how the copy came.
            changed = part is not None and copy.parts.get(item.rating_key) not in (None, part)
            if got is not None:
                status, progress, minutes[copy.id] = got
            elif copy.language in have and (changed or item.rating_key in copy.lacked):
                language_copies.settle(conn, copy.id, "ready")
                continue
            elif changed:
                language_copies.settle(conn, copy.id, "lacks")
            elif _asked_long_ago(copy):
                language_copies.settle(conn, copy.id, "gone")
                continue
            else:
                status = "waiting"
        elif copy.language in have:
            continue
        shown.append(
            {
                "id": copy.id,
                "language": copy.language,
                "scope": copy.scope,
                "status": status,
                "progress": progress,
                "minutes_left": minutes.get(copy.id),
                "release_languages": list(copy.release_languages),
                "quality": copy.quality,
                "size_bytes": copy.size_bytes,
                "mine": copy.username == username,
            }
        )
    # One row a language: the latest.
    latest: dict[object, dict[str, object]] = {}
    for copy_shown in shown:
        latest.setdefault(copy_shown["language"], copy_shown)
    return list(latest.values())


# ── Routes ──


def _language_list() -> list[dict[str, str]]:
    return [
        {"code": code, "name": LANGUAGES[code], "native": NATIVE_NAMES[code]}
        for code in SUBTITLE_LANGUAGES
    ]


@router.get("/api/watch/languages/{rating_key}")
def get_languages(
    request: Request, rating_key: str, username: str = Depends(get_current_user)
) -> Response:
    """The languages to offer for the title, the household's first, and the copies of it asked
    for with another audio language."""
    if not _LIMITER.check(username):
        return rate_limited(refusal(_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item, audio, subtitles = title
    defaults = track_choices.get_defaults(conn, username)
    # Named in the page's words where the engine, not Sonarr or Radarr, fetches the copies.
    service = {"service": "mediaman"} if arr_or_engine.engine_on() else {}
    return respond_ok(
        {
            **service,
            "kind": item.type,
            "season": item.parent_index,
            "languages": _language_list(),
            "subtitle_default": defaults.subtitle_lang,
            "recent": track_choices.recent_subtitle_languages(conn, username),
            "household_subtitles": track_choices.household_languages(conn, "subtitle"),
            "household_audio": track_choices.household_languages(conn, "audio"),
            "have": _have(item, audio),
            "copies": _copies(request, conn, username, item, audio),
        }
    )


def _found_subtitle(found: SubtitleFound) -> dict[str, object]:
    return {
        "file": found.file,
        "provider": found.provider,
        "hearing_impaired": found.hearing_impaired,
        "forced": found.forced,
    }


@router.get("/api/watch/languages/{rating_key}/subtitles")
def search_subtitles(
    request: Request, rating_key: str, language: str, username: str = Depends(get_current_user)
) -> Response:
    """The subtitles in *language* Plex can add to the title, best first."""
    if not _LIMITER.check(username):
        return rate_limited(refusal(_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    if language not in SUBTITLE_LANGUAGES:
        return respond_err("unknown_language", status=422)
    conn = get_db()
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    try:
        found = open_plex(request, conn, timeout=ITEM_TIMEOUT).search_subtitles(
            rating_key, language
        )
    except PlexError as exc:
        return plex_failure(exc)
    _keep_found((username, rating_key, "subtitle", language, ""), found)
    return respond_ok({"found": [_found_subtitle(f) for f in found]})


@router.post("/api/watch/languages/{rating_key}/subtitles")
def add_subtitle(
    request: Request, rating_key: str, body: _AddSubtitle, username: str = Depends(get_current_user)
) -> Response:
    """Add to the title the subtitle at *index* of what this person's last search in the
    language found; the id of its track, or null while Plex is still adding it."""
    if not _LIMITER.check(username):
        return rate_limited(refusal(_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    found = _was_found((username, rating_key, "subtitle", body.language, ""), body.index)
    if not isinstance(found, SubtitleFound):
        return respond_err("search_again", status=409)
    with _adding_lock:
        if _adding.get(username, 0) >= ADDS_AT_ONCE:
            return respond_err("adding_already", status=429)
        _adding[username] = _adding.get(username, 0) + 1
    try:
        subtitle = get_stream_manager().add_subtitle(rating_key, found.key)
    except PlexError as exc:
        return plex_failure(exc)
    finally:
        with _adding_lock:
            _adding[username] -= 1
            if not _adding[username]:
                del _adding[username]
    return respond_ok({"subtitle": subtitle})


def _copy(copy: Copy, have: list[str]) -> dict[str, object]:
    return {
        "languages": list(copy.languages),
        "quality": copy.quality,
        "size_bytes": copy.size_bytes,
        "age_days": copy.age_days,
        "indexer": copy.indexer,
        "season_pack": copy.season_pack,
        "loses": [code for code in have if code not in copy.languages],
    }


def _release_shown(release: Release, have: list[str]) -> dict[str, object]:
    languages = audio_languages(release)
    return {
        "languages": list(languages),
        "quality": release.quality,
        "size_bytes": release.size_bytes,
        "age_days": release.age_days,
        "indexer": release.indexer,
        "season_pack": release.season_pack,
        "loses": [code for code in have if code not in languages],
    }


def _copy_title(
    request: Request, conn: sqlite3.Connection, rating_key: str, language: str, scope: str
) -> tuple[PlexItem, list[Track], Scope] | Response:
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    if language not in LANGUAGES:
        return respond_err("unknown_language", status=422)
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item, audio, _ = title
    wanted = _scope_of(item, scope)
    if wanted is None:
        return respond_err("bad_scope", status=422)
    return item, audio, wanted


#: Said where the engine is on and could not be asked.
_ENGINE_UNREACHABLE = (
    "The download engine couldn’t search just now. Nothing was asked for; try again in a moment."
)


def _not_tracked(item: PlexItem) -> Response:
    what = "film" if item.type == "movie" else "show"
    return respond_err(
        "not_in_arr",
        status=404,
        message=f"The download engine doesn’t have this {what}, so no copy can be found for it.",
    )


def _engine_title(
    request: Request,
    conn: sqlite3.Connection,
    engine: Engine,
    rating_key: str,
    language: str,
    scope: str,
) -> tuple[PlexItem, list[Track], _Target, Scope] | Response:
    title = _copy_title(request, conn, rating_key, language, scope)
    if isinstance(title, Response):
        return title
    item, audio, wanted = title
    try:
        target = _engine_target(conn, engine, item)
    except EngineError:
        logger.warning("watch.languages: the download engine could not be read", exc_info=True)
        return respond_err("unreachable", status=502, message=_ENGINE_UNREACHABLE)
    if target is None:
        return _not_tracked(item)
    return item, audio, target, wanted


def _arr_title(
    request: Request, conn: sqlite3.Connection, rating_key: str, language: str, scope: str
) -> tuple[PlexItem, list[Track], ArrClient, _Target, Scope] | Response:
    title = _copy_title(request, conn, rating_key, language, scope)
    if isinstance(title, Response):
        return title
    item, audio, wanted = title
    client = _client(request, conn, item)
    if client is None:
        return respond_err("not_set_up", status=503)
    try:
        target = _target(conn, client, item)
    except _ARR_FAILURES:
        logger.warning("watch.languages: the service could not be read", exc_info=True)
        return respond_err("unreachable", status=502)
    if target is None:
        return respond_err("not_in_arr", status=404)
    return item, audio, client, target, wanted


@router.get("/api/watch/languages/{rating_key}/audio")
def search_copies(
    request: Request,
    rating_key: str,
    language: str,
    scope: Scope,
    username: str = Depends(get_current_user),
) -> Response:
    """The copies of the episode, its season or the movie that Sonarr or Radarr find with
    *language* among their audio, best first, and what each would lose of what plays now."""
    if not _COPY_SEARCH_LIMITER.check(username):
        return rate_limited(refusal(_COPY_SEARCH_LIMITER, username))
    conn = get_db()
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return engine
    if engine is not None:
        return _search_engine(request, conn, engine, username, rating_key, language, scope)
    title = _arr_title(request, conn, rating_key, language, scope)
    if isinstance(title, Response):
        return title
    item, audio, client, target, wanted = title
    try:
        releases = client.find_releases(**_search_ids(target, wanted))
    except _ARR_FAILURES:
        logger.warning("watch.languages: the release search failed", exc_info=True)
        return respond_err("unreachable", status=502)
    found = copies_with(releases, language)
    _keep_found((username, rating_key, "audio", language, wanted), found)
    have = _have(item, audio)
    languages = have["languages"]
    assert isinstance(languages, list)
    return respond_ok(
        {
            "service": "Radarr" if target.service == "radarr" else "Sonarr",
            "have": have,
            "found": [_copy(c, languages) for c in found],
        }
    )


def _search_engine(
    request: Request,
    conn: sqlite3.Connection,
    engine: Engine,
    username: str,
    rating_key: str,
    language: str,
    scope: str,
) -> Response:
    title = _engine_title(request, conn, engine, rating_key, language, scope)
    if isinstance(title, Response):
        return title
    item, audio, target, wanted = title
    assert target.key is not None  # an engine target
    try:
        if wanted == "movie":
            releases = engine.search_releases(target.key)
        elif wanted == "season":
            releases = engine.search_releases(target.key, target.season_number)
        else:
            releases = engine.search_releases(target.key, target.season_number, item.index)
    except EngineError:
        logger.warning("watch.languages: the engine's release search failed", exc_info=True)
        return respond_err("unreachable", status=502, message=_ENGINE_UNREACHABLE)
    found = engine_copies_with(releases, language)
    _keep_found((username, rating_key, "audio", language, wanted), found)
    have = _have(item, audio)
    languages = have["languages"]
    assert isinstance(languages, list)
    return respond_ok(
        {
            "service": "mediaman",
            "have": have,
            "found": [_release_shown(r, languages) for r in found],
        }
    )


def _refused(exc: Exception) -> bool:
    """Whether the grab surely did not happen: the service said no, or was never reached. A
    late or broken answer may follow a grab the service did."""
    if isinstance(exc, SafeHTTPError):
        return 0 < exc.status_code < 500
    if isinstance(exc, requests.ConnectTimeout):
        return True
    if isinstance(exc, requests.ConnectionError):
        reason = getattr(exc.args[0], "reason", None) if exc.args else None
        return isinstance(reason, NewConnectionError)
    return False


def _forget_failed(
    conn: sqlite3.Connection,
    item: PlexItem,
    language: str,
    reader: Callable[[list[Asked]], _Read],
) -> None:
    """A copy in *language* whose downloads all failed no longer stands in the way of another."""
    asked = [
        c
        for c in language_copies.for_item(conn, item.rating_key, item.parent_rating_key)
        if c.state == "asked" and c.language == language
    ]
    if not asked:
        return
    read = reader(asked)
    for copy in asked:
        got = read(copy)
        if got is not None and got[0] == "failed":
            language_copies.settle(conn, copy.id, "gone")


@router.post("/api/watch/languages/{rating_key}/audio")
def get_copy(
    request: Request, rating_key: str, body: _GetCopy, username: str = Depends(get_current_user)
) -> Response:
    """Download the copy at *index* of what this person's last search found, as a new request
    is: it replaces the file of the episode, season or movie once it is in."""
    limited = _check_rate_limits(username, request)
    if limited is not None:
        return limited
    conn = get_db()
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return engine
    if engine is not None:
        return _get_engine(request, conn, engine, username, rating_key, body)
    title = _arr_title(request, conn, rating_key, body.language, body.scope)
    if isinstance(title, Response):
        return title
    item, audio, client, target, wanted = title
    _forget_failed(conn, item, body.language, lambda asked: partial(_arr_read, _queue(client)))
    if language_copies.asked_already(conn, item.rating_key, item.parent_rating_key, body.language):
        return respond_err("already_asked", status=409)
    key = (username, rating_key, "audio", body.language, wanted)
    taken = _take_found(key, body.index)
    if taken is None or not isinstance(taken[0], Copy):
        return respond_err("search_again", status=409)
    found, everything = taken
    try:
        parts = _parts(request, conn, item, wanted)
    except PlexError:
        _keep_found(key, everything)
        logger.warning("watch.languages: Plex could not be read for the copy", exc_info=True)
        return respond_err("unreachable", status=502)
    try:
        client.grab_release(found.guid, found.indexer_id)
    except _ARR_FAILURES as exc:
        if _refused(exc):
            _keep_found(key, everything)
            logger.warning("watch.languages: the copy could not be asked for", exc_info=True)
            return respond_err("unreachable", status=502)
        # The service had the ask but no answer came back in time, as when it is still fetching
        # the release from the indexer: kept as asked, so it is followed and not asked for twice.
        logger.warning("watch.languages: the copy was asked for without an answer", exc_info=True)
    return _asked(
        request, conn, username, item, audio, body, wanted, target, parts,
        (found.languages, found.quality, found.size_bytes),
    )  # fmt: skip


def _get_engine(
    request: Request,
    conn: sqlite3.Connection,
    engine: Engine,
    username: str,
    rating_key: str,
    body: _GetCopy,
) -> Response:
    title = _engine_title(request, conn, engine, rating_key, body.language, body.scope)
    if isinstance(title, Response):
        return title
    item, audio, target, wanted = title
    _forget_failed(conn, item, body.language, partial(_engine_reader, conn, engine, item))
    if language_copies.asked_already(conn, item.rating_key, item.parent_rating_key, body.language):
        return respond_err("already_asked", status=409)
    key = (username, rating_key, "audio", body.language, wanted)
    taken = _take_found(key, body.index)
    if taken is None or not isinstance(taken[0], Release):
        return respond_err("search_again", status=409)
    found, everything = taken
    try:
        parts = _parts(request, conn, item, wanted)
    except PlexError:
        _keep_found(key, everything)
        logger.warning("watch.languages: Plex could not be read for the copy", exc_info=True)
        return respond_err("unreachable", status=502)
    conn.commit()
    try:
        engine.grab(found, replace_existing=True)
    except ReleaseGone:
        return respond_err("search_again", status=409)
    except GrabRefused:
        _keep_found(key, everything)
        logger.warning("watch.languages: the engine refused the copy", exc_info=True)
        return respond_err(
            "refused",
            status=409,
            message="The download engine wouldn’t take that copy. Nothing was asked for; pick"
            " another.",
        )
    except Evicted:
        return respond_err(
            "evicted",
            status=409,
            message="This was removed from the library, so no copy is downloaded for it. Nothing"
            " was asked for.",
        )
    except EngineError:
        _keep_found(key, everything)
        logger.warning("watch.languages: the copy could not be asked for", exc_info=True)
        return respond_err("unreachable", status=502, message=_ENGINE_UNREACHABLE)
    return _asked(
        request, conn, username, item, audio, body, wanted, target, parts,
        (audio_languages(found), found.quality, found.size_bytes),
    )  # fmt: skip


def _asked(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    item: PlexItem,
    audio: list[Track],
    body: _GetCopy,
    wanted: Scope,
    target: _Target,
    parts: dict[str, str],
    release: tuple[tuple[str, ...], str, int | None],
) -> Response:
    """Keep the copy just asked for, as a request, and answer with the item's copies."""
    release_languages, quality, size_bytes = release
    language_copies.add(
        conn,
        username=username,
        rating_key=item.rating_key,
        season_key=item.parent_rating_key,
        scope=wanted,
        language=body.language,
        service=target.service,
        arr_id=target.arr_id,
        season_number=target.season_number,
        episode_id=target.episode_id,
        parts=parts,
        # Known of the item it was asked from alone: the others' tracks are not read.
        lacked=[] if body.language in _audio_languages(audio) else [item.rating_key],
        release_languages=release_languages,
        quality=quality,
        size_bytes=size_bytes,
    )
    name = item.grandparent_title or item.title
    movie = item.type == "movie"
    try:
        row = conn.execute(
            "SELECT tmdb_id FROM media_items WHERE id = ?",
            (item.rating_key if movie else item.parent_rating_key,),
        ).fetchone()
    except sqlite3.Error:  # what it was asked as is only noted: the copy is asked for
        logger.warning("watch.languages: the title's TMDB id could not be read", exc_info=True)
        row = None
    if row and row["tmdb_id"]:
        requested.record_ask(conn, username, "movie" if movie else "tv", row["tmdb_id"], now_utc())
    with conn:
        log_audit(
            conn,
            item.rating_key if item.type == "movie" else item.parent_rating_key or item.rating_key,
            "downloaded",
            f"Asked for a copy of '{name}' with {LANGUAGES[body.language]} audio by {username}",
            actor=username,
        )
    watch_catalog.invalidate()
    return respond_ok({"copies": _copies(request, conn, username, item, audio)})
