"""TVs paired with a code, the streams started on them, and the remote.

The TV's own routes are under ``/api/tv/device``. They read no cookie: a token in a header, which
no other site can send, is all that counts, and it opens those routes alone. Whatever a token is
refused for, the answer is the same 404 (429 once an address fails too often), which says why
only of a code that a phone ended. A person's routes
are under ``/api/tvs``; a TV of someone else's is answered as one that never was.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import math
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Coroutine, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import asdict, replace
from functools import partial
from hashlib import sha256
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Path, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, ValidationError
from starlette.responses import Response

from mediaman.domain.ai.call import key_state
from mediaman.domain.auth import tv_viewer
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_admin, get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.session_store import validate_session
from mediaman.domain.auth.tv_viewer import Viewer, device_tv, device_viewer
from mediaman.domain.library.following import NOT_KNOWN, NotKnown, missing_after
from mediaman.domain.library.metadata import plex_stream
from mediaman.domain.library.metadata.plex_quality import ORIGINAL, TV_LADDER, Decodes, TvQuality
from mediaman.domain.library.metadata.plex_stream import (
    StreamGone,
    StreamInfo,
    StreamManager,
    StreamReplaced,
    get_stream_manager,
)
from mediaman.domain.library.metadata.plex_watch import (
    PlexError,
    PlexItem,
    PlexWatch,
    is_in_libraries,
)
from mediaman.domain.mail.tv_paired import mail_tv_paired
from mediaman.domain.tv import control
from mediaman.domain.tv.cast.tickets import TICKET_SECONDS
from mediaman.domain.tv.codes import CODE_SECONDS, Needed, WrongNumber, get_codes
from mediaman.domain.tv.players import (
    Broke,
    Choice,
    Claim,
    Left,
    NotPlaying,
    Pickup,
    Play,
    Players,
    Report,
    Reported,
    Stale,
    TvOff,
    get_players,
)
from mediaman.platform.crypto import generate_tv_resume_ticket, validate_tv_resume_ticket
from mediaman.platform.db import close_db, get_db
from mediaman.platform.idle_pool import IdlePool
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.platform.rate_limit.ip_resolver import seen_address
from mediaman.platform.storage import disk_cache
from mediaman.shared.audit import security_event
from mediaman.shared.time import now_utc
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware.admin_touch import touch_refusal
from mediaman.web.repository import avatars, track_choices
from mediaman.web.repository import tv as repo
from mediaman.web.repository import watch_together as together
from mediaman.web.repository.ratings import find_user_id
from mediaman.web.repository.watch_library import (
    find_show,
    is_poster_key_allowed,
    scanned_library_ids,
)
from mediaman.web.repository.watch_progress import get_progress
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.avatars import photo_answer
from mediaman.web.routes.cast import _CastRequest
from mediaman.web.routes.cast import _start as _start_cast
from mediaman.web.routes.poster import _serve_art
from mediaman.web.routes.poster.fetch import ART_WIDTH, snap_width
from mediaman.web.routes.watch.browse_api import api_watch_thumb
from mediaman.web.routes.watch.chapter_api import chapter_picture
from mediaman.web.routes.watch.image_api import is_tmdb_image, tmdb_image_response
from mediaman.web.routes.watch.pages import episode_away, open_plex, resumable
from mediaman.web.routes.watch.stream_api import (
    ITEM_TIMEOUT,
    DecodesIn,
    _credits_start,
    _gone_answer,
    _guarded_start,
    _save,
    _StreamRoute,
    _window_of,
    plex_failure,
    previous_of,
    save_for_other,
)
from mediaman.web.routes.watch.tracks_api import _Choice as _TrackChoice
from mediaman.web.routes.watch.tracks_api import set_tracks

logger = logging.getLogger(__name__)

router = APIRouter(route_class=_StreamRoute)
# Pictures keep the cache headers they are given.
images = APIRouter()

# The backdrop widths a TV is given: the web page has smaller ones the TV never asks for.
_TV_ART_WIDTHS = (1280, 1920)

_CODE_RE = re.compile(r"[0-9]{6}")
#: A poll that takes mediaman this long finds it held up: a picture that stalls for the next while
#: waited for mediaman, not for a line too slow for its quality.
_SLOW_POLL_S = 2.0
_SLOW_FOR_S = 60.0
_POLL_MS = {
    "pairing": 2000,
    "idle": 3000,
    "playing": 1000,
    "watching": 3000,
    "searching": 1000,
    "phone": 1000,
}
# A play in one of these goes on by itself: what changes it comes from a phone with the remote or
# Play on open, which is near, and the TV then polls each second.
_STEADY = frozenset(("playing", "paused"))

# What follows may take Plex long to say: apart from the server's worker threads, and from a
# start's answer.
_LOOKUPS = IdlePool(4, "tv-next")
_LOOKUP_WAIT_S = 4.0

# How long after it last heard of mediaman a TV may have what it played start again by itself.
_RESUME_SECONDS = 1800
# How far past where it last said it was the TV may ask to go on from: it plays on while it is away.
_RESUME_AHEAD_S = 60.0
# A TV that holds its ticket is sent a new one as where it plays, or the time, moves on by this
# much: well within _RESUME_AHEAD_S, so that a pick-up with it goes on from where the TV got to.
_TICKET_FRESH_S = 30.0
# How long after the TV last told mediaman of it what it played starts again on it, by mediaman's
# own doing, after a restart.
_SERVER_RESUME_SECONDS = 600.0
# How far behind the place saved last a phone may start a title on a TV: one further back was
# heard of the TV before the phone slept, not chosen.
_BEHIND_SAVED_S = 15.0

# A container is killed some seconds after it is told to stop, and more is to be done in them.
_SAVE_BUDGET_S = 2.0

# The TVs of a home share an address.
_CODE_LIMITER = RateLimiter(max_attempts=30, window_seconds=600)
_POLL_LIMITER = RateLimiter(max_attempts=150, window_seconds=60)
_ASK_LIMITER = RateLimiter(max_attempts=30, window_seconds=60)
# A TV's page checks itself once a load: a dozen in an hour is a page that keeps reloading.
_CHECK_LIMITER = RateLimiter(max_attempts=12, window_seconds=3600)
# Twice what a TV asking on each one-second poll asks.
_RESUME_LIMITER = RateLimiter(max_attempts=120, window_seconds=60)
# Only wrong codes count: there are a million, and a hundred may be open.
_WRONG_LIMITER = RateLimiter(max_attempts=10, window_seconds=300, key="actor")
_WRONG_ADDRESS_LIMITER = RateLimiter(max_attempts=30, window_seconds=300)
_ALL_WRONG_LIMITER = RateLimiter(max_attempts=100, window_seconds=300, key="actor")
# One History line for the whole-server limit per trip: a pair attempt that passes it re-arms this.
_ALL_WRONG_NOTED = RateLimiter(max_attempts=1, window_seconds=300, key="actor")
_READ_LIMITER = RateLimiter(max_attempts=240, window_seconds=60, key="actor")
_COMMAND_LIMITER = RateLimiter(max_attempts=240, window_seconds=60, key="actor")
_CHANGE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

_Username = Annotated[str, Depends(get_current_user)]
_Token = Annotated[str, Header(alias="X-TV-Token")]
_TvId = Annotated[int, Path(ge=1, le=2**53)]
_PlayId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
_Seconds = Annotated[float, Field(ge=0, le=1e6, allow_inf_nan=False)]
_Subtitle = Annotated[str, Field(pattern=r"^(off|[0-9]{1,18})$")]


def _try_original_again(key: str) -> None:
    """Picked, the original of what plays is tried again where its sort did not play on the TV
    before; of every sort, where nothing plays."""
    players = get_players()
    try:
        playing: Play | None = players.current(key)
    except NotPlaying:
        playing = None
    kind = playing.tracks.get("original_failed") if playing is not None else None
    if playing is None or isinstance(kind, str):
        players.try_copies_again(key, kind)


def _kept_quality(held: repo.Tv, username: str) -> str:
    """The quality *username* last chose on the TV; the original before they have chosen."""
    return repo.quality(get_db(), held.id, username) or ORIGINAL


def _clean_name(value: str) -> str:
    name = " ".join(value.split())
    if not name or not name.isprintable():
        raise ValueError("not a name")
    return name


_Name = Annotated[str, Field(min_length=1, max_length=40), AfterValidator(_clean_name)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


_MAX_BODY_BYTES = 16 * 1024


class _Polled(BaseModel):
    """Part of a poll: what a newer page adds is let by, so that a page loaded before a rollback
    still polls, and resumes."""

    model_config = ConfigDict(extra="ignore")


class _ReportIn(_Polled):
    play_id: _PlayId
    state: Reported
    position_s: _Seconds = 0
    played_s: _Seconds = 0
    volume: float = Field(default=1, ge=0, le=1)
    muted: bool = False
    can_volume: bool = False
    counted: bool = False
    error: Broke | None = None


class _TvDecodesIn(DecodesIn):
    model_config = ConfigDict(extra="ignore")
    #: The TV draws a text subtitle over the picture itself, from where its play says.
    text_subtitles: bool = False


_Mark = Annotated[str, Field(max_length=32)]


class _Held(_Polled):
    """What the TV holds of the answers to its polls before, by the mark each was sent with: a
    part it holds as it is now is left out of the answer."""

    resume: _Mark = ""
    #: The TV's name, its people, their pictures and who is watching.
    me: _Mark = ""
    #: What of the play stays the same while it plays: everything but _PLAY_LIVE.
    play: _Mark = ""


# What of a play changes as it plays, sent in each answer.
_PLAY_LIVE = frozenset(
    (
        "play_id",
        "state",
        "played_s",
        "paused",
        "paused_by",
        "upnext_in_s",
        "still_in_s",
        "error",
        "unchanged",
        "loud",
    )
)


class _Poll(_Polled):
    ack: int = Field(default=0, ge=0, le=2**53)
    active: bool = False
    report: _ReportIn | None = None
    decodes: _TvDecodesIn | None = None
    #: The TV has forgotten the sorts it was told to forget it kept as failing.
    forgot: bool = False
    #: None from a page that keeps nothing between polls: it is sent every part each time.
    held: _Held | None = None


class _Ask(_Body):
    play_id: _PlayId
    what: Literal["next", "auto", "hold", "again", "cancel", "stop", "resume"]
    #: Of an ``again`` nobody pressed, or a ``resume``, whether the TV is paused.
    paused: bool = False
    #: Of a ``resume``: the ticket the TV was last given, and where the TV got to.
    ticket: str = Field(default="", max_length=2048)
    position_s: _Seconds | None = None
    decodes: _TvDecodesIn | None = None
    #: Of a ``stop``: where the TV stopped, which its last poll may be seconds behind.
    report: _ReportIn | None = None


class _Code(_Body):
    code: str = Field(max_length=20)


class _Pair(_Code):
    confirm: bool = False
    name: _Name | None = None
    #: The number the TV shows, where the pairing needs it.
    match: str | None = Field(default=None, max_length=20)


class _Rename(_Body):
    name: _Name


class _PlayOn(_Body):
    rating_key: str = Field(pattern=r"^[0-9]{1,18}$")
    #: None plays the quality the person last chose on the TV.
    quality: TvQuality | None = None
    subtitle: _Subtitle | None = None
    position_s: _Seconds | None = None
    autoplay: bool = True
    asked_s: _Seconds = 0
    #: Whether to end what someone else plays on the TV.
    confirm: bool = False
    #: The play that must still be on the TV for this to start: an Undo of a step names that step's play.
    over: _PlayId | None = None
    #: The play that must be the last to have ended on the TV, nothing having started since: an
    #: Undo of a Stop names the play stopped.
    after: _PlayId | None = None


class _Command(_Body):
    kind: Literal[
        "play",
        "pause",
        "seek",
        "volume",
        "mute",
        "quality",
        "subtitles",
        "next",
        "again",
        "cancel",
        "stop",
        "loud",
    ]
    play_id: _PlayId | None = None
    position_s: _Seconds | None = None
    level: float | None = Field(default=None, ge=0, le=1)
    muted: bool | None = None
    quality: TvQuality | None = None
    subtitle: _Subtitle | None = None
    #: Of ``subtitles``: the audio to play, which the phone keeps for the title once it plays.
    audio: Annotated[str, Field(pattern=r"^[0-9]{1,18}$")] | None = None
    #: Of ``loud``: Reduce loud sounds for the person whose play ``play_id`` is.
    reduce_loud: StrictBool | None = None


_Ms = Annotated[int, Field(ge=0, le=3_600_000)]
_Px = Annotated[int, Field(ge=0, le=16_384)]


class _Together(_Body):
    play_id: _PlayId
    #: Who is to watch what plays with its person, or no longer: one of the TV's people.
    person: str = Field(min_length=1, max_length=64)
    on: StrictBool


class _Check(_Body):
    """What a TV's page measured of itself as it loaded: its size, and how many milliseconds
    from the start of the load each step took."""

    viewport: tuple[_Px, _Px]
    screen: tuple[_Px, _Px] | None = None
    dpr: float = Field(default=1, gt=0, le=8, allow_inf_nan=False)
    #: The page read, and loaded with all it needs.
    dom_ms: _Ms | None = None
    load_ms: _Ms | None = None
    #: The first poll answered, and Home first drawn.
    poll_ms: _Ms | None = None
    home_ms: _Ms | None = None
    #: What the app's own code threw meanwhile.
    errors: int = Field(default=0, ge=0, le=1000)


def _read[B: _Body](
    model: type[B], most: int = _MAX_BODY_BYTES
) -> Callable[[Request], Coroutine[Any, Any, B]]:
    """A dependency that reads the body, of at most *most* bytes, as *model*.

    FastAPI's own answer to a body it refuses repeats the body, and fails where that holds NaN.
    """

    async def read(request: Request) -> B:
        raw = await request.body()
        try:
            if len(raw) <= most:
                return model.model_validate_json(raw)
        except ValidationError:
            pass
        raise HTTPException(status_code=422, detail="That request couldn’t be read.")

    return read


_PollBody = Annotated[_Poll, Depends(_read(_Poll))]
_AskBody = Annotated[_Ask, Depends(_read(_Ask))]
_PairBody = Annotated[_Pair, Depends(_read(_Pair))]
_CodeBody = Annotated[_Code, Depends(_read(_Code))]
_NameBody = Annotated[_Rename, Depends(_read(_Rename))]
_PlayBody = Annotated[_PlayOn, Depends(_read(_PlayOn))]
_CommandBody = Annotated[_Command, Depends(_read(_Command))]
_CheckBody = Annotated[_Check, Depends(_read(_Check, 4096))]
_TogetherBody = Annotated[_Together, Depends(_read(_Together, 4096))]


def _agent(request: Request) -> str:
    # The requests a phone's start is made on, in control.py, carry no headers.
    return str(getattr(request, "headers", {}).get("user-agent", ""))


def _session(request: Request, username: str) -> str:
    """The hash of the person's session, which may have ended while the body was on its way."""
    token = read_session_token(request) or ""
    still = validate_session(
        get_db(),
        token,
        user_agent=request.headers.get("user-agent") or None,
        client_ip=get_client_ip(request) or None,
        request_supplied=True,
    )
    if still != username:
        raise _not_signed_in()
    return hash_token(token)


