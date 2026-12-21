"""Streams for a TV: started by a signed-in person, read by the TV with a ticket and no session.

A ticket reads its own stream's playlist, segments and poster and nothing else. Whatever a ticket is
refused for, the answer is the same 404 (429 once an address fails too often), so that a stranger
learns nothing from it. Only a good ticket whose stream is being started again after a restart is
answered 503 meanwhile. Any origin may read the ticket routes, since a TV's player runs on its
maker's; none may send credentials.
"""

from __future__ import annotations

import contextlib
import logging
import math
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, replace
from functools import partial
from itertools import chain, count
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.routing import APIRoute
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.session_store import session_idle_ended
from mediaman.domain.library.metadata import subtitle_files
from mediaman.domain.library.metadata.plex_quality import (
    ORIGINAL,
    QUALITY_PRESETS,
    TV_LADDER,
    Decodes,
    TvQuality,
    bitrate_kbps,
    tv_copy,
)
from mediaman.domain.library.metadata.plex_stream import (
    ASK_DEADLINE_SECONDS,
    HevcNotTranscoded,
    NoPicture,
    StreamGone,
    StreamInfo,
    StreamManager,
    StreamReplaced,
    TooManyStreams,
    TrackUnavailable,
    TvTracks,
    get_stream_manager,
    segment_type,
)
from mediaman.domain.library.metadata.plex_watch import (
    PlexError,
    PlexItem,
    PlexItemNotFound,
    is_in_libraries,
)
from mediaman.domain.tv.cast.tickets import TICKET_SECONDS, Recipe, Ticket, get_ticket_store
from mediaman.domain.tv.cast.tracks import Pick, Track
from mediaman.domain.tv.players import Choice, get_players
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.time import now_utc, parse_iso_strict_utc
from mediaman.web.cookies import require_session_token
from mediaman.web.repository import track_choices
from mediaman.web.repository.tv import adapt_quality, hevc_allowed, is_paired, mark_hevc_off
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.poster import _serve_poster
from mediaman.web.routes.watch.pages import open_plex
from mediaman.web.routes.watch.stream_api import (
    ITEM_TIMEOUT,
    _gone_answer,
    _guarded_start,
    _progress_info,
    _read_segment,
    _scanned_library_ids,
    _StartRequest,
    _StreamRoute,
    _window_of,
    original_why_for,
    plan_start,
    playlist_answer,
    plex_failure,
    previous_of,
    selected,
    session_lasts,
    stream_lives,
    stream_subtitle,
    title_tracks,
)

logger = logging.getLogger(__name__)

router = APIRouter(route_class=_StreamRoute)

_PLAYLIST_TYPE = "application/vnd.apple.mpegurl"
_TRACK_ID_RE = re.compile(r"[0-9]{1,18}")
_LANGUAGE_RE = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")
_UNQUOTABLE_RE = re.compile(r'["\x00-\x1f\x7f]')

# Keyed by stream, for what is not a segment: a TV that asks again and again for a segment that
# stalled must not use up the budget its playlist is read from, so the segments have their own,
# with room for those asks. Both are reached only with a ticket that is held.
_STREAM_LIMITER = RateLimiter(max_attempts=240, window_seconds=60)
_SEGMENT_LIMITER = RateLimiter(max_attempts=600, window_seconds=60)
# Keyed by address, which the TVs behind a proxy share, so only failures count.
_FAILURE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60)

# A segment's bytes never change under its ticket's address, so the TV may keep it and read it
# again from its own cache: AirPlay TVs read each one twice. No proxy may store it. Short, as a
# kept segment stays readable there after its ticket ends.
_SEGMENT_CACHE = "private, max-age=600, no-transform"

_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Range",
    "Access-Control-Expose-Headers": "Content-Length, Content-Type, Retry-After",
    "Access-Control-Max-Age": "600",
}


class _CastRequest(_StartRequest):
    quality: TvQuality = "auto"
    #: Track ids as an earlier answer gave them; without one, the person's choice for the title,
    #: else their defaults.
    audio: str | None = Field(default=None, pattern=r"^[0-9]{1,18}$")
    subtitle: str | None = Field(default=None, pattern=r"^(off|[0-9]{1,18})$")
    #: The sender gives the TV its text subtitles as tracks of their own, which it reads whole
    #: or, from the stream's master playlist, in windows: each is left out of the picture.
    text_tracks: bool = False


class _SenderRequest(_CastRequest):
    """What a person's device sends: the two in-between steps are for a TV's own app."""

    quality: Literal["original", "auto", "best", "medium", "low"] = "auto"


