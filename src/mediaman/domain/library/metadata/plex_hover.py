"""Light streams for a card's hover, kept apart from ``StreamManager``'s streams.

A hover is never a play: it counts, saves and shows nothing, it selects no tracks, and a real
start ends every one. Its Plex session id carries mediaman's prefix, so the startup tidy clears
what a crash left. No lock here is held across a call to Plex or to the stream manager.
"""

from __future__ import annotations

import contextlib
import math
import posixpath
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

from mediaman.domain.library.metadata.plex_stream import (
    _PLAYLIST_MAX_BYTES,
    _TRANSCODE,
    SegmentRead,
    StreamManager,
    TooManyReads,
    _check_playable,
    _child_path,
    _reading,
    _rewrite_playlist,
    _session_params,
    segment_type,
)

MAX_HOVERS = 3
MAX_HOVER_READS = 2
IDLE_SECONDS = 25.0
# A mouse left resting on a card must not keep Plex converting.
MAX_SECONDS = 300.0
START_SECONDS = 8.0
SEGMENT_SECONDS = 10.0
_QUALITY = "480p-1500"
# A play this soon after a hover of its title ended may still be refused for it.
_JUST_ENDED_SECONDS = 10.0
# Far above what two seconds of the preset weigh.
_SEGMENT_MAX_BYTES = 4 * 1024 * 1024
_STOPS_REMEMBERED = 64
# A start given up unanswered may still open its session: its stop is sent again for this long.
LATE_STOP_SECONDS = 60.0
_LATE_REMEMBERED = 16
HOVER_ID_PATTERN = r"^[A-Za-z0-9_-]{22,64}$"


class HoverGone(Exception):
    """No such hover of this person's: unknown, stopped or ended."""


class HoverTaken(Exception):
    """The id is in use."""


class TooManyHovers(Exception):
    """No hover may start now."""


@dataclass(eq=False)
class Hover:
    id: str
    user: str
    rating_key: str = ""
    session_id: str = ""
    child_path: str = ""
    #: Empty until the start is through.
    playlist: str = ""
    last_read: float = 0.0
    began: float = 0.0
    #: When its start is given up, on the manager's clock.
    deadline: float = math.inf
    ended: bool = False
    reads: set[SegmentRead] = field(default_factory=set)


#: What ending a hover still has to do, outside the lock: its reads and the session to stop.
_Ended = list[tuple[list[SegmentRead], str]]