def _not_signed_in() -> HTTPException:
    return HTTPException(status_code=401, detail="Not authenticated")


_too_many = tv_viewer.too_many
_refused = tv_viewer.refused
_paired = tv_viewer.paired


def _carry_out(players: Players) -> None:
    """Save the places and end the streams that what plays on the TVs has left."""
    ended = players.drain_ended()
    if ended:
        try:
            repo.end_resume_plays(get_db(), ended)
        except Exception:
            logger.exception("tv: could not forget the plays that ended")
    for left in players.drain():
        manager = get_stream_manager()
        # rationale: whatever goes wrong with one, its stream must not go on running, nor the other
        # people's places be lost.
        try:
            _save_place(manager, left)
        except Exception:
            logger.exception("tv: could not save a place")
        if left.end:
            try:
                manager.end(left.stream_id, left.user)
            except StreamGone:
                pass
            except Exception:
                logger.exception("tv: could not end a stream")


def _save_place(manager: StreamManager, left: Left) -> None:
    if left.position_s is None or find_user_id(get_db(), left.user) != left.user_id:
        return
    with contextlib.suppress(StreamGone):
        try:
            stream = manager.get(left.stream_id, left.user)
        except StreamGone:
            stream = manager.reaped(left.stream_id, left.user)
        _save(stream, left.user, left.position_s, left.played_s)
        _share_place(left, stream, left.position_s)


def _share_place(left: Left, stream: StreamInfo, position_s: float) -> None:
    """Save the place for everyone its person watches the title with, of the TV's people.

    Only where the TV itself has said it is, as for ``_give_place``.
    """
    if not left.reported:
        return
    conn = get_db()
    held = repo.find_by_token(conn, left.tv) if left.tv else None
    if held is None:
        return
    title = str(stream.info.get("show_rating_key") or stream.rating_key)
    for _, name in together.partners_on_tv(conn, held.id, left.user, title):
        # rationale: one person's place that will not save must not lose the others'.
        try:
            save_for_other(stream, name, position_s, left.played_s)
        except sqlite3.Error:
            logger.warning("tv: could not save a place for someone watching too", exc_info=True)


def save_places(budget: float = _SAVE_BUDGET_S) -> None:
    """Save where everything that plays on a TV is, waiting at most *budget* seconds."""
    players = get_players()

    def save() -> None:
        try:
            players.leave_places()
            _carry_out(players)
        finally:
            close_db()

    # A database that is busy, or a Plex that hangs, must not hold up the stop this is for.
    thread = threading.Thread(target=save, name="tv-places", daemon=True)
    thread.start()
    thread.join(budget)


def end_plays_of(username: str, *, by: str | None = None, unpaired: Sequence[repo.Tv] = ()) -> None:
    """End what *username* plays on any TV, as stopped by *by*, or by them.

    *unpaired* are the TVs a change of their password has just unpaired them from, which their
    devices are told of.
    """
    players = get_players()
    ended = players.end_plays_of(username, by=by or username)
    _carry_out(players)
    user_id = find_user_id(get_db(), username) if unpaired else None
    if user_id is None:
        return
    for held in unpaired:
        stopped = ended.get(held.token_hash or "")
        players.mark_gone(user_id, held.id, "account", _removal(None, held, stopped))


def leave_every_tv(request: Request, username: str, *, by: str | None = None) -> None:
    """Unpair every TV from *username*, as they are signed out everywhere, by *by* or by
    themselves: no TV goes on as them."""
    actor = by or username
    for held in repo.owned(get_db(), username):
        if _leave(request, held, username, actor=actor) == "last":
            _unpair(request, held, actor=actor)


def restart_for_loud(request: Request, username: str) -> None:
    """Start again, from where it is, what *username* plays on each of their TVs, so that it
    plays as their Reduce loud sounds now says; someone else's play is left as it is."""
    players = get_players()
    for held in repo.owned(get_db(), username):
        play = players.to_resume(held.token_hash or "")
        if play is None or play.over or play.user != username:
            continue
        done = _change_play(request, held, play.id, lambda was: was.choice, asker=username)
        if isinstance(done, Response):
            logger.info("tv %d: Reduce loud sounds could not restart what plays", held.id)


# Why a person is no longer one of a TV's people: an admin removed them, they left, or their
# password changed.
_REMOVALS = ("removed", "left", "account")


def _removal(by: str | None, held: repo.Tv, stopped: str | None) -> dict[str, Any]:
    return {"by": by, "tv": held.name, "stopped": stopped}


# ── the TV ──


@router.post("/api/tv/device/code")
def device_code(request: Request, x_tv_token: _Token = "") -> Response:
    """Give the TV a code to show and the token it will hold once the code is entered."""
    if not x_tv_token:
        return _refused(request)
    address = get_client_ip(request)
    if not _CODE_LIMITER.check(address):
        return _too_many(_CODE_LIMITER.retry_after(address))
    held = _paired(x_tv_token)
    token = secrets.token_urlsafe(32)
    tv_id = held.id if held is not None else None
    code = get_codes().issue(hash_token(token), tv_id, address, seen_address(request))
    return respond_ok({"code": code, "token": token, "expires_in_s": int(CODE_SECONDS)})


@router.post("/api/tv/device/code/drop")
def device_code_drop(request: Request, x_tv_token: _Token = "") -> Response:
    """End the code the TV no longer shows; only the token given with it ends it."""
    if not x_tv_token:
        return _refused(request)
    key = hash_token(x_tv_token)
    if not _POLL_LIMITER.check(key):
        return _too_many(_POLL_LIMITER.retry_after(key))
    get_codes().drop(key)
    return respond_ok()


async def _came_at() -> float:
    """When the request came. Run on the event loop, so a wait for a thread counts as well."""
    return time.monotonic()


@router.post("/api/tv/device/poll")
def device_poll(
    request: Request,
    body: _PollBody,
    came_at: Annotated[float, Depends(_came_at)],
    x_tv_token: _Token = "",
) -> Response:
    held = _paired(x_tv_token)
    key = hash_token(x_tv_token)
    if held is None:
        left = get_codes().seconds_left(key)
        if left is None and get_codes().was_joined(key):
            # Its code joined someone to it: it goes on under the token it holds.
            return respond_ok({"state": "joined", "poll_ms": _POLL_MS["pairing"]})
        if left is None and (why := get_codes().why_ended(key)) is not None:
            if not _POLL_LIMITER.check(key):
                return _too_many(_POLL_LIMITER.retry_after(key))
            return respond_err("not_found", status=404, why=why)
        if left is None:
            # It may have been paired since the first look.
            held = _paired(x_tv_token)
            if held is None:
                return _refused(request)
    if held is None:
        if not _POLL_LIMITER.check(key):
            return _too_many(_POLL_LIMITER.retry_after(key))
        return respond_ok(
            {
                "state": "pairing",
                "expires_in_s": left,
                "match": get_codes().number_of(key),
                "poll_ms": _POLL_MS["pairing"],
            }
        )
    if not _POLL_LIMITER.check(key):
        return _too_many(_POLL_LIMITER.retry_after(key))
    players = get_players()
    _keep_alive(players, key)
    if players.due_stamp(key):
        repo.mark_seen(get_db(), held.id, now_utc())
    report = Report(**body.report.model_dump()) if body.report is not None else None
    play, commands = players.poll(key, ack=body.ack, active=body.active, report=report)
    if (ending := players.near_end(key)) is not None:
        _look_again(request, key, ending)
    # Once polled, as a TV first met is kept only once it has been seen: a restart's resume
    # just below starts with it.
    rich = repo.hdr_surround(get_db(), held.id)
    if body.decodes is not None:
        players.note_decodes(
            key, _switched(body.decodes.decodes(), rich), settled=body.forgot, agent=_agent(request)
        )
    _carry_out(players)
    told = body.held is not None
    if play is None and report is not None and _server_resume(request, held, report, told):
        play, commands = players.poll(key, ack=body.ack, active=False, report=None)
    _note_resume(players, key)
    if play is not None:
        play["loud"] = _loud_of(players, key, play["play_id"])
        play["loud_available"] = plex_stream.loud_available()
        # Whoever watches it with its person: the TV says whose it is as one.
        play["together"] = _watching_with(held, play["by"], _title_key(play, play["rating_key"]))
        # Asked on its person's remote alone.
        play.pop("asks", None)
    searching, typed = players.search(key)
    waits = "playing" if play is not None else "searching" if searching else "idle"
    if waits in ("idle", "playing") and players.phone_near(key):
        # A phone with the remote or Play on open may send a command at any moment.
        waits = "phone"
    elif waits == "playing" and play is not None and play["state"] in _STEADY and not commands:
        waits = "watching"
    kept = body.held
    answer: dict[str, Any] = {}
    viewer = _viewer_of(held)
    me = {
        "name": held.name,
        "people": repo.people(get_db(), held.id),
        "avatars": _avatars(held, device=True),
        "viewer": viewer,
        "admin": viewer is not None and get_user_role(get_db(), viewer["name"]) == "admin",
        "hdr_surround": rich,
    }
    marks = {
        "resume": _resume_part(request, players, held, answer, kept.resume if kept else None),
        "me": _unless_held(answer, me, kept.me if kept else None),
    }
    shown = play
    if play is not None:
        shown = {name: value for name, value in play.items() if name in _PLAY_LIVE}
        lasting = {name: value for name, value in play.items() if name not in _PLAY_LIVE}
        marks["play"] = _unless_held(shown, lasting, kept.play if kept else None)
    if time.monotonic() - came_at >= _SLOW_POLL_S:
        players.note_slow(key)
    return respond_ok(
        {
            **answer,
            "held": marks,
            "state": "ready",
            "boot": players.boot,
            "v": _page_version(request),
            "id": held.id,
            # A TV page left open from an older mediaman, which cannot load itself anew, names
            # this person as who is starting what plays.
            "owner": play["by"] if play else held.owner,
            "play": shown,
            "commands": commands,
            "poll_ms": _POLL_MS[waits],
            "search_asked": searching,
            "search_text": typed if searching else None,
            "forget_failed": players.forgets_failed(key),
        }
    )


def _note_resume(players: Players, key: str) -> None:
    """Keep where what plays on the TV got to, where it is time to."""
    noted = players.due_note(key)
    # A change still starting keeps, in its record, the tracks that last played.
    if noted is not None and noted.stream_id is not None:
        repo.note_resume(get_db(), key, noted.id, _resume_state(players, noted))


def _switched(decodes: Decodes, rich: bool) -> Decodes:
    """What a TV decodes, less HDR and Dolby sound where its switch for them is off: it is
    sent SDR pictures and stereo sound, whatever it says, as an older page says it all."""
    if rich:
        return decodes
    return replace(decodes, hdr=False, dv5=False, ac3=False, eac3=False, eac3_fmp4=False)


def _loud_of(players: Players, key: str, play_id: str) -> str | None:
    """Reduce loud sounds of the play's stream, as ``StreamInfo.loud``; None while it has none."""
    playing = players.stream(key)
    if playing is None or playing[0] != play_id:
        return None
    try:
        return get_stream_manager().peek(playing[1], playing[2]).loud
    except StreamGone:
        return None


def _viewer_of(held: repo.Tv) -> dict[str, Any] | None:
    chosen = repo.viewer(get_db(), held.id)
    return {"id": chosen[0], "name": chosen[1]} if chosen is not None else None


def _page_version(request: Request) -> str:
    """The version of the TV page's scripts this server has; "" while they carry none.

    A TV's page stays open for days, through every update: it loads itself anew once this changes.
    """
    return str(request.app.state.templates.env.globals.get("static_v", ""))


def _keep_alive(players: Players, key: str) -> None:
    """Count the poll as use of the stream, which a paused TV reads nothing of."""
    playing = players.stream(key)
    if playing is None:
        return
    play_id, stream_id, user = playing
    try:
        get_stream_manager().get(stream_id, user)
    except StreamGone as exc:
        players.stream_gone(key, play_id, moved=isinstance(exc, StreamReplaced))