@router.post("/api/cast/stream")
def start_cast(
    request: Request,
    body: _SenderRequest,
    username: str = Depends(get_current_user),
    session_token: str = Depends(require_session_token),
) -> Response:
    """Start a stream any TV can play and return the address the TV reads it at.

    It replaces the person's own stream of the same title, and counts as one of theirs.
    """
    session_hash = hash_token(session_token)
    return _guarded_start(
        body,
        username,
        lambda manager, began: _start(
            request, body, username, session_hash, manager, began, check=True
        ),
    )


def _start(
    request: Request,
    body: _CastRequest,
    username: str,
    session_hash: str,
    manager: StreamManager,
    began: float,
    *,
    check: bool = False,
    decodes: Decodes | None = None,
    choice: Choice | None = None,
    tv_id: int | None = None,
    agent: str = "",
) -> Response:
    """*check* refuses what the session no longer holds once it has started; a TV's start has
    checks of its own.

    A TV on Automatic or Original (*tv_id*, as *agent* its browser) plays the step its *choice*
    says a restart of its own is on, else the one last remembered for it, and the answer's
    ``adapt`` says what it may move between; a quality picked by hand stays as it is. Video is
    converted to HEVC where the TV decodes it, and to H.264 where Plex will not.

    An original goes to a TV as it is where *decodes*, what the TV says it plays, takes it; else,
    as everything goes to a Cast, converted to what every TV plays. A TV that says it draws
    ``text_subtitles`` has a text subtitle left out of the picture, read at ``subtitle_vtt``.
    """
    # Asked for while the stream starts, as the answer waits for both; given up where the
    # start is.
    previous: Future[dict[str, Any] | None] | None = None
    try:
        conn = get_db()
        try:
            plex = open_plex(request, conn, timeout=ITEM_TIMEOUT)
            draws = decodes is not None and decodes.text_subtitles

            def look_up_previous(item: PlexItem) -> None:
                nonlocal previous
                previous = _lookups.submit(previous_of, plex, item)

            plan = plan_start(
                conn,
                plex,
                manager,
                username,
                body.rating_key,
                # Kept on the server for the subtitle route: where each one the TV draws is read.
                reads_text=draws or (decodes is None and body.text_tracks),
                draws_text=draws,
                audio_id=body.audio,
                subtitle=body.subtitle,
                found=look_up_previous,
            )
            if plan is None:
                return respond_err("not_found", status=404)
            item, pick, drawable, levels = plan.item, plan.pick, plan.drawable, plan.levels
            subtitle = None if body.subtitle == "off" else body.subtitle
            plan.info["subtitle_names"] = _subtitle_names(drawable, plan.subtitles)
            # A burned subtitle is drawn into a new picture, so the video is never copied.
            offer = (
                tv_copy(item, decodes, level=levels)
                if decodes is not None and body.quality == ORIGINAL and not pick.burn
                else None
            )
            adapts = decodes is not None and body.quality in ("auto", ORIGINAL)
            remembered = (
                adapt_quality(conn, tv_id)
                if adapts and tv_id is not None and (choice is None or choice.step is None)
                else None
            )
            aim = _aim(body.quality, choice.step if choice is not None else None, remembered)
            # Original is copied only where it is the aim, the TV's memory or its step restart
            # having not put it on a converted step.
            copy = offer if aim == ORIGINAL else None
            quality = (
                ORIGINAL
                if copy
                else aim
                if adapts and aim != ORIGINAL
                else "best"
                if body.quality in ("auto", ORIGINAL)
                else body.quality
            )
            # The sort the TV said it could not play, which picking Original has it try again:
            # known whatever quality plays, as Original may be picked over any.
            failed = (
                tv_copy(item, replace(decodes, failed=frozenset()), level=levels)
                if decodes is not None
                and decodes.failed
                and not pick.burn
                and tv_copy(item, decodes, level=levels) is None
                else None
            )
            plan.info["container"] = copy.container if copy else "mpegts"
            # An original that may fall back to a conversion is never asked for as HEVC.
            hevc = (
                decodes is not None
                and decodes.hevc_mp4
                and tv_id is not None
                and quality != ORIGINAL
                and not plan.level
                and not (choice is not None and choice.h264_only)
                and hevc_allowed(conn, tv_id, agent)
            )

            def start(chosen: Pick) -> str:
                nonlocal hevc

                def begin(as_hevc: bool) -> str:
                    # Read back for what the stream's segments are, which Plex's session decides.
                    plan.info["hevc"] = as_hevc
                    return manager.start(
                        username,
                        body.rating_key,
                        quality,
                        chosen.burn,
                        plan.info,
                        fallback="best",
                        page=body.page,
                        asked_ago=body.asked_s + manager.now() - began,
                        deadline=began + ASK_DEADLINE_SECONDS,
                        tv=TvTracks(
                            audio=chosen.audio,
                            subtitle=chosen.subtitle if chosen.burn else None,
                            seen=plan.seen,
                            container=copy.container if copy else "mpegts",
                            surround=decodes.surround(copy.container) if copy and decodes else (),
                        ),
                        level=plan.level,
                        hevc=as_hevc,
                    )

                if hevc:
                    try:
                        return begin(True)
                    except HevcNotTranscoded:
                        if tv_id is not None:
                            mark_hevc_off(conn, tv_id, agent)
                        logger.info("cast: Plex would not convert to HEVC, using H.264")
                    except PlexError:
                        # Plex being unreachable says nothing of the TV, so it is not marked.
                        logger.warning("cast: the HEVC start failed, using H.264", exc_info=True)
                    hevc = False
                return begin(False)

            started = pick
            try:
                stream_id = start(pick)
            except TrackUnavailable:
                started = Pick(body.audio, subtitle, drawn=subtitle in drawable)
                if started == pick:
                    raise
                # Tracks only the person's defaults or their choice for the title named: what
                # Plex selects plays rather than nothing.
                logger.warning("cast: Plex would not play the tracks picked")
                stream_id = start(started)
                pick = Pick(body.audio or selected(plan.audio), subtitle, drawn=started.drawn)
        except TooManyStreams:
            return respond_err("too_many_streams", status=429)
        except TrackUnavailable:
            return respond_err("track_unavailable", status=409)
        except StreamReplaced as exc:
            return _gone_answer(exc)
        except PlexError as exc:
            return plex_failure(exc)
        store = get_ticket_store()
        # A person's Cast is started again after a restart with the subtitle it burned in, as the
        # TV keeps the ones it was given as tracks; a paired TV starts its own again.
        recipe = (
            Recipe(
                body.rating_key,
                quality,
                started.audio,
                started.subtitle if started.burn else None,
            )
            if check
            else None
        )
        try:
            token = store.issue(stream_id, username, session_hash, live=stream_lives, recipe=recipe)
        except sqlite3.Error:
            logger.warning("cast: a Cast could not be kept", exc_info=True)
            with contextlib.suppress(StreamGone):
                manager.end(stream_id, username)
            return respond_err("unavailable", status=503)
        ticket = store.read(token)
        try:
            if ticket is None:
                raise StreamGone("stream is gone")
            manager.allow(stream_id, username, partial(_holds, token))
            playing = manager.peek(stream_id, username)
            loud = playing.loud
            copied = copy.kind if copy is not None and playing.quality == ORIGINAL else None
            original_why = None
            if (
                decodes is not None
                and body.quality == ORIGINAL
                and aim == ORIGINAL
                and playing.quality != ORIGINAL
            ):
                # Said so that the person knows why it is converted, and how to have it.
                original_why = (
                    "browser_cannot_play"
                    if failed is not None
                    else "start_failed"
                    if copy is not None
                    else original_why_for(
                        manager,
                        item,
                        username,
                        decodes,
                        level=levels,
                        unburned=tv_copy(item, replace(decodes, failed=frozenset()), level=levels)
                        is not None,
                        burned_why="subtitle_unreadable" if plan.unreadable else "image_subtitles",
                    )
                )
            # After `allow`, so that the reaper sees what ends the session from here on. Here the
            # session must not have run out; later, only its being ended before its set end stops the
            # stream.
            if check and not (session_lasts(get_db(), session_hash) and _is_good(ticket)):
                store.drop(token)
                manager.end(stream_id, username)
                return respond_err("not_authenticated", status=401)
        except StreamGone as exc:
            # A later start of the title took its place meanwhile.
            store.drop(token)
            return _gone_answer(exc)
        adapt = None
        if adapts:
            step = playing.quality
            if aim == remembered != ORIGINAL:
                logger.info("tv.start tv=%s stream=%s step=%s", tv_id, stream_id, step)
            adapt = {
                "from": body.quality,
                "step": step,
                "run": (choice.adapt_run if choice is not None else None) or secrets.token_hex(6),
                "ladder": [dict(rung) for rung in TV_LADDER],
                "file_kbps": bitrate_kbps(item),
                # Back to a copy is only for one that was tried and played, or could have been.
                "original_ok": failed is None
                and offer is not None
                and (copy is None or playing.quality == ORIGINAL),
                "hevc": hevc,
            }
        return respond_ok(
            {
                "stream_id": stream_id,
                "url": f"/api/cast/{token}/index.m3u8",
                # The stream with its text subtitles as a group, for a TV that picks its own.
                "master_url": f"/api/cast/{token}/master.m3u8",
                "expires_in_s": int(TICKET_SECONDS),
                "duration_s": item.duration_s,
                # What was asked, which the sender keeps as its choice; what plays is apart.
                "quality": body.quality,
                "played_quality": playing.quality,
                # Also for a quality picked by hand, whose play has no ``adapt`` to say it.
                "hevc": bool(hevc),
                # Kept by the TV's play beside it, which a TV on Automatic or Original steps by.
                "adapt": adapt,
                "audio": pick.audio,
                "subtitle": pick.subtitle,
                "subtitle_burned": pick.burn,
                # The subtitle the TV draws over the picture itself.
                "subtitle_vtt": f"/api/cast/{token}/subtitles/{pick.subtitle}.vtt"
                if pick.drawn and pick.subtitle is not None
                else None,
                # Those of the title's subtitles that the TV can draw, which leave the picture be.
                "text_subtitles": list(drawable),
                # Of those, the ones read in windows, which only the master playlist gives whole.
                "text_subtitles_windowed": [
                    track for track, source in drawable.items() if _window_of(source) is not None
                ],
                "subtitle_window_s": _window_of(drawable.get(pick.subtitle or ""))
                if pick.drawn
                else None,
                "subtitle_why": "subtitle_unreadable" if plan.unreadable else None,
                "audio_tracks": plan.audio,
                "subtitle_tracks": plan.subtitles,
                "loud": loud,
                # Of a TV's original whose video Plex copies: what sort of video it is.
                "copied": copied,
                "original_why": original_why,
                "original_failed": failed.kind if failed is not None else None,
                "markers": [asdict(m) for m in item.markers],
                "chapters": [asdict(c) for c in item.chapters],
                "previous": _previous_within(previous, began + ASK_DEADLINE_SECONDS - manager.now())
                if previous is not None
                else None,
            }
        )
    finally:
        if previous is not None:
            previous.cancel()


