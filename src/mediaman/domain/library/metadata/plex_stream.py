"""Plex universal-transcoder streams, proxied through mediaman and bound to the user who started them.

Only transcode sessions are touched on Plex (decision, start, playlist and segment reads, ping,
stop). Plex is told that a session is playing, paused or stopped, since it ends one it hears
nothing of, but never a place: every report says 0, which Plex keeps nothing of. With no scrobble
and no settings either, watched marks and resume positions on Plex stay as they were: its one
account here is shared by everyone who watches. The one write is a title's
selected audio and subtitle tracks, for the moment of a start's decision only, since Plex plays
the selected tracks and ignores the ones a session asks for; what was selected is put back.
Plex's API does not tell a selection it made by itself (from the account's languages) from one
a person made, and has no way to give a part back to the former: an audio track put back stays
selected for that part, so only what a start must change is written, and the subtitles are
left alone unless one is burned in.

Plex session URLs work without a token, so they never leave this module: the browser sees only
``/api/watch/stream/<stream_id>/...`` paths, ``stream_id`` is unrelated to the Plex session id,
and every access is checked against the owning user. No exception message or log line carries
the Plex address, a session URL or the token.
"""

from __future__ import annotations

import contextlib
import functools
import http.client
import io
import itertools
import json
import logging
import posixpath
import re
import secrets
import socket
import sqlite3
import subprocess
import threading
import time
import traceback
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as ET
import requests
from requests.adapters import HTTPAdapter
from urllib3 import HTTPConnectionPool, HTTPResponse, HTTPSConnectionPool
from urllib3.connection import HTTPConnection, HTTPSConnection

from mediaman import __version__
from mediaman.domain.library.metadata import held_selections, plex_files, ts_audio
from mediaman.domain.library.metadata.plex_level import Leveller, tail_of
from mediaman.domain.library.metadata.plex_quality import (
    LEVELLED_SEGMENT_MAX_BYTES,
    ORIGINAL,
    QUALITY_PRESETS,
)
from mediaman.domain.library.metadata.plex_watch import (
    _RATING_KEY_RE,
    PlexError,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexUnavailable,
)
from mediaman.domain.tv.cast.tracks import part_of
from mediaman.platform.http import ensure_hook_installed, pin, resolve_safe_outbound_url
from mediaman.platform.http.streaming import (
    _ContentTypeMismatch,
    _read_capped,
    _SizeCapExceeded,
)

logger = logging.getLogger(__name__)

SESSION_PREFIX = "mediaman-"
IDLE_TIMEOUT_SECONDS = 180.0
# A paused TV asks for nothing, and the phone that started it may be asleep.
# Plex may end the session sooner, by its own limit on how long one is paused.
TV_IDLE_TIMEOUT_SECONDS = 2 * 3600.0
#: How long after its last segment read a stream still counts as playing. A player holds some of
#: the film ahead and reads nothing for a while as it plays. Calling a paused stream playing for
#: a few minutes more costs nothing, but one called paused as it plays may be ended by Plex.
PLAYING_WINDOW_SECONDS = 300.0

_CLIENT_IDENTIFIER = "mediaman-watch"
_USER_AGENT = f"mediaman/{__version__}"
_TRANSCODE = "/video/:/transcode/universal"
_TIMELINE = "/:/timeline"
_TIMEOUT: tuple[float, float] = (5.0, 30.0)
# Stop and ping only nudge Plex, so a hung Plex must not hold them for the full read timeout.
_QUIET_TIMEOUT: tuple[float, float] = (5.0, 5.0)
# A start is several Plex calls in a row, which must end in time for what waits on them.
START_DEADLINE_SECONDS = 45.0
#: An ask to play, every Plex call and retry of it included, must end before a proxy in front of
#: mediaman (Cloudflare's origin limit is 100 s) gives up on the request.
ASK_DEADLINE_SECONDS = 80.0
#: How long an added subtitle has to show among the item's tracks, and how often it is looked for.
ADD_SUBTITLE_SECONDS = 30.0
#: How long an add that had not settled is watched by the reaper, Plex finishing it late.
ADD_WATCH_SECONDS = 600.0
_ADD_POLL_SECONDS = 1.0
# One reaper round stops pinging and reporting once it has run this long, so idle streams are
# stopped on time.
REAP_PING_BUDGET_SECONDS = 60.0
SHUTDOWN_BUDGET_SECONDS = 5.0
_SEGMENT_MAX_BYTES = 32 * 1024 * 1024
_SEGMENT_CHUNK_BYTES = 256 * 1024
# Enough of a segment's start for its PAT and program map, which Plex writes first.
_PICTURE_HEAD_BYTES = 16 * ts_audio.PACKET
# A levelled original's segment is held twice while it is levelled, as Plex sent it and as
# levelled, and once while it is sent: two at once take about 384 MiB, which the container's
# 1 GiB has room for beside the rest.
MAX_LEVELLED_ORIGINAL_READS = 2
_PLAYLIST_MAX_BYTES = 4 * 1024 * 1024
_SUBTITLE_MAX_BYTES = 8 * 1024 * 1024
#: How long a segment read waits for the segment before it to be levelled, to warm up from it.
WARM_UP_WAIT_SECONDS = 2.0
# Enough for each of a TV's reads at once to find the segment before it.
_TAILS_KEPT = 4
#: Levellings failing in a row before a stream plays on unlevelled; one alone (a timeout under
#: load) costs only its own segment.
LEVEL_FAILURES_ALLOWED = 3

# How long after a user last touched an item a new stream of it still counts as the same viewing,
# so the time the player has already played carries over a restart, even after a long pause.
VIEWING_KEEP_SECONDS = 24 * 3600.0
# How long a stop or progress beacon that lost the race with the reaper still saves the position.
REAPED_KEEP_SECONDS = 600.0
#: How long after a TV's last read a page's save still stands for the place: a TV reads ahead,
#: and a page that saves as it plays saves this often and more.
TV_READ_SAVED_WITHIN_SECONDS = 60.0
# How far ahead of what it shows a TV may have read.
TV_READ_AHEAD_SECONDS = 30.0
# How long a stream a TV reads is quiet before the place it read to is saved; it plays on.
TV_QUIET_SAVE_SECONDS = 4 * 60.0
# How long Plex's word on whether it would copy a file's video is kept.
COPY_VERDICT_KEEP_SECONDS = 3600.0
# How long a question Plex failed to answer is not asked again.
COPY_FAILURE_KEEP_SECONDS = 60.0

MAX_STREAMS_PER_USER = 3
MAX_STREAMS_TOTAL = 20
# A playing player saves its place every 10 s and tries a lost connection again for 60 s, so a
# stream silent longer is no longer fetched: at the limit, a new start of its person's ends it.
# One a TV reads waits longer, but less than TV_IDLE_TIMEOUT_SECONDS, so a TV left paused does
# not hold one of the person's few streams for hours.
REPLACEABLE_AFTER_SECONDS = 90.0
TV_REPLACEABLE_AFTER_SECONDS = 30 * 60.0
_POOL_MAXSIZE = 32

# A segment is read whole on a worker thread, and the pages share those (40 by default), so reads
# are few per stream and per user, and far fewer than the threads in all. A player reads one or
# two ahead.
MAX_READS_PER_STREAM = 2
# A TV reading with a ticket may ask for each segment twice, as an AirPlay TV does: at the player's
# limit its second read would wait on its first, and the sound stalls.
MAX_TV_READS_PER_STREAM = 2 * MAX_READS_PER_STREAM
MAX_READS_PER_USER = MAX_READS_PER_STREAM * MAX_STREAMS_PER_USER
MAX_READS_TOTAL = 16
# The whole of a segment read; the read timeout alone would let a trickling body hold its slot.
SEGMENT_DEADLINE_SECONDS = 60.0
#: How long a TV's segment read waits before asking Plex again for a segment it failed to give.
SEGMENT_RETRY_SECONDS = 0.5

# A start holds one of the same threads for as long as Plex takes over it. Of a person's starts at
# the limit, the oldest is given up once it has run longer than Plex takes when it is well.
MAX_STARTS_PER_USER = 3
# Of one person's, those given up and not yet ended included.
MAX_STARTS_HELD = 2 * MAX_STARTS_PER_USER
MAX_STARTS_TOTAL = 10
HUNG_START_SECONDS = 10.0