@router.post("/api/tv/device/ask")
def device_ask(request: Request, body: _AskBody, x_tv_token: _Token = "") -> Response:
    """What the TV's own keys, and its countdown, ask for."""
    held = _paired(x_tv_token)
    if held is None:
        return _refused(request)
    key = hash_token(x_tv_token)
    get_players().heard(key)
    # A pick-up is asked again on every poll until it starts: it has a budget of its own.
    limiter = _RESUME_LIMITER if body.what == "resume" else _ASK_LIMITER
    if not limiter.check(key):
        return _too_many(limiter.retry_after(key))
    if body.decodes is not None:
        # What failed as the TV asks is of now, whatever it was told to forget before.
        decodes = _switched(body.decodes.decodes(), repo.hdr_surround(get_db(), held.id))
        get_players().note_decodes(key, decodes, settled=True, agent=_agent(request))
    if body.what == "stop" and body.report is not None:
        get_players().poll(key, ack=0, active=False, report=Report(**body.report.model_dump()))
    if body.what == "resume":
        done = _resume(request, held, body)
    else:
        done = _carry_on(
            request, held, body.what, body.play_id, pressed=body.what != "again", paused=body.paused
        )
    return done if isinstance(done, Response) else respond_ok()


def _resume_state(players: Players, play: Play) -> dict[str, Any]:
    """What it takes to start *play* again as it was, and where it had got to; a start of a lost
    play also stands for that play, whose ticket its TV may hold yet."""
    lost = {"lost": play.resumed} if play.resumed is not None else {}
    # Until the TV plays the change, it may still report, or hold the ticket of, the play before.
    change = (
        {"change_of": play.change_of}
        if play.change_of is not None and play.state in ("starting", "loading")
        else {}
    )
    return {
        **lost,
        **change,
        "user": play.user,
        "user_id": play.user_id,
        "rating_key": play.rating_key,
        "play_id": play.id,
        "place": play.place_s,
        "quality": play.choice.quality,
        "subtitle": play.choice.subtitle,
        "audio": play.choice.audio,
        "autoplay": play.choice.autoplay,
        "step": play.choice.step,
        "adapt_run": play.choice.adapt_run,
        "h264_only": play.choice.h264_only,
        "via": play.via,
        "paused": play.state == "paused" or (play.paused and play.state in ("starting", "loading")),
        "boot": players.boot,
        "at": now_utc().timestamp(),
    }


def _kept_state(players: Players, play: Play) -> dict[str, Any]:
    """What a restart is to go on with of *play*: itself, or, at its end, the episode after it,
    from that episode's own saved place, and paused where nothing was to start it by itself. At an
    end with an episode missing before what follows, it is itself at its end, its card up again."""
    if play.over and play.missing:
        place = play.about.get("duration_s")
        return {**_resume_state(players, play), "place": place, "gap": play.missing}
    item = play.next_item
    if not play.over or item is None:
        return _resume_state(players, play)
    choice = _next_choice(play.choice)
    return {
        **_resume_state(players, play),
        "rating_key": item["rating_key"],
        "place": None,
        "subtitle": choice.subtitle,
        "audio": choice.audio,
        "step": choice.step,
        "adapt_run": choice.adapt_run,
        "h264_only": choice.h264_only,
        "paused": play.upnext_at is None,
        "next": True,
    }


def _resumed_choice(state: dict[str, Any]) -> Choice:
    """The tracks and quality a play kept for a restart was asked in; a state from before the
    audio was kept plays the person's choice for it. A change that had not started yet goes on
    with what played before it."""
    was = state.get("was")
    asked = was if isinstance(was, dict) else state
    audio, subtitle = asked.get("audio"), asked.get("subtitle")
    step, run = asked.get("step"), asked.get("adapt_run")
    return Choice(
        quality=str(asked.get("quality") or "auto"),
        subtitle=subtitle if isinstance(subtitle, str) else None,
        autoplay=bool(state.get("autoplay", True)),
        audio=audio if isinstance(audio, str) and audio.isdigit() else None,
        step=step if isinstance(step, str) else None,
        adapt_run=run if isinstance(run, str) else None,
        h264_only=asked.get("h264_only") is True,
    )


def _lost_change(state: dict[str, Any]) -> str | None:
    """What of a change still starting a restart goes on without, as the TV is to say."""
    was = state.get("was")
    if not isinstance(was, dict):
        return None
    names = (("subtitle", "subtitles"), ("audio", "audio"), ("quality", "quality"))
    lost = [said for name, said in names if was.get(name) != state.get(name)]
    if not lost:
        return None
    return "subtitles_audio" if lost[:2] == ["subtitles", "audio"] else lost[0]


def _stands_for(state: dict[str, Any] | None, play_id: str | None) -> bool:
    """Whether the TV's resume record is that of *play_id*: the play it names, the one a change
    took the place of, or the lost play it is a start of."""
    if state is None or not isinstance(play_id, str):
        return False
    was = state.get("was")
    return play_id in (state.get("play_id"), state.get("lost"), state.get("change_of")) or (
        isinstance(was, dict) and was.get("play_id") == play_id
    )


def _usual(choice: Choice) -> Choice:
    """*choice* with its person's own tracks for the title."""
    return replace(choice, audio=None, subtitle=None)


def _start_resumed(
    request: Request, held: repo.Tv, lost: str, rating_key: str, choice: Choice, **how: Any
) -> int | Response:
    """Start again what played as *lost*; where Plex refuses its tracks, once more with its
    person's usual ones, so that a restart never leaves the TV on a track it cannot play."""
    usual = _usual(choice)
    done = _start_on(
        request, held, rating_key, choice, resumed=lost, retry_tracks=usual != choice, **how
    )
    if isinstance(done, Response) and usual != choice and _error_of(done) == "track_unavailable":
        logger.info("tv %d: Plex refused the tracks it played in; it goes on in the usual", held.id)
        done = _start_on(request, held, rating_key, usual, resumed=lost, **how)
    return done


# Why a lost play is not started again, as whether it may be says.
_UNFREE: dict[Pickup, str] = {
    "starting": "a pick-up of it is starting already",
    "started": "a pick-up of it has started already",
    "taken": "something else has played since",
}

# Why a lost play is not started again, as the claim on it says.
_UNCLAIMED: dict[Claim, str] = {
    "busy": "it is starting again already",
    "later": "a start that failed is tried again later",
    "spent": "it was tried for too long",
}


def _try_later(wait_s: float) -> Response:
    """The pick-up is asked again once Plex may answer: a TV tries again after any 5xx."""
    answer = respond_err("unreachable", status=503)
    answer.headers["Retry-After"] = str(max(1, math.ceil(wait_s)))
    return answer


def _may_pass(answer: Response | None) -> bool:
    """Whether a start failed for what may pass by itself: Plex, or too many streams."""
    return answer is None or answer.status_code >= 500 or answer.status_code == 429


def _put_back_resume(key: str, play_id: str, before: dict[str, Any] | None) -> None:
    """A start of a lost play not taken: the TV's resume record is again the lost play's."""
    conn = get_db()
    if before is None:
        repo.end_resume_plays(conn, [play_id])
    else:
        repo.put_back_resume_play(conn, key, play_id, str(before["play_id"]), before)


def _resumed_via(state: dict[str, Any]) -> str:
    return "tv" if state.get("via") == "tv" else "phone"