def _aim(asked: str, step: str | None, remembered: str | None) -> str:
    """The step a TV asking for *asked* (auto or original) plays: *step* where a restart of its
    own names one, else what is *remembered* for it; Automatic never aims at the original."""
    ladder = {rung["id"] for rung in TV_LADDER}
    kept: str | None
    if step is not None:
        kept = step
    elif asked == "auto":
        kept = remembered
    else:
        kept = remembered or ORIGINAL
    if kept == ORIGINAL and asked == ORIGINAL:
        return ORIGINAL
    return kept if kept in ladder else "best"


def _subtitle_names(
    drawable: dict[str, dict[str, object]], subtitles: list[Track]
) -> dict[str, list[str | None]]:
    """The name and language a master playlist gives each text subtitle left out of the
    picture."""
    return {t["id"]: [t["label"], t["language"]] for t in subtitles if t["id"] in drawable}


# A hanging Plex holds these workers; more asks queue behind them instead of each starting a thread.
_lookups = ThreadPoolExecutor(max_workers=2, thread_name_prefix="previous-episode")


def _previous_within(asked: Future[dict[str, Any] | None], left: float) -> dict[str, Any] | None:
    """The episode *asked* names, if Plex names it within *left* seconds; else None.

    The ask's one deadline is shared with the work before, so a slow Plex must not stretch the
    answer past it: a start plays without the previous episode.
    """
    try:
        return asked.result(timeout=max(0.0, left))
    except Exception:
        asked.cancel()
        return None