class HoverStreams:
    """The hover streams, one a person, guarded by one lock and keyed by the browser's id."""

    def __init__(self, manager: StreamManager) -> None:
        self._manager = manager
        self._lock = threading.Lock()
        self._live: dict[str, Hover] = {}
        # Starts not yet through, ended ones included.
        self._opening: set[Hover] = set()
        # (user, id) of the latest stops, in order: a stop may arrive before its start.
        self._stopped: dict[tuple[str, str], None] = {}
        # The stops sent to Plex, each with its session id.
        self._stops: dict[threading.Thread, str] = {}
        # rating key -> when a hover of it that had reached Plex was last ended.
        self._just_ended: dict[str, float] = {}
        # session id -> until when the stop of a start given up unanswered is sent again.
        self._late: dict[str, float] = {}
        self._real_starts = 0
        self._closed = False
        manager.giving_way = self._giving_way

    def now(self) -> float:
        return self._manager.now()

    @contextlib.contextmanager
    def starting(self, user: str, hover_id: str) -> Iterator[Hover]:
        """Hold *hover_id* for a start of *user*'s, ending the one before. It is given up, and
        any Plex session of it stopped, unless ``open`` got through and nothing ended it.

        Raises ``HoverTaken``, ``HoverGone`` for an id already stopped, or ``TooManyHovers``.
        """
        with self._lock:
            if hover_id in self._live or any(h.id == hover_id for h in self._opening):
                raise HoverTaken
            if (user, hover_id) in self._stopped:
                raise HoverGone
            others = {h for h in (*self._live.values(), *self._opening) if h.user != user}
            if self._closed or self._real_starts or len(others) >= MAX_HOVERS:
                raise TooManyHovers
            ended = self._take(lambda h: h.user == user)
            hover = self._live[hover_id] = Hover(hover_id, user, began=self.now())
            self._opening.add(hover)
        try:
            self._release(ended)
            yield hover
        finally:
            with self._lock:
                self._opening.discard(hover)
                give_back = ""
                if hover.ended or not hover.playlist:
                    hover.ended = True
                    give_back = hover.session_id
                    if give_back:
                        self._note_ended(hover)
                        if not hover.playlist and self.now() >= hover.deadline:
                            self._late[give_back] = self.now() + LATE_STOP_SECONDS
                            while len(self._late) > _LATE_REMEMBERED:
                                del self._late[next(iter(self._late))]
                    if self._live.get(hover_id) is hover:
                        del self._live[hover_id]
            if give_back:
                self._send_stop(give_back)

    def open(self, hover: Hover, rating_key: str, offset_s: int, deadline: float) -> None:
        """Open *hover*'s Plex session from *offset_s*, once, by *deadline* on the manager's
        clock. Raises ``HoverGone`` where it was ended meanwhile, and ``PlexError``."""
        manager = self._manager
        base, token = manager._creds()

        def wanted() -> None:
            if hover.ended:
                raise HoverGone

        def get(
            path: str, op: str, params: Mapping[str, str] | None = None, session: str = ""
        ) -> bytes:
            return manager._get(
                base,
                token,
                path,
                op=op,
                params=params,
                extra_headers={"X-Plex-Session-Identifier": session} if session else None,
                max_bytes=_PLAYLIST_MAX_BYTES,
                deadline=deadline,
                check=wanted,
            )

        hover.rating_key = rating_key
        hover.deadline = deadline
        hover.session_id = session_id = manager.new_session_id()
        # Short segments from the place itself: the first comes in about a second, and the
        # playlist still spans the whole title, so the browser starts at the place.
        params = _session_params(session_id, rating_key, _QUALITY, False) | {
            "offset": str(offset_s),
            "secondsPerSegment": "2",
        }
        _check_playable(get(f"{_TRANSCODE}/decision", "decision", params, session_id))
        child = _child_path(get(f"{_TRANSCODE}/start.m3u8", "start.m3u8", params, session_id))
        playlist = _rewrite_playlist(get(child, "playlist").decode("utf-8", "replace"))
        with self._lock:
            wanted()
            hover.child_path = child
            hover.playlist = playlist
            hover.last_read = self.now()

    def playlist(self, user: str, hover_id: str) -> str:
        with self._lock:
            hover = self._owned(user, hover_id)
            hover.last_read = self.now()
            return hover.playlist

    def segment(self, user: str, hover_id: str, name: str) -> tuple[bytes, str]:
        """One segment, whole, and its content type; it is two seconds of a small picture.

        Raises ``ValueError`` for another file name, ``HoverGone``, ``TooManyReads`` and
        ``PlexError``.
        """
        content_type = segment_type(name)
        read = SegmentRead(hover_id, user)
        with self._lock:
            hover = self._owned(user, hover_id)
            if len(hover.reads) >= MAX_HOVER_READS:
                raise TooManyReads("too many segments are being read")
            hover.reads.add(read)
            hover.last_read = self.now()

        def wanted() -> None:
            if read.unwanted:
                raise HoverGone

        try:
            base, token = self._manager._creds()
            # Lets ``cancel`` hang up on Plex while this thread waits for it.
            _reading.read = read
            body = self._manager._get(
                base,
                token,
                f"{posixpath.dirname(hover.child_path)}/{name}",
                op="segment",
                max_bytes=_SEGMENT_MAX_BYTES,
                deadline=self.now() + SEGMENT_SECONDS,
                check=wanted,
            )
            wanted()
        finally:
            _reading.read = None
            with self._lock:
                hover.reads.discard(read)
                hover.last_read = self.now()
        return body, content_type

    def stop(self, user: str, hover_id: str) -> None:
        """End *user*'s hover, one still starting or not yet asked for included."""
        if not re.fullmatch(HOVER_ID_PATTERN, hover_id):
            return
        with self._lock:
            self._stopped.pop((user, hover_id), None)
            self._stopped[(user, hover_id)] = None
            while len(self._stopped) > _STOPS_REMEMBERED:
                del self._stopped[next(iter(self._stopped))]
            ended = self._take(lambda h: h.id == hover_id and h.user == user)
        self._release(ended)

    def reap(self) -> int:
        """End the hovers nothing has read for a while or that began too long ago, and send again
        the stops of the starts given up unanswered; return how many hovers were ended."""
        with self._lock:
            now = self.now()
            ended = self._take(
                lambda h: (
                    h not in self._opening
                    and (now - h.last_read >= IDLE_SECONDS or now - h.began >= MAX_SECONDS)
                )
            )
            # A hanging Plex must not gather a thread a round for one session.
            under_way = {sid for thread, sid in self._stops.items() if thread.is_alive()}
            late = [sid for sid in self._late if sid not in under_way]
            self._late = {
                sid: until for sid, until in self._late.items() if now < until or sid in under_way
            }
        self._release(ended)
        for session_id in late:
            self._send_stop(session_id)
        return len(ended)

    def close(self) -> None:
        """End every hover, at shutdown; ``wait`` for Plex to have been told."""
        with self._lock:
            self._closed = True
            ended = self._take(lambda h: True)
            # The process may end before these starts are through.
            ended += [([], h.session_id) for h in self._opening if h.session_id]
            ended += [([], session_id) for session_id in self._late]
            self._late.clear()
        self._release(ended)

    def wait(self, budget: float) -> None:
        """Wait at most *budget* seconds for the stops sent to Plex."""
        end = time.monotonic() + budget
        with self._lock:
            threads = list(self._stops)
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))

    @contextlib.contextmanager
    def _giving_way(self, rating_key: str) -> Iterator[bool]:
        """End every hover and let none start for as long as a real start of *rating_key*
        opens. Yields whether a hover of it was ended just now or shortly before."""
        with self._lock:
            self._real_starts += 1
            ended = self._take(lambda h: True)
            # The browser stops its hover before it asks for the play, so look back as well.
            # Those taken just above are in it too.
            ended_at = self._just_ended.get(rating_key, -math.inf)
            hovered = self.now() - ended_at < _JUST_ENDED_SECONDS
        try:
            self._release(ended)
            yield hovered
        finally:
            with self._lock:
                self._real_starts -= 1

    def _owned(self, user: str, hover_id: str) -> Hover:
        """The lock must be held."""
        hover = self._live.get(hover_id)
        if hover is None or hover.user != user or not hover.playlist:
            raise HoverGone
        return hover

    def _take(self, which: Callable[[Hover], bool]) -> _Ended:
        """End the hovers *which* picks. The lock must be held."""
        ended: _Ended = []
        for hover in [h for h in self._live.values() if which(h)]:
            hover.ended = True
            del self._live[hover.id]
            if hover.session_id:
                self._note_ended(hover)
            # One still opening gives its session back itself, once Plex has answered: a stop
            # sent before could leave the session that Plex then opens.
            ended.append((list(hover.reads), "" if hover in self._opening else hover.session_id))
        return ended

    def _note_ended(self, hover: Hover) -> None:
        """The lock must be held."""
        now = self.now()
        self._just_ended = {
            key: at for key, at in self._just_ended.items() if now - at < _JUST_ENDED_SECONDS
        }
        self._just_ended[hover.rating_key] = now

    def _release(self, ended: _Ended) -> None:
        for reads, session_id in ended:
            for read in reads:
                read.cancel()
            if session_id:
                self._send_stop(session_id)

    def _send_stop(self, session_id: str) -> None:
        """Tell Plex on a thread of its own, so that no caller waits for it."""
        thread = threading.Thread(
            target=self._manager._call_quietly,
            args=("stop", session_id, "hover stop"),
            daemon=True,
        )
        thread.start()
        with self._lock:
            self._stops = {t: sid for t, sid in self._stops.items() if t.is_alive()}
            self._stops[thread] = session_id


_hovers: HoverStreams | None = None


def init_hover_streams(manager: StreamManager) -> HoverStreams:
    """Create the process-wide register beside *manager* (replacing any earlier one)."""
    global _hovers
    _hovers = HoverStreams(manager)
    return _hovers


def get_hover_streams() -> HoverStreams:
    if _hovers is None:
        raise RuntimeError("hover streams are not initialised")
    return _hovers
