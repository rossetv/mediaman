"""Watch stream and progress API: Plex streams proxied per person, progress kept by mediaman.

The browser only ever sees ``/api/watch/stream/<stream_id>/...`` paths. Every stream route
answers for the person who started the stream; any other id, someone else's included, is
410 Gone with the same body, but for a stream of their own that a newer start of the same title
replaced, which says so. Plex errors are mapped to short codes so no Plex address,
session or token reaches a response or a log line.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import logging
import sqlite3
from collections import Counter
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from dataclasses import asdict, dataclass, replace
from typing import Annotated, Any, Literal
from xml.etree.ElementTree import Element

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.responses import Response, StreamingResponse

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.session_store import session_idle_ended
from mediaman.domain.library.metadata import subtitle_files
from mediaman.domain.library.metadata.plex_quality import (
    ORIGINAL,
    Decodes,
    QualityId,
    may_copy,
    quality_rows,
    resolve_quality,
    too_big_to_level,
    tv_copy,
    without_original,
)
from mediaman.domain.library.metadata.plex_stream import (
    ASK_DEADLINE_SECONDS,
    SEGMENT_DEADLINE_SECONDS,
    FileUnplayable,
    Seen,
    Segment,
    SegmentRead,
    StreamGone,
    StreamInfo,
    StreamManager,
    StreamReplaced,
    StreamStopped,
    TooManyReads,
    TooManyStarts,
    TooManyStreams,
    Tracks,
    TrackUnavailable,
    get_stream_manager,
    loud_available,
    seen_in,
)
from mediaman.domain.library.metadata.plex_watch import (
    PREVIEW_INTERVAL_S,
    PlexError,
    PlexItem,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexWatch,
    is_in_libraries,
)
from mediaman.domain.library.metadata.webvtt import to_webvtt
from mediaman.domain.tv.cast.tickets import Recipe, Ticket, get_ticket_store
from mediaman.domain.tv.cast.tracks import Pick, Track, is_text, resolve, tracks_of
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.settings_reader import get_setting
from mediaman.shared.time import now_utc, parse_iso_strict_utc
from mediaman.web.cookies import require_session_token
from mediaman.web.encoding import takes_gzip
from mediaman.web.repository import track_choices
from mediaman.web.repository.watch_progress import (
    CREDIT_SECONDS,
    WATCHED_FRACTION,
    get_progress,
    is_watched,
    save_progress,
)
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.watch.pages import open_plex

logger = logging.getLogger(__name__)

# A CDN or reverse proxy in front of mediaman must neither store nor re-encode video, and
# nginx must not buffer it.
_PLAYLIST_TYPE = "application/vnd.apple.mpegurl"
_STREAM_HEADERS = {"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"}

# The player's played time can run a little ahead of the server's clock for the viewing.
_PLAYED_SLACK_SECONDS = 30.0

# A place this close to the saved one is the same place; a save is rounded and the video may snap.
_SAME_PLACE_SECONDS = 0.5
# How far short of the watched mark, or of a play's credit, a guessed place stops.
_SHORT_OF_MARK_SECONDS = 1.0
# Final credits marked no further into the title than this share of it are taken as a wrong marker.
_CREDITS_AFTER_FRACTION = 0.7

# A segment request past the limits waits this long for a slot, so a player that fetches a little
# ahead, or a seek whose old requests Plex still holds, is not refused. Well under the 10 s the
# player allows before the first byte.
_SLOT_WAIT_SECONDS = 4.0
_SLOT_POLL_SECONDS = 0.1
_MAX_WAITING_PER_STREAM = 4
_RETRY_AFTER_SECONDS = 2

#: stream id -> segment requests waiting for a slot; only touched on the event loop.
_waiting: Counter[str] = Counter()

# The question about the title, which giving up a start does not interrupt.
ITEM_TIMEOUT = (3.0, 7.0)

_START_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, key="actor")
# A player asks for a window every few minutes, and again after each seek.
_SUBTITLE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")


class _StreamRoute(APIRoute):
    """Route that puts the stream headers on every response its handler returns."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def with_stream_headers(request: Request) -> Response:
            response = await handler(request)
            response.headers.update(_STREAM_HEADERS)
            if response.media_type == _PLAYLIST_TYPE:
                # A player that sends no Accept-Encoding may be handed the playlist unpacked by
                # a proxy; only the video's bytes must reach it untouched.
                response.headers["Cache-Control"] = "no-store"
            return response

        return with_stream_headers


router = APIRouter(route_class=_StreamRoute)


class _StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)

    rating_key: str = Field(pattern=r"^[0-9]{1,18}$")
    quality: QualityId
    #: The player that asks, by a name it made up, and how long ago its person asked it to play.
    #: Neither is needed: a start without a page always starts.
    page: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$")
    asked_s: float = Field(default=0, ge=0)