def _may_still_watch(conn: sqlite3.Connection, ticket: Ticket) -> bool:
    """Whether the session that started the stream, or the pairing of the TV it was started for,
    and its user are still good.

    Signing out, a new password and removing the user each end the session, as does mediaman
    deleting it for lying idle too long or for a browser that no longer matches it; unpairing, a
    new password and removing the user each end the pairing. A session that reached its set end
    leaves the stream to play on.
    """
    user = conn.execute(
        "SELECT must_change_password FROM admin_users WHERE username = ?", (ticket.user,)
    ).fetchone()
    if user is None or user["must_change_password"]:
        return False
    return _session_holds(conn, ticket) or is_paired(conn, ticket.session_hash, ticket.user)


def _session_holds(conn: sqlite3.Connection, ticket: Ticket) -> bool:
    """Whether the ticket's session is there, or is gone only as it reached its set end: one
    deleted before then, as for lying idle or a browser that does not match, is ended."""
    row = conn.execute(
        "SELECT expires_at FROM admin_sessions WHERE token_hash = ?", (ticket.session_hash,)
    ).fetchone()
    if row is None:
        return ticket.session_ends is not None and now_utc().timestamp() >= ticket.session_ends
    # Idle past its window, it has ended though it is not yet deleted.
    if session_idle_ended(conn, ticket.session_hash):
        return False
    ends = parse_iso_strict_utc(row["expires_at"])
    get_ticket_store().note_session_ends(
        ticket.session_hash, None if ends is None else ends.timestamp()
    )
    return True