_ID_RE = re.compile(r"[0-9]{1,18}")
_SEGMENT_NAME_RE = re.compile(r"[0-9]{1,6}\.(ts|m4s|mp4|vtt|aac)")
_VARIANT_RE = re.compile(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*/index\.m3u8")
_EXTINF_RE = re.compile(r"#EXTINF:([0-9]{1,6}(?:\.[0-9]{1,9})?)(?:,.*)?")
# The initialisation section of an fMP4 play: only a converted HEVC stream is served with one.
_INIT_NAME_RE = re.compile(r"header|init\.mp4")
_MAP_RE = re.compile(r'#EXT-X-MAP:URI="([^"]*)"')
_PLAIN_TAG_VALUE_RE = re.compile(r"[A-Za-z0-9.@-]*")
# Tags kept verbatim when their value is plain; any other tag or comment is dropped, since
# free text in a playlist could carry a Plex address or session path to the browser.
_PLAIN_TAGS = frozenset(
    {
        "#EXTM3U",
        "#EXT-X-VERSION",
        "#EXT-X-TARGETDURATION",
        "#EXT-X-MEDIA-SEQUENCE",
        "#EXT-X-DISCONTINUITY-SEQUENCE",
        "#EXT-X-PLAYLIST-TYPE",
        "#EXT-X-DISCONTINUITY",
        "#EXT-X-INDEPENDENT-SEGMENTS",
        "#EXT-X-BYTERANGE",
        "#EXT-X-ENDLIST",
    }
)
# Every TV that plays H.264 and AAC plays this; whatever the source, Plex must convert to it.
_TV_PROFILE = "+".join(
    [
        "add-transcode-target(type=videoProfile&context=streaming&protocol=hls"
        "&container=mpegts&videoCodec=h264&audioCodec=aac&replace=true)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=match"
        "&name=video.profile&list=baseline|main|high&isRequired=true)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=upperBound"
        "&name=video.level&value=41&isRequired=true)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=upperBound"
        "&name=video.bitDepth&value=8&isRequired=true)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=upperBound"
        "&name=video.frameRate&value=30&isRequired=true)",
        "add-limitation(scope=videoAudioCodec&scopeName=aac&type=upperBound"
        "&name=audio.channels&value=2&isRequired=true)",
    ]
)
# The same limits, converted to HEVC in fragmented MP4 for the TVs that play it.
_TV_PROFILE_HEVC = "+".join(
    [
        "add-transcode-target(type=videoProfile&context=streaming&protocol=hls"
        "&container=mp4&videoCodec=hevc&audioCodec=aac&replace=true)",
        "add-limitation(scope=videoCodec&scopeName=hevc&type=match"
        "&name=video.profile&list=main&isRequired=true)",
        "add-limitation(scope=videoCodec&scopeName=hevc&type=upperBound"
        "&name=video.bitDepth&value=8&isRequired=true)",
        "add-limitation(scope=videoCodec&scopeName=hevc&type=upperBound"
        "&name=video.frameRate&value=30&isRequired=true)",
        "add-limitation(scope=videoAudioCodec&scopeName=aac&type=upperBound"
        "&name=audio.channels&value=2&isRequired=true)",
    ]
)
# Without it Plex converts HEVC of more than 8 bits, whatever the target allows.
_HEVC_10_BIT = (
    "add-limitation(scope=videoCodec&scopeName=hevc&type=upperBound"
    "&name=video.bitDepth&value=10&replace=true)"
)
# A TV's own video, copied as it is, with a TV's sound; nothing else is converted to.
_TV_COPY_PROFILE = "+".join(
    [
        "add-transcode-target(type=videoProfile&context=streaming&protocol=hls"
        "&container={container}&videoCodec=h264,hevc&audioCodec=aac&replace=true)",
        _HEVC_10_BIT,
        "add-limitation(scope=videoAudioCodec&scopeName=aac&type=upperBound"
        "&name=audio.channels&value=2&isRequired=true)",
    ]
)
# As above, with the Dolby sound the player decodes kept as it is, its channels all kept.
_SURROUND_COPY_PROFILE = "+".join(
    [
        "add-transcode-target(type=videoProfile&context=streaming&protocol=hls"
        "&container={container}&videoCodec=h264,hevc&audioCodec={codecs},aac&replace=true)",
        _HEVC_10_BIT,
    ]
)
_SURROUND_CODECS = frozenset({"eac3", "ac3"})
_TV_CONTAINERS = frozenset({"mpegts", "mp4"})
# Only AAC audio can be levelled.
_AAC_PROFILE = (
    "add-transcode-target-audio-codec(type=videoProfile&context=streaming"
    "&protocol=hls&audioCodec=aac)"
)
# Decision codes: 2000 "neither direct play nor conversion is available", 2003 "file is
# unplayable". 2001 (not enough bandwidth) and 2002 (too many streams) can pass, so a 2000 that
# comes with one of them is not the file's fault.
_UNPLAYABLE_CODES = frozenset({"2000", "2003"})
_PASSING_CODES = frozenset({"2001", "2002"})
_DOLBY_VISION_5_RE = re.compile(r"\b(?:DoVi|Dolby Vision)\W+Profile 5\b", re.IGNORECASE)
_CONTENT_TYPES = {
    "ts": "video/mp2t",
    "m4s": "video/iso.segment",
    "mp4": "video/mp4",
    "vtt": "text/vtt",
    "aac": "audio/aac",
}


class StreamGone(Exception):
    """The stream is unknown, belongs to someone else, or was stopped or reaped."""


class StreamStopped(StreamGone):
    """The stream was stopped on purpose, from any device: unlike one mediaman lost as it
    restarted, it is not to be opened again unasked."""


class NoPicture(StreamGone):
    """A segment a TV asked for holds no picture: the title's picture ends before its sound.

    *last_s* is where the segment before it starts, the last that may hold a picture, and
    *first_s* where this one starts; None where the playlist did not say.
    """

    def __init__(self, last_s: float | None, first_s: float | None) -> None:
        super().__init__("the segment holds no picture")
        self.last_s = last_s
        self.first_s = first_s


class StreamReplaced(StreamGone):
    """The same user has started the same item anew, so this stream made way or stays ended.

    *by* is the page that plays the item now, where it gave its name.
    """

    def __init__(self, message: str, by: str | None = None) -> None:
        super().__init__(message)
        self.by = by


class _Unservable(PlexUnavailable):
    """Plex answered, and what it answered cannot be played: asking again soon changes nothing."""


class _Answered(PlexUnavailable):
    """Plex answered with an error, so it did not do what it was asked."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class HevcNotTranscoded(Exception):
    """Plex would not convert the video to HEVC when asked to (it copies or ignores it, or
    sends H.264); ``start`` raises it, with its Plex session given back, for the caller to
    start again as H.264."""


class FileUnplayable(PlexError):
    """Plex says it can neither play nor convert the file, so no start or retry can play it.

    *cause* names why, where Plex's reason is one mediaman knows: ``"dolby_vision_5"``.
    """

    def __init__(self, message: str, cause: str | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class TrackUnavailable(Exception):
    """Plex would not play the audio or subtitle track that was asked for."""


class TooManyStreams(Exception):
    """The user, or mediaman as a whole, already has as many live streams as allowed."""


class TooManyStarts(Exception):
    """The user or mediaman as a whole starts as many streams as allowed right now, or this start
    hung and was given up for the same user's next."""


class TooManyReads(Exception):
    """The stream, its user or mediaman as a whole reads as many segments as allowed right now."""


#: Returns ``(plex_url, plex_token)``, or ``None`` when Plex is not set up.
CredentialsProvider = Callable[[], tuple[str, str] | None]

#: Outbound host allow-list: the set itself, or a callable returning it (read on every call).
AllowedHosts = frozenset[str] | Callable[[], frozenset[str]] | None


@dataclass(frozen=True)
class StreamInfo:
    rating_key: str
    quality: str
    info: Mapping[str, Any]
    #: Seconds since the viewing of this item began; it carries across restarts of the stream.
    elapsed_s: float = 0.0
    #: The viewing's played time as last saved.
    saved_played_s: float = 0.0
    #: The viewing's place as last saved, or None before its first save.
    saved_position_s: float | None = None
    #: Place of its start among all starts.
    order: int = 0
    #: Reduce loud sounds: "off", "on", "failed" (for the rest of the stream) or "unavailable".
    loud: str = "off"
    #: The codec of the sound sent as the file holds it, as Plex names it; None where Plex
    #: converts the sound, or its decision does not say.
    sound_copied: str | None = None


@dataclass(frozen=True)
class Seen:
    """Plex's selection for an item's part, read while the manager's writes stood at *mark*."""

    part: str
    audio: str
    subtitle: str
    mark: int


def seen_in(node: Element, mark: int) -> Seen | None:
    """The selection an item's metadata *node* shows, read at *mark*; None without a part."""
    found = _part_selection(part_of(node))
    return None if found is None else Seen(*found, mark)


# rating key -> the index of the version that plays, where it is not the first. Plex plays the
# first one asked or not, though its file be gone.
_versions: dict[str, int] = {}


def note_version(rating_key: str, node: Element) -> None:
    """Have the item's streams play the version whose file *node*, read just now, says is there."""
    found = plex_files.there(node)
    if found is not None and found[0]:
        _versions[rating_key] = found[0]
    else:
        _versions.pop(rating_key, None)


@dataclass(frozen=True)
class Tracks:
    """The tracks asked for; None leaves Plex's own choice."""

    audio: str | None = None
    subtitle: str | None = None
    #: Plex's selection as the caller read it, which spares reading it again.
    seen: Seen | None = None
    #: How the segments of an original are packaged, "mpegts" or "mp4", where the player said
    #: it decodes more than plain H.264; None leaves it to Plex. A TV's are MPEG-TS unless said.
    container: str | None = None
    #: Of such an original: the Dolby codecs, as Plex names them, the player decodes in those
    #: segments, whose sound then keeps its channels unless it is levelled.
    surround: tuple[str, ...] = ()


@dataclass(frozen=True)
class TvTracks(Tracks):
    """Marks a stream as one for a TV, with the tracks asked for."""


class SegmentRead:
    """One segment to read: ``claim_read`` gives it a slot, ``release_read`` takes it back."""

    def __init__(self, stream_id: str, user: str, *, by_tv: bool = False) -> None:
        self.stream_id = stream_id
        self.user = user
        #: Read by a TV with a ticket, as ``playlist``'s *by_tv*.
        self.by_tv = by_tv
        self.unwanted = False
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self._process: subprocess.Popen[bytes] | None = None

    def cancel(self) -> None:
        """Say that nobody waits for the segment any more; wakes a thread that waits for Plex."""
        with self._lock:
            self.unwanted = True
            self._hang_up()
            self._kill()

    def hold_process(self, process: subprocess.Popen[bytes]) -> None:
        """Let ``cancel`` kill *process*; does so now if the read was cancelled already."""
        with self._lock:
            self._process = process
            if self.unwanted:
                self._kill()

    def _kill(self) -> None:
        if self._process is not None:
            with contextlib.suppress(OSError):
                self._process.kill()

    def hold(self, sock: socket.socket) -> None:
        """Let ``cancel`` hang up *sock*; does so now if the read was cancelled already."""
        with self._lock:
            self._socket = sock
            if self.unwanted:
                self._hang_up()

    def _hang_up(self) -> None:
        if self._socket is not None:
            with contextlib.suppress(OSError):
                # The plain socket's: TLS's own also drops state the reading thread is using.
                socket.socket.shutdown(self._socket, socket.SHUT_RDWR)


class _Start(SegmentRead):
    """A start under way, from the first question to Plex on; cancelled as a read is."""

    def __init__(self, user: str, rating_key: str, page: str | None, asked: float) -> None:
        super().__init__("", user)
        self.rating_key = rating_key
        self.page = page
        self.asked = asked
        self.began = 0.0
        self._why: Exception | None = None

    def give_up(self, why: Exception) -> None:
        self._why = why
        self.cancel()

    def check(self) -> None:
        """Raise what the start was given up for, if it was."""
        if self._why is not None:
            raise self._why


_reading = threading.local()


def _check_start() -> None:
    """Raise if this thread runs a start that was given up."""
    read = getattr(_reading, "read", None)
    if isinstance(read, _Start):
        read.check()


class _ReadResponse(http.client.HTTPResponse):
    def begin(self) -> None:
        super().begin()
        if getattr(_reading, "read", None) is not None:
            # Whatever Plex says of keeping the connection, it must never serve another request:
            # the read can hang it up until its body is in.
            self.will_close = True


class _ReadConnection(HTTPConnection):
    """Lets the read this thread is doing, if any, be cancelled while it waits for Plex.

    An outbound proxy's connections are not of this kind: there a cancelled read ends at the next
    chunk of its body.
    """

    response_class = _ReadResponse

    def getresponse(self) -> HTTPResponse:  # type: ignore[override]
        read: SegmentRead | None = getattr(_reading, "read", None)
        if read is not None:
            read.hold(self.sock)
        return super().getresponse()


class _ReadTLSConnection(_ReadConnection, HTTPSConnection):
    pass


class _ReadPool(HTTPConnectionPool):
    ConnectionCls = _ReadConnection


class _ReadTLSPool(HTTPSConnectionPool):
    ConnectionCls = _ReadTLSConnection


class _Adapter(HTTPAdapter):
    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _ReadPool, "https": _ReadTLSPool}


@dataclass
class _Viewing:
    """One user's viewing of one item, across restarts of its stream."""

    began: float
    touched: float
    saved_played_s: float = 0.0
    saved_position_s: float | None = None
    #: When a place was last saved, on the manager's clock.
    saved_at: float = float("-inf")
    #: The latest start whose stream saved a place.
    saved_order: int = -1
    #: The latest start of the item that succeeded.
    started: int = -1
    #: The page that start came from, "" where it gave no name, and when its person asked for it;
    #: never, once the page has stopped the stream.
    page: str = ""
    asked: float = float("-inf")


@dataclass(frozen=True)
class _Held:
    """Plex's own ids of the fields a start changed on *part*, by Plex's parameter names."""

    part: str
    ids: dict[str, str]


@dataclass(frozen=True)
class _Adding:
    """A subtitle Plex was asked to add whose selection had not settled: Plex's own *original*
    ids on *part*, its subtitle tracks *had* before, watched until *until*."""

    part: str
    original: dict[str, str]
    had: set[str]
    until: float


@dataclass
class _CopyVerdict:
    """Whether Plex would copy a file's video; *known* is False while Plex has not answered."""

    copied: bool
    known: bool
    until: float


@dataclass
class _Stream:
    user: str
    rating_key: str
    quality: str
    session_id: str
    child_path: str
    last_access: float
    viewing_started: float
    info: dict[str, Any] = field(default_factory=dict)
    #: Place of its start among all starts: of two of the same item, the later one plays.
    order: int = 0
    tv: bool = False
    #: Converted to HEVC in fragmented MP4: its ``.ts``-named segments are MP4 fragments.
    hevc: bool = False
    #: A TV has read its playlist or a segment: of one started for a TV, or by a ticket, as an
    #: AirPlay TV reads a player's stream, and its player has read neither since.
    tv_read: bool = False
    #: When a segment was last asked for, by any player; at first, when the stream started.
    read_at: float = float("-inf")
    #: Whether a TV may go on reading; asked by the reaper, without the lock.
    allowed: Callable[[], bool] | None = None
    #: As ``StreamInfo.loud`` and ``StreamInfo.sound_copied``.
    loud: str = "off"
    sound_copied: str | None = None
    #: Segment number -> the last audio frames of that segment as levelled, to warm up the next.
    tails: dict[int, tuple[bytes, ...]] = field(default_factory=dict)
    #: Numbers of the segments being levelled now -> how many reads are levelling each.
    levelling: dict[int, int] = field(default_factory=dict)
    #: Levellings failed since the last that worked.
    level_failures: int = 0
    #: Kinds of levelling failure already logged for this stream.
    level_failures_said: set[str] = field(default_factory=set)
    #: Segment number -> where in the title that segment starts, in seconds.
    starts: dict[int, float] = field(default_factory=dict)
    #: Where the segment a TV read last starts, whether it is the title's last, and when.
    read_from_s: float | None = None
    read_last: bool = False
    tv_read_at: float = float("-inf")
    #: The read whose place was last held to save, by when it was.
    noted_read_at: float = float("-inf")

    @property
    def item(self) -> tuple[str, str]:
        return self.user, self.rating_key


class _CheckedBody:
    """A Plex response that runs *check*, which may raise, before handing on each chunk."""

    def __init__(self, response: requests.Response, check: Callable[[], None]) -> None:
        self.headers = response.headers
        self._response = response
        self._check = check

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        for chunk in self._response.iter_content(chunk_size=chunk_size):
            self._check()
            yield chunk


@dataclass(frozen=True)
class Segment:
    """An open segment: its body as it comes, and what to do once it has been sent."""

    chunks: Iterator[bytes]
    content_type: str
    #: In bytes, where Plex said it or it was read whole.
    length: int | None
    #: Gives back the room it holds; run once it has been sent or given up.
    close: Callable[[], None] = lambda: None
    #: Lets go of a body held in memory, which ``chunks`` can then not give; run only once the
    #: answer is over, as a send that was cancelled leaves a cycle that would hold the body.
    drop: Callable[[], None] = lambda: None


def _whole(body: bytes) -> tuple[Iterator[bytes], Callable[[], None]]:
    """*body* in one piece, and what lets go of it."""
    # A view can let go of the body while the cycle a cancelled send leaves still holds the view.
    view = memoryview(body)

    def drop() -> None:
        # The server may still be sending the end of it, and lets go of it itself.
        with contextlib.suppress(BufferError):
            view.release()

    # The server takes a view as it does bytes.
    return iter([cast("bytes", view)]), drop


def _clear_frames(exc: BaseException) -> None:
    """Let go of what the calls *exc* came through held: its traceback keeps them for as long as
    it lives, which may be until the cycle collector runs."""
    link: BaseException | None = exc
    while link is not None:
        traceback.clear_frames(link.__traceback__)
        link = link.__context__


def _length(response: requests.Response) -> int | None:
    declared = (response.headers.get("Content-Length") or "").strip()
    return int(declared) if declared.isdigit() else None


def _with_picture(
    chunks: Generator[bytes], last_s: float | None, first_s: float | None
) -> Iterator[bytes]:
    """*chunks*, a TS segment's body, once its start is seen to hold a picture; raises
    ``NoPicture`` where it holds none for sure, and nothing of it is passed on."""
    head: list[bytes] = []
    size = 0
    for chunk in chunks:
        head.append(chunk)
        size += len(chunk)
        if size >= _PICTURE_HEAD_BYTES:
            break
    if ts_audio.no_picture(b"".join(head)):
        chunks.close()
        raise NoPicture(last_s, first_s)
    return itertools.chain(head, chunks)


def _once(call: Callable[[], None]) -> Callable[[], None]:
    done = threading.Lock()

    def run() -> None:
        if done.acquire(blocking=False):
            call()

    return run