class DecodesIn(BaseModel):
    """What a browser says it decodes; see ``Decodes``."""

    model_config = ConfigDict(extra="forbid")

    h264_level: int = Field(default=41, ge=30, le=62)
    hevc_ts: bool = False
    hevc_mp4: bool = False
    main10: bool = False
    uhd: bool = False
    hdr: bool = False
    dv5: bool = False
    #: Dolby Digital and Dolby Digital Plus in MPEG-TS segments, and Dolby Digital Plus in
    #: fragmented MP4 ones.
    ac3: bool = False
    eac3: bool = False
    eac3_fmp4: bool = False
    failed: list[Annotated[str, Field(pattern=r"^[a-z0-9-]{1,40}$")]] = Field(
        default_factory=list, max_length=32
    )

    def decodes(self) -> Decodes:
        return Decodes(**self.model_dump(exclude={"failed"}), failed=frozenset(self.failed))

    def surround(self, container: str) -> tuple[str, ...]:
        return self.decodes().surround(container)


class _WatchStartRequest(_StartRequest):
    #: Whether the player may hand the stream to an AirPlay TV, which reads it with no session.
    airplay: bool = False
    #: What the browser decodes, which lets more than plain H.264 go to it as it is.
    decodes: DecodesIn | None = None
    #: Whether the player draws a text subtitle itself, from the answer's ``subtitle_vtt``.
    text_subtitles: bool = False
    #: "off" plays no subtitle for this start alone; what is kept for the title stays as it is.
    subtitle: Literal["off"] | None = None


class _ProgressRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stream_id: str = Field(min_length=1, max_length=64)
    position_s: float = Field(ge=0)
    played_s: float = Field(ge=0)


class _StopRequest(BaseModel):
    """The player's final position, sent with the stop so one beacon on leave saves it."""

    model_config = ConfigDict(extra="forbid")

    position_s: float = Field(ge=0)
    played_s: float = Field(ge=0)


def _scanned_library_ids(conn: sqlite3.Connection) -> list[str]:
    libs = get_setting(conn, "plex_libraries", default=[])
    return [str(v) for v in libs] if isinstance(libs, list) else []


def playable_here(conn: sqlite3.Connection, item: PlexItem) -> bool:
    """Whether *item* is a movie or episode of the scanned libraries, which alone play."""
    return item.type in ("movie", "episode") and is_in_libraries(item, _scanned_library_ids(conn))


def refuse_another_title(
    conn: sqlite3.Connection, rating_key: str, item: PlexItem, node: Element
) -> None:
    """Raise ``OfAnotherTitle`` where *node*'s file is one mediaman fetched for another title."""
    part = node.find("Media/Part")
    path = part.get("file") if part is not None else None
    if path:
        # Imported where used: an app that starts with downloads off loads no engine code.
        from mediaman.domain.engine.library import plex_match

        if plex_match.plays_another_title(conn, item.parent_rating_key or rating_key, path):
            raise OfAnotherTitle("Plex has the file under another title")


def stream_gone() -> Response:
    return respond_err("gone", status=410)


def _gone_answer(exc: StreamGone) -> Response:
    if isinstance(exc, StreamStopped):
        # Told from one mediaman lost as it restarted, which a TV goes on from by itself.
        return respond_err("gone", status=410, reason="stopped")
    if not isinstance(exc, StreamReplaced):
        return stream_gone()
    # The page's own name for itself, no secret: a player told of its own start goes on.
    return respond_err("replaced", status=410, **({"by": exc.by} if exc.by else {}))


class OfAnotherTitle(PlexError):
    """Plex takes the file for one title, and mediaman fetched it for another."""


def plex_failure(exc: PlexError) -> Response:
    if isinstance(exc, PlexItemNotFound):
        return respond_err("not_found", status=404)
    if isinstance(exc, PlexNotConfigured):
        return respond_err("not_set_up", status=503)
    if isinstance(exc, OfAnotherTitle):
        return respond_err("another_title", status=422)
    if isinstance(exc, FileUnplayable):
        logger.info("watch.stream: Plex cannot play the file (%s)", exc.cause or "no known cause")
        code = f"unplayable_{exc.cause}" if exc.cause else "unplayable"
        return respond_err(code, status=422)
    logger.warning("watch.stream: Plex call failed (%s)", type(exc).__name__)
    return respond_err("unreachable", status=502)


def _credits_start(item: PlexItem) -> float | None:
    """Where *item*'s last final credits start, or None where Plex has none to believe."""
    starts = [
        m.start_s
        for m in item.markers
        if m.kind == "credits"
        and m.final
        and _CREDITS_AFTER_FRACTION * item.duration_s < m.start_s < item.duration_s
    ]
    return max(starts, default=None)


def _may_play_original(
    manager: StreamManager, item: PlexItem, username: str, *, level: bool
) -> bool:
    media = item.media
    if media is None or not may_copy(item, level=level):
        return False
    return manager.copies_video(item.rating_key, f"{media.part_id}:{media.part_size}", username)