def _is_good(ticket: Ticket) -> bool:
    return not get_ticket_store().expired(ticket) and _may_still_watch(get_db(), ticket)


def _holds(token: str) -> bool:
    """Whether the ticket *token* is still good, read again since a sign-in may have moved it.

    One that is not is forgotten, so that a restart does not start its stream again.
    """
    store = get_ticket_store()
    ticket = store.read(token)
    good = ticket is not None and _is_good(ticket)
    if not good:
        store.drop(token)
    return good


# A kept Cast's title, as its user's, while its stream is started again, so that the TV's reads
# that come together after a restart start one stream between them; and, after a start that
# failed, when it may be tried again.
_REVIVING: set[tuple[str, str]] = set()
_RETRY_AT: dict[tuple[str, str], float] = {}
# Titles Plex did not find at the last try, as it may not while it starts itself.
_MISSING: set[tuple[str, str]] = set()
_REVIVING_LOCK = threading.Lock()
_RETRY_SECONDS = 10.0


def _revived(request: Request, token: str) -> Ticket | Response | None:
    """The ticket *token* of a Cast that played as mediaman restarted, its stream started again
    with the same title, quality and tracks; None where there is none to go on with.

    The TV reads its segments by their place in the title, so the new stream goes on from
    wherever the TV is. While the stream starts, or a little after a start that failed, the
    answer is a 503 that says when to ask again, as a 404 may end the TV's play for good.
    """
    store = get_ticket_store()
    kept = store.kept(token)
    if kept is None:
        # Another read may have started it again meanwhile.
        return store.read(token)
    ticket, recipe = kept
    if not _may_still_watch(get_db(), ticket):
        store.drop(token)
        return None
    title = (ticket.user, recipe.rating_key)
    now = get_stream_manager().now()
    with _REVIVING_LOCK:
        wait = _RETRY_AT.get(title, now) - now
        if title in _REVIVING or wait > 0:
            return _busy(wait)
        _RETRY_AT.pop(title, None)
        _REVIVING.add(title)
    try:
        return _revive(request, token, ticket, recipe)
    finally:
        with _REVIVING_LOCK:
            _REVIVING.discard(title)


def _revive(
    request: Request, token: str, ticket: Ticket, recipe: Recipe
) -> Ticket | Response | None:
    store = get_ticket_store()
    manager = get_stream_manager()
    held = store.read(token)
    if held is not None:
        return held
    if manager.plays(ticket.user, recipe.rating_key):
        # The person has played the title anew since, and that stream is the one to keep.
        store.drop(token)
        return None
    title = (ticket.user, recipe.rating_key)
    try:
        stream_id = _start_again(request, ticket.user, recipe)
    except PlexItemNotFound as exc:
        with _REVIVING_LOCK:
            # Plex finds nothing for a little while it starts: only a second miss is for good.
            missed = title in _MISSING
            _MISSING.add(title)
        if not missed:
            return _retry_later(title, exc)
        _forget_missing(title)
        store.drop(token)
        return None
    except (ValueError, StreamReplaced):
        # Kept with what no start takes, or a page asked to play the title meanwhile.
        _forget_missing(title)
        store.drop(token)
        return None
    except (PlexError, TooManyStreams, TrackUnavailable, StreamGone) as exc:
        _forget_missing(title)
        return _retry_later(title, exc)
    _forget_missing(title)
    if stream_id is None:
        store.drop(token)
        return None
    held = replace(ticket, stream_id=stream_id)
    try:
        if not store.restore(token, held):
            # Ended while it started: by a sign-out, or a new password.
            manager.end(stream_id, ticket.user)
            return None
        manager.allow(stream_id, ticket.user, partial(_holds, token))
    except StreamGone:
        # A later start of the title took its place meanwhile.
        store.drop(token)
        return None
    except sqlite3.Error as exc:
        # Not held, so the reaper would never check it: a read a little later starts it again.
        with contextlib.suppress(StreamGone):
            manager.end(stream_id, ticket.user)
        return _retry_later(title, exc)
    logger.info("cast: a Cast goes on after a restart")
    return held


def _forget_missing(title: tuple[str, str]) -> None:
    with _REVIVING_LOCK:
        _MISSING.discard(title)