#: Saves a place of *user*'s stream as a page's save does: (user, stream, place, played, and
#: whether the TV read the title's last segment).
PlaceSaver = Callable[[str, StreamInfo, float, float, bool], None]


class StreamManager:
    """In-memory map of live streams, guarded by one lock and keyed by an opaque stream id.

    The lock is never held across a Plex call, so a slow Plex never blocks other users.
    """

    def __init__(
        self,
        credentials: CredentialsProvider,
        *,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
        allowed_hosts: AllowedHosts = None,
        db: Callable[[], sqlite3.Connection] | None = None,
        leveller: Leveller | None = None,
        place_saver: PlaceSaver | None = None,
    ) -> None:
        """*db* keeps Plex's own selections held while a start has others selected, so that
        a later run puts back what this one could not; without it they are kept in memory.
        Without a *leveller*, Reduce loud sounds is unavailable. *place_saver* saves where a TV
        read to, for a stream no page saved since: the page that cast it may be asleep."""
        self._credentials = credentials
        self._place_saver = place_saver
        self._leveller = leveller
        self._allowed_hosts = allowed_hosts
        self._db = db
        if session is None:
            session = requests.Session()
            adapter = _Adapter(pool_maxsize=_POOL_MAXSIZE)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
        self._session = session
        self._clock = clock
        self._lock = threading.Lock()
        # Wakes a segment read waiting for the segment before it to be levelled.
        self._levelled = threading.Condition(self._lock)
        self._levelled_originals = threading.BoundedSemaphore(MAX_LEVELLED_ORIGINAL_READS)
        self._streams: dict[str, _Stream] = {}
        # Plex session ids handed out and not yet stopped, including ones whose Plex session is
        # still opening and so not yet in ``_streams``; the startup tidy must leave them alone.
        self._issued: set[str] = set()
        # Plex session id -> the rating key it plays, of each session Plex was told of and not yet
        # told is stopped.
        self._told: dict[str, str] = {}
        # The session the reaper is reporting now, until that is through or the session stops.
        self._reporting = ""
        # (user, rating_key) -> the viewing.
        self._viewings: dict[tuple[str, str], _Viewing] = {}
        # stream id -> (when it was reaped, the stream), kept as long as a viewing.
        self._reaped: dict[str, tuple[float, _Stream]] = {}
        # stream id -> (when a newer start of its item dropped it, its user and item, that start),
        # kept as long as a viewing.
        self._replaced: dict[str, tuple[float, tuple[str, str], int]] = {}
        # stream id -> (when it was stopped on purpose, its user), kept as long as a viewing. In
        # memory alone, as a restart, which forgets it, is what may be gone on from.
        self._stopped: dict[str, tuple[float, str]] = {}
        # (user and item, start) of each start not yet through -> (its page, when it was asked for).
        self._opening: dict[tuple[tuple[str, str], int], tuple[str, float]] = {}
        self._starting: set[_Start] = set()
        self._starts = itertools.count()
        # (rating_key, file) -> Plex's word on copying its video.
        self._copies: dict[tuple[str, str], _CopyVerdict] = {}
        # (user, rating_key) -> an original that would not start for that person alone, as no
        # copy; *known* where Plex's answer, not a failure to reach it, said so.
        self._failed_originals: dict[tuple[str, str], _CopyVerdict] = {}
        # An ended stream's reads stay here until Plex lets go of them, so starting anew is no
        # way around the limits.
        self._reads: set[SegmentRead] = set()
        # rating key -> (the lock its decisions take turns at, the starts holding or awaiting it).
        # Plex's selected tracks are shared by all, so only one start may change them at a time;
        # mediaman runs as one process, so a lock in memory is enough.
        self._deciding: dict[str, tuple[threading.Lock, list[int]]] = {}
        # rating key -> Plex's own selection of the fields a start changed, until put back.
        self._held: dict[str, _Held] = {}
        # rating key -> a subtitle added whose selection the reaper still has to put back.
        self._adding: dict[str, _Adding] = {}
        # Counts writes of selections begun and ended: a selection read while it stood still
        # was no start's temporary one.
        self._writes = 0
        # Places of ended streams a TV read on past their page's last save, still to be saved.
        self._unsaved: list[tuple[str, StreamInfo, float, float, bool]] = []
        #: Held while a start of the rating key opens: the hover streams' register has them
        #: make way for it, and says whether one of that item has only just ended.
        self.giving_way: Callable[[str], contextlib.AbstractContextManager[bool]] = (
            lambda rating_key: contextlib.nullcontext(False)
        )

    def new_session_id(self) -> str:
        """A Plex session id of mediaman's own, which the startup tidy leaves alone."""
        session_id = SESSION_PREFIX + secrets.token_urlsafe(16)
        with self._lock:
            self._issued.add(session_id)
        return session_id

    def now(self) -> float:
        """The time on the manager's clock, in seconds from no set moment."""
        return self._clock()

    def selection_mark(self) -> int:
        """Take before reading an item's metadata, for ``seen_in``."""
        with self._lock:
            return self._writes

    @contextlib.contextmanager
    def starting(
        self, user: str, rating_key: str, page: str | None = None, asked_ago: float = 0.0
    ) -> Iterator[_Start]:
        """Hold one of *user*'s places among the starts, for all that a start asks Plex.

        *user*'s starts of the item that were asked for earlier are given up, and count no more
        towards the user's limit while they end. Never waits: raises ``TooManyStarts`` at a limit.
        Of the user's own at that limit the oldest is given up if it hangs, so that the next try
        finds its place free; no other is while one is still ending.
        """
        now = self._clock()
        start = _Start(user, rating_key, page, now - asked_ago)
        start.began = now
        with self._lock:
            own = [s for s in self._starting if s.user == user]
            wanted = [s for s in own if not s.unwanted]
            earlier = [
                s
                for s in wanted
                if s.rating_key == rating_key and (s.page == page or s.asked <= start.asked)
            ]
            full = len(wanted) - len(earlier) >= MAX_STARTS_PER_USER
            if full and len(wanted) == len(own):
                oldest = min(own, key=lambda s: s.began)
                if now - oldest.began >= HUNG_START_SECONDS:
                    oldest.give_up(TooManyStarts("the start hung"))
            if full or len(own) >= MAX_STARTS_HELD or len(self._starting) >= MAX_STARTS_TOTAL:
                raise TooManyStarts("too many streams are starting")
            for old in earlier:
                old.give_up(StreamReplaced("the item was started anew", page))
            self._starting.add(start)
        _reading.read = start
        try:
            yield start
        finally:
            _reading.read = None
            with self._lock:
                self._starting.discard(start)

    def start(
        self,
        user: str,
        rating_key: str,
        quality: str,
        burn_subtitles: bool,
        info: Mapping[str, Any] | None = None,
        *,
        fallback: str | None = None,
        page: str | None = None,
        asked_ago: float = 0.0,
        tv: TvTracks | None = None,
        tracks: Tracks | None = None,
        level: bool = False,
        deadline: float | None = None,
        hevc: bool = False,
    ) -> str:
        """Open a Plex transcode session at offset 0 and return the new stream id.

        An item plays on the page where its person last asked for it. *page* names the player
        that starts and *asked_ago* is how many seconds ago its person asked it to play: 0 for
        a press, more for what the player does by itself, such as trying again after a drop.
        A start asked for before another page's raises ``StreamReplaced`` and touches nothing.
        One with no *page* was asked for as it came, and always starts. One whose *page* is ""
        names none, and with an *asked_ago* of ``math.inf`` gives way to every page that names
        itself, whenever that asks.

        A failed start is retried once with a fresh session, since Plex intermittently refuses
        a start right after another one for the same item. An original that Plex would not copy
        or could not start is retried as the *fallback* quality; where a hover of the item has
        only just ended, one Plex could not start is first tried once more as it is. The user's
        other streams of the same item are stopped first, since the player starts a new one on a
        quality change or restart; they count as replaced unless nothing could be started in
        their place. Of two starts of one item at the same time the later wins, and the other's
        id is returned as one already replaced.
        With *tv* the audio is converted to what any TV plays, and the video too unless the
        quality is the original. An original whose *tv* or *tracks* names a container is
        packaged so, with a TV's sound. A track *tv* or
        *tracks* names that Plex would not play raises ``TrackUnavailable``.
        With *level* the loud parts of its audio are made quieter, where that can be done.
        A *deadline* on the manager's clock, that of the whole ask, is the start's, its retry
        included, in place of one of its own; once it has passed, ``PlexUnavailable`` is raised.
        With *hevc*, for a *tv* and a quality other than the original, the video is converted to
        HEVC in fragmented MP4 instead of H.264, and cannot be levelled. Where Plex does not
        convert it to HEVC, ``HevcNotTranscoded`` is raised and nothing is left open: the
        caller starts again without *hevc*.
        Raises ``ValueError`` for an unknown quality or a malformed rating key, and
        ``TooManyStreams`` when the user, or mediaman as a whole, is at the limit.
        """
        if quality not in QUALITY_PRESETS and quality != ORIGINAL:
            raise ValueError(f"unknown quality {quality!r}")
        chosen = tv or tracks
        if chosen is not None and chosen.container not in {*_TV_CONTAINERS, None}:
            raise ValueError(f"unknown container {chosen.container!r}")
        if chosen is not None and not _SURROUND_CODECS.issuperset(chosen.surround):
            raise ValueError(f"unknown sound {chosen.surround!r}")
        if not _RATING_KEY_RE.fullmatch(rating_key):
            raise ValueError("rating key must be numeric")
        if hevc and (tv is None or quality == ORIGINAL or level):
            raise ValueError("HEVC is for a converted, unlevelled TV stream")
        if deadline is not None and self._clock() >= deadline:
            raise PlexUnavailable("Plex took too long")
        creds = self._creds()
        item = (user, rating_key)
        with self._lock:
            # A start given up must not take the item from the one it made way for.
            _check_start()
            asked = self._clock() - asked_ago
            if page is not None:
                later = self._asked_later(item, page, asked)
                if later is not None:
                    raise StreamReplaced("another page was asked to play the item since", later)
            order = next(self._starts)
            # A TV's stream plays on until the one for its new tracks has started: Plex may
            # refuse them, and the TV would start its picture over for nothing.
            dropped = {} if tv is not None else self._replace_same_item(user, rating_key, order)
            self._opening[(item, order)] = (page or "", asked)
        try:
            with self.giving_way(rating_key) as hovered:
                for session_id in dropped.values():
                    self._call_quietly("stop", session_id)
                return self._start_new(
                    creds,
                    user,
                    rating_key,
                    quality,
                    burn_subtitles,
                    info,
                    fallback,
                    order,
                    tv,
                    tracks,
                    level,
                    deadline,
                    hevc,
                    hovered,
                )
        finally:
            with self._lock:
                del self._opening[(item, order)]

    def _asked_later(self, item: tuple[str, str], page: str, asked: float) -> str | None:
        """The page other than *page* that was asked to play *item* after *asked*, "" where it
        gave no name; None where there is none. The lock must be held."""
        viewing = self._viewings.get(item)
        held = [(viewing.page, viewing.asked)] if viewing is not None else []
        held += [who for (i, _), who in self._opening.items() if i == item]
        others = [(at, other) for other, at in held if other != page and at > asked]
        return max(others)[1] if others else None

    def _playing_page(self, item: tuple[str, str]) -> str | None:
        """The page of the latest start of *item*, one still opening included; None where it
        gave no name. The lock must be held."""
        viewing = self._viewings.get(item)
        latest = (viewing.started, viewing.page) if viewing is not None else (-1, "")
        opening = [(order, who[0]) for (i, order), who in self._opening.items() if i == item]
        return max([latest, *opening])[1] or None

    def _start_new(
        self,
        creds: tuple[str, str],
        user: str,
        rating_key: str,
        quality: str,
        burn_subtitles: bool,
        info: Mapping[str, Any] | None,
        fallback: str | None,
        order: int,
        tv: TvTracks | None,
        tracks: Tracks | None,
        level: bool,
        deadline: float | None,
        hevc: bool,
        hovered: bool,
    ) -> str:
        asked = quality
        base, token = creds
        with self._lock:
            ended = self._make_room(user, sparing=rating_key)
        self._save_places()
        for stream in ended:
            self._call_quietly("stop", stream.session_id)
        if deadline is None:
            deadline = self._clock() + START_DEADLINE_SECONDS
        refused = False
        why = ""
        # Plex may refuse the original only because of the hover: it gets one more try first.
        spare = hovered and quality == ORIGINAL and fallback is not None
        retried = False
        while True:
            session_id = self.new_session_id()
            try:
                child_path, levellable, starts, sound_copied = self._open_session(
                    base,
                    token,
                    session_id,
                    rating_key,
                    quality,
                    burn_subtitles,
                    deadline,
                    tv,
                    tracks,
                    level,
                    hevc,
                )
                break
            except PlexUnavailable as exc:
                refused = isinstance(exc, _Unservable)
                if hevc and refused:
                    # Output mediaman cannot serve will not be served on a second try either, and
                    # the caller starts again as H.264.
                    self._call_quietly("stop", session_id)
                    raise HevcNotTranscoded from exc
                why = str(exc)
                self._call_quietly("stop", session_id)
                if retried or self._clock() >= deadline:
                    raise
                if spare and not refused:
                    spare = False
                    logger.info("plex_stream: start failed after a hover, trying it again")
                    continue
                retried = True
                logger.info("plex_stream: start failed, retrying once")
                if quality == ORIGINAL and fallback is not None:
                    quality = fallback
            except BaseException:
                # Whatever failed, the Plex session may already be open: give it back.
                self._call_quietly("stop", session_id)
                raise
        stream_id = secrets.token_urlsafe(16)
        failed = quality != asked and tv is None
        if failed:
            logger.info("plex_stream: an original of item %s did not start (%s)", rating_key, why)
        with self._lock:
            if failed:
                # Of this person's alone: what went wrong may be theirs, and others play on.
                now = self._clock()
                keep = COPY_VERDICT_KEEP_SECONDS if refused else COPY_FAILURE_KEEP_SECONDS
                self._failed_originals = {
                    k: v
                    for k, v in self._failed_originals.items()
                    if now - v.until <= VIEWING_KEEP_SECONDS
                }
                self._failed_originals[(user, rating_key)] = _CopyVerdict(
                    False, refused, now + keep
                )
            # Another start of the same item may have stored its stream meanwhile.
            beaten = any(
                s.item == (user, rating_key) and s.order > order for s in self._streams.values()
            )
            if beaten:
                self._replaced[stream_id] = (self._clock(), (user, rating_key), order)
            else:
                replaced = self._replace_same_item(user, rating_key, order)
                ended = []
                try:
                    ended = self._make_room(user)
                except TooManyStreams:
                    full = True
                else:
                    full = False
                    now = self._clock()
                    self._viewings = {
                        k: v
                        for k, v in self._viewings.items()
                        if now - v.touched <= VIEWING_KEEP_SECONDS
                    }
                    viewing = self._viewings.setdefault((user, rating_key), _Viewing(now, now))
                    viewing.touched = now
                    viewing.started = max(viewing.started, order)
                    viewing.page, viewing.asked = self._opening[((user, rating_key), order)]
                    self._streams[stream_id] = _Stream(
                        user=user,
                        rating_key=rating_key,
                        quality=quality,
                        session_id=session_id,
                        child_path=child_path,
                        last_access=now,
                        read_at=now,
                        viewing_started=viewing.began,
                        info=dict(info or {}),
                        order=order,
                        tv=tv is not None,
                        hevc=hevc,
                        starts=starts,
                        sound_copied=sound_copied,
                        loud=(
                            "off"
                            if not level
                            else "on"
                            if levellable and self._leveller is not None
                            else "unavailable"
                        ),
                    )
        self._save_places()
        if beaten:
            self._call_quietly("stop", session_id)
            return stream_id
        for old_session in [*replaced.values(), *(s.session_id for s in ended)]:
            self._call_quietly("stop", old_session)
        if full:
            # Concurrent starts can all pass the first check; the one that loses gives its session back.
            self._call_quietly("stop", session_id)
            raise TooManyStreams("too many streams are open")
        return stream_id

    def _replace_same_item(self, user: str, rating_key: str, order: int) -> dict[str, str]:
        """Drop the user's streams of the item as replaced; return their Plex session ids by
        stream id. The lock must be held."""
        now = self._clock()
        self._replaced = {
            k: v for k, v in self._replaced.items() if now - v[0] <= VIEWING_KEEP_SECONDS
        }
        ids = [sid for sid, s in self._streams.items() if s.item == (user, rating_key)]
        self._replaced.update((sid, (now, (user, rating_key), order)) for sid in ids)
        dropped = [self._streams.pop(sid) for sid in ids]
        self._cancel_reads(ids)
        self._drop_levelling(dropped)
        return {sid: s.session_id for sid, s in zip(ids, dropped, strict=True)}

    def _make_room(self, user: str, sparing: str | None = None) -> list[_Stream]:
        """Make room for a new stream of *user*'s; the lock must be held.

        *user*'s streams of the item *sparing* names, which the new one replaces, take no room.
        At *user*'s limit, their stream silent longest is ended as reaped, if nothing fetches it
        any more; the ended are returned, to stop on Plex. Raises ``TooManyStreams`` if a new
        stream would still pass a limit.
        """
        now = self._clock()
        own = [(sid, s) for sid, s in self._streams.items() if s.user == user]
        spared = [sid for sid, s in own if s.rating_key == sparing]
        own = [(sid, s) for sid, s in own if sid not in spared]
        ending: list[str] = []
        if len(own) >= MAX_STREAMS_PER_USER:
            silent = [
                (s.last_access, sid)
                for sid, s in own
                if now - s.last_access
                > (TV_REPLACEABLE_AFTER_SECONDS if s.tv_read else REPLACEABLE_AFTER_SECONDS)
            ]
            if not silent:
                raise TooManyStreams(f"at most {MAX_STREAMS_PER_USER} streams can be open at once")
            ending = [min(silent)[1]]
        if len(self._streams) - len(spared) - len(ending) >= MAX_STREAMS_TOTAL:
            raise TooManyStreams("too many streams are open")
        return self._end(ending, now)

    def playlist(self, stream_id: str, user: str, *, by_tv: bool = False) -> str:
        """Return the media playlist with every URI rewritten to mediaman's segment route,
        relative to the playlist's own address, whichever route serves it.

        *by_tv* is a read by a TV with a ticket, which gives the stream a TV's idle time.
        """
        stream = self._touch(stream_id, user, read=True, by_tv=by_tv)
        base, token = self._creds()
        raw = self._get(
            base, token, stream.child_path, op="playlist", max_bytes=_PLAYLIST_MAX_BYTES
        )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise PlexUnavailable("Plex sent a playlist that is not text") from None
        return _rewrite_playlist(text, init=stream.hevc)

    def claim_read(self, read: SegmentRead) -> None:
        """Take a slot for *read*; give it back with ``release_read``.

        Never waits: raises ``TooManyReads`` when the stream, the user or mediaman as a whole is
        at the limit.
        """
        self._touch(read.stream_id, read.user)
        with self._lock:
            if (
                len(self._reads) >= MAX_READS_TOTAL
                or sum(r.user == read.user for r in self._reads) >= MAX_READS_PER_USER
                or sum(r.stream_id == read.stream_id for r in self._reads)
                >= (MAX_TV_READS_PER_STREAM if read.by_tv else MAX_READS_PER_STREAM)
            ):
                raise TooManyReads("too many segments are being read")
            self._reads.add(read)

    def release_read(self, read: SegmentRead) -> None:
        with self._lock:
            self._reads.discard(read)

    def segment(self, read: SegmentRead, name: str) -> Segment:
        """Open one segment.

        One whose sound is levelled is read whole first; any other is passed on as Plex sends it,
        as is one too big to be held whole, or one of a levelled original while as many are held
        as there is room for. Raises ``ValueError`` for a name that is not a plain segment file
        name, and ``StreamGone`` once the stream ends or the read is cancelled.
        """
        content_type = segment_type(name)
        stream = self._touch(read.stream_id, read.user, read=True, by_tv=read.by_tv)
        if stream.hevc:
            # Plex names the fragments of an fMP4 play like MPEG-TS ones.
            content_type = _CONTENT_TYPES["mp4"]
        with self._lock:
            stream.read_at = stream.last_access
            if _INIT_NAME_RE.fullmatch(name):
                start = before = None
            else:
                number = int(name.split(".", 1)[0])
                start = stream.starts.get(number)
                before = stream.starts.get(number - 1, start)
            if stream.tv_read and start is not None:
                stream.read_from_s = start
                stream.read_last = start == stream.starts[max(stream.starts)]
                stream.tv_read_at = stream.last_access
        base, token = self._creds()
        path = f"{posixpath.dirname(stream.child_path)}/{name}"

        def still_wanted() -> None:
            self.peek(read.stream_id, read.user)
            if read.unwanted:
                raise StreamGone("the segment is no longer wanted")

        still_wanted()
        deadline = self._clock() + SEGMENT_DEADLINE_SECONDS

        def send() -> tuple[requests.Response, Callable[[], None]]:
            _reading.read = read
            try:
                try:
                    return self._send(
                        base, token, path, op="segment", deadline=deadline, check=still_wanted
                    )
                except PlexUnavailable:
                    # A TV's own player stops at a failed segment, where a page's asks again.
                    if not read.by_tv or self._clock() + SEGMENT_RETRY_SECONDS >= deadline:
                        raise
                logger.info("plex_stream: a TV's segment failed, asking Plex again")
                time.sleep(SEGMENT_RETRY_SECONDS)
                return self._send(
                    base, token, path, op="segment", deadline=deadline, check=still_wanted
                )
            finally:
                _reading.read = None

        def opened() -> tuple[Iterator[bytes], int | None]:
            """The segment's body as it comes, and its length where Plex says it."""
            response, go_on = send()
            chunks = self._chunks(response, go_on, still_wanted)
            if read.by_tv and name.endswith(".ts") and not stream.hevc:
                return _with_picture(chunks, before, start), _length(response)
            return chunks, _length(response)

        def passed_on() -> Segment:
            chunks, length = opened()
            return Segment(chunks, content_type, length)

        levels = name.endswith(".ts") and stream.loud == "on" and self._leveller is not None
        if not levels:
            return passed_on()
        big = stream.quality == ORIGINAL
        if big and not self._levelled_originals.acquire(timeout=WARM_UP_WAIT_SECONDS):
            self._unlevelled(stream, "no_room")
            return passed_on()
        release = _once(self._levelled_originals.release if big else lambda: None)
        held = io.BytesIO()
        try:
            chunks, declared = opened()
            cap = LEVELLED_SEGMENT_MAX_BYTES if big else _SEGMENT_MAX_BYTES
            if declared is not None and declared > cap:
                release()
                self._unlevelled(stream, "too_big")
                return Segment(chunks, content_type, declared)
            for chunk in chunks:
                if held.tell() + len(chunk) > cap:
                    # What came so far goes first, then the rest as Plex sends it.
                    release()
                    self._unlevelled(stream, "too_big")
                    held.seek(0)
                    so_far = iter(functools.partial(held.read, _SEGMENT_CHUNK_BYTES), b"")
                    rest = itertools.chain(so_far, [chunk], chunks)
                    return Segment(rest, content_type, declared, drop=held.close)
                held.write(chunk)
            # getvalue hands over the buffer itself, so the segment is held once.
            body = self._level(stream, read, int(name[:-3]), held.getvalue())
        except BaseException as exc:
            release()
            held.close()
            _clear_frames(exc)
            raise
        whole, drop = _whole(body)
        return Segment(whole, content_type, len(body), release, drop)

    def _unlevelled(self, stream: _Stream, kind: str) -> None:
        """Say once of *stream* that a segment of it plays unlevelled, and why."""
        with self._levelled:
            new_kind = kind not in stream.level_failures_said
            stream.level_failures_said.add(kind)
        if new_kind:
            logger.warning(
                "plex_stream: a segment could not be levelled (%s); it plays unlevelled", kind
            )

    @staticmethod
    def _chunks(
        response: requests.Response, go_on: Callable[[], None], still_wanted: Callable[[], None]
    ) -> Generator[bytes]:
        """*response*'s body as it comes, closed once read or given up."""
        failure = ""
        try:
            encoding = (response.headers.get("Content-Encoding", "") or "").strip().lower()
            if encoding and encoding != "identity":
                logger.warning("plex_stream: segment got an encoded body")
                raise PlexUnavailable("Plex sent an unusable response")
            for chunk in _CheckedBody(response, go_on).iter_content(_SEGMENT_CHUNK_BYTES):
                if chunk:
                    yield chunk
        except requests.RequestException as exc:
            failure = type(exc).__name__
        finally:
            response.close()
        if failure:
            still_wanted()
            logger.warning("plex_stream: segment could not reach Plex (%s)", failure)
            raise PlexUnavailable("Plex could not be reached")

    def _level(self, stream: _Stream, read: SegmentRead, number: int, body: bytes) -> bytes:
        """Segment *number* of *stream*, *body* as Plex sent it, levelled where the stream is.

        The end of the segment before warms the levelling up, if it was levelled lately: one
        being levelled now is waited for a while. A failure gives Plex's own bytes for that
        segment; after ``LEVEL_FAILURES_ALLOWED`` in a row the stream plays on unlevelled.
        """
        with self._levelled:
            if stream.loud != "on" or self._leveller is None:
                return body
            self._levelled.wait_for(
                lambda: number - 1 not in stream.levelling, timeout=WARM_UP_WAIT_SECONDS
            )
            if self._streams.get(read.stream_id) is not stream:
                raise StreamGone("stream is gone")
            if stream.loud != "on":
                return body
            warm_up = stream.tails.get(number - 1, ())
            stream.levelling[number] = stream.levelling.get(number, 0) + 1

        def heard(tail: tuple[bytes, ...]) -> None:
            # Kept before the wait for a turn: the next segment may not wait that long for this.
            with self._levelled:
                if stream.loud == "on":
                    self._keep_tail(stream, read, number, tail)

        try:
            levelled = self._leveller.level(body, warm_up, read.hold_process, heard)
        # Whatever the leveller raises, the segment plays unlevelled rather than breaking the stream.
        except Exception as exc:
            if read.unwanted:
                # Says how the stream ended, where it did.
                self.peek(read.stream_id, read.user)
                raise StreamGone("the segment is no longer wanted") from None
            kind = getattr(exc, "kind", type(exc).__name__)
            # The next segment warms up from this one as it plays, so its join does not click.
            # Levelled sound lags one AAC frame and this does not, so a join to a levelled
            # neighbour drops or repeats a frame: lining them up would mean rewriting Plex's TS.
            tail = tail_of(body)
            with self._levelled:
                if stream.loud != "on":
                    return body
                stream.level_failures += 1
                new_kind = kind not in stream.level_failures_said
                stream.level_failures_said.add(kind)
                given_up = stream.level_failures >= LEVEL_FAILURES_ALLOWED
                if given_up:
                    stream.loud = "failed"
                    self._drop_levelling([stream])
                else:
                    self._keep_tail(stream, read, number, tail)
            if new_kind:
                logger.warning(
                    "plex_stream: levelling a segment failed (%s, exit %s); it plays unlevelled",
                    kind,
                    getattr(exc, "code", None),
                )
            if given_up:
                logger.warning(
                    "plex_stream: levelling failed %d times in a row; the stream plays unlevelled",
                    LEVEL_FAILURES_ALLOWED,
                )
            return body
        finally:
            with self._levelled:
                remaining = stream.levelling.get(number, 0) - 1
                if remaining > 0:
                    stream.levelling[number] = remaining
                else:
                    stream.levelling.pop(number, None)
                self._levelled.notify_all()
        with self._levelled:
            if stream.loud == "on":
                if not levelled.waited_out:
                    stream.level_failures = 0
                self._keep_tail(stream, read, number, levelled.tail)
        return levelled.data

    def _keep_tail(
        self, stream: _Stream, read: SegmentRead, number: int, tail: tuple[bytes, ...]
    ) -> None:
        """Keep *tail* as the warm-up for the segment after *number*; the lock must be held."""
        if not tail or self._streams.get(read.stream_id) is not stream:
            return
        stream.tails[number] = tail
        while len(stream.tails) > _TAILS_KEPT:
            del stream.tails[next(iter(stream.tails))]

    def _drop_levelling(self, streams: Iterable[_Stream]) -> None:
        """Forget what levelling *streams* holds and wake whoever waits on it; the lock must
        be held."""
        for stream in streams:
            stream.tails.clear()
            stream.levelling.clear()
        self._levelled.notify_all()

    def get(self, stream_id: str, user: str) -> StreamInfo:
        stream = self._touch(stream_id, user)
        with self._lock:
            return self._info(stream, self._clock())

    def _info(self, stream: _Stream, until: float) -> StreamInfo:
        """*stream* as callers see it, its time counted to *until*; the lock must be held."""
        viewing = self._viewings.get((stream.user, stream.rating_key))
        return StreamInfo(
            rating_key=stream.rating_key,
            quality=stream.quality,
            info=dict(stream.info),
            elapsed_s=until - stream.viewing_started,
            saved_played_s=viewing.saved_played_s if viewing else 0.0,
            saved_position_s=viewing.saved_position_s if viewing else None,
            order=stream.order,
            loud=stream.loud,
            sound_copied=stream.sound_copied,
        )

    def note_saved(self, user: str, stream: StreamInfo, position_s: float, played_s: float) -> None:
        """Remember the place and played time *stream* just saved for *user*'s viewing."""
        with self._lock:
            viewing = self._viewings.get((user, stream.rating_key))
            if viewing is not None:
                viewing.saved_position_s = position_s
                viewing.saved_played_s = played_s
                viewing.saved_at = self._clock()
                viewing.saved_order = max(viewing.saved_order, stream.order)

    def _gone(self, stream_id: str, user: str) -> StreamGone:
        """Why *user* has no such stream; the lock must be held."""
        _, reaped = self._reaped.get(stream_id, (0.0, None))
        if reaped is not None and reaped.user == user:
            since = self._viewings.get(reaped.item)
            if since is not None and since.started > reaped.order:
                return StreamReplaced(
                    "a newer stream of the item was started since", self._playing_page(reaped.item)
                )
        _, item, order = self._replaced.get(stream_id, (0.0, ("", ""), 0))
        viewing = self._viewings.get(item)
        # A start that fails replaces nothing.
        taken = viewing is not None and viewing.started >= order
        if item[0] == user and (taken or any(i == item for i, _ in self._opening)):
            return StreamReplaced(
                "a newer stream of the item replaced this one", self._playing_page(item)
            )
        if self._stopped.get(stream_id, (0.0, ""))[1] == user:
            return StreamStopped("the stream was stopped")
        return StreamGone("stream is gone")

    def peek(self, stream_id: str, user: str) -> StreamInfo:
        """As ``get``, without counting as use of the stream, so an idle one still ends on time."""
        with self._lock:
            stream = self._streams.get(stream_id)
            if stream is None or stream.user != user:
                raise self._gone(stream_id, user)
            return self._info(stream, stream.last_access)

    def plays(self, user: str, rating_key: str) -> bool:
        """Whether *user* has a stream of the item, or one on its way."""
        item = (user, rating_key)
        with self._lock:
            return (
                any(s.item == item for s in self._streams.values())
                or any(i == item for i, _ in self._opening)
                or any((s.user, s.rating_key) == item and not s.unwanted for s in self._starting)
            )

    def playing_items(self) -> frozenset[tuple[str, str]]:
        """Each user and rating key of an item the user has a stream of, or one on its way."""
        with self._lock:
            return frozenset(
                {s.item for s in self._streams.values()}
                | {item for item, _ in self._opening}
                | {(s.user, s.rating_key) for s in self._starting if not s.unwanted}
            )

    def playing_keys(self) -> frozenset[str]:
        """The rating keys of every item any user has a stream of, or one on its way."""
        return frozenset(rating_key for _, rating_key in self.playing_items())

    def allow(self, stream_id: str, user: str, allowed: Callable[[], bool]) -> None:
        """Have the reaper stop the stream once *allowed* says no; raises ``StreamGone``."""
        with self._lock:
            stream = self._streams.get(stream_id)
            if stream is None or stream.user != user:
                raise self._gone(stream_id, user)
            stream.allowed = allowed

    def failed_original(self, rating_key: str, user: str) -> bool:
        """Whether an original of the item lately would not start for *user*, who is not offered
        it for a while: a restart of their viewing goes on without it where Plex refused it."""
        now = self._clock()
        with self._lock:
            failed = self._failed_originals.get((user, rating_key))
            viewing = self._viewings.get((user, rating_key))
        restart = viewing is not None and now - viewing.touched <= IDLE_TIMEOUT_SECONDS
        return failed is not None and (now <= failed.until or (failed.known and restart))

    def copies_video(self, rating_key: str, file: str, user: str = "") -> bool:
        """Whether Plex would send this item's video as it is to *user*, remembered per *file*
        for a while. Asked on the way to a real start: the hovers give way before Plex is.

        A restart of *user*'s viewing keeps the answer it has, however old. Only asks Plex for
        its decision, and stops the session the question named. When Plex cannot say, its
        earlier answer stands; without one, False. False too while ``failed_original``.
        """
        if not _RATING_KEY_RE.fullmatch(rating_key) or self.failed_original(rating_key, user):
            return False
        now = self._clock()
        with self._lock:
            held = self._copies.get((rating_key, file))
            viewing = self._viewings.get((user, rating_key))
        if held is not None:
            restart = viewing is not None and now - viewing.touched <= IDLE_TIMEOUT_SECONDS
            if now <= held.until or (held.known and restart):
                return held.copied

        def decide() -> tuple[str, bytes]:
            session_id = SESSION_PREFIX + secrets.token_urlsafe(16)
            body = self._get(
                base,
                token,
                f"{_TRANSCODE}/decision",
                op="decision",
                params=_session_params(session_id, rating_key, ORIGINAL, False),
                extra_headers={"X-Plex-Session-Identifier": session_id},
                max_bytes=_PLAYLIST_MAX_BYTES,
                timeout=_QUIET_TIMEOUT,
            )
            return session_id, body

        try:
            base, token = self._creds()
            with self.giving_way(rating_key) as hovered:
                try:
                    session_id, body = decide()
                except PlexError as exc:
                    if not hovered or not isinstance(exc, _Answered):
                        raise
                    # Plex may refuse only because of the hover: it is asked once more.
                    session_id, body = decide()
        except PlexError:
            known = held is not None and held.known
            until = self._clock() + COPY_FAILURE_KEEP_SECONDS
            verdict = _CopyVerdict(held is not None and held.copied, known, until)
        else:
            self._call_quietly("stop", session_id)
            verdict = _CopyVerdict(_video_copied(body), True, now + COPY_VERDICT_KEEP_SECONDS)
        with self._lock:
            self._copies = {
                k: v for k, v in self._copies.items() if now - v.until <= VIEWING_KEEP_SECONDS
            }
            self._copies[(rating_key, file)] = verdict
        return verdict.copied

    def subtitle_file(self, subtitle_id: str, ext: str) -> bytes:
        """The subtitle file beside a video that Plex lists as track *subtitle_id*, whose
        extension is *ext*. Only reads. Raises ``PlexError`` where Plex cannot give it."""
        if not _ID_RE.fullmatch(subtitle_id) or ext not in ("srt", "ass", "ssa", "vtt"):
            raise PlexItemNotFound("Item not found in Plex")
        base, token = self._creds()
        return self._get(
            base,
            token,
            f"/library/streams/{subtitle_id}.{ext}",
            op="subtitle file",
            max_bytes=_SUBTITLE_MAX_BYTES,
        )

    def reaped(self, stream_id: str, user: str) -> StreamInfo:
        """Return a stream of *user*'s the reaper stopped lately, for a late save of its progress.

        Its played time ends at its last use, since nothing was played once it went idle.
        Raises ``StreamGone`` for any other stream, someone else's included, and once a newer
        stream of the same item saved a place, which a late save would overwrite.
        """
        with self._lock:
            reaped_at, stream = self._reaped.get(stream_id, (0.0, None))
            if (
                stream is None
                or stream.user != user
                or self._clock() - reaped_at > REAPED_KEEP_SECONDS
            ):
                raise StreamGone("stream is gone")
            viewing = self._viewings.get(stream.item)
            if viewing is not None and viewing.saved_order > stream.order:
                raise StreamGone("stream is gone")
            return self._info(stream, stream.last_access)

    def _cancel_reads(self, ids: Iterable[str]) -> None:
        """Cancel the reads of the streams *ids*, which ended; the lock must be held."""
        ended = set(ids)
        for read in self._reads:
            if read.stream_id in ended:
                read.cancel()

    def stop(self, stream_id: str, user: str) -> None:
        """Stop the stream, and mark it stopped on purpose; one the reaper stopped is marked too."""
        with self._lock:
            now = self._clock()
            stream = self._streams.get(stream_id)
            known = stream if stream is not None else self._reaped.get(stream_id, (0.0, None))[1]
            if known is not None and known.user == user:
                self._stopped = {
                    sid: kept
                    for sid, kept in self._stopped.items()
                    if now - kept[0] <= VIEWING_KEEP_SECONDS
                }
                self._stopped[stream_id] = (now, user)
            if stream is None or stream.user != user:
                raise StreamGone("stream is gone")
            del self._streams[stream_id]
            self._cancel_reads([stream_id])
            self._drop_levelling([stream])
            viewing = self._viewings.get(stream.item)
            if viewing is not None:
                viewing.asked = float("-inf")
        self._call_quietly("stop", stream.session_id)

    def end(self, stream_id: str, user: str) -> None:
        """Stop the stream as the reaper does, so that a late save of its progress is kept."""
        with self._lock:
            stream = self._streams.get(stream_id)
            if stream is None or stream.user != user:
                raise self._gone(stream_id, user)
            self._end([stream_id], self._clock())
        self._save_places()
        self._call_quietly("stop", stream.session_id)

    def _end(self, ids: list[str], now: float) -> list[_Stream]:
        """Drop the streams as reaped and return them, to stop on Plex; the lock must be held.

        As with a stop, their pages give up their claim on the items, so another page's own
        start of one plays.
        """
        ended = {sid: self._streams.pop(sid) for sid in ids}
        self._cancel_reads(ended)
        self._drop_levelling(ended.values())
        self._note_unsaved(ended.values())
        for stream in ended.values():
            viewing = self._viewings.get(stream.item)
            if viewing is not None:
                viewing.asked = float("-inf")
        self._reaped = {
            sid: kept for sid, kept in self._reaped.items() if now - kept[0] <= VIEWING_KEEP_SECONDS
        }
        self._reaped.update((sid, (now, s)) for sid, s in ended.items())
        return list(ended.values())

    def _note_unsaved(self, streams: Iterable[_Stream]) -> None:
        """Hold, to save, the place of each of *streams* a TV read on past the last save of its
        item's place by a page; the lock must be held.

        The place is where the TV's last read starts, less what it may hold ahead, but never
        behind the last save, nor further on than the time since that save allows."""
        for stream in streams:
            viewing = self._viewings.get(stream.item)
            if (
                stream.read_from_s is None
                or viewing is None
                or viewing.saved_order > stream.order
                or stream.tv_read_at <= viewing.saved_at + TV_READ_SAVED_WITHIN_SECONDS
                or stream.tv_read_at <= stream.noted_read_at
            ):
                continue
            stream.noted_read_at = stream.tv_read_at
            saved = viewing.saved_position_s or 0.0
            place = min(
                max(saved, stream.read_from_s - TV_READ_AHEAD_SECONDS),
                saved + (stream.tv_read_at - viewing.saved_at),
            )
            played = viewing.saved_played_s + (place - saved)
            self._unsaved.append(
                (
                    stream.user,
                    self._info(stream, stream.last_access),
                    place,
                    played,
                    stream.read_last,
                )
            )

    def save_places(self) -> None:
        """Save where TVs read to in the live streams no page saved since, as before the process
        ends: a cast plays on past a restart, and its page may be asleep."""
        with self._lock:
            self._note_unsaved(self._streams.values())
        self._save_places()

    def _save_places(self) -> None:
        """Save the places held by ``_note_unsaved``; the lock must not be held."""
        with self._lock:
            unsaved, self._unsaved = self._unsaved, []
        saver = self._place_saver
        if saver is None:
            return
        for user, info, position_s, played_s, finished in unsaved:
            try:
                saver(user, info, position_s, played_s, finished)
            except Exception:
                # A place not saved must not keep a stream from being stopped.
                logger.warning(
                    "plex_stream: the place a TV read to could not be saved", exc_info=True
                )

    def reap(self, now: float | None = None) -> int:
        """Stop streams idle past their timeout or no longer allowed, and ping the rest and tell
        Plex whether each plays or is paused; return how many stopped.

        Plex counts a session it is told nothing of as paused, however often it is pinged, and
        ends one paused for longer than its own limit.
        """
        now = self._clock() if now is None else now
        with self._lock:
            asked = {sid: s.allowed for sid, s in self._streams.items() if s.allowed is not None}
        refused = {sid for sid, allowed in asked.items() if _says_no(allowed)}
        with self._lock:
            ended = [
                sid
                for sid, s in self._streams.items()
                if sid in refused
                or now - s.last_access
                > (TV_IDLE_TIMEOUT_SECONDS if s.tv_read else IDLE_TIMEOUT_SECONDS)
            ]
            stopped = self._end(ended, now)
            # A cast whose page sleeps may never be saved by it: its place so far.
            self._note_unsaved(
                s
                for s in self._streams.values()
                if s.tv_read and now - s.last_access > TV_QUIET_SAVE_SECONDS
            )
            live = [(sid, s.session_id) for sid, s in self._streams.items()]
        self._save_places()
        for stream in stopped:
            self._call_quietly("stop", stream.session_id)
        began = self._clock()
        expired: list[tuple[str, str]] = []
        kept: list[tuple[str, str]] = []
        for stream_id, session_id in live:
            if self._clock() - began > REAP_PING_BUDGET_SECONDS:
                break
            if self._call_quietly("ping", session_id):
                expired.append((stream_id, session_id))
            else:
                kept.append((stream_id, session_id))
        # Only once all are pinged: slow reports must not keep a stream from its ping.
        for stream_id, session_id in kept:
            if self._clock() - began > REAP_PING_BUDGET_SECONDS:
                break
            self._report(stream_id, session_id)
        if expired:
            with self._lock:
                # Pings ran unlocked: a stream stopped or replaced since is not this one.
                gone = [
                    sid
                    for sid, session_id in expired
                    if (s := self._streams.get(sid)) is not None and s.session_id == session_id
                ]
                dropped = self._end(gone, self._clock())
            if gone:
                logger.info(
                    "plex_stream: %d stream(s) no longer on Plex were dropped, their session"
                    " having expired",
                    len(gone),
                )
            self._save_places()
            for stream in dropped:
                self._say_stopped(stream.session_id)
        self.watch_adds()
        return len(stopped)

    def stop_all(self, budget: float = SHUTDOWN_BUDGET_SECONDS) -> None:
        """Stop every live stream on Plex, waiting at most *budget* seconds in all."""
        with self._lock:
            sessions = [s.session_id for s in self._streams.values()]
            self._cancel_reads(self._streams)
            self._drop_levelling(self._streams.values())
            # A Cast goes on after the restart, and its page may be asleep: its place so far.
            self._note_unsaved(self._streams.values())
            self._streams.clear()
        self._save_places()
        threads = [
            threading.Thread(target=self._call_quietly, args=("stop", sid), daemon=True)
            for sid in sessions
        ]
        for thread in threads:
            thread.start()
        end = time.monotonic() + budget
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))

    def tidy_orphans(self) -> int:
        """Stop Plex transcode sessions mediaman started but no longer tracks; return how many.

        Meant for startup, so Plex trouble is logged and reported as 0 rather than raised; while
        Plex is not set up there is nothing to tidy, and nothing is said.
        """
        creds = self._credentials()
        if creds is None or not creds[0] or not creds[1]:
            return 0
        try:
            base, token = self._creds()
            raw = self._get(
                base,
                token,
                "/transcode/sessions",
                op="sessions",
                max_bytes=_PLAYLIST_MAX_BYTES,
                extra_headers={"Accept": "application/json"},
            )
            container = json.loads(raw).get("MediaContainer") or {}
            entries = container.get("TranscodeSession") or []
        except (PlexError, ValueError, AttributeError) as exc:
            logger.warning(
                "plex_stream: could not list transcode sessions (%s)", type(exc).__name__
            )
            return 0
        with self._lock:
            ours = {s.session_id for s in self._streams.values()} | self._issued
        orphans = []
        for entry in entries:
            key = str(entry.get("key", "")) if isinstance(entry, dict) else ""
            session_id = key.rsplit("/", 1)[-1]
            if session_id.startswith(SESSION_PREFIX) and session_id not in ours:
                orphans.append(session_id)
        for session_id in orphans:
            self._call_quietly("stop", session_id)
        return len(orphans)

    def _touch(
        self, stream_id: str, user: str, *, read: bool = False, by_tv: bool = False
    ) -> _Stream:
        with self._lock:
            stream = self._streams.get(stream_id)
            if stream is None or stream.user != user:
                raise self._gone(stream_id, user)
            stream.last_access = self._clock()
            if read and (stream.tv or by_tv):
                stream.tv_read = True
            elif read:
                # Back with its player: an AirPlay TV no longer reads it.
                stream.tv_read = False
            viewing = self._viewings.setdefault(
                (user, stream.rating_key), _Viewing(stream.viewing_started, stream.last_access)
            )
            viewing.touched = stream.last_access
            return stream

    def _creds(self) -> tuple[str, str]:
        creds = self._credentials()
        if creds is None or not creds[0] or not creds[1]:
            raise PlexNotConfigured("Plex is not set up")
        url, token = creds
        parts = urlsplit(url.strip())
        if (
            parts.scheme.lower() not in {"http", "https"}
            or not parts.hostname
            or "@" in parts.netloc
        ):
            raise PlexNotConfigured("the Plex address is not a valid http(s) address")
        return f"{parts.scheme.lower()}://{parts.netloc}{parts.path.rstrip('/')}", token

    def _open_session(
        self,
        base: str,
        token: str,
        session_id: str,
        rating_key: str,
        quality: str,
        burn_subtitles: bool,
        deadline: float,
        tv: TvTracks | None,
        tracks: Tracks | None = None,
        level: bool = False,
        hevc: bool = False,
    ) -> tuple[str, bool, dict[int, float], str | None]:
        """Open the session; return its child playlist's path, whether its segments are
        ones that can be levelled, where each segment ends, and the codec of its sound where
        Plex sends it as it is."""
        chosen = tv or tracks
        params = _session_params(
            session_id,
            rating_key,
            quality,
            burn_subtitles,
            tv,
            chosen,
            level and self._leveller is not None,
            hevc,
        )
        session_header = {"X-Plex-Session-Identifier": session_id}
        decided = b""
        # start.m3u8 answers 400 unless a decision for the same session came first.
        for action in ("decision", "start.m3u8"):
            # The session keeps the tracks its decision found selected, whatever is selected later.
            selecting = (
                self._tracks_selected(base, token, rating_key, chosen, deadline)
                if action == "decision"
                else contextlib.nullcontext()
            )
            with selecting:
                body = self._get(
                    base,
                    token,
                    f"{_TRANSCODE}/{action}",
                    op=action,
                    params=params,
                    extra_headers=session_header,
                    max_bytes=_PLAYLIST_MAX_BYTES,
                    deadline=deadline,
                )
            if action == "decision":
                _check_playable(body)
                decided = body
            if action == "decision" and hevc and not _video_transcoded(body):
                raise HevcNotTranscoded
            if hevc and _names_other_than_hevc(body, action):
                raise HevcNotTranscoded
            if action == "decision" and quality == ORIGINAL and not _video_copied(body):
                raise _Unservable("Plex would not copy the video")
            if action == "decision" and chosen is not None:
                _check_tracks(body, chosen)
        child_path = _child_path(body)
        # Plex answers 404 for every segment until the child playlist has been read once.
        playlist = self._get(
            base, token, child_path, op="playlist", max_bytes=_PLAYLIST_MAX_BYTES, deadline=deadline
        )
        text = playlist.decode("utf-8", "replace")
        if hevc and "#EXT-X-MAP" not in text:
            raise HevcNotTranscoded
        if quality == ORIGINAL or hevc:
            # A copied video may be packaged in a way mediaman does not serve: know it now.
            _rewrite_playlist(text, init=hevc)
        levellable = _only_ts(text)
        if level and self._leveller is not None and levellable:
            logger.info(
                "plex_stream: reducing loud sounds of item %s (%s audio)",
                rating_key,
                _audio_codec(decided),
            )
        return child_path, levellable, _segment_starts(text), _sound_copied(decided)

    @contextlib.contextmanager
    def _tracks_selected(
        self, base: str, token: str, rating_key: str, chosen: Tracks | None, deadline: float
    ) -> Iterator[None]:
        """Have *chosen*'s tracks selected on Plex for the item while the block runs.

        Plex decides on the tracks selected for the item's part, the same for every client, so
        where they differ the chosen ones are selected, and Plex's own put back as the block
        ends, however it ends. Only what differs is written: a subtitle of None burns none,
        and leaves Plex's selection of subtitles as it is. Plex's own is held until it is put
        back, and a selection a start left behind is put right before anything else, never
        taken for Plex's own. Raises ``TrackUnavailable`` when Plex refuses the chosen tracks.
        Starts of one item take turns.
        """
        with self._taking_turns(rating_key, deadline):
            with self._lock:
                held = self._held.get(rating_key)
            asked = {} if chosen is None else _ids(chosen.audio, chosen.subtitle)
            if not asked and held is None:
                yield
                return
            found = self._selection(base, token, rating_key, chosen, deadline)
            if found is None:
                yield
                return
            part, now = found[0], _ids(*found[1:])
            original = now | (held.ids if held is not None and held.part == part else {})
            want = original | asked
            writes = {name: id_ for name, id_ in want.items() if id_ != now[name]}
            if not writes:
                self._hold(rating_key, part, original, now)
                try:
                    yield
                finally:
                    # Puts back Plex's own where a selection left behind is what was asked.
                    self._put_back(base, token, rating_key)
                return
            self._hold(rating_key, part, original, now, want)
            refused = False
            try:
                self._select(base, token, part, writes, deadline=deadline)
            except _Answered:
                # Plex did nothing it was asked.
                self._hold(rating_key, part, original, now)
                refused = True
            except PlexUnavailable:
                # Plex may have done it all the same.
                self._put_back(base, token, rating_key)
                refused = True
            except BaseException:
                self._put_back(base, token, rating_key)
                raise
            if refused and any(want[name] != original[name] for name in asked):
                raise TrackUnavailable("Plex would not select the tracks")
            if refused:
                # Only a selection left behind was to be put right; it plays as it is.
                logger.warning("plex_stream: could not put item %s's selection right", rating_key)
                yield
                return
            try:
                yield
            finally:
                self._put_back(base, token, rating_key)

    @contextlib.contextmanager
    def _taking_turns(self, rating_key: str, deadline: float) -> Iterator[None]:
        with self._lock:
            lock, holders = self._deciding.setdefault(rating_key, (threading.Lock(), [0]))
            holders[0] += 1
        try:
            if not lock.acquire(timeout=max(0.0, deadline - self._clock())):
                raise PlexUnavailable("Plex took too long")
            try:
                yield
            finally:
                lock.release()
        finally:
            with self._lock:
                holders[0] -= 1
                if not holders[0]:
                    del self._deciding[rating_key]

    def _selection(
        self, base: str, token: str, rating_key: str, chosen: Tracks | None, deadline: float
    ) -> tuple[str, str, str] | None:
        """``(part id, audio id, subtitle id or "0")`` selected on Plex for the part that plays,
        which a session plays; None when Plex names no such part. What *chosen* saw serves
        where no selection was written since."""
        seen = chosen.seen if chosen is not None else None
        with self._lock:
            fresh = seen is not None and seen.mark == self._writes
        if seen is not None and fresh:
            return seen.part, seen.audio, seen.subtitle
        return _part_selection(self._playing_part(base, token, rating_key, deadline))

    def _playing_part(
        self, base: str, token: str, rating_key: str, deadline: float
    ) -> Element | None:
        """The part of the version that plays, as Plex has it now; None when it names none."""

        def item(params: Mapping[str, str] | None = None) -> Element | None:
            body = self._get(
                base,
                token,
                f"/library/metadata/{rating_key}",
                op="metadata",
                params=params,
                max_bytes=_PLAYLIST_MAX_BYTES,
                deadline=deadline,
            )
            try:
                root: Element = ET.fromstring(body)
                return root.find("./*")
            except (ParseError, ValueError, LookupError):
                return None

        node = item()
        # Plex says which files are there only when asked, which one version needs not.
        if node is not None and len(node.findall("Media")) > 1:
            node = item({"checkFiles": "1"})
        return None if node is None else part_of(node)

    def _hold(
        self, rating_key: str, part: str, original: dict[str, str], *states: dict[str, str]
    ) -> None:
        """Hold Plex's *original* ids of each field that differs from it in any of *states*,
        which Plex may be in until the next hold; forget the item where none does."""
        ids = {name: id_ for name, id_ in original.items() if any(s[name] != id_ for s in states)}
        held = _Held(part, ids) if ids else None
        with self._lock:
            if self._held.get(rating_key) == held:
                return
            if held is None:
                del self._held[rating_key]
            else:
                self._held[rating_key] = held
        if self._db is None:
            return
        try:
            held_selections.save(self._db(), rating_key, part, ids)
        except sqlite3.Error as exc:
            logger.warning(
                "plex_stream: could not keep the selection held for item %s (%s)",
                rating_key,
                type(exc).__name__,
            )

    def put_back_held(self) -> int:
        """Put back on Plex each selection held, as an earlier run or a refused put-back left
        them; return how many were put back.

        Meant for startup: Plex trouble is logged, and what is still held waits for the next
        start of its item.
        """
        if self._db is not None:
            try:
                rows = held_selections.load(self._db())
            except sqlite3.Error as exc:
                logger.warning(
                    "plex_stream: could not read held selections (%s)", type(exc).__name__
                )
                rows = []
            with self._lock:
                for rating_key, part, ids in rows:
                    if ids:
                        self._held.setdefault(rating_key, _Held(part, ids))
        with self._lock:
            keys = list(self._held)
        creds = self._credentials()
        if not keys or creds is None or not creds[0] or not creds[1]:
            return 0
        put_back = 0
        try:
            base, token = self._creds()
            for rating_key in keys:
                deadline = self._clock() + START_DEADLINE_SECONDS
                with self._taking_turns(rating_key, deadline):
                    put_back += self._put_back(base, token, rating_key)
        except PlexError as exc:
            logger.warning("plex_stream: could not put held selections back (%s)", exc)
        return put_back

    def add_subtitle(self, rating_key: str, key: str) -> str | None:
        """Have Plex add the subtitle its search found under *key* to the item; the id of the
        new track, or None where Plex had not shown it by the deadline.

        Plex selects what it adds for every client alike, which would make it everyone's
        default: the part's selection is held while it adds and put back once the new track
        shows. However the wait ends short of that, the selection is put back at once, stays
        held, and is watched by ``reap`` until the track shows or ``ADD_WATCH_SECONDS`` pass,
        since Plex may finish the add, and select it, later.
        """
        base, token = self._creds()
        deadline = self._clock() + ADD_SUBTITLE_SECONDS
        with self._taking_turns(rating_key, deadline):
            found = self._part_subtitles(base, token, rating_key, deadline)
            if found is None:
                raise PlexItemNotFound("Item not found in Plex")
            (part, audio, subtitle), had = found
            with self._lock:
                held = self._held.get(rating_key)
            original = _ids(audio, subtitle) | (
                held.ids if held is not None and held.part == part else {}
            )
            self._hold(rating_key, part, original, dict.fromkeys(original, ""))
            settled = False
            try:
                try:
                    self._get(
                        base,
                        token,
                        f"/library/metadata/{rating_key}/subtitles",
                        method="PUT",
                        op="add subtitle",
                        params={"key": key},
                        max_bytes=_PLAYLIST_MAX_BYTES,
                        deadline=deadline,
                    )
                except _Answered:
                    # Plex did nothing it was asked.
                    settled = self._put_back(base, token, rating_key)
                    raise
                while self._clock() < deadline:
                    time.sleep(_ADD_POLL_SECONDS)
                    now = self._part_subtitles(base, token, rating_key, deadline)
                    new = sorted(now[1] - had, key=int) if now is not None else []
                    if new:
                        self._put_back(base, token, rating_key)
                        settled = self._settle(base, token, rating_key, part, original, deadline)
                        return new[-1]
                logger.info("plex_stream: item %s's new subtitle had not shown in time", rating_key)
                return None
            finally:
                if not settled:
                    self._put_back(base, token, rating_key)
                    self._hold(rating_key, part, original, dict.fromkeys(original, ""))
                    with self._lock:
                        self._adding[rating_key] = _Adding(
                            part, original, had, self._clock() + ADD_WATCH_SECONDS
                        )

    def watch_adds(self) -> int:
        """Put Plex's own selection back on each item whose added subtitle had not settled, once
        the track shows or the watch on it ends; return how many were put back.

        One Plex cannot be asked about now is tried again on the next round, until its watch
        ends: then its selection stays held for the item's next start, or the next run.
        """
        with self._lock:
            adding = dict(self._adding)
        if not adding:
            return 0
        put_back = 0
        try:
            base, token = self._creds()
        except PlexError:
            return 0
        for rating_key, add in adding.items():
            deadline = self._clock() + START_DEADLINE_SECONDS
            over = self._clock() >= add.until
            try:
                with self._taking_turns(rating_key, deadline):
                    now = self._part_subtitles(base, token, rating_key, deadline)
                    shown = now is not None and bool(now[1] - add.had)
                    if not (shown or over):
                        continue
                    self._hold(rating_key, add.part, add.original, dict.fromkeys(add.original, ""))
                    if self._put_back(base, token, rating_key):
                        put_back += 1
                        # Plex may select its track once more, late, as it may during an add.
                        settled = self._settle(
                            base, token, rating_key, add.part, add.original, deadline
                        )
                        if not (settled or over):
                            continue
                    elif not over:
                        # Could not put it back yet: keep watching for Plex's next chance.
                        continue
            except PlexError as exc:
                logger.warning(
                    "plex_stream: could not look at item %s's new subtitle (%s)", rating_key, exc
                )
                if not over:
                    continue
            with self._lock:
                if self._adding.get(rating_key) is add:
                    del self._adding[rating_key]
        return put_back

    def _settle(
        self,
        base: str,
        token: str,
        rating_key: str,
        part: str,
        original: dict[str, str],
        deadline: float,
    ) -> bool:
        """Put Plex's own selection back once more where an add, which Plex finishes on its
        own, selected its track after the first put-back; whether it is known to be back."""
        time.sleep(_ADD_POLL_SECONDS)
        try:
            now = self._part_subtitles(base, token, rating_key, deadline)
        except PlexError:
            return False
        if now is None or now[0][0] != part:
            return False
        if any(_ids(*now[0][1:]).get(name) != id_ for name, id_ in original.items()):
            self._hold(rating_key, part, original, dict.fromkeys(original, ""))
            return self._put_back(base, token, rating_key)
        return True

    def _part_subtitles(
        self, base: str, token: str, rating_key: str, deadline: float
    ) -> tuple[tuple[str, str, str], set[str]] | None:
        """The selection of the part that plays, as ``_selection`` gives it, and the ids of its
        subtitle tracks; None when Plex names no such part."""
        part = self._playing_part(base, token, rating_key, deadline)
        selection = _part_selection(part)
        if part is None or selection is None:
            return None
        ids = {
            s.get("id", "")
            for s in part.iter("Stream")
            if s.get("streamType") == "3" and _ID_RE.fullmatch(s.get("id", ""))
        }
        return selection, ids

    def _select(
        self,
        base: str,
        token: str,
        part: str,
        ids: dict[str, str],
        *,
        deadline: float | None = None,
        timeout: tuple[float, float] = _TIMEOUT,
    ) -> None:
        with self._lock:
            self._writes += 1
        try:
            self._get(
                base,
                token,
                f"/library/parts/{part}",
                method="PUT",
                op="select",
                params=ids,
                max_bytes=_PLAYLIST_MAX_BYTES,
                deadline=deadline,
                timeout=timeout,
            )
        finally:
            with self._lock:
                self._writes += 1

    def _put_back(self, base: str, token: str, rating_key: str) -> bool:
        """Select Plex's own ids held for the item again, trying twice, and forget them once
        Plex has them; a start given up still does it. False when they stay held."""
        with self._lock:
            held = self._held.get(rating_key)
        if held is None:
            return True
        read, _reading.read = getattr(_reading, "read", None), None
        try:
            for attempt in (1, 2):
                try:
                    self._select(base, token, held.part, held.ids, timeout=_QUIET_TIMEOUT)
                # Any failure is logged and retried once; it must not break the caller.
                except Exception as exc:
                    failure = str(exc) if isinstance(exc, PlexError) else type(exc).__name__
                    logger.warning(
                        "plex_stream: putting back the tracks selected for item %s failed"
                        " (try %d of 2: %s); they were audio %s, subtitle %s",
                        rating_key,
                        attempt,
                        failure,
                        held.ids.get("audioStreamID", "unchanged"),
                        held.ids.get("subtitleStreamID", "unchanged"),
                    )
                else:
                    self._hold(rating_key, held.part, held.ids)
                    return True
            return False
        finally:
            _reading.read = read

    def _call_quietly(self, action: str, session_id: str, op: str = "") -> bool:
        """Call *action* on Plex, never raising, logged as *op* where given; return whether Plex
        answered 404 for the session. A stop also tells Plex that the session is stopped, where
        it was told of it."""
        if action == "stop":
            with self._lock:
                self._issued.discard(session_id)
        status = self._ask_quietly(f"{_TRANSCODE}/{action}", op or action, {"session": session_id})
        if action == "stop":
            if status is None:
                # Plex hangs or is away: a request thread must not wait for it a second time.
                with self._lock:
                    self._told.pop(session_id, None)
            else:
                self._say_stopped(session_id)
        return status == 404

    def _report(self, stream_id: str, session_id: str) -> None:
        """Tell Plex whether the stream plays or is paused, unless it has ended meanwhile."""
        with self._lock:
            stream = self._streams.get(stream_id)
            if stream is None:
                return
            playing = self._clock() - stream.read_at <= PLAYING_WINDOW_SECONDS
            self._told[session_id] = stream.rating_key
            self._reporting = session_id
        self._tell(session_id, stream.rating_key, "playing" if playing else "paused")
        with self._lock:
            stopped = self._reporting != session_id
            self._reporting = ""
        if stopped:
            self._say_stopped(session_id)

    def _say_stopped(self, session_id: str) -> None:
        """Tell Plex once that the session is stopped, if it was ever told of it: until then it
        lists the session as playing for minutes."""
        with self._lock:
            if self._reporting == session_id:
                # A report on its way would reach Plex after this one and list the session again,
                # so the reaper says it once that report is through.
                self._reporting = ""
                return
            rating_key = self._told.pop(session_id, None)
        if rating_key is not None:
            self._tell(session_id, rating_key, "stopped")

    def _tell(self, session_id: str, rating_key: str, state: str) -> None:
        self._ask_quietly(
            _TIMELINE,
            "timeline",
            {
                "ratingKey": rating_key,
                "key": f"/library/metadata/{rating_key}",
                "state": state,
                # Never a place: Plex would keep it as the resume place of its one account.
                "time": "0",
            },
            {"X-Plex-Session-Identifier": session_id, "X-Plex-Device-Name": "mediaman"},
        )

    def _ask_quietly(
        self,
        path: str,
        op: str,
        params: Mapping[str, str],
        extra_headers: Mapping[str, str] | None = None,
    ) -> int | None:
        """Ask for *path* on Plex, never raising, a failure logged as *op*; return the status Plex
        answered, None where it gave no answer."""
        # A start that is given up must still be able to give its session back.
        read, _reading.read = getattr(_reading, "read", None), None
        try:
            base, token = self._creds()
            self._get(
                base,
                token,
                path,
                op=op,
                params=params,
                extra_headers=extra_headers,
                max_bytes=_PLAYLIST_MAX_BYTES,
                timeout=_QUIET_TIMEOUT,
            )
        except PlexError as exc:
            status = exc.status if isinstance(exc, _Answered) else None
            if status != 404:
                logger.warning("plex_stream: %s failed (%s)", op, exc)
            return status
        except Exception as exc:
            # Best effort: a failing cleanup must not replace the error that led to it.
            logger.warning("plex_stream: %s failed (%s)", op, type(exc).__name__)
            return None
        finally:
            _reading.read = read
        return 200

    def _send(
        self,
        base: str,
        token: str,
        path: str,
        *,
        op: str,
        params: Mapping[str, str] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout: tuple[float, float] = _TIMEOUT,
        deadline: float | None = None,
        check: Callable[[], None] = lambda: None,
        method: str = "GET",
    ) -> tuple[requests.Response, Callable[[], None]]:
        """Ask for *path* on Plex with the token in a header only, inside a DNS pin; return the
        answer, its body unread, and what to run before each chunk of it.

        With a *deadline* (on the manager's clock) the call is refused once it has passed, and
        its timeouts never run beyond it, nor the reading of the body. *check* runs before each
        chunk of the body and after a failure to reach Plex, and may raise to end the call.
        """

        def still_wanted() -> None:
            check()
            _check_start()

        still_wanted()
        if deadline is not None:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise PlexUnavailable("Plex took too long")
            timeout = (min(timeout[0], remaining), min(timeout[1], remaining))
        url = base + path
        allowed = self._allowed_hosts() if callable(self._allowed_hosts) else self._allowed_hosts
        safe, hostname, pinned_ips = resolve_safe_outbound_url(url, allowed_hosts=allowed)
        if not safe:
            raise PlexUnavailable("the Plex address was refused by the outbound safety check")
        headers = {
            "X-Plex-Token": token,
            "X-Plex-Client-Identifier": _CLIENT_IDENTIFIER,
            "X-Plex-Product": "mediaman",
            "X-Plex-Version": __version__,
            "X-Plex-Platform": "Chrome",
            "User-Agent": _USER_AGENT,
            "Accept-Encoding": "identity",
            **(extra_headers or {}),
        }

        def go_on() -> None:
            still_wanted()
            if deadline is not None and self._clock() > deadline:
                raise PlexUnavailable("Plex took too long")

        ensure_hook_installed()
        pinned = pin(hostname, pinned_ips) if hostname and pinned_ips else contextlib.nullcontext()
        # No error raised here carries a requests exception: that names the URL, which holds the
        # Plex address and session id.
        try:
            with pinned:
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    headers=headers,
                    stream=True,
                    allow_redirects=False,
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            failure = type(exc).__name__
        else:
            # A write that took may answer with any success; a read must bring its body.
            if response.status_code == 200 or (
                method == "PUT" and 200 <= response.status_code < 300
            ):
                return response, go_on
            response.close()
            # A ping for a session Plex let expire is an end, which the reaper logs once; a
            # hover's stop may name a session Plex has not opened.
            unknown = response.status_code == 404 and op in ("ping", "hover stop")
            level = logging.INFO if unknown else logging.WARNING
            logger.log(level, "plex_stream: %s answered HTTP %s", op, response.status_code)
            raise _Answered(f"Plex answered HTTP {response.status_code}", response.status_code)
        # Outside the handler, so that what is raised here does not hold the requests error.
        still_wanted()
        logger.warning("plex_stream: %s could not reach Plex (%s)", op, failure)
        raise PlexUnavailable("Plex could not be reached")

    def _get(
        self,
        base: str,
        token: str,
        path: str,
        *,
        op: str,
        max_bytes: int,
        params: Mapping[str, str] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout: tuple[float, float] = _TIMEOUT,
        deadline: float | None = None,
        check: Callable[[], None] = lambda: None,
        method: str = "GET",
    ) -> bytes:
        """As ``_send``, with the body read whole, up to *max_bytes*."""
        response, go_on = self._send(
            base,
            token,
            path,
            op=op,
            params=params,
            extra_headers=extra_headers,
            timeout=timeout,
            deadline=deadline,
            check=check,
            method=method,
        )
        try:
            try:
                return _read_capped(
                    cast(requests.Response, _CheckedBody(response, go_on)), max_bytes
                )
            finally:
                response.close()
        except requests.RequestException as exc:
            failure = type(exc).__name__
        except (_SizeCapExceeded, _ContentTypeMismatch):
            logger.warning("plex_stream: %s got an oversized or encoded body", op)
            raise PlexUnavailable("Plex sent an unusable response") from None
        check()
        _check_start()
        logger.warning("plex_stream: %s could not reach Plex (%s)", op, failure)
        raise PlexUnavailable("Plex could not be reached")