def _resume_part(
    request: Request, players: Players, held: repo.Tv, answer: dict[str, Any], kept: str | None
) -> str:
    """Put in *answer* what the TV is to show to have what plays started again, should it be
    lost, unless the ticket it *kept* still stands for it; return the mark of that ticket, ""
    where there is none.

    Each ticket is signed anew, never the same: its mark is of what it says, its place and its
    time to within _TICKET_FRESH_S."""
    play = players.to_resume(held.token_hash or "")
    state = {"key": held.token_hash, **_kept_state(players, play)} if play is not None else None
    mark = ""
    if state is not None:
        place = state.get("place")
        mark = _mark(
            {k: v for k, v in state.items() if k not in ("at", "place")},
            None if place is None else int(float(place) // _TICKET_FRESH_S),
            int(players.now() // _TICKET_FRESH_S),
        )
    if kept != mark:
        answer["resume"] = (
            generate_tv_resume_ticket(
                state=state, ttl_s=_RESUME_SECONDS, secret_key=request.app.state.config.secret_key
            )
            if state is not None
            else None
        )
    return mark


def _unless_held(into: dict[str, Any], part: dict[str, Any], kept: str | None) -> str:
    """Put *part* in *into*, unless the TV *kept* it as it is; return its mark."""
    mark = _mark(part)
    if kept != mark:
        into.update(part)
    return mark


def _mark(*parts: object) -> str:
    """A short mark of *parts*, the same for the same parts."""
    text = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(text.encode()).hexdigest()[:16]


def _server_resume(request: Request, held: repo.Tv, report: Report, told: bool) -> bool:
    """Start again what played on the TV as mediaman restarted, as the TV still shows it.

    A TV whose page is from before it could ask for this itself is told of what plays in the
    poll's answer alone: the play started here is what it loads. *told*: the page says what it
    decodes, if not in this poll then in its next. Whether it started.
    """
    key, conn, players = held.token_hash or "", get_db(), get_players()
    state = repo.resume_state(conn, key)
    if state is None or not _stands_for(state, report.play_id):
        return False
    user, user_id, rating_key = state.get("user"), state.get("user_id"), state.get("rating_key")
    if not (isinstance(user, str) and isinstance(rating_key, str)):
        logger.info("tv %d: no server resume: what played is not known", held.id)
        return False
    away = now_utc().timestamp() - float(state.get("at") or 0)
    why = None
    if state.get("boot") == players.boot:
        why = "mediaman did not restart"
    elif report.state == "ended":
        why = "the title ended"
    elif told and players.decodes(key) is None:
        # A stream picked now could be one the TV cannot play. A page from before it kept parts
        # between polls may never say, and asks for nothing once this poll is answered.
        why = "what the TV decodes is not yet told"
    elif away > _SERVER_RESUME_SECONDS:
        why = f"it last played {away:.0f}s ago"
    elif find_user_id(conn, user) != user_id or not repo.is_paired(conn, key, user):
        why = "its person is no longer paired"
    elif (
        pickup := players.may_resume(
            key, report.play_id, str(state.get("boot")), user, rating_key, latest=True
        )
    ) != "free":
        why = _UNFREE[pickup]
    elif (claim := players.claim_resume(key, report.play_id)) != "claimed":
        why = _UNCLAIMED[claim]
    if why is not None:
        logger.info("tv %d: no server resume: %s", held.id, why)
        return False
    place = float(state.get("place") or 0)
    # The TV played on from its last word until mediaman stopped answering.
    start_s = min(report.position_s, place + _RESUME_AHEAD_S) if report.position_s else place
    logger.info("tv %d: server resume of %s at %.0fs for %s", held.id, rating_key, start_s, user)
    choice = _resumed_choice(state)
    done: int | Response | None = None
    try:
        done = _start_resumed(
            request,
            replace(held, owner=user, owner_id=user_id),
            report.play_id,
            rating_key,
            choice,
            start_s=start_s,
            kept=True,
            unchanged=_lost_change(state),
            asked_s=min(max(0.0, away), _SERVER_RESUME_SECONDS),
            paused=report.state == "paused"
            or (report.state == "loading" and bool(state.get("paused"))),
            pressed=False,
            via=_resumed_via(state),
        )
    finally:
        if not isinstance(done, int):
            players.release_resume(key, report.play_id)
    if isinstance(done, Response):
        logger.info("tv %d: server resume of %s failed: %s", held.id, rating_key, done.status_code)
        return False
    return True


def _resume(request: Request, held: repo.Tv, body: _Ask) -> int | Response:
    """Start again what the TV's ticket says played on it, where nothing has played since.

    The ticket names no title the TV chose: only what a person started on this TV, and still
    paired with it, plays again.
    """
    got = validate_tv_resume_ticket(body.ticket, request.app.state.config.secret_key)
    state: dict[str, Any] = dict(got["st"]) if got is not None else {}
    key, conn = held.token_hash or "", get_db()
    user, user_id, rating_key = state.get("user"), state.get("user_id"), state.get("rating_key")
    if not hmac.compare_digest(str(state.get("key")), key) or not (
        isinstance(user, str) and isinstance(rating_key, str)
    ):
        # Said, as a TV that comes back to ready after a restart leaves nothing else to go by.
        logger.info("tv: a pick-up was refused: no good ticket for this TV")
        return _refusal(NotPlaying())
    why = None
    players, play_id = get_players(), str(state.get("play_id"))
    # The episode after the one that ended, which the TV knows no place of.
    following = bool(state.get("next"))
    kept = repo.resume_state(conn, key)
    latest = _stands_for(kept, state.get("play_id"))
    if latest and kept is not None and "was" in kept and not following:
        state["was"] = kept["was"]
    if kept is not None and kept.get("change_of") == play_id and not following:
        # The ticket is of the play a change took the place of: go on with the change.
        state.update(
            {
                n: kept.get(n)
                for n in ("quality", "subtitle", "audio", "step", "adapt_run", "h264_only")
            }
        )
    if find_user_id(conn, user) != user_id or not repo.is_paired(conn, key, user):
        why = "its person is no longer paired"
    elif (
        pickup := players.may_resume(
            key, play_id, str(state.get("boot")), user, rating_key, latest=latest
        )
    ) == "starting":
        return _try_later(0)
    elif pickup == "started":
        # Asked before the TV was told of the start: it is to play that one.
        return respond_ok()
    elif pickup == "taken":
        why = _UNFREE[pickup]
    elif (claim := players.claim_resume(key, play_id)) in ("later", "busy"):
        return _try_later(players.resume_wait(key))
    elif claim != "claimed":
        why = _UNCLAIMED[claim]
    if why is not None:
        logger.info("tv: a pick-up was refused: %s", why)
        return _refusal(NotPlaying())
    logger.info("tv: a pick-up after a restart or a dropped network goes on")
    choice = _resumed_choice(state)
    away = max(0.0, now_utc().timestamp() - float(state.get("at") or 0))
    start_s = None if following else body.position_s
    gap = state.get("gap")
    if gap is not None:
        # A card is at its title's end, whatever the TV, which holds no video, says.
        start_s = float(state.get("place") or 0)
    was = state.get("was")
    if start_s is not None:
        # The ticket's place may be up to _TICKET_FRESH_S older than the TV's last word.
        ahead = _RESUME_AHEAD_S + min(away, _TICKET_FRESH_S)
        start_s = min(start_s, float(state.get("place") or 0) + ahead)
    elif isinstance(was, dict) and isinstance(was.get("place"), (int, float)):
        # A TV that never loaded the change knows no place of it: the play it replaced had one.
        start_s = float(was["place"])
    done: int | Response | None = None
    try:
        done = _start_resumed(
            request,
            replace(held, owner=user, owner_id=user_id),
            play_id,
            rating_key,
            choice,
            start_s=start_s,
            kept=True,
            unchanged=_lost_change(state),
            # Anything its person started elsewhere while the TV was away is newer.
            asked_s=min(away, _RESUME_SECONDS),
            paused=bool(state.get("paused")) if following else body.paused,
            pressed=False,
            via=_resumed_via(state),
            gap=gap if isinstance(gap, str) else None,
        )
    finally:
        if not isinstance(done, int):
            players.release_resume(key, play_id)
    return done


@router.post("/api/tv/device/check")
def device_check(request: Request, body: _CheckBody, x_tv_token: _Token = "") -> Response:
    """What the TV's page measured of its own load, logged as one line with what it decodes."""
    held = _paired(x_tv_token)
    if held is None:
        return _refused(request)
    key = hash_token(x_tv_token)
    if not _CHECK_LIMITER.check(key):
        return _too_many(_CHECK_LIMITER.retry_after(key))
    decodes = get_players().decodes(key)
    said = {**body.model_dump(), "decodes": asdict(decodes) if decodes is not None else None}
    logger.info(
        "tv.check tv=%d %s", held.id, json.dumps(said, separators=(",", ":"), default=sorted)
    )
    return respond_ok()


@router.post("/api/tv/device/unpair")
def device_unpair(request: Request, x_tv_token: _Token = "") -> Response:
    held = _paired(x_tv_token)
    if held is None:
        refused = _refused(request)
        # The TV is as unpaired as it asked to be.
        return refused if refused.status_code == 429 else respond_ok()
    _unpair(request, held, actor=held.owner or "")
    return respond_ok()


@router.get("/api/tv/device/art/{play_id}")
def device_art(request: Request, play_id: str, w: str | None = None) -> Response:
    """The picture of what plays, under a name only its TV and its person were told: an episode's
    own, and a film's wide backdrop, which fills the screen as its poster cannot; the backdrop at
    the narrowest width that covers *w*."""
    playing = get_players().art(play_id)
    if playing is None:
        return _refused(request)
    user, rating_key, episode = playing
    if not episode:
        art = _serve_art(
            request.app.state.config,
            rating_key,
            "private",
            snap_width(w, _TV_ART_WIDTHS, ART_WIDTH),
        )
        if art is not None:
            return art
    return api_watch_thumb(request, rating_key, user)


def _avatar_key(token_hash: str, user_id: int) -> str:
    """Names one person's photo for one TV; it changes as the TV is paired anew."""
    return hmac.new(token_hash.encode(), f"avatar:{user_id}".encode(), sha256).hexdigest()[:32]


def _avatars(held: repo.Tv, *, device: bool = False) -> dict[str, str]:
    """The picture of each person the TV is paired with, by name.

    The TV's own page has no session: a photo goes to it under a name only that TV is told, which
    tells nothing of who the person is in mediaman nor where their photo is kept.
    """
    conn = get_db()
    members = repo.members(conn, held.id)
    found = avatars.avatars_of(conn, [user_id for user_id, _ in members])
    shown: dict[str, str] = {}
    for user_id, name in members:
        avatar = found[user_id]
        if device and avatar.file_name is not None and held.token_hash is not None:
            key = _avatar_key(held.token_hash, user_id)
            shown[name] = f"/api/tv/device/avatar/{held.id}/{key}?v={avatar.version}"
        else:
            shown[name] = avatar.url
    return shown


@router.get("/api/tv/device/avatar/{tv_id}/{user_id}")
def device_avatar(request: Request, tv_id: _TvId, user_id: str, v: str = "") -> Response:
    """The photo of one of a TV's people, for that TV's page, by the name the TV was told."""
    conn = get_db()
    held = repo.find(conn, tv_id)
    found = None
    if held is not None and held.token_hash is not None:
        for member, _ in repo.members(conn, tv_id):
            if hmac.compare_digest(user_id.encode(), _avatar_key(held.token_hash, member).encode()):
                found = member
    if found is None:
        return _refused(request)
    return photo_answer(conn, found, v)


# ── starting a stream on a TV ──


def _refusal(exc: Exception) -> Response:
    codes: dict[type[Exception], str] = {
        TvOff: "tv_off",
        NotPlaying: "not_playing",
        Stale: "stale",
    }
    return respond_err(codes[type(exc)], status=409)


def _title(item: PlexItem) -> dict[str, Any]:
    episode = item.type == "episode"
    return {
        "title": (item.grandparent_title or item.title) if episode else item.title,
        "year": item.year,
        "season": item.parent_index if episode else None,
        "episode": item.index if episode else None,
        "episode_title": item.title if episode else None,
        # The show's title screen, which the TV's Episodes button opens.
        "show_ref": f"show-{item.grandparent_rating_key}"
        if episode and item.grandparent_rating_key
        else None,
        "duration_s": item.duration_s,
        "markers": [asdict(m) for m in item.markers],
        "chapters": [asdict(c) for c in item.chapters],
    }


def _following(
    plex: PlexWatch, play: Play
) -> tuple[Any, dict[str, Any] | None, str | NotKnown | None]:
    """Whether an episode follows, which, and the words for one missing before it."""
    try:
        episode = plex.next_episode(play.rating_key)
    except PlexError:
        return "unknown", None, NOT_KNOWN
    missing = missing_after(
        get_db(),
        str(play.about.get("show_ref") or "").removeprefix("show-"),
        play.about.get("season"),
        play.about.get("episode"),
        None if episode is None else (episode.season_index, episode.index),
    )
    if episode is None:
        return "end", None, missing
    conn = get_db()
    show_key = str(play.about.get("show_ref") or "").removeprefix("show-")
    show = find_show(conn, scanned_library_ids(conn), show_key)
    if show and episode_away(conn, show, episode.season_index, episode.index):
        return "end", None, None
    found = {
        "rating_key": episode.rating_key,
        "season": episode.season_index,
        "episode": episode.index,
        "title": episode.title,
    }
    return "next", found, missing


def _look_up_next(plex: PlexWatch, key: str, play: Play) -> Future[None]:
    """Find what follows, for the play to learn."""

    def look() -> None:
        state, item, missing = _following(plex, play)
        # Plex out of reach for a second look takes nothing from the first.
        if state != "unknown" or play.next_state == "unknown":
            unsure = missing is NOT_KNOWN
            # A gap known already stands where this look cannot tell.
            words = play.missing if isinstance(missing, NotKnown) else missing
            get_players().set_next(key, play.id, state, item, words, unsure=unsure)

    return _LOOKUPS.submit(look)


def _look_again(request: Request, key: str, play: Play) -> None:
    """Near a play's end, find once more what follows: it may have landed since it began."""
    try:
        plex = open_plex(request, get_db(), timeout=ITEM_TIMEOUT)
    except PlexError:
        return
    _look_up_next(plex, key, play)


def _look_up_previous(plex: PlexWatch, key: str, play: Play, item: PlexItem) -> None:
    """Find the episode before, for the play to learn; apart, so a wait for what follows is not
    held up by it."""

    def look() -> None:
        get_players().set_previous(key, play.id, previous_of(plex, item))

    _LOOKUPS.submit(look)


def _start_on(
    request: Request,
    held: repo.Tv,
    rating_key: str,
    choice: Choice,
    *,
    start_s: float | None = None,
    asked_s: float = 0,
    over: str | None = None,
    after: str | None = None,
    by_itself: bool = False,
    paused: bool = False,
    renewed: bool = False,
    pressed: bool = True,
    asked_by: str | None = None,
    asker: str | None = None,
    via: str = "phone",
    unchanged: str | None = None,
    resumed: str | None = None,
    retry_tracks: bool = False,
    asks: bool = False,
    kept: bool = False,
    gap: str | None = None,
) -> int | Response:
    """Play a title on the TV, as its owner's stream; the command's id, or the refusal.

    *start_s* None goes on from the saved place. *kept*: *start_s* is where a play was kept, and
    one kept in the title's final credits begins at its end, as a play that ended: the next
    episode's card, or the film's end. With *over* it starts only while that plays, and with
    *after* only while that is the last play to have ended, with nothing started since.
    *asked_by* is the session that asks, where one does, and nothing starts once it has ended.
    A *resumed* start, of the lost play of that id, that fails for what may pass is taken back from the TV, to
    be tried again, rather than left on it as failed; with *retry_tracks*, so is one whose tracks
    Plex refused, to be tried at once with others. *gap*: the title is at its end, an episode
    missing before what follows, as these words say.
    """
    user, user_id, key = held.owner, held.owner_id, held.token_hash
    if user is None or user_id is None or key is None:
        return respond_err("not_found", status=404)
    players = get_players()
    body = _CastRequest(
        rating_key=rating_key,
        quality=choice.quality,  # type: ignore[arg-type]
        audio=choice.audio,
        subtitle=choice.subtitle,
        page=f"tv-{held.id:06d}",
        asked_s=asked_s,
    )
    begun: list[Play] = []
    command: list[int] = []
    plex: list[PlexWatch] = []
    items: list[PlexItem] = []
    lost: list[dict[str, Any] | None] = []

    def go(manager: StreamManager, began: float) -> Response:
        conn = get_db()
        try:
            plex[:] = [open_plex(request, conn, timeout=ITEM_TIMEOUT)]
            item = plex[0].get_item(rating_key, marks=True)
        except PlexError as exc:
            return plex_failure(exc)
        items[:] = [item]
        if item.type not in ("movie", "episode") or not is_in_libraries(
            item, scanned_library_ids(conn)
        ):
            return respond_err("not_found", status=404)
        place = start_s
        credits_s = _credits_start(item) if kept else None
        # A file's picture may end before its sound, inside the final credits: started there, the
        # TV gets no picture, and asked again it lands on the same place.
        ended = gap is not None or (
            place is not None and credits_s is not None and place >= credits_s
        )
        if place is None:
            saved = get_progress(conn, user, [rating_key]).get(rating_key)
            place = saved.position_s if saved is not None and resumable(saved) else 0
        if item.duration_s:
            place = min(place, item.duration_s)
        play = Play(
            user=user,
            user_id=user_id,
            rating_key=rating_key,
            about=_title(item),
            choice=choice,
            start_s=place,
            played_s=0,
            paused=paused,
            renewed=renewed,
            asked=players.now() - asked_s,
            next_state="end" if item.type == "movie" else "unknown",
            auto_skip=track_choices.skips_on_tv(conn, user),
            reduce_loud=track_choices.reduces_loud(conn, user),
            via=via,
            unchanged=unchanged,
            resumed=resumed,
            kind=item.type,
            asks=asks,
            missing=gap,
        )
        was = _played_before(conn, key, over, rating_key, players)
        if was is not None:
            play.change_of = was["play_id"]
        if resumed:
            lost.append(repo.resume_state(conn, key))
        command.append(
            players.begin(
                key,
                play,
                over=over,
                after=after,
                by_itself=by_itself,
                pressed=pressed,
                start=start,
            )
        )
        begun.append(play)
        state = _resume_state(players, play)
        repo.set_resume_play(conn, key, play.id, state if was is None else {**state, "was": was})
        # Not before: signing out everywhere ends what has begun by then.
        if asked_by is not None and not repo.has_session(conn, asker or user, asked_by):
            with contextlib.suppress(NotPlaying, Stale):
                players.stop(key, play.id)
            raise _not_signed_in()
        # What played counts among the owner's streams until it has ended.
        _carry_out(players)
        if ended:
            players.at_end(key, play.id)
            _carry_out(players)
            return respond_ok()
        answer = _start_cast(
            request,
            body,
            user,
            key,
            manager,
            began,
            decodes=players.decodes(key),
            choice=choice,
            tv_id=held.id,
            agent=players.agent(key) or _agent(request),
        )
        if answer.status_code == 200:
            answer = _take_stream(answer, manager, held, play)
        if answer.status_code == 200 and was is not None:
            # Up: a restart from now on goes on with the change.
            repo.note_resume(conn, key, play.id, _resume_state(players, play))
        return answer

    answer: Response | None = None
    # A Stop that comes while Plex is asked finds nothing to stop yet: it calls the start off.
    start = players.starting(key, resumed)
    try:
        answer = _guarded_start(body, user, go)
    except (TvOff, Stale) as exc:
        return _refusal(exc)
    finally:
        players.started(key, start)
        if begun and (answer is None or answer.status_code != 200):
            tracks_refused = (
                retry_tracks and answer is not None and _error_of(answer) == "track_unavailable"
            )
            # Dropped as the TV stopped answering while Plex started it: the TV is to ask again.
            dropped = resumed is not None and players.dropped(key, begun[0].id)
            # Stopped, or replaced by another play, meanwhile.
            gone = not dropped and not players.holds(key, begun[0].id)
            if resumed and (dropped or (not gone and (_may_pass(answer) or tracks_refused))):
                # The record first: an ask between the two finds the lost play's.
                _put_back_resume(key, begun[0].id, lost[0])
                players.withdraw(key, begun[0].id)
            else:
                if gone:
                    repo.end_resume_plays(get_db(), [begun[0].id])
                error = "unreachable" if answer is None else _error_of(answer)
                players.failed(key, begun[0].id, error)
            _carry_out(players)
            if dropped:
                answer = _try_later(0)
    if answer.status_code != 200:
        return answer
    if begun[0].next_state == "unknown":
        _look_up_next(plex[0], key, begun[0])
        _look_up_previous(plex[0], key, begun[0], items[0])
    return command[0]


def _played_before(
    conn: sqlite3.Connection, key: str, over: str | None, rating_key: str, players: Players
) -> dict[str, Any] | None:
    """The tracks and quality of the play of the same title that a change takes the place of, as
    its resume record keeps them: what a restart goes on with until the change has started, since
    Plex may yet refuse it."""
    state = repo.resume_state(conn, key)
    if over is None or state is None or state.get("rating_key") != rating_key:
        return None
    if not _stands_for(state, over):
        return None
    was = state.get("was")
    if isinstance(was, dict):
        return was
    place = state.get("place")
    with contextlib.suppress(NotPlaying, Stale):
        place = players.current(key, over).place_s
    kept = {
        name: state.get(name)
        for name in ("quality", "subtitle", "audio", "step", "adapt_run", "h264_only")
    }
    return {"play_id": over, "place": place, **kept}


def _error_of(answer: Response) -> str:
    return str(json.loads(bytes(answer.body))["error"])


def _end_started(manager: StreamManager, answer: Response, user: str) -> None:
    with contextlib.suppress(StreamGone):
        manager.end(json.loads(bytes(answer.body))["stream_id"], user)


def _take_stream(answer: Response, manager: StreamManager, held: repo.Tv, play: Play) -> Response:
    """Hand the stream that started to the TV."""
    started = json.loads(bytes(answer.body))
    stream_id, user, key = started["stream_id"], play.user, held.token_hash or ""
    players = get_players()
    until = manager.now() + TICKET_SECONDS
    tracks = {
        name: started[name]
        for name in (
            "audio_tracks",
            "subtitle_tracks",
            "audio",
            "subtitle",
            "copied",
            "original_why",
            "original_failed",
            # Not ``subtitle_vtt``: it holds the ticket, kept from the owner's devices; the TV makes
            # it from its own address.
            "subtitle_burned",
            "subtitle_window_s",
            "text_subtitles",
        )
    }
    # Kept apart from ``quality``, which is what was asked and which the tracks would overwrite.
    tracks["played_quality"] = started.get("played_quality")
    tracks["adapt"] = started.get("adapt")
    tracks["hevc"] = started.get("hevc") is True
    try:
        manager.allow(
            stream_id, user, partial(_may_go_on, key, user, play.id, lambda: manager.now() < until)
        )
        # The source track's channels do not say what is sent: Plex may convert it to stereo.
        tracks["sound_copied"] = manager.peek(stream_id, user).sound_copied
        taken = players.loaded(key, play.id, stream_id=stream_id, url=started["url"], tracks=tracks)
    except StreamGone as exc:
        return _gone_answer(exc)
    if taken:
        return answer
    _end_started(manager, answer, user)
    return respond_err("superseded", status=409)


def _may_go_on(key: str, user: str, play_id: str, in_time: Callable[[], bool]) -> bool:
    """Whether the reaper is to leave a TV's stream: its TV answers and is still the person's."""
    players = get_players()
    conn = get_db()
    paired = repo.is_paired(conn, key, user)
    if not paired:
        players.forget(key, "unpaired")
    goes_on = paired and players.holds(key, play_id) and in_time()
    _carry_out(players)
    return goes_on


def _forget_stopped(key: str, play_id: str | None) -> None:
    """A Stop of a play lost in a restart, which the TV has not picked up yet: it never is. A
    stale Stop of the play a change took the place of leaves the change that plays to go on."""
    conn = get_db()
    state = repo.resume_state(conn, key)
    if (
        state is not None
        and _stands_for(state, play_id)
        and not get_players().holds(key, str(state["play_id"]))
    ):
        repo.end_resume_plays(conn, [str(state["play_id"])])


def _carry_on(
    request: Request,
    held: repo.Tv,
    what: str,
    play_id: str | None,
    *,
    pressed: bool,
    paused: bool = False,
    change: Callable[[Choice], Choice] = lambda choice: choice,
    asked_by: str | None = None,
    asker: str | None = None,
) -> int | Response:
    """Go on from what plays on the TV, as the stream of whoever started it; the command's id, or the
    refusal."""
    players, key = get_players(), held.token_hash or ""
    try:
        if what == "stop":
            try:
                command = players.stop(key, play_id, by=asker)
            except (NotPlaying, Stale):
                _forget_stopped(key, play_id)
                raise
            _carry_out(players)
            return command
        if what == "cancel":
            players.cancel(key, play_id)
            return 0
        if what == "hold":
            players.hold_next(key, play_id)
            return 0
        if what == "auto":
            play = players.due_next(key, play_id or "")
        else:
            play = players.current(key, play_id)
    except (NotPlaying, Stale) as exc:
        return _refusal(exc)
    conn = get_db()
    if not repo.is_paired(conn, key, play.user):
        # Nothing goes on as somebody the TV is no longer theirs.
        with contextlib.suppress(NotPlaying, Stale):
            players.stop(key, play.id)
        _carry_out(players)
        return _refusal(NotPlaying())
    held = replace(held, owner=play.user, owner_id=play.user_id)
    if what in ("next", "auto"):
        return _start_next(
            request, held, play, by_itself=what == "auto", asked_by=asked_by, asker=asker
        )
    over = play.state in ("ended", "upnext", "still")
    if over and what == "restart":
        return _refusal(NotPlaying())
    renewed = what == "again" and paused
    choice = change(play.choice)
    if what == "again" and play.state == "failed" and play.error == "track_unavailable":
        # Asked again, Plex would refuse the same tracks: the person's usual ones play.
        choice = _usual(choice)
    return _start_on(
        request,
        held,
        play.rating_key,
        choice,
        start_s=0 if over else play.place_s,
        kept=what == "again",
        # What nobody pressed must not take the title from where it was asked for since.
        asked_s=0 if pressed else players.now() - play.asked,
        over=play.id,
        paused=_was_paused(play) if what == "restart" else renewed,
        renewed=renewed,
        pressed=pressed,
        asked_by=asked_by,
        asker=asker,
        via=play.via,
    )


def _was_paused(play: Play) -> bool:
    return play.state == "paused" or (play.paused and play.state in ("starting", "loading"))


def _change_play(
    request: Request,
    held: repo.Tv,
    play_id: str | None,
    change: Callable[[Play], Choice],
    *,
    asker: str,
    asked_by: str | None = None,
    undo: Callable[[], None] = lambda: None,
) -> int | Response:
    """Start what plays again with its tracks or quality changed; the command's id, or the refusal.

    Where the change does not start, *undo* puts back what it changed outside the play, then what
    played starts again as it was, from the same place, and the refusal says so with ``kept`` and
    the id of the play that goes on.
    """
    players, key = get_players(), held.token_hash or ""
    try:
        was = players.current(key, play_id)
    except (NotPlaying, Stale) as exc:
        return _refusal(exc)
    swapped = _swap_subtitle(players, key, was, change(was))
    if swapped is not None:
        return swapped
    done = _carry_on(
        request,
        held,
        "restart",
        was.id,
        pressed=True,
        change=lambda _: change(was),
        asked_by=asked_by,
        asker=asker,
    )
    if not isinstance(done, Response):
        return done
    undo()
    try:
        failed = players.current(key)
    except NotPlaying:
        return done
    # Refused before it began, or something else started meanwhile: what played is as it was.
    if failed.id == was.id or failed.state != "failed":
        return done
    again = _start_on(
        request,
        replace(held, owner=was.user, owner_id=was.user_id),
        was.rating_key,
        was.choice,
        start_s=was.place_s,
        over=failed.id,
        paused=_was_paused(was),
        asked_by=asked_by,
        asker=asker,
        via=was.via,
    )
    if isinstance(again, Response):
        return done
    logger.info("tv %d: a change Plex would not play gave way to what played", held.id)
    try:
        going_on = players.current(key).id
    except NotPlaying:
        return done
    return respond_err(_error_of(done), status=done.status_code, kept=True, play_id=going_on)


def _swap_subtitle(players: Players, key: str, was: Play, choice: Choice) -> int | Response | None:
    """Change *was*'s subtitle to *choice*'s in place, where its TV draws both over the picture of
    the same stream; the command its TV acks the change with, or None where the play must restart.
    """
    tracks, subtitle = was.tracks, choice.subtitle
    drawable = tracks.get("text_subtitles") or []
    if (
        replace(was.choice, subtitle=subtitle) != choice
        or subtitle == was.choice.subtitle
        or tracks.get("subtitle_burned") is not False
        or (subtitle != "off" and subtitle not in drawable)
        or was.stream_id is None
        or was.over
        or was.state == "failed"
        or not players.is_on(key)
        # A restart stops it instead.
        or not repo.is_paired(get_db(), key, was.user)
    ):
        return None
    shown = None if subtitle == "off" else subtitle
    window = None
    if shown is not None:
        try:
            sources = (
                get_stream_manager().peek(was.stream_id, was.user).info.get("text_subtitles", {})
            )
        except StreamGone:
            return None
        window = _window_of(sources.get(shown))
    swapped = {**tracks, "subtitle": shown, "subtitle_window_s": window}
    try:
        sent = players.retrack(key, was.id, was.stream_id, choice, swapped)
    except (NotPlaying, Stale, TvOff) as exc:
        return _refusal(exc)
    repo.note_resume(get_db(), key, was.id, _resume_state(players, was))
    return sent


def _phone_subtitles(play: Play, subtitle: str | None) -> Choice:
    """The choice a phone's subtitles ask for, from *play*.

    A phone changes the audio by keeping it for the title, then asking for the subtitles that
    play: the person's choice for the title plays then. Subtitles changed keep this play's audio.
    """
    playing = play.tracks.get("subtitle")
    same = subtitle == playing or (subtitle in (None, "off") and playing is None)
    return replace(play.choice, subtitle=subtitle, audio=None if same else play.choice.audio)


def _start_next(
    request: Request,
    held: repo.Tv,
    play: Play,
    *,
    by_itself: bool,
    asked_by: str | None,
    asker: str | None = None,
) -> int | Response:
    if play.next_state == "unknown":
        try:
            plex = open_plex(request, get_db(), timeout=ITEM_TIMEOUT)
        except PlexError as exc:
            return plex_failure(exc)
        with contextlib.suppress(TimeoutError):
            _look_up_next(plex, held.token_hash or "", play).result(_LOOKUP_WAIT_S)
    # Nothing is passed over by itself.
    if by_itself and play.missing:
        return _refusal(Stale())
    item = play.next_item
    if item is None:
        if play.next_state == "unknown":
            return respond_err("unreachable", status=502)
        with contextlib.suppress(NotPlaying, Stale):
            get_players().cancel(held.token_hash or "", play.id)
        return respond_err("no_next", status=409)
    return _start_on(
        request,
        held,
        item["rating_key"],
        _next_choice(play.choice),
        over=play.id,
        by_itself=by_itself,
        asked_by=asked_by,
        asker=asker,
        via=play.via,
    )


def _next_choice(choice: Choice) -> Choice:
    """The choice the episode after one played in starts in: track ids are of one title; that
    subtitles are off is not."""
    # Another title is a fresh play: it starts at what the TV last played smoothly.
    choice = replace(choice, audio=None, step=None, adapt_run=None, h264_only=False)
    return choice if choice.subtitle == "off" else replace(choice, subtitle=None)


# ── the person ──


def _not_found() -> Response:
    return respond_err("not_found", status=404)


def _own(username: str, tv_id: _TvId) -> repo.Tv | Response:
    """The person's paired TV; the answer to give where it is not theirs."""
    held = repo.find(get_db(), tv_id)
    if (
        held is not None
        and held.token_hash is not None
        and repo.is_member(get_db(), tv_id, username)
    ):
        return _as(held, username)
    user_id = find_user_id(get_db(), username)
    was = get_players().gone(user_id, tv_id) if user_id is not None else None
    if was is None:
        return _not_found()
    reason, last = was
    if reason in _REMOVALS:
        return respond_err(reason, status=410, reason=reason, **last)
    return respond_err(reason, status=410, last=last)


def _as(held: repo.Tv, username: str) -> repo.Tv:
    """A TV paired with *username*, among others, as theirs: what they start is their stream."""
    return replace(held, owner=username, owner_id=find_user_id(get_db(), username))


def _limited(limiter: RateLimiter, username: str) -> Response | None:
    return None if limiter.check(username) else _too_many(limiter.retry_after(username))


def _shown(held: repo.Tv) -> dict[str, Any]:
    view = get_players().view(held.token_hash or "")
    play = view.get("play")
    if view["last"] is not None:
        last = view["last"] = dict(view["last"])
        by, stopped_by = last.pop("by", None), last.pop("stopped_by", None)
        # Their own stop needs no name.
        last["stopped_by"] = stopped_by if stopped_by != held.owner else None
        last["mine"] = by == held.owner
    if play:
        mine = play["mine"] = play["by"] == held.owner
        play["started_by"] = None if mine else play["by"]
        replaced = play.pop("replaced", None)
        # Only whoever's film it took the place of is told which.
        theirs = not mine and replaced is not None and replaced["by"] == held.owner
        play["replaced"] = {"title": replaced["title"], "place_kept": True} if theirs else None
        # Their own pause needs no name.
        if play["paused_by"] == held.owner:
            play["paused_by"] = None
        watching = _watching_with(held, play["by"], _title_key(play, play["rating_key"]))
        # Who watches it with its person, and whether the one who looks is among them.
        play["together"] = [name for name in watching if name != held.owner]
        play["joined"] = not mine and held.owner in watching
        # Only whoever started it is asked whom they watch it with.
        play["asks"] = mine and bool(play.get("asks"))
    return {
        "id": held.id,
        "kind": held.kind,
        "name": held.name,
        "paired_at": held.paired_at,
        "last_seen_at": held.last_seen_at,
        **view,
        "people": repo.people(get_db(), held.id),
        "avatars": _avatars(held),
        "viewer": _viewer_of(held),
    }


def _note_all_wrong_tripped(username: str, address: str) -> None:
    """Write the server-wide wrong-code limit tripping to History, once until it has cleared."""
    if _ALL_WRONG_NOTED.reserve("all") is None:
        return
    security_event(
        get_db(),
        event="tv.pairing_locked",
        actor=username,
        ip=address,
        detail={"reason": "too many wrong pairing codes across the server"},
    )


class _Guess:
    """A code a person sent, counted as a wrong one until it proves right."""

    def __init__(self, request: Request, username: str) -> None:
        self._counted: list[tuple[RateLimiter, str, float]] = []
        #: The answer where no more codes are taken from them.
        self.refusal: Response | None = None
        address = get_client_ip(request)
        limits: tuple[tuple[RateLimiter, str], ...] = (
            (_WRONG_LIMITER, username),
            (_WRONG_ADDRESS_LIMITER, address),
            (_ALL_WRONG_LIMITER, "all"),
        )
        for limiter, who in limits:
            at = limiter.reserve(who)
            if at is None:
                self.uncount()
                if limiter is _ALL_WRONG_LIMITER:
                    _note_all_wrong_tripped(username, address)
                self.refusal = _too_many(limiter.retry_after(who), "too_many_tries")
                return
            self._counted.append((limiter, who, at))
            if limiter is _ALL_WRONG_LIMITER:
                _ALL_WRONG_NOTED.reset()

    def uncount(self) -> None:
        for limiter, who, at in self._counted:
            limiter.release(who, at)


def _digits(code: str) -> str | None:
    """The six digits of a code as typed; None where it is none."""
    code = "".join(code.split())
    return code if _CODE_RE.fullmatch(code) else None


def _wrong_code() -> Response:
    return respond_err("wrong_code", status=404)


def _at_limit(conn: sqlite3.Connection, again: repo.Tv | None, username: str) -> bool:
    """True where pairing would give the person one TV too many."""
    if again is not None and repo.is_member(conn, again.id, username):
        return False
    return len(repo.owned(conn, username)) >= repo.MAX_TVS_PER_PERSON


def _match_needed(needed: Needed) -> Response:
    return respond_err("match_needed", status=409, expires_in_s=needed.expires_in_s)


@router.post("/api/tvs/pair/open")
def pair_open(request: Request, body: _CodeBody, username: _Username) -> Response:
    """Before anything is paired, have the code's TV show its number."""
    _session(request, username)
    guess = _Guess(request, username)
    if guess.refusal is not None:
        return guess.refusal
    code = _digits(body.code)
    asked = get_codes().look(code) if code else None
    if code is None or asked is None:
        return _wrong_code()
    conn = get_db()
    again = repo.find(conn, asked.tv_id) if asked.tv_id is not None else None
    if _at_limit(conn, again, username):
        guess.uncount()
        return respond_err("too_many_tvs", status=409)
    opened = get_codes().open_for(code)
    if opened is None:
        return _wrong_code()
    guess.uncount()
    return respond_ok({"match_needed": True, "expires_in_s": opened.expires_in_s})


@router.post("/api/tvs/pair/stop")
def pair_stop(request: Request, body: _CodeBody, username: _Username) -> Response:
    """End a code the person did not ask a TV for, pairing nothing."""
    _session(request, username)
    guess = _Guess(request, username)
    if guess.refusal is not None:
        return guess.refusal
    code = _digits(body.code)
    if code is None or not get_codes().stop(code):
        return _wrong_code()
    guess.uncount()
    return respond_ok()


def _name_to_mail(paired: repo.Tv, username: str, *, given: bool) -> Callable[[], str | None]:
    """The name of *paired* as it stands when asked: None while nobody has named it, or once it
    is no longer the person's. *given* says it had a name when it was paired."""

    def look() -> str | None:
        held = repo.find(get_db(), paired.id)
        if held is None or not repo.is_member(get_db(), paired.id, username):
            return None
        return held.name if given or held.name != paired.name else None

    return look


@router.post("/api/tvs/pair")
def pair_tv(request: Request, body: _PairBody, username: _Username) -> Response:
    """Pair the TV that shows the code with the person."""
    session_hash = _session(request, username)
    address = get_client_ip(request)
    guess = _Guess(request, username)
    if guess.refusal is not None:
        return guess.refusal
    code = _digits(body.code)
    asked = get_codes().look(code) if code else None
    if code is None or asked is None:
        return _wrong_code()
    conn, players = get_db(), get_players()
    again = repo.find(conn, asked.tv_id) if asked.tv_id is not None else None
    joins = again is not None and not repo.is_member(conn, again.id, username)
    too_many = respond_err("too_many_tvs", status=409)
    if _at_limit(conn, again, username):
        guess.uncount()
        return too_many
    claimed = get_codes().claim(code, match=body.match)
    if isinstance(claimed, WrongNumber):
        # It stays counted, as a wrong code does.
        return respond_err("wrong_match", status=409)
    guess.uncount()
    if isinstance(claimed, Needed):
        return _match_needed(claimed)
    if claimed != asked:
        if claimed is not None:
            get_codes().release(code)
        return _wrong_code()
    try:
        paired = repo.pair(
            conn,
            username=username,
            session_hash=session_hash,
            token_hash=asked.token_hash,
            name=body.name,
            again=again,
            ip=address,
            now=now_utc(),
        )
    except BaseException as exc:
        get_codes().release(code)
        if isinstance(exc, repo.TooManyTvs):
            return too_many
        if isinstance(exc, repo.SessionEnded):
            raise _not_signed_in() from None
        raise
    # Only now: until it is stored, the TV is to go on waiting.
    get_codes().end(code)
    if paired is None:
        return _wrong_code()
    if again is not None and paired.token_hash != asked.token_hash:
        get_codes().joined(asked.token_hash)
    elif again is not None:
        players.forget(again.token_hash or "", "stopped")
        _carry_out(players)
    if again is None or joins:
        mail_tv_paired(
            username,
            name=_name_to_mail(paired, username, given=joins or body.name is not None),
            came_from=asked.seen,
            secret_key=request.app.state.config.secret_key,
        )
    people = repo.people(conn, paired.id)
    return respond_ok(
        {
            "tv": {
                "id": paired.id,
                "name": paired.name,
                "people": people,
                "avatars": _avatars(paired),
            }
        }
    )


@router.get("/api/tvs")
def own_tvs(username: _Username, near: bool = False) -> Response:
    """The person's TVs; *near* says Play on is open, as the bar on every page, which reads this
    too, is not."""
    try:
        shown = control.list_tvs(get_db(), username, near=near)
    except control.TvError as exc:
        return _answer(exc)
    return respond_ok({"tvs": shown})


@router.get("/api/tvs/all")
def all_tvs(admin: Annotated[str, Depends(get_current_admin)]) -> Response:
    """Every TV, for its name and owner; what plays on it is its owner's alone."""
    limited = _limited(_READ_LIMITER, admin)
    if limited is not None:
        return limited
    players = get_players()
    every = repo.every(get_db())
    return respond_ok(
        {
            "tvs": [
                {
                    "id": held.id,
                    "kind": held.kind,
                    "name": held.name,
                    "owner": held.owner,
                    "people": repo.people(get_db(), held.id),
                    "avatars": _avatars(held),
                    "paired_at": held.paired_at,
                    "last_seen_at": held.last_seen_at,
                    "on": players.is_on(held.token_hash or ""),
                    "playing": players.is_playing(held.token_hash or ""),
                }
                for held in every
            ]
        }
    )


@router.get("/api/tvs/{tv_id}")
def own_tv(tv_id: _TvId, username: _Username) -> Response:
    limited = _limited(_READ_LIMITER, username)
    if limited is not None:
        return limited
    held = _own(username, tv_id)
    if isinstance(held, Response):
        return held
    get_players().phone_seen(held.token_hash or "")
    shown = _shown(held)
    _carry_out(get_players())
    return respond_ok({"tv": shown})


@images.get("/api/tvs/{tv_id}/chapter/{rating_key}/{n}.jpg")
def tv_chapter(
    request: Request, tv_id: _TvId, rating_key: str, n: str, username: _Username
) -> Response:
    """The picture of chapter ``n`` of the title that plays on the person's TV, for its remote."""
    held = _own(username, tv_id)
    if isinstance(held, Response):
        return held
    if not get_players().plays(held.token_hash or "", rating_key):
        return _not_found()
    return chapter_picture(request, rating_key, n, username)


def _own_or_admins(username: str, tv_id: _TvId) -> repo.Tv | None:
    held = repo.find(get_db(), tv_id)
    if held is None:
        return None
    if repo.is_member(get_db(), held.id, username) or get_user_role(get_db(), username) == "admin":
        return held
    return None


@router.patch("/api/tvs/{tv_id}")
def rename_tv(request: Request, tv_id: _TvId, body: _NameBody, username: _Username) -> Response:
    _session(request, username)
    limited = _limited(_CHANGE_LIMITER, username)
    if limited is not None:
        return limited
    held = _own_or_admins(username, tv_id)
    if held is None:
        return _not_found()
    if not repo.is_member(get_db(), held.id, username):
        refused = touch_refusal(request, username)
        if refused is not None:
            return refused
    if not repo.rename(get_db(), held, body.name, username=username):
        return _not_found()
    return respond_ok({"tv": {"id": tv_id, "name": body.name}})


@router.delete("/api/tvs/{tv_id}")
def remove_tv(request: Request, tv_id: _TvId, username: _Username) -> Response:
    limited = _limited(_CHANGE_LIMITER, username)
    if limited is not None:
        return limited
    held = _own_or_admins(username, tv_id)
    if held is None:
        return _not_found()
    everyone = request.query_params.get("everyone") == "1"
    is_admin = get_user_role(get_db(), username) == "admin"
    if everyone and not is_admin:
        return respond_err("forbidden", status=403)
    # Taking everyone off a TV reaches other people, even on the admin's own.
    if everyone or not repo.is_member(get_db(), held.id, username):
        refused = touch_refusal(request, username)
        if refused is not None:
            return refused
    if everyone:
        _unpair(request, held, actor=username)
        return respond_ok()
    # The last of them unpairs it for good; an admin may unpair any TV. A viewer whose leave
    # lost a race to another's is no longer a member, and must leave the TV standing.
    left = _leave(request, held, username, actor=username)
    if left == "last" or (left == "not_member" and is_admin):
        _unpair(request, held, actor=username)
    return respond_ok()


@router.delete("/api/tvs/{tv_id}/people/{person}")
def remove_person(
    request: Request,
    tv_id: _TvId,
    person: Annotated[str, Path(max_length=64)],
    admin: Annotated[str, Depends(get_current_admin)],
) -> Response:
    """Unpair one of the people a TV is paired with; the others keep it."""
    limited = _limited(_CHANGE_LIMITER, admin)
    if limited is not None:
        return limited
    held = repo.find(get_db(), tv_id)
    if held is None or not repo.is_member(get_db(), tv_id, person):
        return _not_found()
    if _leave(request, held, person, actor=admin) == "last":
        _unpair(request, held, actor=admin)
    return respond_ok()


def _leave(request: Request, held: repo.Tv, username: str, *, actor: str) -> repo.LeaveOutcome:
    """Unpair *held* from *username* alone, and end what of theirs plays on it; "last" where
    nobody else is paired with it, "not_member" where they are no longer one of its people."""
    outcome = repo.leave(get_db(), held, username, actor=actor, ip=get_client_ip(request))
    if outcome != "left":
        return outcome
    players, key = get_players(), held.token_hash or ""
    stopped: str | None = None
    with contextlib.suppress(NotPlaying, Stale):
        play = players.current(key)
        if play.user == username:
            players.stop(key, play.id, by=actor)
            stopped = play.about.get("title")
    _carry_out(players)
    user_id = find_user_id(get_db(), username)
    if user_id is not None:
        removed = actor != username
        about = _removal(actor if removed else None, held, stopped)
        players.mark_gone(user_id, held.id, "removed" if removed else "left", about)
    return "left"


def _unpair(request: Request, held: repo.Tv, *, actor: str) -> None:
    if not repo.remove(get_db(), held, actor=actor, ip=get_client_ip(request)):
        return
    players = get_players()
    players.forget(held.token_hash or "", "unpaired", held.id)
    _carry_out(players)


@router.post("/api/tvs/{tv_id}/play")
def play_on_tv(request: Request, tv_id: _TvId, body: _PlayBody, username: _Username) -> Response:
    session_hash = _session(request, username)
    try:
        shown = control.play(
            get_db(),
            request.app.state.config,
            username,
            tv_id,
            body.rating_key,
            confirm=body.confirm,
            client_ip=get_client_ip(request),
            origin=None,
            quality=body.quality,
            subtitle=body.subtitle,
            autoplay=body.autoplay,
            position_s=body.position_s,
            asked_s=body.asked_s,
            over=body.over,
            after=body.after,
            asked_by=session_hash,
        )
    except control.TvError as exc:
        return _answer(exc)
    return respond_ok({"tv": shown})


def _answer(exc: control.TvError) -> Response:
    """The answer a refusal to steer a TV is."""
    answer = respond_err(exc.code, status=exc.status, **exc.extra)
    answer.headers.update(exc.headers)
    return answer


def _not_behind_saved(
    held: repo.Tv, username: str, rating_key: str, start_s: float | None
) -> float | None:
    """Where a phone's start goes on from: never far behind the place saved last.

    A phone that slept through what the TV played asks for where it last heard the TV was; 0, from
    the start, and None, the saved place, are chosen.
    """
    if not start_s:
        return start_s
    saved = get_progress(get_db(), username, [rating_key]).get(rating_key)
    if saved is None or not resumable(saved) or saved.position_s - start_s <= _BEHIND_SAVED_S:
        return start_s
    logger.info(
        "tv %d: a start of %s at %.0fs goes on from the saved %.0fs",
        held.id,
        rating_key,
        start_s,
        saved.position_s,
    )
    return saved.position_s


def _title_key(about: Mapping[str, Any], rating_key: str) -> str:
    """What names the title a play is of for those who watch it together: the show an episode is
    of, as its progress has it, or the movie."""
    show = about.get("show_ref")
    return show.removeprefix("show-") if isinstance(show, str) and show else rating_key


def _watching_with(held: repo.Tv, person: str, title: str) -> list[str]:
    """The names of those of the TV's people who watch the title with *person*."""
    return [name for _, name in together.partners_on_tv(get_db(), held.id, person, title)]


def _others_play(held: repo.Tv, username: str) -> dict[str, Any] | None:
    """Who else is watching what on a TV paired with several people, where that is on."""
    try:
        play = get_players().current(held.token_hash or "")
    except NotPlaying:
        return None
    if play.user == username or play.state in ("ended", "failed", "still"):
        return None
    watching = _watching_with(held, play.user, _title_key(play.about, play.rating_key))
    return {
        "by": play.user,
        "title": play.about.get("title"),
        # Whoever else watches it with them: it is theirs too that would be stopped.
        "together": [name for name in watching if name != username],
    }


@router.post("/api/tvs/{tv_id}/commands")
def command_tv(request: Request, tv_id: _TvId, body: _CommandBody, username: _Username) -> Response:
    session_hash = _session(request, username)
    # An explicit null clears the TV's own subtitle choice; leaving it out is refused.
    absent = body.kind == "subtitles" and "subtitle" not in body.model_fields_set
    values = {
        "seek": body.position_s,
        "volume": body.level,
        "mute": body.muted,
        "quality": body.quality,
        "subtitles": control.UNSET if absent else body.subtitle,
        "loud": body.reduce_loud,
    }
    try:
        sent = control.command(
            get_db(),
            request.app.state.config,
            username,
            tv_id,
            body.kind,
            value=values.get(body.kind),
            client_ip=get_client_ip(request),
            play_id=body.play_id,
            audio=body.audio,
            asked_by=session_hash,
        )
    except control.TvError as exc:
        return _answer(exc)
    return respond_ok({"id": sent.id, "tv": sent.tv})


def _watched_with(held: repo.Tv, play_id: str, person: str) -> tuple[Play, int] | Response:
    """What plays on the TV and the id of *person*, one of its people who is not the play's own;
    the refusal otherwise."""
    try:
        play = get_players().current(held.token_hash or "", play_id)
    except (NotPlaying, Stale) as exc:
        return _refusal(exc)
    people = {name: user_id for user_id, name in repo.members(get_db(), held.id)}
    if play.state == "failed" or play.user not in people:
        return _refusal(NotPlaying())
    if person not in people or person == play.user:
        return _not_found()
    return play, people[person]


def _give_place(play: Play, person: str) -> None:
    """Save where *play* is as *person*'s place, who watches it from now.

    Only where the TV itself has said it is: where it was asked to start, or to seek to and has not
    yet, is a phone's word, and nobody's phone puts a place in another person's account.
    """
    if play.stream_id is None or not play.reported:
        return
    try:
        stream = get_stream_manager().peek(play.stream_id, play.user)
        save_for_other(stream, person, play.position_s, 0.0, joining=True)
    except StreamGone:
        return
    except sqlite3.Error:
        # They are watching it together all the same: the play's next save is theirs too.
        logger.warning("tv: could not save a place for someone watching too", exc_info=True)


@router.post("/api/tvs/{tv_id}/together")
def watch_together(
    request: Request, tv_id: _TvId, body: _TogetherBody, username: _Username
) -> Response:
    """Have one of the TV's people watch what plays on it with its person, or no longer.

    The play's person may say so of anyone the TV is paired with, and anyone of themselves: all
    of them can see what plays on it as it is. It holds for the title, a show or a movie, on every
    TV the two are paired with, until one of them ends it.
    """
    _session(request, username)
    limited = _limited(_CHANGE_LIMITER, username)
    if limited is not None:
        return limited
    held = _own(username, tv_id)
    if isinstance(held, Response):
        return held
    get_players().phone_seen(held.token_hash or "")
    found = _watched_with(held, body.play_id, body.person)
    if isinstance(found, Response):
        return found
    play, person_id = found
    if username not in (play.user, body.person):
        return respond_err("not_yours", status=403)
    conn = get_db()
    title = _title_key(play.about, play.rating_key)
    if body.on:
        changed = together.add(conn, play.user, person_id, title, now_utc())
        if changed:
            _give_place(play, body.person)
    else:
        changed = together.remove(conn, play.user, person_id, title)
    # Two who say the same at once change it once, and history says it once.
    if changed:
        security_event(
            conn,
            event="tv.together" if body.on else "tv.together_ended",
            actor=username,
            ip=get_client_ip(request),
            detail={
                "device": held.name,
                "user": body.person,
                "with": play.user,
                "title": play.about.get("title"),
            },
        )
    return respond_ok({"tv": _shown(held)})


def _change_quality(
    request: Request,
    held: repo.Tv,
    play_id: str | None,
    quality: TvQuality,
    asker: str,
    asked_by: str | None = None,
) -> int | Response:
    """Start what plays again at *quality*, which the TV keeps as *asker*'s choice."""
    repo.set_quality(get_db(), held.id, asker, quality)
    if quality == ORIGINAL:
        _try_original_again(held.token_hash or "")
    return _change_play(
        request,
        held,
        play_id,
        # A pick starts afresh: the step an automatic play was on is not the pick's.
        lambda play: replace(play.choice, quality=quality, step=None, adapt_run=None),
        asked_by=asked_by,
        asker=asker,
    )


def _change_loud(
    request: Request, held: repo.Tv, play_id: str, on: bool, asker: str, asked_by: str | None
) -> int | Response:
    """Turn Reduce loud sounds *on* or off for whoever plays *play_id* on the TV, and start it again
    where it is: anyone who steers the TV may, for the person of what plays on it and nobody else.
    """
    players, key, conn = get_players(), held.token_hash or "", get_db()
    try:
        play = players.current(key, play_id)
    except (NotPlaying, Stale) as exc:
        return _refusal(exc)
    # As a restart is refused: nothing is changed for a play that would not start again.
    if play.state in ("ended", "upnext", "still") or not repo.is_paired(conn, key, play.user):
        return _refusal(NotPlaying())
    had = track_choices.reduces_loud(conn, play.user)
    if had != on:
        track_choices.set_reduces_loud(conn, play.user, on)
    # A play that already levels as asked is not started again: its id is None.
    done: int | Response = respond_ok({"id": None, "tv": _shown(held)})
    if play.reduce_loud != on:

        def undo() -> None:
            track_choices.set_reduces_loud(conn, play.user, had)

        done = _change_play(
            request,
            held,
            play.id,
            lambda was: was.choice,
            asked_by=asked_by,
            asker=asker,
            undo=undo,
        )
        if isinstance(done, Response):
            # Refused before the restart was tried, too: the setting stays as it was.
            undo()
            return done
    if had != on:
        logger.info(
            "tv %d: %s turned Reduce loud sounds %s for %s",
            held.id,
            asker,
            "on" if on else "off",
            play.user,
        )
    return done


def _run(
    request: Request, held: repo.Tv, body: _Command, asked_by: str | None, asker: str
) -> int | Response:
    missing = respond_err("invalid", status=422)
    if body.kind == "quality":
        if body.quality is None:
            return missing
        return _change_quality(request, held, body.play_id, body.quality, asker, asked_by)
    if body.kind == "loud":
        if body.reduce_loud is None or body.play_id is None:
            return missing
        return _change_loud(request, held, body.play_id, body.reduce_loud, asker, asked_by)
    if body.kind == "subtitles":
        # An explicit null clears the TV's own choice, so the person's stored one plays again.
        if "subtitle" not in body.model_fields_set:
            return missing
        audio = body.audio
        return _change_play(
            request,
            held,
            body.play_id,
            lambda play: (
                _phone_subtitles(play, body.subtitle)
                if audio is None
                else replace(play.choice, subtitle=body.subtitle, audio=audio)
            ),
            asked_by=asked_by,
            asker=asker,
        )
    if body.kind in ("next", "again", "cancel", "stop"):
        return _carry_on(
            request, held, body.kind, body.play_id, pressed=True, asked_by=asked_by, asker=asker
        )
    args: dict[str, Any] = {}
    if body.kind == "seek":
        args = {"position_s": body.position_s}
    elif body.kind == "volume":
        args = {"level": body.level}
    elif body.kind == "mute":
        args = {"muted": body.muted}
    if None in args.values():
        return missing
    try:
        sent = get_players().send(
            held.token_hash or "",
            body.kind,
            body.play_id,
            by=asker,
            **args,
        )
    except (NotPlaying, Stale, TvOff) as exc:
        return _refusal(exc)
    _note_resume(get_players(), held.token_hash or "")
    return sent


class _SearchText(_Body):
    text: Annotated[str, Field(max_length=200)]


_SearchBody = Annotated[_SearchText, Depends(_read(_SearchText))]


@router.post("/api/tvs/{tv_id}/search")
def search_on_tv(
    request: Request, tv_id: _TvId, body: _SearchBody, username: _Username
) -> Response:
    """Type the search a TV asks its phones for."""
    _session(request, username)
    limited = _limited(_COMMAND_LIMITER, username)
    if limited is not None:
        return limited
    held = _own(username, tv_id)
    if isinstance(held, Response):
        return held
    if not body.text.isprintable():
        return respond_err("invalid", status=422)
    if not get_players().type_search(held.token_hash or "", body.text):
        return respond_err("not_asked", status=409)
    return respond_ok()


# ── the TV's own app ──
#
# Each takes the TV's token alone. Those that act as a person take them from `device_viewer`, the
# one way a device route gets a person.

_DeviceTv = Annotated[repo.Tv | Response, Depends(device_tv)]
_DeviceViewer = Annotated[Viewer | Response, Depends(device_viewer)]
_Audio = Annotated[str, Field(pattern=r"^[0-9]{1,18}$")]


class _Chosen(_Body):
    user_id: int = Field(ge=1, le=2**53)


class _DevicePlay(_Body):
    rating_key: str = Field(pattern=r"^[0-9]{1,18}$")
    #: None goes on from the saved place, 0 plays from the start.
    position_s: _Seconds | None = None
    #: None plays the quality the person last chose on the TV.
    quality: TvQuality | None = None
    audio: _Audio | None = None
    subtitle: _Subtitle | None = None
    #: Whether to end what someone else plays on the TV.
    confirm: bool = False


class _Tracks(_Body):
    play_id: _PlayId
    #: A field left out keeps what plays; a null subtitle plays the person's choice for the title.
    audio: _Audio | None = None
    subtitle: _Subtitle | None = None
    #: Sent alone: the quality to play at, kept as the person's on this TV, as from their phone.
    quality: TvQuality | None = None


class _Settings(_Body):
    auto_skip: StrictBool | None = None
    reduce_loud: StrictBool | None = None
    #: Of the TV, for whoever watches on it: off plays SDR pictures and stereo sound.
    hdr_surround: StrictBool | None = None


class _SearchAsk(_Body):
    on: bool
    text: Annotated[str, Field(max_length=200)] = ""
    #: Words typed on the TV itself while it asks, for its phones to show: they change only the
    #: words, and never ask anew.
    typed: bool = False


_ChosenBody = Annotated[_Chosen, Depends(_read(_Chosen))]
_DevicePlayBody = Annotated[_DevicePlay, Depends(_read(_DevicePlay))]
_TracksBody = Annotated[_Tracks, Depends(_read(_Tracks))]
_SettingsBody = Annotated[_Settings, Depends(_read(_Settings))]
_SearchAskBody = Annotated[_SearchAsk, Depends(_read(_SearchAsk))]


def _has_ai_key(request: Request) -> bool:
    return key_state(get_db(), request.app.state.config.secret_key) != "no_key"


def _me(held: repo.Tv, request: Request) -> dict[str, Any]:
    conn = get_db()
    shown = _avatars(held, device=True)
    people = [
        {"id": user_id, "name": name, "avatar": shown.get(name)}
        for user_id, name in repo.members(conn, held.id)
    ]
    return {
        "id": held.id,
        "name": held.name,
        "people": people,
        "viewer": _viewer_of(held),
        "capabilities": {"ai": _has_ai_key(request)},
    }


@router.get("/api/tv/device/me")
def device_me(request: Request, held: _DeviceTv) -> Response:
    """The TV's people, who of them is chosen, and what the app may offer."""
    if isinstance(held, Response):
        return held
    limited = tv_viewer.limited(tv_viewer.READS, held.token_hash or "")
    if limited is not None:
        return limited
    return respond_ok(_me(held, request))


@router.post("/api/tv/device/viewer")
def device_choose(request: Request, held: _DeviceTv, body: _ChosenBody) -> Response:
    """Choose who is watching: one of the TV's people."""
    if isinstance(held, Response):
        return held
    key = held.token_hash or ""
    limited = tv_viewer.limited(tv_viewer.READS, key)
    if limited is not None:
        return limited
    if not repo.set_viewer(get_db(), held, body.user_id):
        return respond_err("viewer_gone", status=409)
    chosen = repo.viewer(get_db(), held.id)
    if chosen is None:
        return respond_err("viewer_gone", status=409)
    viewer = Viewer(replace(held, owner=chosen[1], owner_id=chosen[0]), chosen[1], chosen[0])
    tv_viewer.audit(request, viewer, "viewer")
    return respond_ok(_me(held, request))


@router.post("/api/tv/device/play")
def device_play(request: Request, viewer: _DeviceViewer, body: _DevicePlayBody) -> Response:
    """Start a title on this TV as the person chosen on it."""
    if isinstance(viewer, Response):
        return viewer
    limited = tv_viewer.limited(tv_viewer.PLAYS, viewer.key)
    if limited is not None:
        return limited
    get_players().heard(viewer.key)
    theirs = _others_play(viewer.tv, viewer.username)
    if theirs is not None and not body.confirm:
        return respond_err("in_use", status=409, playing=True, **theirs)
    quality = body.quality or _kept_quality(viewer.tv, viewer.username)
    choice = Choice(quality=quality, subtitle=body.subtitle, audio=body.audio)
    done = _start_on(
        request,
        viewer.tv,
        body.rating_key,
        choice,
        start_s=body.position_s,
        asker=viewer.username,
        via="tv",
    )
    if isinstance(done, Response):
        return done
    # Their pairing may have ended while it started: nothing plays as someone the TV is not theirs.
    if not repo.is_paired(get_db(), viewer.key, viewer.username):
        players = get_players()
        with contextlib.suppress(NotPlaying, Stale):
            play = players.current(viewer.key)
            if play.user == viewer.username:
                players.stop(viewer.key, play.id)
        _carry_out(players)
        return respond_err("viewer_gone", status=409)
    title = None
    with contextlib.suppress(NotPlaying, Stale):
        title = get_players().current(viewer.key).about.get("title")
    tv_viewer.audit(request, viewer, "play", rating_key=body.rating_key, title=title)
    if theirs is not None:
        security_event(
            get_db(),
            event="tv.play_replaced",
            actor=viewer.username,
            ip=get_client_ip(request),
            detail={"device": viewer.tv.name, "user": theirs["by"]},
        )
    return respond_ok({"id": done})


@router.post("/api/tv/device/tracks")
def device_tracks(request: Request, viewer: _DeviceViewer, body: _TracksBody) -> Response:
    """Change the audio, subtitles or quality of what plays, from the TV.

    The chosen person's own title keeps a change of tracks for the title, as their phone would;
    anyone else's has it for this play alone.
    """
    if isinstance(viewer, Response):
        return viewer
    sent = body.model_fields_set & {"audio", "subtitle"}
    quality = "quality" in body.model_fields_set
    if quality == bool(sent) or (quality and body.quality is None):
        return respond_err("invalid", status=422)
    limited = tv_viewer.limited(tv_viewer.PLAYS, viewer.key)
    if limited is not None:
        return limited
    get_players().heard(viewer.key)
    try:
        play = get_players().current(viewer.key, body.play_id)
    except (NotPlaying, Stale) as exc:
        return _refusal(exc)
    if body.quality is not None:
        changed = _change_quality(request, viewer.tv, play.id, body.quality, viewer.username)
        return changed if isinstance(changed, Response) else respond_ok({"id": changed})
    changes = {name: getattr(body, name) for name in sent}
    done = _change_play(
        request,
        viewer.tv,
        play.id,
        lambda now: replace(now.choice, **changes),
        asker=viewer.username,
    )
    if isinstance(done, Response):
        return done
    # Kept once it plays: a choice Plex would not play would fail every start after.
    if play.user == viewer.username:
        kept = set_tracks(
            request, play.rating_key, _TrackChoice(**changes), username=viewer.username
        )
        if kept.status_code != 200:
            logger.warning(
                "tv %d: a track change plays but was not kept: %s",
                viewer.tv.id,
                kept.status_code,
            )
    return respond_ok({"id": done})


class _Step(_Body):
    play_id: _PlayId
    what: Literal["down", "up", "proven", "nohevc"]
    to: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,20}$")]
    kbps: Annotated[float, Field(ge=0, le=1e7, allow_inf_nan=False)] | None = None


_StepBody = Annotated[_Step, Depends(_read(_Step))]


def _rank(step: object) -> int:
    """Where *step* sits on the ladder, the original above all of it."""
    ids = [rung["id"] for rung in TV_LADDER]
    return ids.index(step) if step in ids else -1 if step == ORIGINAL else len(ids)


@router.post("/api/tv/device/step")
def device_step(request: Request, held: _DeviceTv, body: _StepBody) -> Response:
    """Move a play that adapts by itself to another quality, or note what the TV played smoothly.

    The person's choice is never stored: the play was asked for Automatic or Original and stays so.
    """
    if isinstance(held, Response):
        return held
    key = held.token_hash or ""
    limited = tv_viewer.limited(tv_viewer.PLAYS, key)
    if limited is not None:
        return limited
    get_players().heard(key)
    try:
        play = get_players().current(key, body.play_id)
    except (NotPlaying, Stale) as exc:
        return _refusal(exc)
    adapt = play.tracks.get("adapt")
    adapts = isinstance(adapt, dict) and play.choice.quality in ("auto", ORIGINAL)
    if body.what == "nohevc" and not adapts and play.tracks.get("hevc") is True:
        # A quality picked by hand has no ``adapt``, but a TV that cannot show HEVC must get out of it.
        repo.mark_hevc_off(get_db(), held.id, _agent(request))
        again = replace(play.choice, h264_only=True)
        done = _change_play(request, held, play.id, lambda _: again, asker=play.user)
        return done if isinstance(done, Response) else respond_ok({"id": done})
    if not isinstance(adapt, dict) or not adapts:
        return respond_err("not_adapting", status=409)
    asked, now, to = adapt.get("from"), adapt.get("step"), body.to
    if body.what in ("down", "up"):
        unknown = len(TV_LADDER)
        original_ok = to != ORIGINAL or (asked == ORIGINAL and adapt.get("original_ok") is True)
        lower = _rank(to) > _rank(now)
        if (
            _rank(to) == unknown
            or _rank(now) == unknown
            or not original_ok
            or to == now
            or lower != (body.what == "down")
        ):
            return respond_err("bad_step", status=409)
        if body.what == "down" and get_players().slow_within(key, _SLOW_FOR_S):
            logger.info("tv.step not taken tv=%d: mediaman was slow, not the line", held.id)
            return respond_err("busy", status=503)
    elif body.what == "proven" and to != now:
        return respond_err("bad_step", status=409)
    if body.what == "nohevc" and adapt.get("hevc") is not True:
        # An H.264 play has nothing to turn off: the TV is neither marked nor restarted.
        return respond_err("bad_step", status=409)
    step = (
        "tv.step tv=%d play=%s %s %s->%s kbps=%s",
        held.id,
        play.id,
        body.what,
        now,
        to,
        "null" if body.kbps is None else round(body.kbps),
    )
    conn = get_db()
    if body.what == "proven":
        logger.info(*step)
        repo.set_adapt_quality(conn, held.id, to)
        return respond_ok({"id": None})
    run = adapt.get("run") if isinstance(adapt.get("run"), str) else play.choice.adapt_run
    if body.what == "nohevc":
        repo.mark_hevc_off(conn, held.id, _agent(request))
        again = replace(play.choice, step=now, adapt_run=run, h264_only=True)
    else:
        again = replace(play.choice, step=to, adapt_run=run)
    done = _change_play(request, held, play.id, lambda _: again, asker=play.user)
    if isinstance(done, Response):
        logger.info("tv.step refused tv=%d play=%s %s %s->%s", held.id, play.id, body.what, now, to)
        return done
    logger.info(*step)
    # Remembered only once the play has moved: a refused restart leaves memory as it was.
    if body.what == "down":
        repo.set_adapt_quality(conn, held.id, to)
    return respond_ok({"id": done})


@router.post("/api/tv/device/settings")
def device_settings(
    request: Request, viewer: _DeviceViewer, body: _SettingsBody, after: BackgroundTasks
) -> Response:
    """The chosen person's TV playback settings; a field left out stays as it is."""
    if isinstance(viewer, Response):
        return viewer
    limited = tv_viewer.limited(tv_viewer.READS, viewer.key)
    if limited is not None:
        return limited
    conn = get_db()
    if body.auto_skip is not None:
        track_choices.set_skips_on_tv(conn, viewer.username, body.auto_skip)
    if body.reduce_loud is not None and body.reduce_loud != track_choices.reduces_loud(
        conn, viewer.username
    ):
        track_choices.set_reduces_loud(conn, viewer.username, body.reduce_loud)
        # Starting new Plex sessions takes a while; the answer does not wait for them.
        after.add_task(restart_for_loud, request, viewer.username)
    if body.hdr_surround is not None:
        repo.set_hdr_surround(conn, viewer.tv.id, body.hdr_surround)
        # A start before the TV next tells what it decodes is sent as the switch now says.
        told = get_players().decodes(viewer.key)
        if told is not None and not body.hdr_surround:
            get_players().note_decodes(viewer.key, _switched(told, False))
    return respond_ok(
        {
            "hdr_surround": repo.hdr_surround(conn, viewer.tv.id),
            "auto_skip": track_choices.skips_on_tv(conn, viewer.username),
            "reduce_loud": track_choices.reduces_loud(conn, viewer.username),
            "loud_available": plex_stream.loud_available(),
        }
    )


@router.post("/api/tv/device/search-ask")
def device_search_ask(held: _DeviceTv, body: _SearchAskBody) -> Response:
    """Ask the TV's phones to type its search, or stop asking."""
    if isinstance(held, Response):
        return held
    key = held.token_hash or ""
    limited = tv_viewer.limited(tv_viewer.READS, key)
    if limited is not None:
        return limited
    if not body.text.isprintable():
        return respond_err("invalid", status=422)
    if body.typed:
        if not body.on or not get_players().type_search(key, body.text):
            return respond_err("not_asked", status=409)
        return respond_ok({"search_asked": True})
    get_players().ask_search(key, body.on, body.text)
    return respond_ok({"search_asked": body.on})


def _img_tv(tv_id: int, kind: str, ref: str, k: str, secret_key: str) -> repo.Tv | None:
    """The TV a picture's address was given to, where it names a picture that TV was told of."""
    if kind not in tv_viewer.IMG_KINDS or len(k) != 32:
        return None
    plex = kind in ("plex", "plex-art")
    if plex and not (ref.isascii() and ref.isdigit() and len(ref) <= 18):
        return None
    if not plex and not is_tmdb_image(kind.removeprefix("tmdb-"), ref):
        return None
    held = repo.find(get_db(), tv_id)
    if held is None or held.token_hash is None:
        return None
    wanted = tv_viewer.img_key(secret_key, held.token_hash, kind, ref)
    if not hmac.compare_digest(k.encode(), wanted.encode()):
        return None
    # Addresses are given to the person chosen on the TV: none is served once they have left it.
    return held if repo.viewer(get_db(), held.id) is not None else None


# A TV's pictures are the same for everyone, and a shared cache may keep them, but for a day at most:
# unpairing ends the TV's key in their address, but a copy kept on the way is served till it expires.
# A TMDB file's name changes with it.
_IMG_CACHE = "public, max-age=86400, s-maxage=86400"
_TMDB_IMG_CACHE = "public, max-age=2592000, s-maxage=86400, immutable"
_MISSING_IMG_CACHE = "public, max-age=300"
# A title Plex has just been given may have its pictures a moment later.
_MISSING_PLEX_IMG_CACHE = "public, max-age=30"


def _plex_art(request: Request, rating_key: str, w: str | None) -> Response:
    """The wide backdrop Plex holds for a title of the scanned libraries, at the narrowest width
    that covers *w*; a plain 404 else."""
    conn = get_db()
    if not is_poster_key_allowed(conn, scanned_library_ids(conn), rating_key):
        return Response(status_code=404)
    width = snap_width(w, _TV_ART_WIDTHS, ART_WIDTH)
    art = _serve_art(request.app.state.config, rating_key, "private", width)
    return art if art is not None else Response(status_code=404)


@images.get("/api/tv/device/img/{tv_id}/{kind}/{ref}")
async def device_img(
    request: Request, tv_id: _TvId, kind: str, ref: str, k: str = "", w: str | None = None
) -> Response:
    """A poster, backdrop or face, for the one TV its address was made for; a Plex poster, still
    or backdrop at the width *w* covers, which the address carries outside its key."""
    secret = request.app.state.config.secret_key
    held = await run_in_threadpool(_img_tv, tv_id, kind, ref, k, secret)
    if held is None:
        return _refused(request)
    limited = tv_viewer.limited(tv_viewer.IMAGES, str(held.id))
    if limited is not None:
        return limited
    if kind == "plex":
        # Plex's poster limit is counted for this TV alone, never against a person's phone: the
        # leading space keeps the key apart from every username, which is stripped.
        answer = await run_in_threadpool(api_watch_thumb, request, ref, f" tv:{held.id}", w)
    elif kind == "plex-art":
        answer = await run_in_threadpool(_plex_art, request, ref, w)
    else:
        answer = await tmdb_image_response(kind.removeprefix("tmdb-"), ref, lambda: True)
    if answer.status_code == 200:
        # A wider copy stands in, uncached, until Plex has sized the picture.
        if "no-cache" not in answer.headers.get("Cache-Control", ""):
            answer.headers["Cache-Control"] = (
                _IMG_CACHE if kind.startswith("plex") else _TMDB_IMG_CACHE
            )
    elif answer.status_code == 404:
        answer.headers["Cache-Control"] = (
            _MISSING_PLEX_IMG_CACHE if kind.startswith("plex") else _MISSING_IMG_CACHE
        )
    else:
        answer.headers["Cache-Control"] = "no-store"
        if answer.status_code == 503:
            answer.headers.setdefault("Retry-After", str(math.ceil(disk_cache.BACKOFF_S)))
    return answer