def _retry_later(title: tuple[str, str], exc: Exception) -> Response:
    """The answer to a start of *title* that failed, which a read a little later tries again."""
    logger.warning("cast: a Cast could not start again after a restart (%s)", type(exc).__name__)
    now = get_stream_manager().now()
    with _REVIVING_LOCK:
        for done, at in list(_RETRY_AT.items()):
            if at <= now:
                del _RETRY_AT[done]
        _RETRY_AT[title] = now + _RETRY_SECONDS
    return _busy(_RETRY_SECONDS)


def _busy(retry_after: float) -> Response:
    response = _for_tv(respond_err("unavailable", status=503))
    response.headers["Retry-After"] = str(max(1, math.ceil(retry_after)))
    return response


def _start_again(request: Request, user: str, recipe: Recipe) -> str | None:
    """Start the stream *recipe* names for a TV, as `_start` did; None where the title may not
    play any more."""
    manager = get_stream_manager()
    # Started by a TV's read, which a proxy in front of mediaman waits on as it does on an ask.
    deadline = manager.now() + ASK_DEADLINE_SECONDS
    conn = get_db()
    plex = open_plex(request, conn, timeout=ITEM_TIMEOUT)
    item = plex.get_item(recipe.rating_key, marks=True)
    if item.type not in ("movie", "episode") or not is_in_libraries(
        item, _scanned_library_ids(conn)
    ):
        return None
    chosen = Pick(recipe.audio, recipe.subtitle)
    level = track_choices.reduces_loud(conn, user)
    info = _progress_info(item)
    # The TV may still ask for a subtitle it was given as a track before the restart.
    node, _, subtitles = title_tracks(conn, plex, recipe.rating_key)
    drawable = subtitle_files.sources(node, subtitles)
    info["text_subtitles"] = drawable
    info["subtitle_names"] = _subtitle_names(drawable, subtitles)
    # Asked for before any page, so that a page that plays the title meanwhile keeps it.
    try:
        return manager.start(
            user,
            recipe.rating_key,
            recipe.quality,
            chosen.burn,
            info,
            tv=TvTracks(audio=chosen.audio, subtitle=chosen.subtitle),
            page="",
            asked_ago=math.inf,
            level=level,
            deadline=deadline,
        )
    except TrackUnavailable:
        # What Plex selects plays rather than nothing.
        logger.warning("cast: Plex would not play the tracks a Cast went on with")
        return manager.start(
            user,
            recipe.rating_key,
            recipe.quality,
            False,
            info,
            tv=TvTracks(),
            page="",
            asked_ago=math.inf,
            level=level,
            deadline=deadline,
        )


def _read_ticket(
    request: Request, token: str, limiter: RateLimiter = _STREAM_LIMITER
) -> Ticket | Response:
    """The one way a ticket is read; the answer to give, where it may not be."""
    try:
        return _checked_ticket(request, token, limiter)
    except sqlite3.Error as exc:
        logger.warning("cast: a TV's ticket could not be checked (%s)", type(exc).__name__)
        return _busy(_RETRY_SECONDS)


def _checked_ticket(request: Request, token: str, limiter: RateLimiter) -> Ticket | Response:
    store = get_ticket_store()
    ticket = store.read(token) or _revived(request, token)
    if isinstance(ticket, Response):
        return ticket
    if ticket is not None and not _is_good(ticket):
        # A player's stream an AirPlay TV reads outlives its ticket: an old address ends nothing.
        if ticket.holds_stream or not store.expired(ticket):
            with contextlib.suppress(StreamGone):
                get_stream_manager().end(ticket.stream_id, ticket.user)
        store.drop(token)
        ticket = None
    if ticket is not None and not stream_lives(ticket):
        store.drop(token)
        ticket = None
    if ticket is None:
        return _refused(request)
    if not limiter.check(ticket.stream_id):
        return _too_many(limiter.retry_after(ticket.stream_id))
    return ticket


def _refused(request: Request) -> Response:
    address = get_client_ip(request)
    if not _FAILURE_LIMITER.check(address):
        return _too_many(_FAILURE_LIMITER.retry_after(address))
    return _for_tv(respond_err("not_found", status=404))


def _too_many(retry_after: int) -> Response:
    response = _for_tv(respond_err("rate_limited", status=429))
    response.headers["Retry-After"] = str(retry_after)
    return response


def _for_tv(response: Response) -> Response:
    response.headers.update(_CORS)
    return response


def _head(content_type: str) -> Response:
    response = Response(media_type=content_type)
    # The length a GET would give is not known without asking Plex for it.
    del response.headers["content-length"]
    return _for_tv(response)