def _says_no(allowed: Callable[[], bool]) -> bool:
    try:
        return not allowed()
    except Exception as exc:
        # One stream that cannot be asked about must not keep the round from the others.
        logger.warning("plex_stream: could not check a stream (%s)", type(exc).__name__)
        return False


def _session_params(
    session_id: str,
    rating_key: str,
    quality: str,
    burn_subtitles: bool,
    tv: TvTracks | None = None,
    tracks: Tracks | None = None,
    level: bool = False,
    hevc: bool = False,
) -> dict[str, str]:
    params = {
        "path": f"/library/metadata/{rating_key}",
        "protocol": "hls",
        "directPlay": "0",
        "directStream": "1",
        "fastSeek": "1",
        "mediaIndex": str(_versions.get(rating_key, 0)),
        "partIndex": "0",
        "offset": "0",
        "subtitles": "burn" if burn_subtitles else "none",
        "session": session_id,
    }
    if quality != ORIGINAL:
        resolution, bitrate = QUALITY_PRESETS[quality]
        params |= {"videoResolution": resolution, "maxVideoBitrate": str(bitrate)}
    copy_in = tracks.container if tracks is not None else None
    surround = tracks.surround if tracks is not None and not level else ()
    if quality == ORIGINAL and surround and (tv is not None or copy_in is not None):
        params |= {
            "directStreamAudio": "1",
            "X-Plex-Client-Profile-Extra": _SURROUND_COPY_PROFILE.format(
                container=copy_in or "mpegts", codecs=",".join(surround)
            ),
        }
    elif quality == ORIGINAL and (tv is not None or copy_in is not None):
        params |= {
            "directStreamAudio": "0",
            "audioChannelCount": "2",
            "X-Plex-Client-Profile-Extra": _TV_COPY_PROFILE.format(container=copy_in or "mpegts"),
        }
    elif tv is not None:
        params |= {
            "directStream": "0",
            "directStreamAudio": "0",
            "audioChannelCount": "2",
            "X-Plex-Client-Profile-Extra": _TV_PROFILE_HEVC if hevc else _TV_PROFILE,
        }
    elif level:
        # A TV's audio is AAC stereo already; levelling needs it so, with the video still copied.
        params |= {
            "directStreamAudio": "0",
            "audioChannelCount": "2",
            "X-Plex-Client-Profile-Extra": _AAC_PROFILE,
        }
    if tracks is not None and tracks.audio is not None:
        params["audioStreamID"] = tracks.audio
    if tracks is not None and tracks.subtitle is not None:
        params["subtitleStreamID"] = tracks.subtitle
    return params