def original_why_for(
    manager: StreamManager,
    item: PlexItem,
    username: str,
    decodes: Decodes | None,
    *,
    level: bool,
    unburned: bool,
    burned_why: str,
    mp4_first: bool = False,
) -> str:
    """Why *item*'s original does not play for *username*, as a code the player words;
    *unburned* is whether it would, were no subtitle burned in, and *burned_why* why one is.
    *mp4_first* is as ``tv_copy`` takes it."""
    media = item.media
    if media is None or not media.bitrate_kbps:
        return "no_details"
    if manager.failed_original(item.rating_key, username):
        return "start_failed"
    if not may_copy(item) and (
        decodes is None or tv_copy(item, decodes, level=False, mp4_first=mp4_first) is None
    ):
        if media.dovi_profile == 5 and (decodes is None or not decodes.dv5):
            return "dolby_vision"
        return "browser_cannot_play"
    if level and too_big_to_level(item):
        return "too_big_to_level"
    if unburned:
        return burned_why
    if (
        level
        and mp4_first
        and decodes is not None
        and tv_copy(item, decodes, level=False, mp4_first=True) is not None
    ):
        # The browser plays it in MP4 segments alone, whose sound cannot be levelled; a cast
        # or a TV is never told this code.
        return "cannot_level"
    return "plex_converts"


@router.post("/api/watch/stream")
def start_stream(
    request: Request,
    body: _WatchStartRequest,
    username: str = Depends(get_current_user),
    session_token: str = Depends(require_session_token),
) -> Response:
    """Start a stream of a movie or episode from offset 0 for the signed-in person.

    A start the player made by itself is answered 410 ``replaced`` where the person has asked
    another page to play the title since. Asked for ``airplay``, the answer has the same stream's
    address with a ticket in it as well, as ``airplay``: Safari gives an AirPlay TV only an
    address, and the TV reads it without the session. A player that draws ``text_subtitles``
    itself has a text subtitle left out of the picture, and is given its ``subtitle_vtt``.
    """
    session_hash = hash_token(session_token)
    return _guarded_start(
        body,
        username,
        lambda manager, began: _start(request, body, username, session_hash, manager, began),
    )


def stream_lives(ticket: Ticket) -> bool:
    """Whether the stream a ticket reads is still there."""
    try:
        get_stream_manager().peek(ticket.stream_id, ticket.user)
    except StreamGone:
        return False
    return True


def session_lasts(conn: sqlite3.Connection, session_hash: str) -> bool:
    """Whether the session *session_hash* is still there and has not run out."""
    row = conn.execute(
        "SELECT expires_at FROM admin_sessions WHERE token_hash = ?", (session_hash,)
    ).fetchone()
    expires = parse_iso_strict_utc(row["expires_at"]) if row is not None else None
    return (
        expires is not None and expires >= now_utc() and not session_idle_ended(conn, session_hash)
    )


def _guarded_start(
    body: _StartRequest, username: str, go: Callable[[StreamManager, float], Response]
) -> Response:
    """Answer with what *go* starts, within the limits on starts."""
    manager = get_stream_manager()
    began = manager.now()
    if not _START_LIMITER.check(username):
        return respond_err("rate_limited", status=429)
    try:
        with manager.starting(username, body.rating_key, body.page, body.asked_s) as start:
            answer = go(manager, began)
            if answer.status_code != 200:
                # The answer is the one of a start given up, not of what it ran into: the player
                # tries again by itself after a failure of Plex's.
                start.check()
            return answer
    except StreamReplaced as exc:
        return _gone_answer(exc)
    except TooManyStarts:
        refused = respond_err("rate_limited", status=429)
        refused.headers["Retry-After"] = str(_RETRY_AFTER_SECONDS)
        return refused


def _progress_info(item: PlexItem) -> dict[str, Any]:
    """What a stream of *item* keeps so that its progress can be saved."""
    movie = item.type == "movie"
    return {
        "duration_s": item.duration_s,
        "media_item_id": item.rating_key if movie else item.parent_rating_key,
        "show_rating_key": None if movie else item.grandparent_rating_key,
        "credits_s": _credits_start(item),
    }


def previous_of(plex: PlexWatch, item: PlexItem) -> dict[str, Any] | None:
    """The episode before *item*, as a remote names it; None for a film, the first episode, a
    special, or where Plex cannot say: a start never fails for it."""
    if item.type != "episode":
        return None
    try:
        episode = plex.previous_episode(item.rating_key, item)
    except PlexError:
        return None
    if episode is None:
        return None
    return {
        "rating_key": episode.rating_key,
        "season": episode.season_index,
        "episode": episode.index,
        "title": episode.title,
    }


def title_key(item: PlexItem) -> str:
    """The show of an episode, or the movie: what a person's choice of tracks is kept for."""
    return item.grandparent_rating_key or item.rating_key


def pick_tracks(
    conn: sqlite3.Connection,
    username: str,
    item: PlexItem,
    audio: list[Track],
    subtitles: list[Track],
    *,
    audio_id: str | None = None,
    subtitle: str | None = None,
) -> Pick:
    """The tracks of *item* to play for *username*; *audio_id* and *subtitle* as ``resolve``'s."""
    defaults = track_choices.get_defaults(conn, username)
    return resolve(
        audio,
        subtitles,
        item.rating_key,
        audio_lang=defaults.audio_lang,
        subtitle_lang=defaults.subtitle_lang,
        remembered=track_choices.get_choice(conn, username, title_key(item)),
        audio_id=audio_id,
        subtitle=subtitle,
    )