@router.options("/api/cast/{ticket}/index.m3u8")
@router.options("/api/cast/{ticket}/master.m3u8")
@router.options("/api/cast/{ticket}/subtitles/{track_id}.m3u8")
@router.options("/api/cast/{ticket}/seg/{name}")
@router.options("/api/cast/{ticket}/poster")
@router.options("/api/cast/{ticket}/subtitles/{track_id}.vtt")
def cast_preflight() -> Response:
    return _for_tv(Response(status_code=204))


@router.api_route("/api/cast/{ticket}/index.m3u8", methods=["GET", "HEAD"])
def cast_playlist(request: Request, ticket: str) -> Response:
    held = _read_ticket(request, ticket)
    if isinstance(held, Response):
        return held
    if request.method == "HEAD":
        return _head(_PLAYLIST_TYPE)
    try:
        text = get_stream_manager().playlist(held.stream_id, held.user, by_tv=True)
    except StreamGone:
        return _refused(request)
    except PlexError as exc:
        return _for_tv(plex_failure(exc))
    return _for_tv(playlist_answer(request, text))


@router.api_route("/api/cast/{ticket}/master.m3u8", methods=["GET", "HEAD"])
def cast_master(request: Request, ticket: str) -> Response:
    """The ticket's stream as the one variant of a master playlist, with its text subtitles as
    a group: an AirPlay or Cast TV shows them as tracks of its own."""
    held = _read_ticket(request, ticket)
    if isinstance(held, Response):
        return held
    if request.method == "HEAD":
        return _head(_PLAYLIST_TYPE)
    try:
        stream = get_stream_manager().peek(held.stream_id, held.user)
    except StreamGone:
        return _refused(request)
    return _for_tv(playlist_answer(request, _master_playlist(stream)))


@router.api_route("/api/cast/{ticket}/subtitles/{track_id}.m3u8", methods=["GET", "HEAD"])
def cast_subtitle_playlist(request: Request, ticket: str, track_id: str) -> Response:
    """One of the master playlist's text subtitles: its windows, or the whole of one beside
    the video, across the title."""
    held = _read_ticket(request, ticket)
    if isinstance(held, Response):
        return held
    try:
        stream = get_stream_manager().peek(held.stream_id, held.user)
    except StreamGone:
        return _refused(request)
    source = stream.info.get("text_subtitles", {}).get(track_id)
    if source is None or not _TRACK_ID_RE.fullmatch(track_id):
        return _for_tv(respond_err("not_found", status=404))
    if request.method == "HEAD":
        return _head(_PLAYLIST_TYPE)
    duration = max(float(stream.info.get("duration_s") or 0), 1.0)
    window = _window_of(source)
    if window is None:
        segments = [(duration, f"{track_id}.vtt?ts=1")]
    else:
        segments = [
            (min(window, duration - at), f"{track_id}.vtt?from={at}&ts=1")
            for at in range(0, math.ceil(duration), window)
        ]
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{math.ceil(max(length for length, _ in segments))}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
    ]
    for length, uri in segments:
        lines += [f"#EXTINF:{length:.3f},", uri]
    lines.append("#EXT-X-ENDLIST")
    return _for_tv(playlist_answer(request, "\n".join(lines) + "\n"))


_TIMESTAMP_MAP = b"X-TIMESTAMP-MAP=MPEGTS:126000,LOCAL:00:00:00.000\n"
# The file's first line, which the map goes after: a byte order mark may come before it, words
# after it, and it may end as any WebVTT line does.
_VTT_HEADER = re.compile(rb"\A(?:\xef\xbb\xbf)?WEBVTT(?:[ \t][^\r\n]*)?(?:\r\n|\r|\n)")


def _master_playlist(stream: StreamInfo) -> str:
    names = stream.info.get("subtitle_names", {})
    lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
    taken: set[str] = set()
    for track in stream.info.get("text_subtitles", {}):
        if not _TRACK_ID_RE.fullmatch(track):
            continue
        label, language = names.get(track, ["", None])
        # A name is free text from the file, and must be one a group holds once.
        name = _UNQUOTABLE_RE.sub("", label or "").strip() or "Subtitles"
        name = next(n for n in chain([name], (f"{name} ({i})" for i in count(2))) if n not in taken)
        taken.add(name)
        attrs = f'TYPE=SUBTITLES,GROUP-ID="text",NAME="{name}"'
        if isinstance(language, str) and _LANGUAGE_RE.fullmatch(language):
            attrs += f',LANGUAGE="{language}"'
        lines.append(f'#EXT-X-MEDIA:{attrs},DEFAULT=NO,AUTOSELECT=YES,URI="subtitles/{track}.m3u8"')
    # The one variant: its figure only has to be there, as nothing is picked from it.
    kbps = QUALITY_PRESETS[stream.quality][1] if stream.quality in QUALITY_PRESETS else 40_000
    group = ',SUBTITLES="text"' if taken else ""
    lines += [f"#EXT-X-STREAM-INF:BANDWIDTH={kbps * 1000}{group}", "index.m3u8"]
    return "\n".join(lines) + "\n"