def _ids(audio: str | None, subtitle: str | None) -> dict[str, str]:
    """The ids given, by Plex's parameter names; a subtitle of "0" is none."""
    named = (("audioStreamID", audio), ("subtitleStreamID", subtitle))
    return {name: id_ for name, id_ in named if id_ is not None}


def _part_selection(part: Element | None) -> tuple[str, str, str] | None:
    """``(part id, audio id, subtitle id or "0")`` selected in a part's metadata; None when it
    names no usable part or audio."""
    if part is None or not _ID_RE.fullmatch(part.get("id", "")):
        return None
    picked = {
        s.get("streamType"): s.get("id", "")
        for s in part.iter("Stream")
        if s.get("selected") == "1" and s.get("streamType") in ("2", "3")
    }
    audio = picked.get("2", "")
    if not _ID_RE.fullmatch(audio):
        return None
    subtitle = picked.get("3", "0")
    return part.get("id", ""), audio, subtitle if _ID_RE.fullmatch(subtitle) else "0"


def _decided_streams(body: bytes) -> list[Element]:
    """The tracks of the version a decision chose; none when it cannot be read."""
    try:
        root = ET.fromstring(body)
    except (ParseError, ValueError, LookupError):
        return []
    media = list(root.iter("Media"))
    chosen = [m for m in media if m.get("selected") == "1"] or media
    return [s for m in chosen for s in m.iter("Stream")]


