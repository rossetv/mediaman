"""What plays on each paired TV, in memory: the TV's reports, and the commands it has yet to take.

Nothing here waits for anything. A change that leaves a place to save or a stream to end is put
aside as a `Left`, which the caller carries out with ``drain``.
"""

from __future__ import annotations

import itertools
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from mediaman.domain.library.metadata.plex_quality import Decodes

#: A TV that polls this rarely has stopped answering.
ANSWER_SECONDS = 10.0
#: A play goes on if its TV answers again within this.
HOLD_SECONDS = 120.0
COUNTDOWN_SECONDS = 10.0
#: "Are you still watching?" after so many episodes that began by themselves, or so long without a
#: sign of anybody, and how long it waits for the answer.
ASK_AFTER_EPISODES = 3
ASK_AFTER_SECONDS = 2 * 3600.0
STILL_SECONDS = 600.0
#: How long after its person asked for a play their remote asks whom they watch it with.
WITH_ASK_SECONDS = 120.0
#: With this much of an episode left, what follows it is looked up once more.
LOOK_AGAIN_S = 180.0
#: A look that cannot tell, as while the engine starts, is asked again, this far apart and no
#: more times than this.
NEAR_LOOKS_APART_S = 20.0
NEAR_LOOKS = 6
SAVE_SECONDS = 10.0
#: How often where a play got to is kept where a restart finds it.
NOTE_SECONDS = 5.0
#: A report this far from the place last kept is a jump, kept at once.
JUMP_SECONDS = 15.0
#: How long after a start of a lost play, by itself, failed the next may be tried: doubled at each
#: failure, up to the most; and how long after the first try it is given up.
RESUME_WAIT_SECONDS = 3.0
RESUME_WAIT_MOST_SECONDS = 60.0
RESUME_WINDOW_SECONDS = 1800.0
#: How long someone whose TV was taken over or unpaired while it played is told so.
GONE_KEEP_SECONDS = 600.0
_FORGET_SECONDS = 3600.0
#: How long "type on your phone" stays asked for after it was asked, or last typed into.
SEARCH_SECONDS = 120.0
#: How long after a phone last asked about a TV it counts as having its remote open.
PHONE_SECONDS = 10.0

#: A play in these states has nothing left to go on with.
_OVER = frozenset({"ended", "upnext", "still", "failed"})

NextState = Literal["next", "end", "unknown"]
#: The TV's own word on what it does.
Reported = Literal["loading", "playing", "paused", "buffering", "ended", "error"]
#: Why the TV gave up on a stream, where it was not for the picture: the stream stopped coming,
#: or none of it came.
Broke = Literal["cut_off", "not_coming"]
Kind = Literal["play", "pause", "seek", "volume", "mute", "stop", "load"]
#: Whether a lost play may be started again now: "claimed" it may; "busy", something plays or
#: starts already; "later", only after a wait; "spent", it was tried for too long.
Claim = Literal["claimed", "busy", "later", "spent"]
#: Whether a lost play may start again by itself: "free" it may; "starting", a start of a lost play
#: waits on Plex for its stream; "started", one of this play has its stream; "taken", it may not.
Pickup = Literal["free", "starting", "started", "taken"]

#: A newer command takes the place of these, where the TV has not taken them yet.
_REPLACES: dict[str, frozenset[str]] = {
    "play": frozenset({"play", "pause"}),
    "pause": frozenset({"play", "pause"}),
    "seek": frozenset({"seek"}),
    "volume": frozenset({"volume"}),
    "mute": frozenset({"mute"}),
}


class NotPlaying(Exception):
    """Nothing plays on the TV that the command could be for."""


class Stale(Exception):
    """What plays on the TV is no longer what was asked about."""


class TvOff(Exception):
    """The TV does not answer."""


@dataclass(frozen=True)
class Left:
    """A place to save and, with *end*, a stream to end.

    Someone made since may have the name of a person who was removed: the id tells them apart.
    """

    user: str
    stream_id: str
    #: None until the TV has said where it is.
    position_s: float | None
    played_s: float
    end: bool
    user_id: int
    #: The TV it played on, by the hash of its token: not part of what tells two places apart.
    tv: str = field(default="", compare=False)
    #: Whether the TV said so of this play itself, rather than the place being the one it was sent
    #: to start from.
    reported: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Report:
    play_id: str
    state: Reported
    position_s: float
    played_s: float
    volume: float
    muted: bool
    can_volume: bool
    #: With an end: the TV has counted down to the next episode itself, over the last credits.
    counted: bool = False
    #: With an error: why, where it was the stream and not the picture.
    error: Broke | None = None


@dataclass(frozen=True)
class Choice:
    """How a title was asked to be played."""

    quality: str = "auto"
    #: As ``POST /api/cast/stream`` takes it.
    subtitle: str | None = None
    autoplay: bool = True
    #: As ``POST /api/cast/stream`` takes it; None for the person's choice for the title.
    audio: str | None = None
    #: The ladder step, or "original", a play adapting by itself is on; None when not adapting.
    step: str | None = None
    #: Kept across the automatic step restarts of one play.
    adapt_run: str | None = None
    #: This play must not use HEVC.
    h264_only: bool = False