@router.get("/api/cast/{ticket}/poster")
def cast_poster(request: Request, ticket: str) -> Response:
    """The poster of the title the ticket's stream plays, of its show for an episode: the TV
    shows it beside the stream, and has no session to ask for it otherwise."""
    held = _read_ticket(request, ticket)
    if isinstance(held, Response):
        return held
    try:
        stream = get_stream_manager().peek(held.stream_id, held.user)
    except StreamGone:
        return _refused(request)
    key = str(stream.info.get("show_rating_key") or stream.rating_key)
    poster = _serve_poster(request.app.state.config, key, "private")
    if poster.status_code != 200:
        return _for_tv(respond_err("not_found", status=404))
    return _for_tv(poster)


def cast_subtitle(
    request: Request,
    ticket: str,
    track_id: str,
    from_s: Annotated[int, Query(alias="from", ge=0, le=1_000_000)] = 0,
    ts: Annotated[int, Query(ge=0, le=1)] = 0,
) -> Response:
    """A text subtitle the TV draws over the ticket's stream, as the player's own route gives it."""
    held = _read_ticket(request, ticket)
    if isinstance(held, Response):
        return held
    answer = stream_subtitle(held.stream_id, track_id, username=held.user, from_s=from_s)
    if answer.status_code == 410:
        return _refused(request)
    # Only the playlist's segments take the line: a side-loaded whole file is read from zero.
    if answer.status_code == 200 and ts:
        _time_cues_as_segments_do(answer, held)
    return _for_tv(answer)


def _time_cues_as_segments_do(answer: Response, held: Ticket) -> None:
    """Tell a player that the cues' zero is 1.4 s into MPEG-TS segments, where Plex's start;
    fragmented MP4 ones need no such line."""
    try:
        stream = get_stream_manager().peek(held.stream_id, held.user)
    except StreamGone:
        return
    # The container is the copy's that was asked for; an original that fell back is converted,
    # into MPEG-TS.
    if stream.quality == ORIGINAL and stream.info.get("container") == "mp4":
        return
    body = bytes(answer.body)
    head = _VTT_HEADER.match(body)
    if head is None:
        return
    body = body[: head.end()] + _TIMESTAMP_MAP + body[head.end() :]
    answer.body = body
    answer.headers["content-length"] = str(len(body))


# Not a stream route: a subtitle may be kept by the TV.
router.add_api_route(
    "/api/cast/{ticket}/subtitles/{track_id}.vtt",
    cast_subtitle,
    methods=["GET"],
    route_class_override=APIRoute,
)


class _SegmentRoute(_StreamRoute):
    """A stream route whose segments, once read, the TV may keep."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def kept(request: Request) -> Response:
            response = await handler(request)
            if request.method == "GET" and response.status_code == 200:
                response.headers["Cache-Control"] = _SEGMENT_CACHE
            return response

        return kept


async def cast_segment(request: Request, ticket: str, name: str) -> Response:
    held = await run_in_threadpool(_read_ticket, request, ticket, _SEGMENT_LIMITER)
    if isinstance(held, Response):
        return held
    try:
        content_type = segment_type(name)
        if request.method == "HEAD":
            # As the GET gives it: an HEVC conversion's fragments are MP4 whatever they are named.
            stream = await run_in_threadpool(get_stream_manager().peek, held.stream_id, held.user)
            if stream.info.get("hevc"):
                content_type = segment_type("init.mp4")
            return _head(content_type)
        return _for_tv(await _read_segment(request, held.stream_id, held.user, name, by_tv=True))
    except NoPicture as exc:
        logger.info("cast: a TV asked for a segment past the end of the picture")
        if exc.last_s is not None and exc.first_s is not None:
            get_players().picture_ends(held.stream_id, exc.last_s, exc.first_s)
        # Not counted as a failure of the address: the TV plays what it holds, then its play ends.
        return _for_tv(respond_err("not_found", status=404))
    except (ValueError, StreamGone):
        return _refused(request)


router.add_api_route(
    "/api/cast/{ticket}/seg/{name}",
    cast_segment,
    methods=["GET", "HEAD"],
    route_class_override=_SegmentRoute,
)