def title_tracks(
    conn: sqlite3.Connection, plex: PlexWatch, rating_key: str
) -> tuple[Element, list[Track], list[Track]]:
    """The item's metadata node, as ``get_item`` read it, with its audio and subtitle tracks,
    whose languages are noted as the library's."""
    node = plex.item_node(rating_key)
    audio, subtitles = tracks_of(node)
    track_choices.note_languages(conn, audio + subtitles)
    return node, audio, subtitles


def selected(tracks: list[Track]) -> str | None:
    return next((t["id"] for t in tracks if t["selected"]), None)


@dataclass(frozen=True)
class StartPlan:
    """What a start of a title plays, found before Plex is asked to start it."""

    item: PlexItem
    audio: list[Track]
    subtitles: list[Track]
    seen: Seen | None
    pick: Pick
    # What the stream keeps on the server; none of it is in an answer.
    info: dict[str, Any]
    # Where each text subtitle a player may draw itself is read, by track id.
    drawable: dict[str, dict[str, object]]
    # A text subtitle the player would draw, but that cannot be read here, is burned in.
    unreadable: bool
    # The person's wish to level loud sound, and whether this server can.
    level: bool
    levels: bool


def plan_start(
    conn: sqlite3.Connection,
    plex: PlexWatch,
    manager: StreamManager,
    username: str,
    rating_key: str,
    *,
    reads_text: bool,
    draws_text: bool,
    audio_id: str | None = None,
    subtitle: str | None = None,
    found: Callable[[PlexItem], object] | None = None,
) -> StartPlan | None:
    """Plan a start of *rating_key* for *username*; None where it is not a movie or episode of
    the scanned libraries.

    *reads_text* keeps where the title's text subtitles are read, for a player that may draw them;
    *draws_text* is whether the player draws them. *audio_id* and *subtitle* (``"off"`` for none)
    are the tracks asked for, as ``pick_tracks`` takes them; TrackUnavailable is raised where the
    title has no such track, and OfAnotherTitle where its file is another title's. *found* is given
    the title once it is known to be a movie or episode there, before its tracks are read.
    """
    mark = manager.selection_mark()
    item = plex.get_item(rating_key, marks=True)
    if not playable_here(conn, item):
        return None
    if found is not None:
        found(item)
    node, audio, subtitles = title_tracks(conn, plex, rating_key)
    refuse_another_title(conn, rating_key, item, node)
    if (audio_id is not None and audio_id not in {t["id"] for t in audio}) or (
        subtitle not in (None, "off") and subtitle not in {t["id"] for t in subtitles}
    ):
        raise TrackUnavailable("the title has no such track")
    seen = seen_in(node, mark)
    pick = pick_tracks(conn, username, item, audio, subtitles, audio_id=audio_id, subtitle=subtitle)
    level = track_choices.reduces_loud(conn, username)
    info = _progress_info(item)
    drawable = subtitle_files.sources(node, subtitles) if reads_text else {}
    info["text_subtitles"] = drawable
    if pick.subtitle in drawable:
        pick = replace(pick, drawn=True)
    chosen = next((t for t in subtitles if t["id"] == pick.subtitle), None)
    return StartPlan(
        item=item,
        audio=audio,
        subtitles=subtitles,
        seen=seen,
        pick=pick,
        info=info,
        drawable=drawable,
        unreadable=draws_text and chosen is not None and is_text(chosen) and not pick.drawn,
        level=level,
        # Where this server cannot level, nothing is levelled, so the wish keeps nothing from the
        # original.
        levels=level and loud_available(),
    )


