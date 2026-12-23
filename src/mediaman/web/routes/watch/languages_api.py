"""Another language for a title: subtitles Plex finds and adds in seconds, or another copy of the
episode, season or movie with the audio, which the download engine finds and downloads.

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
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_user, is_admin
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.space import Space, is_making
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    NO_ROOM,
    ChoiceWaits,
    DailyLimitUsed,
    Engine,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    Evicted,
    GrabRefused,
    NamesNoEpisode,
    PickNotServed,
    QueueStatus,
    Release,
    ReleaseGone,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.library.metadata.plex_stream import get_stream_manager
from mediaman.domain.library.metadata.plex_watch import PlexError, PlexItem, SubtitleFound
from mediaman.domain.media_actions import swap as swaps
from mediaman.domain.media_actions.releases import audio_languages, engine_copies_with
from mediaman.domain.tv.cast.tracks import LANGUAGES, NATIVE_NAMES, Track, tracks_of
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import log_audit
from mediaman.shared.format import clamp_progress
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

# Per person, over these routes together: each asks Plex or the download engine.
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


def _season_tracks(
    request: Request, conn: sqlite3.Connection, season_key: str
) -> tuple[list[dict[str, object]], int]:
    """The audio and subtitle languages of each episode of the season, by its key, signs and songs
    aside, and how many more episodes it has whose tracks were not read. Raises ``PlexError``."""
    nodes, total = open_plex(request, conn, timeout=ITEM_TIMEOUT).season_nodes(season_key)
    read: list[dict[str, object]] = []
    for node in nodes:
        audio, subtitles = tracks_of(node)
        if audio:
            said = {t["language"] for t in subtitles if t["language"] and not t["forced"]}
            read.append(
                {
                    "key": node.get("ratingKey", ""),
                    "audio": _audio_languages(audio),
                    "subtitles": sorted(said),
                }
            )
    return read, total - len(read)


def _have(item: PlexItem, audio: list[Track]) -> dict[str, object]:
    media = item.media
    size = int(media.part_size) if media and media.part_size.isdigit() else None
    resolution = media.resolution if media else ""
    quality = f"{resolution}p" if resolution.isdigit() else resolution.upper()
    return {"languages": _audio_languages(audio), "quality": quality, "size_bytes": size}


# ── Where a title is in the download engine ──


@dataclass(frozen=True)
class _Target:
    service: Literal["radarr", "sonarr"]  # the kind: a film's "radarr", a show's "sonarr"
    #: The download engine's row ids, as ``episode_id`` is, and its title.
    arr_id: int
    key: TitleKey
    season_number: int | None = None
    episode_id: int | None = None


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
        return _Target("radarr", ids.title, key)
    season, number = item.parent_index, item.index
    episode_id = (
        None if season is None or number is None else ids.episodes.get(EpisodeRef(season, number))
    )
    if episode_id is None:
        return None
    return _Target("sonarr", ids.title, key, season, episode_id)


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


def _engine_reader(
    conn: sqlite3.Connection, engine: Engine, item: PlexItem, asked: list[Asked]
) -> _Read:
    """How each copy of *asked* is getting on, by the engine's downloads of its title and
    episodes. One whose downloads have all left the queue, the last of them failed or stopped,
    is failed where nothing was put in since the ask: the engine keeps no failed download in
    its queue."""
    try:
        target = _engine_target(conn, engine, item)
        if target is None:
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
    space = Space(conn, engine)
    from mediaman.domain.engine.decide import search_state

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
            held = [q for q in entries if q.status is QueueStatus.NEEDS_ATTENTION]
            # One that waits for room on its way is not stuck, nor one that is fetched once there
            # is some.
            if not all(
                q.attention == NO_ROOM and (q.unfetched or space.waits(q.key, q.title, q.ref))
                for q in held
            ):
                return "stuck", _engine_progress(entries), None
            if held:
                making = any(is_making(space.room(q.key, q.title, q.ref)) for q in held)
                return (
                    "making_room" if making else "waiting_for_space",
                    _engine_progress(entries),
                    None,
                )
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


def _engine_or_refusal(conn: sqlite3.Connection) -> Engine | Response:
    """The download engine; else the refusal to send while downloads are off or it is starting,
    or while the copies kept from before it are not yet moved over to its ids."""
    try:
        engine = current.engine()
    except EngineUnavailable as exc:
        return respond_err("engine_starting", status=503, message=str(exc))
    if not swaps.engine_ready(conn):
        return respond_err("not_ready", status=409, message=swaps.NOT_READY)
    return engine


def _reader(conn: sqlite3.Connection, item: PlexItem, asked: list[Asked]) -> _Read:
    """How each copy of *asked* is getting on, as the download engine says."""
    if not asked:
        return _nothing_read
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return _nothing_read
    return _engine_reader(conn, engine, item, asked)


def _copies(
    conn: sqlite3.Connection,
    username: str,
    item: PlexItem,
    audio: list[Track],
) -> list[dict[str, object]]:
    """The copies asked for of the item, as they are getting on; each settled as it is found
    in Plex with its language, or without it."""
    asked = language_copies.for_item(conn, item.rating_key, item.parent_rating_key)
    if not asked:
        return []
    have = _audio_languages(audio)
    part = item.media.part_id if item.media else None
    minutes: dict[int, int | None] = {}
    # The engine is read once for all the copies asked for of the item.
    read = _reader(conn, item, [c for c in asked if c.state == "asked"])
    shown: list[dict[str, object]] = []
    for copy in asked:
        status, progress = "lacks", None
        if copy.state == "asked":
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
    request: Request,
    rating_key: str,
    scope: Scope | None = None,
    username: str = Depends(get_current_user),
) -> Response:
    """The languages to offer for the title, the household's first, and the copies of it asked
    for with another audio language. With *scope* ``season``, of an episode, also ``episodes``:
    what each of its season has."""
    if not _LIMITER.check(username):
        return rate_limited(refusal(_LIMITER, username))
    if not _valid_key(rating_key):
        return respond_err("not_found", status=404)
    conn = get_db()
    title = _title(request, conn, rating_key)
    if isinstance(title, Response):
        return title
    item, audio, _ = title
    season: dict[str, object] = {}
    if scope == "season" and item.parent_rating_key:
        try:
            episodes, unread = _season_tracks(request, conn, item.parent_rating_key)
        except PlexError as exc:
            return plex_failure(exc)
        season = {"episodes": episodes, "unread": unread}
    defaults = track_choices.get_defaults(conn, username)
    return respond_ok(
        {
            "kind": item.type,
            "season": item.parent_index,
            "languages": _language_list(),
            "subtitle_default": defaults.subtitle_lang,
            "recent": track_choices.recent_subtitle_languages(conn, username),
            "household_subtitles": track_choices.household_languages(conn, "subtitle"),
            "household_audio": track_choices.household_languages(conn, "audio"),
            "have": _have(item, audio),
            "copies": _copies(conn, username, item, audio),
            **season,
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
    """The subtitles in *language* Plex can add to the title, best first, and whether it has some
    in it already, signs and songs alone aside."""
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
    has = any(t["language"] == language and not t["forced"] for t in title[2])
    return respond_ok({"found": [_found_subtitle(f) for f in found], "has": has})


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


def _release_shown(
    release: Release, have: list[list[str]], *, evicts: bool, admin: bool
) -> dict[str, object]:
    """*have*: the audio languages of each file it takes the place of; ``loses_in`` counts those
    that lose each. *evicts*: older titles may be removed to make room for it. Only an admin is
    told the indexer."""
    languages = audio_languages(release)
    loses = Counter(code for file in have for code in file if code not in languages)
    return {
        "languages": list(languages),
        "quality": release.quality,
        "size_bytes": release.size_bytes,
        "age_days": release.age_days,
        "indexer": release.indexer if admin else None,
        "season_pack": release.season_pack,
        "loses": list(loses),
        "loses_in": dict(loses),
        # Downloaded only once there is room for it.
        "waits": not release.takeable(replace_existing=True, picked=True),
        # Why only a person's pick takes it.
        "why": next((r.text for r in release.rejections if r.kind == "group"), None),
        "evicts": evicts,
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


#: Said where the engine could not be asked.
_ENGINE_UNREACHABLE = (
    "The download engine couldn’t search just now. Nothing was asked for; try again in a moment."
)


def _why_not_asked(request: Request, exc: EngineError) -> str:
    """What this person is told of a copy the engine could not be asked for."""
    # Imported where used: with downloads off no engine code is loaded.
    from mediaman.domain.engine import news_server
    from mediaman.domain.engine.grab.grabber import LibraryAsks, LibraryAway, LibraryWaking
    from mediaman.domain.engine.library import asking

    if isinstance(exc, LibraryAsks):
        said = asking.words(exc.asks) if is_admin(request) else asking.viewer_words(exc.asks.folder)
        return f"{said} Nothing was asked for."
    if isinstance(exc, LibraryWaking):
        return (
            "The disk this title is on isn’t answering yet. Nothing was asked for; try again in"
            " a minute."
        )
    if isinstance(exc, LibraryAway):
        return (
            "The disk this title is on isn’t connected. Nothing was asked for; ask again once"
            " it’s back."
        )
    if str(exc) != news_server.PROBLEM:
        return _ENGINE_UNREACHABLE
    if is_admin(request):
        return f"{news_server.CAUSE}. Nothing was asked for; try again once the server answers."
    return "An admin has to look at the downloads first. Nothing was asked for."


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


@router.get("/api/watch/languages/{rating_key}/audio")
def search_copies(
    request: Request,
    rating_key: str,
    language: str,
    scope: Scope,
    username: str = Depends(get_current_user),
) -> Response:
    """The copies of the episode, its season or the movie that the download engine finds with
    *language* among their audio, best first, and what each would lose of what plays now."""
    if not _COPY_SEARCH_LIMITER.check(username):
        return rate_limited(refusal(_COPY_SEARCH_LIMITER, username))
    conn = get_db()
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return engine
    title = _engine_title(request, conn, engine, rating_key, language, scope)
    if isinstance(title, Response):
        return title
    item, audio, target, wanted = title
    files, unread = [_audio_languages(audio)], 0
    if wanted == "season" and item.parent_rating_key:
        try:
            episodes, unread = _season_tracks(request, conn, item.parent_rating_key)
        except PlexError as exc:
            return plex_failure(exc)
        files = [cast("list[str]", e["audio"]) for e in episodes]
    try:
        if wanted == "movie":
            releases = engine.search_releases(target.key)
        elif wanted == "season":
            releases = engine.search_releases(target.key, target.season_number)
        else:
            releases = engine.search_releases(target.key, target.season_number, item.index)
    except EngineError as exc:
        logger.warning("watch.languages: the engine's release search failed", exc_info=True)
        said = str(exc) if isinstance(exc, DailyLimitUsed) else _ENGINE_UNREACHABLE
        return respond_err("unreachable", status=502, message=said)
    found = engine_copies_with(releases, language)
    _keep_found((username, rating_key, "audio", language, wanted), found)
    evicts = Space(conn, engine).may_remove(target.key)
    admin = is_admin(request)
    return respond_ok(
        {
            "have": _have(item, audio),
            "files": len(files),
            "unread": unread,
            "found": [_release_shown(r, files, evicts=evicts, admin=admin) for r in found],
        }
    )


def _forget_failed(conn: sqlite3.Connection, engine: Engine, item: PlexItem, language: str) -> None:
    """A copy in *language* whose downloads all failed no longer stands in the way of another."""
    asked = [
        c
        for c in language_copies.for_item(conn, item.rating_key, item.parent_rating_key)
        if c.state == "asked" and c.language == language
    ]
    if not asked:
        return
    read = _engine_reader(conn, engine, item, asked)
    for copy in asked:
        got = read(copy)
        if got is not None and got[0] == "failed":
            language_copies.settle(conn, copy.id, "gone")


@router.post("/api/watch/languages/{rating_key}/audio")
def get_copy(
    request: Request, rating_key: str, body: _GetCopy, username: str = Depends(get_current_user)
) -> Response:
    """Download the copy at *index* of what this person's last search found, as a new request
    is: it replaces the file of the episode, season or movie once it is in. One there is no room
    for waits for that."""
    limited = _check_rate_limits(username, request)
    if limited is not None:
        return limited
    conn = get_db()
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return engine
    title = _engine_title(request, conn, engine, rating_key, body.language, body.scope)
    if isinstance(title, Response):
        return title
    item, audio, target, wanted = title
    _forget_failed(conn, engine, item, body.language)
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
        engine.grab(found, replace_existing=True, picked=True, waits=True)
    except ReleaseGone:
        return respond_err(
            "gone",
            status=409,
            message="The indexer no longer has that copy. Nothing was asked for. Go back and look"
            " again.",
        )
    except NamesNoEpisode as exc:
        _keep_found(key, everything)
        return respond_err(
            "refused", status=409, message=f"{exc}. Nothing was asked for; pick another."
        )
    except ChoiceWaits:
        _keep_found(key, everything)
        return respond_err(
            "refused",
            status=409,
            message="A copy has been chosen for this title and waits for room. Nothing was asked"
            " for.",
        )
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
    except PickNotServed as exc:
        _keep_found(key, everything)
        said = str(exc) if is_admin(request) else swaps.NOT_HANDED_OVER
        return respond_err("unreachable", status=502, message=f"{said} Nothing was asked for.")
    except EngineError as exc:
        _keep_found(key, everything)
        logger.warning("watch.languages: the copy could not be asked for", exc_info=True)
        return respond_err("unreachable", status=502, message=_why_not_asked(request, exc))
    forget_built()
    return _asked(
        conn, username, item, audio, body, wanted, target, parts,
        (audio_languages(found), found.quality, found.size_bytes),
    )  # fmt: skip


def _asked(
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
            "SELECT tmdb_id, season_number FROM media_items WHERE id = ?",
            (item.rating_key if movie else item.parent_rating_key,),
        ).fetchone()
    except sqlite3.Error:  # what it was asked as is only noted: the copy is asked for
        logger.warning("watch.languages: the title's TMDB id could not be read", exc_info=True)
        row = None
    if row and row["tmdb_id"]:
        requested.record_ask(
            conn,
            username,
            "movie" if movie else "tv",
            row["tmdb_id"],
            now_utc(),
            # A copy of a file asks for no season of a show.
            asked_for=frozenset(),
            copy_of=frozenset({row["season_number"]} - {None}),
        )
    with conn:
        log_audit(
            conn,
            item.rating_key if item.type == "movie" else item.parent_rating_key or item.rating_key,
            "downloaded",
            f"Asked for a copy of '{name}' with {LANGUAGES[body.language]} audio by {username}",
            actor=username,
        )
    return respond_ok({"copies": _copies(conn, username, item, audio)})