def _audio_codec(body: bytes) -> str:
    """The codec of the audio track a decision plays, as Plex names it."""
    audio = [s for s in _decided_streams(body) if s.get("streamType") == "2"]
    playing = [s for s in audio if s.get("selected") == "1"] or audio
    codec = playing[0].get("codec", "") if playing else ""
    return codec if re.fullmatch(r"[A-Za-z0-9_.-]{1,20}", codec) else "unknown"


def _sound_copied(body: bytes) -> str | None:
    """The codec of the audio track a decision sends as it is; None where Plex converts it or
    the decision does not say."""
    audio = [s for s in _decided_streams(body) if s.get("streamType") == "2"]
    playing = [s for s in audio if s.get("selected") == "1"] or audio
    if not playing or playing[0].get("decision") != "copy":
        return None
    codec = playing[0].get("codec", "")
    return codec if re.fullmatch(r"[A-Za-z0-9_.-]{1,20}", codec) else None


def _check_tracks(body: bytes, tv: Tracks) -> None:
    """Raise ``TrackUnavailable`` unless Plex decided on each track *tv* names.

    Plex ignores what it does not know, and would play the wrong language without a word.
    """
    streams = _decided_streams(body)
    if tv.audio is not None:
        audio = [s for s in streams if s.get("streamType") == "2"]
        playing = [s for s in audio if s.get("selected") == "1"] or audio
        if [s.get("id") for s in playing] != [tv.audio]:
            raise TrackUnavailable("Plex would not play the audio track")
    if tv.subtitle is not None and not any(
        s.get("streamType") == "3" and s.get("id") == tv.subtitle and s.get("decision") == "burn"
        for s in streams
    ):
        raise TrackUnavailable("Plex would not burn in the subtitle track")