def _start(
    request: Request,
    body: _WatchStartRequest,
    username: str,
    session_hash: str,
    manager: StreamManager,
    began: float,
) -> Response:
    conn = get_db()
    try:
        plan = plan_start(
            conn,
            open_plex(request, conn, timeout=ITEM_TIMEOUT),
            manager,
            username,
            body.rating_key,
            reads_text=body.text_subtitles,
            draws_text=body.text_subtitles,
            subtitle=body.subtitle,
        )
        if plan is None:
            return respond_err("not_found", status=404)
        item, pick = plan.item, plan.pick
        if item.media is not None and item.preview_count:
            # Kept on the server for the preview route; none of it is in the answer.
            plan.info["preview"] = {
                "part_id": item.media.part_id,
                "part_size": item.media.part_size,
                "count": item.preview_count,
            }
        # Of more than plain H.264, what the browser says it decodes goes to it as it is.
        decodes = body.decodes.decodes() if body.decodes is not None else None
        # What the video could go as, were no subtitle burned in.
        could = _may_play_original(manager, item, username, level=plan.levels)
        # The browser takes HEVC in MP4 where it can, which an AirPlay TV plays it in alone.
        could_copy = (
            tv_copy(item, decodes, level=plan.levels, mp4_first=True)
            if decodes is not None
            else None
        )
        # A sort this browser kept as one it could not play stays offered, not played: picked,
        # the player forgets it and asks again.
        could_fail = (
            tv_copy(item, replace(decodes, failed=frozenset()), level=plan.levels, mp4_first=True)
            if decodes is not None and could_copy is None
            else None
        )
        # A burned subtitle is drawn into a new picture, so the video is never copied.
        original = could and not pick.burn
        copy = could_copy if not pick.burn and not original else None
        failed = could_fail if not pick.burn and not original and copy is None else None
        rows = quality_rows(item)
        playable = rows if original or copy is not None else without_original(rows)
        # Said so that the person knows how to have it; a sort the browser kept as failing is
        # also said by ``original_failed``, and was learned from a picture it could not play.
        burned_why = "subtitle_unreadable" if plan.unreadable else "image_subtitles"
        original_why = (
            None
            if original or copy is not None
            else "browser_cannot_play"
            if failed is not None
            else original_why_for(
                manager,
                item,
                username,
                decodes,
                level=plan.levels,
                unburned=could or could_copy is not None or could_fail is not None,
                burned_why=burned_why,
                mp4_first=True,
            )
        )
        # Whether the burned subtitle alone keeps the original from playing.
        burn_withholds = original_why == burned_why
        quality = resolve_quality(playable, body.quality)

        def start(chosen: Pick) -> str:
            return manager.start(
                username,
                body.rating_key,
                quality,
                chosen.burn,
                plan.info,
                fallback=resolve_quality(without_original(rows), ORIGINAL),
                page=body.page,
                # Plex was asked about the title first, and that may have taken long.
                asked_ago=body.asked_s + manager.now() - began,
                deadline=began + ASK_DEADLINE_SECONDS,
                tracks=Tracks(
                    chosen.audio,
                    chosen.subtitle if chosen.burn else None,
                    plan.seen,
                    container=copy.container if copy else None,
                    surround=body.decodes.surround(copy.container)
                    if copy and body.decodes is not None
                    else (),
                ),
                level=plan.level,
            )

        try:
            stream_id = start(pick)
        except TrackUnavailable:
            # Plex would not select the tracks, or not play them: what it selects plays rather
            # than nothing, and the answer says so.
            logger.warning("watch.stream: Plex would not play the tracks picked")
            pick = Pick(selected(plan.audio), None)
            stream_id = start(Pick(None, None))
            # Nothing is burned in now: that no longer keeps the original from playing.
            if burn_withholds:
                original_why = None
    except TooManyStreams:
        return respond_err("too_many_streams", status=429)
    except StreamReplaced as exc:
        return _gone_answer(exc)
    except PlexError as exc:
        return plex_failure(exc)
    # Plex may take long to start, and the person may sign out meanwhile.
    if not session_lasts(conn, session_hash):
        with contextlib.suppress(StreamGone):
            manager.end(stream_id, username)
        return respond_err("not_authenticated", status=401)
    loud = "off"
    with contextlib.suppress(StreamGone):
        playing = manager.peek(stream_id, username)
        loud = playing.loud
        if playing.quality != quality:
            quality = playing.quality
            original_why = "start_failed"
    # Of an original sent as the browser said it decodes: what sort of video it is.
    copied = copy.kind if copy is not None and quality == ORIGINAL else None
    original_failed = failed.kind if failed is not None else None
    airplay = None
    if body.airplay:
        # Bound to this one stream and this session: it ends with either, as a Cast's does. The
        # stream is the player's, so the ticket's running out leaves it. Kept as a Cast is, so that
        # a restart starts the TV's stream again, converted for a TV and its subtitle burned in.
        recipe = Recipe(
            body.rating_key, "best" if quality == ORIGINAL else quality, pick.audio, pick.subtitle
        )
        store = get_ticket_store()
        try:
            token = store.issue(
                stream_id,
                username,
                session_hash,
                live=stream_lives,
                holds_stream=False,
                recipe=recipe,
            )
        except sqlite3.Error:
            logger.warning("watch: an AirPlay address could not be kept past a restart")
            token = store.issue(
                stream_id, username, session_hash, live=stream_lives, holds_stream=False
            )
        airplay = f"/api/cast/{token}/index.m3u8"
    return respond_ok(
        {
            "stream_id": stream_id,
            "playlist": f"/api/watch/stream/{stream_id}/index.m3u8",
            "airplay": airplay,
            "quality": quality,
            "qualities": rows,
            "original_why": original_why,
            "copied": copied,
            # The sort of video the browser said it could not play, which it offers again.
            "original_failed": original_failed,
            "audio": pick.audio,
            "subtitle": pick.subtitle,
            "subtitle_burned": pick.burn,
            # The subtitle the player draws over the picture itself.
            "subtitle_vtt": f"/api/watch/stream/{stream_id}/subtitles/{pick.subtitle}.vtt"
            if pick.drawn and pick.subtitle is not None
            else None,
            # Those of the title's subtitles that a player can draw, which leave the picture be.
            "text_subtitles": list(plan.drawable),
            "subtitle_window_s": _window_of(plan.drawable.get(pick.subtitle or ""))
            if pick.drawn
            else None,
            "subtitle_why": "subtitle_unreadable" if plan.unreadable else None,
            "audio_tracks": plan.audio,
            "subtitle_tracks": plan.subtitles,
            "loud": loud,
            "markers": [asdict(m) for m in item.markers],
            "chapters": [asdict(c) for c in item.chapters],
            "previews": {"interval_s": PREVIEW_INTERVAL_S, "count": item.preview_count}
            if item.preview_count
            else None,
        }
    )