@dataclass
class Play:
    user: str
    user_id: int
    rating_key: str
    #: The title's own fields, as both screens show them.
    about: Mapping[str, Any]
    choice: Choice
    start_s: float
    played_s: float
    #: When its person asked for it.
    asked: float
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    #: Whether the TV is to load it paused.
    paused: bool = False
    #: Whether a paused TV took this stream by itself, the last having ended, and has not played
    #: since.
    renewed: bool = False
    state: str = "starting"
    position_s: float = 0.0
    reported_at: float = 0.0
    #: Whether the TV has said where it is.
    placed: bool = False
    #: Whether the TV has said so of this play itself: a start again from where the play before it
    #: was sent is placed before the TV says anything of it.
    reported: bool = False
    saved_at: float = 0.0
    #: The ticket is in it.
    url: str | None = field(default=None, repr=False)
    stream_id: str | None = None
    tracks: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None
    next_state: NextState = "unknown"
    next_item: Mapping[str, Any] | None = None
    #: The words for an episode missing before what follows; nothing then follows by itself.
    missing: str | None = None
    #: Whether the last look could not tell whether an episode is missing.
    unsure: bool = False
    #: How often what follows was looked up once more, near the end, and when last.
    near_looks: int = 0
    near_looked_at: float = float("-inf")
    #: The episode before this one, once looked up; None for a film, the first or a special.
    previous_item: Mapping[str, Any] | None = None
    upnext_at: float | None = None
    still_at: float | None = None
    #: Who paused it from their phone or computer, while it stays paused.
    paused_by: str | None = None
    #: Whose film, and which, someone else started this over.
    replaced: Mapping[str, Any] | None = None
    #: Whether the TV jumps past intros and credits by itself, as its person chose.
    auto_skip: bool = True
    #: Whether the TV evens out loud sounds, as its person chose.
    reduce_loud: bool = False
    #: Where it was started: "tv", on the TV's own app, or "phone", from a person's device.
    via: str = "phone"
    #: A seek the TV was sent and has not taken yet: the command's id, and where to.
    sought: tuple[int, float] | None = None
    #: What a restart lost of a change of its tracks, till the TV has played it and said so:
    #: "subtitles", "audio", "subtitles_audio" or "quality".
    unchanged: str | None = None
    #: The lost play it is a start of, by the id its TV knew that play by.
    resumed: str | None = None
    #: The play a change of quality or tracks took the place of, by its id: a TV that has not yet
    #: heard of the change still knows that one.
    change_of: str | None = None
    #: The title's type in Plex: "movie" or "episode".
    kind: str = "movie"
    #: The TV it plays on, by the hash of its token, once begun.
    tv: str = ""
    #: Whether its person started it from a phone or computer just now: their remote then asks
    #: whom they watch it with.
    asks: bool = False
    #: Where its title's picture runs out, as a segment the TV asked for found: where the last
    #: segment that may hold a picture starts, and where the first that holds none starts.
    picture_ends: tuple[float, float] | None = None

    @property
    def over(self) -> bool:
        """Whether it has nothing left to go on with."""
        return self.state in _OVER

    @property
    def hidden(self) -> bool:
        """Whether it is a start of a lost play not given a stream yet, which the TV is not told
        of: should Plex fail it, the TV still holds the ticket of the lost play to ask again with."""
        return self.resumed is not None and self.state == "starting"

    @property
    def place_s(self) -> float:
        """Where the TV was last asked to be: a seek it was sent and has not taken, else where it is."""
        return self.position_s if self.sought is None else self.sought[1]


@dataclass
class _Tv:
    seen: float | None = None
    stamped: float | None = None
    play: Play | None = None
    last: dict[str, Any] | None = None
    #: The play that *last* tells of, kept apart: a play's id is not shown to all who see the TV.
    last_id: str | None = None
    commands: list[dict[str, Any]] = field(default_factory=list)
    acked: int = 0
    volume: float = 1.0
    muted: bool = False
    can_volume: bool = False
    #: Episodes that began by themselves, and the last sign of anybody.
    sitting: int = 0
    active_at: float = 0.0
    #: The play last kept where a restart finds it, and when.
    noted: str | None = None
    noted_at: float = 0.0
    noted_placed: bool = False
    noted_s: float = 0.0
    #: Whether what was kept still named the play a change took the place of.
    noted_changing: bool = False
    #: The lost play that is starting again by itself, whether a start of it is under way, how
    #: many failed, when it was first tried and when it may be tried next.
    resuming: str | None = None
    resume_held: bool = False
    resume_tries: int = 0
    resume_since: float = 0.0
    resume_after: float = 0.0
    #: What *last* and *last_id* were before the play last begun, which a start not taken puts back.
    last_before: tuple[dict[str, Any] | None, str | None] = (None, None)
    #: When a phone last asked about the TV.
    phone_at: float | None = None
    #: When mediaman was last slow to answer its poll.
    slow_at: float | None = None
    #: Since when "type on your phone" is asked for, and what was typed.
    search_at: float | None = None
    search_text: str = ""
    #: What its browser last said it decodes; None before it has said.
    decodes: Decodes | None = None
    #: The browser's own name as of its last say, which a start from a phone has no sight of.
    agent: str = ""
    #: Original was picked for it: the sort it is to forget it keeps as failing, "" for every
    #: sort, till it says it has; None when it is to forget none.
    forget_failed: str | None = None
    #: Starts under way that have not begun a play yet, by their id: the lost play each is a start
    #: of, if any; and those a Stop has called off.
    starts: dict[int, str | None] = field(default_factory=dict)
    called_off: set[int] = field(default_factory=set)