def _check_playable(body: bytes) -> None:
    """Raise ``FileUnplayable`` where a decision says Plex can neither play nor convert the file.

    Plex still answers a later start.m3u8 for such a decision, with a bare 400.
    """
    try:
        root = ET.fromstring(body)
    except (ParseError, ValueError, LookupError):
        return
    codes = {root.get("generalDecisionCode"), root.get("transcodeDecisionCode")}
    if not codes & _UNPLAYABLE_CODES or codes & _PASSING_CODES:
        return
    # Plex's own words are never passed on: only a cause mediaman knows is named.
    why = root.get("transcodeDecisionText") or ""
    raise FileUnplayable(
        "Plex cannot play or convert the file",
        "dolby_vision_5" if _DOLBY_VISION_5_RE.search(why) else None,
    )


def _video_copied(body: bytes) -> bool:
    """True when a decision says the chosen version's video is copied, with nothing burned in."""
    streams = _decided_streams(body)
    video = [s for s in streams if s.get("streamType") == "1"]
    return (
        bool(video)
        and all(s.get("decision") == "copy" for s in video)
        and not any(s.get("decision") == "burn" for s in streams)
    )


def _video_transcoded(body: bytes) -> bool:
    """True when a decision says the video is converted, not copied, ignored or left out."""
    video = [s for s in _decided_streams(body) if s.get("streamType") == "1"]
    return bool(video) and all(s.get("decision") == "transcode" for s in video)