def _window_of(source: dict[str, Any] | None) -> int | None:
    """The seconds each answer of a subtitle's route holds, or None where one holds it whole."""
    return None if source is None or "external" in source else subtitle_files.WINDOW_S


def stream_subtitle(
    stream_id: str,
    track_id: str,
    username: str = Depends(get_current_user),
    from_s: Annotated[int, Query(alias="from", ge=0, le=1_000_000)] = 0,
) -> Response:
    """One of the text subtitles of the title the person's stream plays, as WebVTT: the cues
    that start in the window from *from_s*, or the whole of one beside the video."""
    manager = get_stream_manager()
    try:
        stream = manager.peek(stream_id, username)
    except StreamGone as exc:
        return _gone_answer(exc)
    source = stream.info.get("text_subtitles", {}).get(track_id)
    if source is None:
        return respond_err("not_found", status=404)
    if not _SUBTITLE_LIMITER.check(username):
        return respond_err("rate_limited", status=429)
    try:
        if "external" in source:
            text = to_webvtt(manager.subtitle_file(track_id, source["external"]))
        else:
            text = subtitle_files.window(source["file"], source["index"], from_s)
    except PlexError as exc:
        return plex_failure(exc)
    except subtitle_files.Unreadable:
        return respond_err("subtitle_unreadable", status=422)
    except subtitle_files.Busy:
        busy = respond_err("busy", status=503)
        busy.headers["Retry-After"] = str(_RETRY_AFTER_SECONDS)
        return busy
    return Response(
        text,
        media_type="text/vtt",
        # Its stream's alone, whose id a new start changes.
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


# Not a stream route: a subtitle may be kept by the browser.
router.add_api_route(
    "/api/watch/stream/{stream_id}/subtitles/{track_id}.vtt",
    stream_subtitle,
    methods=["GET"],
    route_class_override=APIRoute,
)


@router.get("/api/watch/stream/{stream_id}/index.m3u8")
def stream_playlist(
    request: Request, stream_id: str, username: str = Depends(get_current_user)
) -> Response:
    try:
        text = get_stream_manager().playlist(stream_id, username)
    except StreamGone as exc:
        return _gone_answer(exc)
    except PlexError as exc:
        return plex_failure(exc)
    return playlist_answer(request, text)


def playlist_answer(request: Request, text: str) -> Response:
    """*text* as a playlist, gzipped only where the client's Accept-Encoding takes gzip: a long
    title's runs to hundreds of kilobytes."""
    body = text.encode()
    headers = {"Vary": "Accept-Encoding"}
    if takes_gzip(request.headers.get("accept-encoding", "")):
        body = gzip.compress(body, compresslevel=6, mtime=0)
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type=_PLAYLIST_TYPE, headers=headers)


async def _cancel_on_disconnect(request: Request, read: SegmentRead) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass
    read.cancel()


async def _claim_read(manager: StreamManager, read: SegmentRead) -> None:
    """Take a slot for *read*, waiting a little for one to come free.

    Waits on the event loop, so a request that waits holds none of the threads the pages use.
    """
    stream_id = read.stream_id
    try:
        return manager.claim_read(read)
    except TooManyReads:
        if _waiting[stream_id] >= _MAX_WAITING_PER_STREAM:
            raise
    _waiting[stream_id] += 1
    try:
        end = asyncio.get_running_loop().time() + _SLOT_WAIT_SECONDS
        while True:
            await asyncio.sleep(_SLOT_POLL_SECONDS)
            try:
                return manager.claim_read(read)
            except TooManyReads:
                if read.unwanted or asyncio.get_running_loop().time() >= end:
                    raise
    finally:
        _waiting[stream_id] -= 1
        if not _waiting[stream_id]:
            del _waiting[stream_id]


async def _read_segment(
    request: Request, stream_id: str, user: str, name: str, *, by_tv: bool = False
) -> Response:
    """Read a segment for as long as the client waits for it; its stream's end raises.

    *by_tv* is a read by a TV with a ticket, as ``StreamManager.playlist``'s.
    """
    manager = get_stream_manager()
    read = SegmentRead(stream_id, user, by_tv=by_tv)
    watch = asyncio.create_task(_cancel_on_disconnect(request, read))
    try:
        await _claim_read(manager, read)
        segment: Segment | None = None
        try:
            segment = await run_in_threadpool(manager.segment, read, name)
            # Its first bytes, or its failure, come before the answer's status is sent.
            first = await run_in_threadpool(next, segment.chunks, b"")
        except BaseException:
            read.cancel()
            if segment is not None:
                segment.close()
            manager.release_read(read)
            raise
    except TooManyReads:
        refused = respond_err("rate_limited", status=429)
        refused.headers["Retry-After"] = str(_RETRY_AFTER_SECONDS)
        return refused
    except PlexError as exc:
        return plex_failure(exc)
    finally:
        # The answer itself ends on a disconnect from here on.
        watch.cancel()

    def done() -> None:
        # Hangs up on Plex where the body was not read to its end.
        read.cancel()
        segment.close()
        manager.release_read(read)

    return _SegmentResponse(_rest_of(first, segment.chunks), segment, done)