class Players:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        #: Another after a restart, which ends all that plays.
        self.boot = secrets.token_urlsafe(6)
        self._lock = threading.Lock()
        # By the hash of the TV's token, which changes when the TV is paired anew, so that nothing
        # begun before reaches it.
        self._tvs: dict[str, _Tv] = {}
        self._left: list[Left] = []
        # Plays that ended, which no restart is to start again.
        self._ended: list[str] = []
        # (person's id, TV) that was theirs -> (since when not, why, what had played).
        self._gone: dict[tuple[int, int], tuple[float, str, dict[str, Any]]] = {}
        # A TV skips ids it has had, and it outlives this process.
        self._ids = itertools.count(int(time.time() * 1000))

    def now(self) -> float:
        return self._clock()

    def drain(self) -> list[Left]:
        with self._lock:
            left, self._left = self._left, []
        return left

    def drain_ended(self) -> list[str]:
        """The plays that ended since the last call."""
        with self._lock:
            ended, self._ended = self._ended, []
        return ended

    # The methods below that take a _Tv need the lock.

    def _tv(self, token_hash: str) -> _Tv:
        now = self._clock()
        for other in self._tvs.values():
            self._settle(other)
        self._tvs = {
            key: tv
            for key, tv in self._tvs.items()
            if tv.play is not None or (tv.seen is not None and now - tv.seen < _FORGET_SECONDS)
        }
        # A TV first met, as after a restart, counts from now: the clock started long before.
        return self._tvs.setdefault(token_hash, _Tv(active_at=now))

    def _settle(self, tv: _Tv) -> None:
        """Do what the time that has passed alone decides."""
        now = self._clock()
        if tv.play is None:
            return
        if tv.seen is None or now - tv.seen > HOLD_SECONDS:
            self._close(tv, "lost")
        elif tv.play.still_at is not None and now >= tv.play.still_at + STILL_SECONDS:
            self._close(tv, "still")

    def _put_aside(self, play: Play, *, end: bool) -> None:
        if play.stream_id is None:
            return
        place = play.position_s if play.placed else None
        self._left.append(
            Left(
                play.user,
                play.stream_id,
                place,
                play.played_s,
                end,
                play.user_id,
                play.tv,
                reported=play.reported,
            )
        )
        play.saved_at = self._clock()
        if end:
            play.stream_id = play.url = None

    def _close(self, tv: _Tv, reason: str, by: str | None = None) -> None:
        if tv.play is None:
            return
        self._put_aside(tv.play, end=True)
        # A start of a lost play the TV dropped keeps its record, for that play's to be put back.
        if not (reason == "lost" and tv.play.hidden):
            self._ended.append(tv.play.id)
        tv.last = {"reason": reason, **_summary(tv.play), "by": tv.play.user, "stopped_by": by}
        tv.last_id = tv.play.id
        tv.play = None
        tv.commands = []

    def _command(self, tv: _Tv, kind: Kind, **args: Any) -> int:
        replaced = _REPLACES.get(kind)
        tv.commands = (
            [c for c in tv.commands if c["kind"] not in replaced] if replaced is not None else []
        )
        command_id = next(self._ids)
        tv.commands.append({"id": command_id, "kind": kind, **args})
        return command_id

    def _answers(self, tv: _Tv) -> bool:
        return tv.seen is not None and self._clock() - tv.seen <= ANSWER_SECONDS

    def _current(self, tv: _Tv, play_id: str | None) -> Play:
        """What plays; raises unless it is *play_id*, where that is given."""
        if tv.play is None:
            raise NotPlaying("nothing plays")
        if play_id is not None and tv.play.id != play_id:
            raise Stale("something else plays")
        return tv.play

    # ── the TV ──

    def poll(
        self, token_hash: str, *, ack: int, active: bool, report: Report | None
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Take in what the TV says; return what it is to play, and the commands it has not had."""
        with self._lock:
            tv = self._tv(token_hash)
            now = tv.seen = self._clock()
            tv.acked = max(tv.acked, ack)
            tv.commands = [c for c in tv.commands if c["id"] > ack]
            if active:
                tv.sitting, tv.active_at = 0, now
            if report is not None:
                self._report(tv, report)
            if tv.play is None:
                return None, list(tv.commands)
            if tv.play.hidden:
                return None, []
            play = tv.play
            art = f"/api/tv/device/art/{play.id}"
            shown = self._shown(play) | {
                "rating_key": play.rating_key,
                "quality": play.choice.quality,
                "url": play.url,
                "art_url": art,
                "start_s": play.start_s,
                "paused": play.paused,
                **play.tracks,
                "adapt": play.tracks.get("adapt"),
            }
            return shown, list(tv.commands)

    def _report(self, tv: _Tv, report: Report) -> None:
        tv.volume, tv.muted, tv.can_volume = report.volume, report.muted, report.can_volume
        play, now = tv.play, self._clock()
        if play is None or play.id != report.play_id or play.url is None:
            return
        if play.picture_ends is not None and _ran_out(play.picture_ends, report):
            # Played to where the picture runs out, the TV is at the title's end, whatever it says.
            play.position_s, play.placed, play.reported_at = report.position_s, True, now
            play.played_s = max(play.played_s, report.played_s)
            self._at_end(tv, play)
            return
        if report.state == "error":
            self._put_aside(play, end=True)
            play.state, play.error = "failed", report.error or "tv"
            return
        was = play.state
        if report.state != "loading":
            # Not before the TV says where it is: its place till then is from before the seek.
            if play.sought is not None and tv.acked >= play.sought[0]:
                play.sought = None
            play.position_s, play.placed, play.reported_at = report.position_s, True, now
            play.reported = True
            play.played_s = max(play.played_s, report.played_s)
        if report.state == "ended":
            self._at_end(tv, play, counted=report.counted)
            return
        play.state = report.state
        if was == "paused" and play.state == "playing":
            play.paused_by = None
        if play.state == "playing":
            play.paused = play.renewed = False
            play.unchanged = None
        paused = report.state == "paused" and was != "paused"
        if paused or (report.state == "playing" and now - play.saved_at >= SAVE_SECONDS):
            self._put_aside(play, end=False)

    def _at_end(self, tv: _Tv, play: Play, *, counted: bool = False) -> None:
        self._put_aside(play, end=True)
        now = self._clock()
        if play.next_state == "end":
            play.state = "ended"
            self._ended.append(play.id)
        elif play.missing:
            # Not among the ended: a restart brings the card back.
            play.state, play.upnext_at = "upnext", None
        elif tv.sitting >= ASK_AFTER_EPISODES or now - tv.active_at >= ASK_AFTER_SECONDS:
            play.state, play.still_at = "still", now
        else:
            play.state = "upnext"
            # A countdown the TV has shown already is not shown again.
            wait = 0.0 if counted else COUNTDOWN_SECONDS
            play.upnext_at = now + wait if play.choice.autoplay else None

    def stream_gone(self, token_hash: str, play_id: str, *, moved: bool) -> None:
        """The play's stream ended under the TV; with *moved*, its person plays the title elsewhere."""
        with self._lock:
            tv = self._tv(token_hash)
            play = tv.play
            if play is None or play.id != play_id or play.stream_id is None:
                return
            if moved:
                self._close(tv, "moved")
            elif play.renewed:
                # Paused and alone for as long as two streams last.
                self._close(tv, "still")
            else:
                self._put_aside(play, end=True)
                play.state, play.error = "failed", "gone"

    def at_end(self, token_hash: str, play_id: str) -> None:
        """*play_id*, begun where it had ended already, is at its end, given no stream."""
        with self._lock:
            tv = self._tv(token_hash)
            if tv.play is not None and tv.play.id == play_id:
                self._at_end(tv, tv.play)

    def picture_ends(self, stream_id: str, last_s: float, first_s: float) -> None:
        """A TV asked for a segment of *stream_id* that holds no picture, starting at *first_s*,
        the one before it starting at *last_s*: its play ends once the TV gets there."""
        with self._lock:
            for tv in self._tvs.values():
                play = tv.play
                if play is None or play.stream_id != stream_id:
                    continue
                if play.picture_ends is None or first_s < play.picture_ends[1]:
                    play.picture_ends = (last_s, first_s)

    def stream(self, token_hash: str) -> tuple[str, str, str] | None:
        """The play, stream and person of what plays on the TV."""
        with self._lock:
            play = self._tv(token_hash).play
            if play is None or play.stream_id is None:
                return None
            return play.id, play.stream_id, play.user

    def due_stamp(self, token_hash: str) -> bool:
        """Whether the TV was not marked as seen in the database for a minute; counts as marked."""
        with self._lock:
            tv, now = self._tv(token_hash), self._clock()
            if tv.stamped is not None and now - tv.stamped < 60:
                return False
            tv.stamped = now
            return True

    def holds(self, token_hash: str, play_id: str) -> bool:
        """Whether the play goes on, as far as its TV is concerned."""
        with self._lock:
            play = self._tv(token_hash).play
            return play is not None and play.id == play_id

    def dropped(self, token_hash: str, play_id: str) -> bool:
        """Whether *play_id* was the last to play on the TV, dropped as the TV stopped answering."""
        with self._lock:
            tv = self._tv(token_hash)
            last = tv.last or {}
            return tv.play is None and tv.last_id == play_id and last.get("reason") == "lost"

    def art(self, play_id: str) -> tuple[str, str, bool] | None:
        """The person and the title of a play, and whether it is an episode."""
        with self._lock:
            plays = [tv.play for tv in self._tvs.values()]
        found = next((p for p in plays if p is not None and p.id == play_id), None)
        if found is None:
            return None
        return found.user, found.rating_key, found.kind == "episode"

    def to_resume(self, token_hash: str) -> Play | None:
        """What plays on the TV, where it is to go on should mediaman or the TV drop out; or, at
        its end, where the episode after it is known, the play that episode follows."""
        with self._lock:
            play = self._tv(token_hash).play
            if play is None or play.hidden or not _goes_on(play):
                return None
            return play

    def may_resume(
        self,
        token_hash: str,
        play_id: str,
        boot: str,
        user: str,
        rating_key: str,
        *,
        latest: bool,
    ) -> Pickup:
        """Whether *user*'s *rating_key*, playing on the TV as *play_id* in run *boot*, may start
        again by itself.

        Only where nothing else has played on it since, and the person plays the title on no other
        TV: after a restart, nothing at all, and only the play *latest* says was the last begun on
        it and never ended; in the same run, or where a start of it after the restart was, only
        where the play was dropped because the TV stopped answering.
        """
        with self._lock:
            tv = self._tv(token_hash)
            if tv.play is not None:
                if tv.play.hidden:
                    return "starting"
                if tv.play.resumed == play_id or (
                    tv.play.change_of == play_id and _changing(tv.play)
                ):
                    return "started"
                return "taken"
            for other in self._tvs.values():
                play = other.play
                if play is None or play.state in _OVER:
                    continue
                if play.user == user and play.rating_key == rating_key:
                    return "taken"
            last = tv.last or {}
            dropped = (last.get("reason"), last.get("by"), last.get("rating_key")) == (
                "lost",
                user,
                rating_key,
            )
            if boot != self.boot:
                return "free" if dropped or (latest and tv.last is None) else "taken"
            return "free" if dropped else "taken"

    def due_note(self, token_hash: str) -> Play | None:
        """What plays on the TV, where it is time to keep where it got to; counts as kept."""
        with self._lock:
            tv, now = self._tv(token_hash), self._clock()
            play = tv.play
            if play is None or play.state in _OVER:
                return None
            # The TV's first word of where it is is kept at once: until then, only where it began.
            first = play.placed and not tv.noted_placed
            jumped = abs(play.position_s - tv.noted_s) > JUMP_SECONDS
            # Kept at once when the change starts to play, so that the play before it no longer
            # stands for it.
            settled = tv.noted_changing and not _changing(play)
            if (
                tv.noted == play.id
                and not (first or jumped or settled)
                and now - tv.noted_at < NOTE_SECONDS
            ):
                return None
            tv.noted_changing = _changing(play)
            tv.noted, tv.noted_at, tv.noted_placed = play.id, now, play.placed
            tv.noted_s = play.position_s
            return play

    def claim_resume(self, token_hash: str, play_id: str) -> Claim:
        """Whether the lost *play_id* may be started again now: by one asker at a time, while
        nothing plays, after the wait a failed start left, and for so long."""
        with self._lock:
            tv, now = self._tv(token_hash), self._clock()
            if tv.play is not None:
                return "busy"
            if tv.resuming != play_id:
                tv.resuming, tv.resume_held, tv.resume_tries = play_id, False, 0
                tv.resume_since = tv.resume_after = now
            if tv.resume_held:
                return "busy"
            if now - tv.resume_since > RESUME_WINDOW_SECONDS:
                return "spent"
            if now < tv.resume_after:
                return "later"
            tv.resume_held = True
            return "claimed"

    def release_resume(self, token_hash: str, play_id: str) -> None:
        """The start of the lost play failed: another may be tried, after a wait longer each time."""
        with self._lock:
            tv = self._tv(token_hash)
            if tv.resuming == play_id and tv.resume_held:
                wait = min(RESUME_WAIT_SECONDS * 2**tv.resume_tries, RESUME_WAIT_MOST_SECONDS)
                tv.resume_held, tv.resume_after = False, self._clock() + wait
                tv.resume_tries += 1

    def resume_wait(self, token_hash: str) -> float:
        """How long until the lost play starting again by itself may be tried again."""
        with self._lock:
            tv = self._tv(token_hash)
            return max(0.0, tv.resume_after - self._clock())

    # ── what plays ──

    def note_decodes(
        self, token_hash: str, decodes: Decodes, *, settled: bool = False, agent: str = ""
    ) -> None:
        """Take in what the TV's browser says it decodes, and, with *agent*, what it calls itself.

        While the TV has not yet said it forgot the sorts it was told to, the failures it names
        of them are from before, and are not taken; *settled* says it forgot, or that what it
        names failed since.
        """
        with self._lock:
            tv = self._tv(token_hash)
            if settled:
                tv.forget_failed = None
            elif tv.forget_failed is not None:
                decodes = replace(decodes, failed=_without(decodes.failed, tv.forget_failed))
            tv.decodes = decodes
            tv.agent = agent or tv.agent

    def note_slow(self, token_hash: str) -> None:
        """mediaman took long to answer the TV's poll."""
        with self._lock:
            self._tv(token_hash).slow_at = self._clock()

    def slow_within(self, token_hash: str, seconds: float) -> bool:
        """Whether that was in the last *seconds*."""
        with self._lock:
            at = self._tv(token_hash).slow_at
            return at is not None and self._clock() - at < seconds

    def agent(self, token_hash: str) -> str:
        with self._lock:
            return self._tv(token_hash).agent

    def try_copies_again(self, token_hash: str, kind: str | None) -> None:
        """Let starts send the original of sort *kind*, every sort where None, though the TV
        said it did not play there, and have the TV forget that it did not; see
        ``forgets_failed``."""
        with self._lock:
            tv = self._tv(token_hash)
            tv.forget_failed = kind or ""
            if tv.decodes is not None:
                tv.decodes = replace(tv.decodes, failed=_without(tv.decodes.failed, kind or ""))

    def forgets_failed(self, token_hash: str) -> str | bool:
        """The sort the TV is to forget it kept as failing, True for every sort, False for none:
        until it says it forgot."""
        with self._lock:
            kind = self._tv(token_hash).forget_failed
        return False if kind is None else kind or True

    def decodes(self, token_hash: str) -> Decodes | None:
        with self._lock:
            return self._tv(token_hash).decodes

    def current(self, token_hash: str, play_id: str | None = None) -> Play:
        """What plays on the TV; raises ``NotPlaying`` or, unless it is *play_id*, ``Stale``."""
        with self._lock:
            return self._current(self._tv(token_hash), play_id)

    def starting(self, token_hash: str, resumed: str | None) -> int:
        """Note a start under way on the TV, of the lost play *resumed* if given; its id, for
        ``begin`` and ``started``."""
        with self._lock:
            start = next(self._ids)
            self._tv(token_hash).starts[start] = resumed
            return start

    def started(self, token_hash: str, start: int) -> None:
        """The start is over, begun or not."""
        with self._lock:
            tv = self._tv(token_hash)
            tv.starts.pop(start, None)
            tv.called_off.discard(start)

    def begin(
        self,
        token_hash: str,
        play: Play,
        *,
        over: str | None,
        after: str | None = None,
        by_itself: bool = False,
        pressed: bool = True,
        start: int | None = None,
    ) -> int:
        """Have *play* take the place of what plays, and return the command's id.

        Raises ``TvOff`` where the TV does not answer, and ``Stale`` where *over* is named and no
        longer plays, or *after* is named and is not the play that ended last with nothing since,
        or a Stop has called off the *start* it is the play of.
        """
        with self._lock:
            tv = self._tv(token_hash)
            if start in tv.called_off:
                raise Stale("a stop called the start off")
            if not self._answers(tv):
                raise TvOff("the TV does not answer")
            if over is not None and (tv.play is None or tv.play.id != over):
                raise Stale("something else plays")
            if after is not None and (tv.play is not None or tv.last_id != after):
                raise Stale("something has started since")
            # A start again from where what it replaces had got to is there already: should it never
            # load, a stop or a TV gone quiet still leaves that place.
            was = tv.play
            play.placed = (
                was is not None
                and was.rating_key == play.rating_key
                and (was.placed or was.sought is not None)
                and play.start_s == was.place_s
            )
            if was is not None:
                if was.rating_key == play.rating_key:
                    play.played_s = max(play.played_s, was.played_s)
                if was.user == play.user:
                    play.replaced = was.replaced
                elif was.state not in ("ended", "failed", "still"):
                    play.replaced = {"by": was.user, "title": was.about.get("title")}
                self._put_aside(was, end=True)
                self._ended.append(was.id)
            if by_itself:
                tv.sitting += 1
            elif pressed:
                tv.sitting, tv.active_at = 0, self._clock()
            play.position_s = play.start_s
            play.saved_at = self._clock()
            play.tv = token_hash
            tv.last_before = (tv.last, tv.last_id)
            tv.play, tv.last, tv.last_id = play, None, None
            return self._command(tv, "load")

    def loaded(
        self, token_hash: str, play_id: str, *, stream_id: str, url: str, tracks: Mapping[str, Any]
    ) -> bool:
        """Give the play its stream; False where it was stopped or replaced meanwhile."""
        with self._lock:
            play = self._tv(token_hash).play
            if play is None or play.id != play_id:
                return False
            play.state, play.stream_id, play.url, play.tracks = "loading", stream_id, url, tracks
            return True

    def retrack(
        self,
        token_hash: str,
        play_id: str,
        stream_id: str,
        choice: Choice,
        tracks: Mapping[str, Any],
    ) -> int:
        """Give *play_id* *choice* and *tracks* over the stream it plays, and return the id of the
        command its TV acks the change with.

        Raises ``Stale`` where another play, or another stream of it, plays now, and ``TvOff``
        where the TV does not answer.
        """
        with self._lock:
            tv = self._tv(token_hash)
            play = self._current(tv, play_id)
            if play.stream_id != stream_id:
                raise Stale("another stream plays")
            if not self._answers(tv):
                raise TvOff("the TV does not answer")
            play.choice, play.tracks = choice, tracks
            tv.sitting, tv.active_at = 0, self._clock()
            return self._command(tv, "load")

    def failed(self, token_hash: str, play_id: str, error: str) -> None:
        with self._lock:
            tv = self._tv(token_hash)
            if tv.play is None or tv.play.id != play_id:
                return
            if error == "replaced":
                self._close(tv, "moved")
            else:
                tv.play.state, tv.play.error = "failed", error

    def withdraw(self, token_hash: str, play_id: str) -> None:
        """Take back *play_id*, begun over nothing and never given a stream, as though it had
        not begun: a start of a lost play that is to be tried again."""
        with self._lock:
            tv = self._tv(token_hash)
            if tv.play is None or tv.play.id != play_id or tv.play.stream_id is not None:
                return
            tv.play, tv.commands = None, []
            tv.last, tv.last_id = tv.last_before

    def set_next(
        self,
        token_hash: str,
        play_id: str,
        state: NextState,
        item: Mapping[str, Any] | None,
        missing: str | None = None,
        *,
        unsure: bool = False,
    ) -> None:
        with self._lock:
            play = self._tv(token_hash).play
            if play is None or play.id != play_id:
                return
            # Ended for want of a next, which has landed since: it is offered for a press.
            late = play.state == "ended" and play.next_state == "end" and state == "next"
            play.next_state, play.next_item, play.missing = state, item, missing
            play.unsure = unsure
            if state == "end" and play.state in ("upnext", "still"):
                play.state, play.upnext_at, play.still_at = "ended", None, None
                self._ended.append(play.id)
            elif late or (missing and state == "next" and play.state in ("upnext", "still")):
                play.state, play.upnext_at, play.still_at = "upnext", None, None

    def near_end(self, token_hash: str) -> Play | None:
        """The episode on the TV, where it is near its end with what follows it in doubt and to be
        looked up: once, and again while that cannot tell."""
        with self._lock:
            play = self._tv(token_hash).play
            if play is None or play.hidden or play.kind != "episode":
                return None
            duration = play.about.get("duration_s") or 0
            if not (play.reported and duration and play.position_s >= duration - LOOK_AGAIN_S):
                return None
            sure = play.next_state == "next" and not (play.missing or play.unsure)
            if play.state == "failed" or sure or (play.near_looks and not play.unsure):
                return None
            now = self._clock()
            if play.near_looks >= NEAR_LOOKS or now - play.near_looked_at < NEAR_LOOKS_APART_S:
                return None
            play.near_looks, play.near_looked_at = play.near_looks + 1, now
            return play

    def hold_next(self, token_hash: str, play_id: str | None) -> None:
        """Hold the countdown: what follows waits for a press."""
        with self._lock:
            play = self._current(self._tv(token_hash), play_id)
            if play.state == "upnext":
                play.upnext_at = None

    def set_previous(self, token_hash: str, play_id: str, item: Mapping[str, Any] | None) -> None:
        with self._lock:
            play = self._tv(token_hash).play
            if play is not None and play.id == play_id:
                play.previous_item = item

    def due_next(self, token_hash: str, play_id: str) -> Play:
        """What plays, where its countdown has run out; raises ``Stale`` where it has not."""
        with self._lock:
            play = self._current(self._tv(token_hash), play_id)
            # The TV counts on a clock of its own.
            if play.upnext_at is None or self._clock() < play.upnext_at - 1:
                raise Stale("no countdown has run out")
            return play

    def cancel(self, token_hash: str, play_id: str | None) -> None:
        """Let nothing follow by itself."""
        with self._lock:
            tv = self._tv(token_hash)
            play = self._current(tv, play_id)
            if play.state == "upnext":
                play.state, play.upnext_at = "ended", None
                self._ended.append(play.id)
            tv.sitting, tv.active_at = 0, self._clock()

    def send(
        self, token_hash: str, kind: Kind, play_id: str | None, by: str | None = None, **args: Any
    ) -> int:
        """Put a command in the TV's queue and return its id."""
        with self._lock:
            tv = self._tv(token_hash)
            play = self._current(tv, play_id)
            # A Pause at the countdown holds it: what follows waits for a press.
            if kind == "pause" and play.state == "upnext":
                play.upnext_at = None
                tv.sitting, tv.active_at = 0, self._clock()
                return 0
            if play.url is None:
                raise NotPlaying("no stream plays")
            if not self._answers(tv):
                raise TvOff("the TV does not answer")
            if kind in ("play", "pause"):
                play.paused_by = by if kind == "pause" else None
            tv.sitting, tv.active_at = 0, self._clock()
            command_id = self._command(tv, kind, **args)
            if kind == "seek":
                play.sought = (command_id, float(args["position_s"]))
                # Kept at once: the TV may be there before mediaman next hears from it.
                tv.noted = None
            return command_id

    def stop(self, token_hash: str, play_id: str | None = None, by: str | None = None) -> int:
        """Stop what plays, and call off the starts under way that would play it: all of them, or,
        with *play_id*, those of that play lost in a restart. A play started again in its place
        is that play too.

        Raises as ``current`` does where *play_id* is not what plays; the starts are called off
        even so, since such a stop may come before the start it is for has begun.
        """
        with self._lock:
            tv = self._tv(token_hash)
            tv.called_off.update(
                start for start, lost in tv.starts.items() if play_id is None or lost == play_id
            )
            if play_id is not None and not (tv.play is not None and tv.play.resumed == play_id):
                self._current(tv, play_id)
            self._close(tv, "stopped", by)
            return self._command(tv, "stop")

    def leave_places(self) -> None:
        """Have the place of everything that plays saved, and go on."""
        with self._lock:
            for tv in self._tvs.values():
                if tv.play is not None:
                    self._put_aside(tv.play, end=False)

    def end_plays_of(self, user: str, by: str | None = None) -> dict[str, Any]:
        """End what *user* plays, as stopped by *by*; the title that ended, by TV."""
        ended: dict[str, Any] = {}
        with self._lock:
            for key, tv in self._tvs.items():
                if tv.play is not None and tv.play.user == user:
                    ended[key] = tv.play.about.get("title")
                    self._close(tv, "signed_out", by)
        return ended

    def forget(self, token_hash: str, reason: str, tv_id: int | None = None) -> None:
        """End what plays on a TV whose token is no longer good; with *tv_id*, its person is told."""
        with self._lock:
            tv = self._tvs.pop(token_hash, None)
            if tv is None or tv.play is None:
                return
            user_id = tv.play.user_id
            self._close(tv, reason)
            if tv.last is not None and tv_id is not None:
                self._mark_gone(user_id, tv_id, reason, tv.last)

    def mark_gone(self, user_id: int, tv_id: int, reason: str, about: dict[str, Any]) -> None:
        """Have the person told, for a while, why the TV is no longer theirs."""
        with self._lock:
            self._mark_gone(user_id, tv_id, reason, about)

    def _mark_gone(self, user_id: int, tv_id: int, reason: str, about: dict[str, Any]) -> None:
        now = self._clock()
        self._gone = {k: g for k, g in self._gone.items() if now - g[0] <= GONE_KEEP_SECONDS}
        self._gone[(user_id, tv_id)] = (now, reason, about)

    # ── the TV's own app ──

    def _searching(self, tv: _Tv) -> bool:
        if tv.search_at is not None and self._clock() - tv.search_at > SEARCH_SECONDS:
            tv.search_at, tv.search_text = None, ""
        return tv.search_at is not None

    def ask_search(self, token_hash: str, on: bool, text: str = "") -> None:
        """Have the TV's phones asked to type its search, starting from *text*, or no longer."""
        with self._lock:
            tv = self._tv(token_hash)
            tv.search_at, tv.search_text = (self._clock() if on else None), (text if on else "")

    def type_search(self, token_hash: str, text: str) -> bool:
        """Give the TV what a phone typed; False where the TV does not ask for it."""
        with self._lock:
            tv = self._tv(token_hash)
            if not self._searching(tv):
                return False
            tv.search_at, tv.search_text = self._clock(), text
            return True

    def search(self, token_hash: str) -> tuple[bool, str]:
        """Whether the TV asks for its search to be typed on a phone, and what was typed."""
        with self._lock:
            tv = self._tv(token_hash)
            return self._searching(tv), tv.search_text

    # ── the person ──

    def gone(self, user_id: int, tv_id: int) -> tuple[str, dict[str, Any]] | None:
        """Why the person no longer has the TV that played for them, and what it played."""
        with self._lock:
            at, reason, last = self._gone.get((user_id, tv_id), (0.0, "", {}))
            if not reason or self._clock() - at > GONE_KEEP_SECONDS:
                return None
            return reason, last

    def phone_seen(self, token_hash: str) -> None:
        """A phone asked about the TV: it may send it a command soon."""
        with self._lock:
            self._tv(token_hash).phone_at = self._clock()

    def phone_near(self, token_hash: str) -> bool:
        """Whether a phone asked about the TV in the last few seconds."""
        with self._lock:
            at = self._tv(token_hash).phone_at
            return at is not None and self._clock() - at <= PHONE_SECONDS

    def heard(self, token_hash: str) -> None:
        """The TV itself asked for something, so it answers, whenever it last polled."""
        with self._lock:
            # A play its silence has already lost is closed first.
            tv = self._tv(token_hash)
            tv.seen = self._clock()

    def is_on(self, token_hash: str) -> bool:
        with self._lock:
            return self._answers(self._tv(token_hash))

    def is_playing(self, token_hash: str) -> bool:
        with self._lock:
            return self._tv(token_hash).play is not None

    def playing_items(self) -> frozenset[tuple[str, str]]:
        """Whose and which rating key every TV has playing, as of now."""
        with self._lock:
            for tv in self._tvs.values():
                self._settle(tv)
            return frozenset(
                (tv.play.user, tv.play.rating_key)
                for tv in self._tvs.values()
                if tv.play is not None
            )

    def playing_keys(self) -> frozenset[str]:
        """The rating keys of what every TV has playing, as of now."""
        return frozenset(rating_key for _, rating_key in self.playing_items())

    def plays(self, token_hash: str, rating_key: str) -> bool:
        with self._lock:
            play = self._tv(token_hash).play
            return play is not None and play.rating_key == rating_key

    def view(self, token_hash: str) -> dict[str, Any]:
        """The TV as its owner's devices see it; the ticket is not in it."""
        with self._lock:
            tv, now = self._tv(token_hash), self._clock()
            play = tv.play
            on = self._answers(tv)
            shown: dict[str, Any] | None = None
            if play is not None:
                still = play.still_at
                shown = self._shown(play) | {
                    "rating_key": play.rating_key,
                    "position_s": self._position(play),
                    "quality": play.choice.quality,
                    "still_since_s": None if still is None else now - still,
                    "replaced": play.replaced,
                    **play.tracks,
                    "adapt": play.tracks.get("adapt"),
                }
            return {
                "boot": self.boot,
                "on": on,
                "lost_s": None if on or play is None or tv.seen is None else now - tv.seen,
                "acked": tv.acked,
                "volume": tv.volume,
                "muted": tv.muted,
                "can_volume": tv.can_volume,
                "play": shown,
                "last": tv.last,
                "search_asked": self._searching(tv),
                # A phone's box opens on the words typed so far, from whichever phone typed them.
                "search_text": tv.search_text,
            }

    def _position(self, play: Play) -> float:
        """Where the play is by now, its last report being some seconds old."""
        if play.state != "playing":
            return play.position_s
        since = min(self._clock() - play.reported_at, ANSWER_SECONDS)
        duration = play.about.get("duration_s") or 0
        place = play.position_s + since
        return min(place, duration) if duration else place

    def _shown(self, play: Play) -> dict[str, Any]:
        now = self._clock()
        upnext, still = play.upnext_at, play.still_at
        return {
            **play.about,
            "play_id": play.id,
            "by": play.user,
            "paused_by": play.paused_by,
            "state": play.state,
            "played_s": play.played_s,
            "next": play.next_item
            if play.next_item is not None or play.next_state == "end"
            else {"season": None, "episode": None, "title": None},
            "missing": play.missing,
            "previous": play.previous_item,
            "upnext_in_s": None if upnext is None else max(0.0, upnext - now),
            "still_in_s": None if still is None else max(0.0, still + STILL_SECONDS - now),
            "error": play.error,
            "auto_skip": play.auto_skip,
            "autoplay": play.choice.autoplay,
            "reduce_loud": play.reduce_loud,
            "via": play.via,
            "unchanged": play.unchanged,
            "asks": play.asks and now - play.asked < WITH_ASK_SECONDS,
        }


_SUMMARY = ("title", "year", "season", "episode", "episode_title", "duration_s")


def _summary(play: Play) -> dict[str, Any]:
    return {
        "rating_key": play.rating_key,
        "position_s": play.position_s,
        **{key: play.about.get(key) for key in _SUMMARY},
    }


_players = Players()


def get_players() -> Players:
    return _players


def _changing(play: Play) -> bool:
    """Whether *play* is a change that has not started to play yet."""
    return play.change_of is not None and play.state in ("starting", "loading")


def _goes_on(play: Play) -> bool:
    """Whether a restart is to pick up *play*, or, at its end, the episode after it or the card
    saying which is missing."""
    if not play.over:
        return True
    return play.state in ("upnext", "still") and bool(play.next_item or play.missing)


def _ran_out(picture_ends: tuple[float, float], report: Report) -> bool:
    """Whether *report* finds the TV where its title's picture runs out: past the first segment
    with none, or held up in the last that may have one."""
    last_s, first_s = picture_ends
    held_up = report.state in ("loading", "buffering", "error")
    return report.position_s >= first_s or (held_up and report.position_s >= last_s)


def _without(failed: frozenset[str], kind: str) -> frozenset[str]:
    """*failed* less *kind*; less every sort where *kind* is ""."""
    return failed - {kind} if kind else frozenset()