_CODECS_RE = re.compile(r'CODECS="([^"]*)"')


def _names_other_than_hevc(body: bytes, action: str) -> bool:
    """True when what Plex says of the video it converts to names a codec that is not HEVC.

    A decision names it in its transcode session, a master playlist in its ``CODECS``; where
    nothing names one, this is False and the other checks stand."""
    named: list[str] = []
    if action == "decision":
        try:
            root = ET.fromstring(body)
        except (ParseError, ValueError, LookupError):
            return False
        named = [
            t.get("videoCodec", "").lower()
            for t in root.iter("TranscodeSession")
            if t.get("videoCodec")
        ]
    else:
        for found in _CODECS_RE.findall(body.decode("utf-8", "replace")):
            video = [c.strip().lower() for c in found.split(",") if c.strip()[:4] in _VIDEO_FOURCC]
            named += ["hevc" if v[:4] in ("hvc1", "hev1") else v for v in video]
    return any(c != "hevc" for c in named)


_VIDEO_FOURCC = ("avc1", "avc3", "hvc1", "hev1", "vp09", "av01")


def _only_ts(playlist: str) -> bool:
    """Whether a media playlist's segments are all MPEG-TS, with no initialisation section."""
    lines = [line.strip() for line in playlist.splitlines()]
    names = [line for line in lines if line and not line.startswith("#")]
    return (
        bool(names)
        and all(n.endswith(".ts") for n in names)
        and not any(line.startswith("#EXT-X-MAP") for line in lines)
    )


def segment_type(name: str) -> str:
    """The content type of a segment as its name says; raises ``ValueError`` for any other file
    name. An fMP4 play's init section is MP4, and ``segment`` gives its fragments the same."""
    if _INIT_NAME_RE.fullmatch(name):
        return _CONTENT_TYPES["mp4"]
    if not _SEGMENT_NAME_RE.fullmatch(name):
        raise ValueError("not a segment name")
    return _CONTENT_TYPES[name.rsplit(".", 1)[1]]


def _child_path(master: bytes) -> str:
    """Where the media playlist of a start's answer is on Plex."""
    variant = next(
        (
            line.strip()
            for line in master.decode("utf-8", "replace").splitlines()
            if line.strip() and not line.startswith("#")
        ),
        "",
    )
    if not _VARIANT_RE.fullmatch(variant):
        raise _Unservable("Plex sent a start playlist without a usable variant")
    return f"{_TRANSCODE}/{variant}"


def _rewrite_playlist(text: str, init: bool = False) -> str:
    """Rewrite a Plex media playlist so it names only mediaman segment routes.

    Any URI that is not a plain segment file name (absolute, rooted, traversing, with a query)
    rejects the whole playlist instead of being passed on. An init section is served only
    where *init* is true.
    """
    lines = [line.strip() for line in text.splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        raise _Unservable("Plex sent something that is not a playlist")
    out: list[str] = []
    for line in lines:
        if not line:
            continue
        if not line.startswith("#"):
            out.append(_segment_url(line))
            continue
        if extinf := _EXTINF_RE.fullmatch(line):
            out.append(f"#EXTINF:{extinf.group(1)},")
            continue
        if line.startswith("#EXT-X-MAP"):
            map_tag = _MAP_RE.fullmatch(line)
            if map_tag is None:
                raise _Unservable("Plex sent a playlist mediaman cannot serve")
            out.append(f'#EXT-X-MAP:URI="{_segment_url(map_tag.group(1), init)}"')
            continue
        if line == "#EXT-X-KEY:METHOD=NONE":
            out.append(line)
            continue
        if "URI=" in line:
            raise _Unservable("Plex sent a playlist mediaman cannot serve")
        tag, _, value = line.partition(":")
        if tag in _PLAIN_TAGS and _PLAIN_TAG_VALUE_RE.fullmatch(value):
            out.append(line)
    return "\n".join(out) + "\n"


def _segment_starts(playlist: str) -> dict[int, float]:
    """Where in the title each segment of a media playlist starts, in seconds, by its number."""
    starts: dict[int, float] = {}
    at = 0.0
    length = 0.0
    for line in (line.strip() for line in playlist.splitlines()):
        if extinf := _EXTINF_RE.fullmatch(line):
            length = float(extinf.group(1))
        elif line and not line.startswith("#") and _SEGMENT_NAME_RE.fullmatch(line):
            starts[int(line.split(".", 1)[0])] = at
            at += length
            length = 0.0
    return starts


def _segment_url(name: str, init: bool = False) -> str:
    if not (_SEGMENT_NAME_RE.fullmatch(name) or (init and _INIT_NAME_RE.fullmatch(name))):
        raise _Unservable("Plex sent a playlist mediaman cannot serve")
    return f"seg/{name}"


_manager: StreamManager | None = None


def init_stream_manager(
    credentials: CredentialsProvider,
    *,
    allowed_hosts: AllowedHosts = None,
    db: Callable[[], sqlite3.Connection] | None = None,
    leveller: Leveller | None = None,
    place_saver: PlaceSaver | None = None,
) -> StreamManager:
    """Create the process-wide manager (replacing any earlier one) and return it."""
    global _manager
    _manager = StreamManager(
        credentials,
        allowed_hosts=allowed_hosts,
        db=db,
        leveller=leveller,
        place_saver=place_saver,
    )
    return _manager


def loud_available() -> bool:
    """Whether this server can reduce loud sounds: it found a working ffmpeg at startup."""
    return _manager is not None and _manager._leveller is not None


def get_stream_manager() -> StreamManager:
    """Return the process-wide manager; raises ``RuntimeError`` before ``init_stream_manager``."""
    if _manager is None:
        raise RuntimeError("stream manager is not initialised")
    return _manager