class _SegmentResponse(StreamingResponse):
    """A segment's answer, which gives back what its read holds once it has been sent, the
    client has gone or the read has run out of time, whichever comes first."""

    def __init__(
        self, content: AsyncIterator[bytes], segment: Segment, done: Callable[[], None]
    ) -> None:
        length = {"Content-Length": str(segment.length)} if segment.length is not None else None
        super().__init__(content, media_type=segment.content_type, headers=length)
        self._give_back: Callable[[], None] | None = done
        self._drop = segment.drop

    def _done(self) -> None:
        # The timer and the answer's end both run on the event loop: one of them gives it back.
        give_back, self._give_back = self._give_back, None
        if give_back is not None:
            give_back()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # A client that stops reading would hold its slot, and a Plex socket, for ever.
        timer = asyncio.get_running_loop().call_later(SEGMENT_DEADLINE_SECONDS, self._done)
        try:
            await super().__call__(scope, receive, send)
        finally:
            timer.cancel()
            self._done()
            # Not in _done: the timer runs that while a slow client is still being sent the body.
            self._drop()


async def _rest_of(first: bytes, chunks: Iterator[bytes]) -> AsyncIterator[bytes]:
    """A segment's body from its first bytes on."""
    try:
        if first:
            yield first
        async for chunk in iterate_in_threadpool(chunks):
            yield chunk
    except (PlexError, StreamGone) as exc:
        # Its status is sent: the answer is broken off, so that the player never takes what
        # came of it for the whole segment, and asks for it again.
        logger.info("watch.stream: a segment ended part way (%s)", type(exc).__name__)
        raise SegmentBrokenOff from None


class SegmentBrokenOff(Exception):
    """Breaks off a segment's answer part way; said already, so the server says no more."""

    said = True


@router.get("/api/watch/stream/{stream_id}/seg/{name}")
async def stream_segment(
    request: Request, stream_id: str, name: str, username: str = Depends(get_current_user)
) -> Response:
    try:
        return await _read_segment(request, stream_id, username, name)
    except ValueError:
        return respond_err("not_found", status=404)
    except StreamGone as exc:
        return _gone_answer(exc)


async def _stop_body(request: Request) -> _StopRequest | None:
    """The optional final position; a missing or malformed body is ignored."""
    raw = await request.body()
    if not raw:
        return None
    try:
        return _StopRequest.model_validate_json(raw)
    except ValidationError:
        return None


@router.post("/api/watch/stream/{stream_id}/stop", status_code=204)
def stop_stream(
    stream_id: str,
    username: Annotated[str, Depends(get_current_user)],
    final: Annotated[_StopRequest | None, Depends(_stop_body)],
) -> Response:
    """Stop the stream; one that is already gone is not an error.

    A body with the final position and played time is saved first, as progress would be,
    even when the reaper has just stopped the stream. A missing or malformed body never keeps
    the stream from stopping.
    """
    manager = get_stream_manager()
    # A Cast started again after a restart plays as a stream the page never knew.
    revived = get_ticket_store().drop_stream(stream_id, username)
    if final is not None:
        for known in (stream_id, *revived):
            try:
                stream = _stopped_stream(manager, known, username)
            except StreamGone:
                continue
            try:
                _save(stream, username, final.position_s, final.played_s)
            except sqlite3.Error:
                # The stream ends all the same: a stop must never leave it running.
                logger.warning("watch: the place a stream stopped at could not be saved")
            break
    for known in (stream_id, *revived):
        with contextlib.suppress(StreamGone):
            manager.stop(known, username)
    return Response(status_code=204)


def _stopped_stream(manager: StreamManager, stream_id: str, username: str) -> StreamInfo:
    """The stream, or what the reaper left of it; raises ``StreamGone``."""
    try:
        return manager.get(stream_id, username)
    except StreamGone:
        return manager.reaped(stream_id, username)


def _save(stream: StreamInfo, username: str, position_s: float, played_s: float) -> bool:
    info = stream.info
    conn = get_db()
    row = get_progress(conn, username, [stream.rating_key]).get(stream.rating_key)
    if row is not None and played_s <= stream.saved_played_s:
        # What this viewing saved where it has: a mark may have moved the row's own place.
        place = stream.saved_position_s
        if place is None:
            place = row.position_s
        if abs(position_s - place) < _SAME_PLACE_SECONDS:
            # A paused player left open: saving again would bring a dismissed title back, or
            # undo a mark made meanwhile.
            return row.watched
    watched = save_progress(
        conn,
        username=username,
        rating_key=stream.rating_key,
        media_item_id=info.get("media_item_id"),
        show_rating_key=info.get("show_rating_key"),
        position_s=position_s,
        duration_s=info.get("duration_s") or 0,
        # played_s is the client's own count, so it cannot exceed the time the viewing has run.
        played_s=min(played_s, stream.elapsed_s + _PLAYED_SLACK_SECONDS),
        now=now_utc(),
        credits_s=info.get("credits_s"),
    )
    get_stream_manager().note_saved(username, stream, position_s, played_s)
    return watched


def save_for_other(
    stream: StreamInfo,
    username: str,
    position_s: float,
    played_s: float,
    *,
    joining: bool = False,
) -> None:
    """Save where *stream*, another person's, is as *username*'s place too: they watch it together.

    *stream* is as it was before its own person's place was saved. *joining*: they watch it from
    now, so where it is becomes their place though nothing has played since. Their own stream of
    the title, should they have one, is left as it is.

    What they have finished stays finished: another person's play may mark it watched or move
    their place, but never takes a watch of theirs back.
    """
    info = stream.info
    conn = get_db()
    # A mark made between the read and the save would otherwise be taken back by it.
    with write_transaction(conn):
        row = get_progress(conn, username, [stream.rating_key]).get(stream.rating_key)
        if row is not None:
            # As for the stream's own person: nothing played since, and a mark, a mark taken back or
            # a dismissal stands.
            last = stream.saved_position_s
            still = (
                not joining
                and played_s <= stream.saved_played_s
                and last is not None
                and abs(position_s - last) < _SAME_PLACE_SECONDS
            )
            if still or abs(position_s - row.position_s) < _SAME_PLACE_SECONDS:
                return
            if row.watched and not is_watched(
                position_s, info.get("duration_s") or 0, info.get("credits_s")
            ):
                return
        save_progress(
            conn,
            username=username,
            rating_key=stream.rating_key,
            media_item_id=info.get("media_item_id"),
            show_rating_key=info.get("show_rating_key"),
            position_s=position_s,
            duration_s=info.get("duration_s") or 0,
            played_s=min(played_s, stream.elapsed_s + _PLAYED_SLACK_SECONDS),
            now=now_utc(),
            credits_s=info.get("credits_s"),
        )


def save_tv_place(
    username: str, stream: StreamInfo, position_s: float, played_s: float, finished: bool
) -> None:
    """Save where a TV read to; short of the title's last segment, that guess neither marks
    it watched nor counts as a play.

    With no save of the viewing in this process, the guess only moves the stored place on, to
    no further than the place plus the time since the viewing began, and never unwatches it."""
    duration = stream.info.get("duration_s") or 0.0
    mark = WATCHED_FRACTION * duration
    credits_s = stream.info.get("credits_s")
    if credits_s is not None:
        mark = min(mark, credits_s)
    floor = stream.saved_position_s
    if floor is None:
        try:
            row = get_progress(get_db(), username, [stream.rating_key]).get(stream.rating_key)
        except sqlite3.Error:
            logger.warning("watch: the place a TV read to could not be saved")
            return
        floor = row.position_s if row else 0.0
        if floor + stream.elapsed_s < position_s:
            position_s = floor + stream.elapsed_s
            # The time a restart took is not counted, so a cap that reaches the mark is trusted.
            finished = finished and duration > 0 and position_s >= mark
        position_s = max(position_s, floor)
        if row is not None and row.watched and (not finished or duration <= 0 or position_s < mark):
            return
    if not finished:
        if duration > 0:
            position_s = min(position_s, max(mark - _SHORT_OF_MARK_SECONDS, floor))
        credit = (
            min(CREDIT_SECONDS, WATCHED_FRACTION * duration) if duration > 0 else CREDIT_SECONDS
        )
        played_s = min(played_s, credit - _SHORT_OF_MARK_SECONDS)
    try:
        _save(stream, username, position_s, played_s)
    except sqlite3.Error:
        logger.warning("watch: the place a TV read to could not be saved")


async def _progress_body(request: Request) -> _ProgressRequest:
    """Parse the body as JSON whatever its content type, since a beacon may arrive as text."""
    try:
        return _ProgressRequest.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(status_code=422, detail="Invalid progress body") from None


@router.post("/api/watch/progress")
def save_watch_progress(
    username: Annotated[str, Depends(get_current_user)],
    body: Annotated[_ProgressRequest, Depends(_progress_body)],
) -> Response:
    """Save the person's position; the item and its duration come from their stream.

    A save for a stream the reaper stopped lately is kept, and still answered 410 so the
    player starts a new stream.
    """
    try:
        stream = get_stream_manager().get(body.stream_id, username)
    except StreamGone as exc:
        with contextlib.suppress(StreamGone):
            stream = get_stream_manager().reaped(body.stream_id, username)
            _save(stream, username, body.position_s, body.played_s)
        return _gone_answer(exc)
    watched = _save(stream, username, body.position_s, body.played_s)
    return respond_ok({"watched": watched, "loud": stream.loud})
