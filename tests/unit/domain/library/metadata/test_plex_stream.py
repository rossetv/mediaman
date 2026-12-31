"""Tests for the Plex stream proxy service, against a fake Plex HTTP layer."""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import ssl
import threading
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import anyio.to_thread
import defusedxml.ElementTree as ET
import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from mediaman.domain.library.metadata import plex_stream
from mediaman.domain.library.metadata.plex_level import LevelError, Levelled
from mediaman.domain.library.metadata.plex_stream import (
    MAX_READS_PER_STREAM,
    MAX_READS_PER_USER,
    MAX_READS_TOTAL,
    MAX_STARTS_PER_USER,
    MAX_STARTS_TOTAL,
    MAX_STREAMS_PER_USER,
    MAX_STREAMS_TOTAL,
    FileUnplayable,
    SegmentRead,
    StreamGone,
    StreamManager,
    StreamReplaced,
    StreamStopped,
    TooManyReads,
    TooManyStarts,
    TooManyStreams,
    init_stream_manager,
)
from mediaman.domain.library.metadata.plex_watch import (
    PlexError,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexUnavailable,
)

PLEX_URL = "http://plex.test:32400"
TOKEN = "SECRET-TOKEN-123"
TRANSCODE = "/video/:/transcode/universal"
TIMELINE = "/:/timeline"

CHILD_PLAYLIST = (
    "#EXTM3U\n"
    "#EXT-X-VERSION:3\n"
    "#EXT-X-TARGETDURATION:8\n"
    "#EXT-X-MEDIA-SEQUENCE:0\n"
    "#EXT-X-PLAYLIST-TYPE:VOD\n"
    f"# served by {PLEX_URL}/?X-Plex-Token={TOKEN}\n"
    '#EXT-X-SESSION-DATA:DATA-ID="x",VALUE="http://plex.test:32400/"\n'
    "#EXTINF:8.000000,plex.test title\n"
    "00000.ts\n"
    "#EXTINF:3.5,\n"
    "00001.ts\n"
    "#EXT-X-ENDLIST\n"
)


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._body = body

    def iter_content(self, chunk_size: int = 65536):
        yield self._body

    def close(self) -> None:
        pass


class FakePlex:
    """Plex's transcoder as observed: start needs a prior decision for the same session, and
    segments answer 404 until the child playlist has been read."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.decided: set[str] = set()
        self.child_read: set[str] = set()
        self.fail_decisions = 0
        self.decision = b"<MediaContainer/>"
        self.child_playlist = CHILD_PLAYLIST
        self.master_codecs = ""
        self.sessions: list[dict] = []
        self.unreachable = False
        self.variant = None
        self.prefix = ""
        self.on_start = None
        self.on_call = None
        #: The tracks selected for the item's part on Plex, which a decision plays.
        self.selection = ("6", "0")
        self.selections: list[tuple[str, str]] = []
        self.fail_puts = 0
        #: The selection at each decision.
        self.decided_on: list[tuple[str, str]] = []
        #: Make each decision play the selected tracks.
        self.decides_by_selection = False
        #: Segment reads answered 502 before the rest are served.
        self.fail_segments = 0
        #: The status Plex answers a ping with.
        self.ping_status = 200
        #: The statuses it answers a stop and a report of how a session is doing with.
        self.stop_status = 200
        self.report_status = 200

    def metadata(self) -> bytes:
        streams = "".join(
            f'<Stream id="{i}" streamType="{t}"'
            + (' selected="1"' if i in self.selection else "")
            + "/>"
            for i, t in (("6", "2"), ("7", "2"), ("9", "3"), ("10", "3"))
        )
        return f'<MediaContainer><Video><Media><Part id="55">{streams}</Part></Media></Video></MediaContainer>'.encode()

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers),
                "timeout": kwargs.get("timeout"),
            }
        )
        if self.on_call:
            self.on_call(urlsplit(url).path)
        if self.unreachable:
            raise requests.ConnectionError(f"cannot connect to {url}?X-Plex-Token={TOKEN}")
        path = urlsplit(url).path
        if not path.startswith(self.prefix):
            return FakeResponse(404)
        path = path[len(self.prefix) :]
        session = (params or {}).get("session")
        if path.startswith("/library/metadata/"):
            return FakeResponse(200, self.metadata())
        if method == "PUT" and path == "/library/parts/55":
            if self.fail_puts:
                self.fail_puts -= 1
                return FakeResponse(500)
            self.selection = _selected_by(self.selection, params)
            self.selections.append(self.selection)
            return FakeResponse(200)
        if path == f"{TRANSCODE}/decision":
            if self.fail_decisions:
                self.fail_decisions -= 1
                return FakeResponse(500)
            self.decided.add(session)
            self.decided_on.append(self.selection)
            if self.decides_by_selection:
                audio, subtitle = self.selection
                burn = subtitle != "0" and params["subtitles"] == "burn"
                burned = f'<Stream id="{subtitle}" streamType="3" decision="burn"/>' if burn else ""
                body = f'<Media><Stream id="{audio}" streamType="2" selected="1"/>{burned}</Media>'
                return FakeResponse(200, f"<MediaContainer>{body}</MediaContainer>".encode())
            return FakeResponse(200, self.decision)
        if path == f"{TRANSCODE}/start.m3u8":
            if self.on_start:
                self.on_start(session)
            if session not in self.decided:
                return FakeResponse(400)
            variant = self.variant or f"session/{session}/base/index.m3u8"
            master = (
                f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=8000000{self.master_codecs}\n{variant}\n"
            )
            return FakeResponse(200, master.encode())
        if path == f"{TRANSCODE}/ping" and self.ping_status != 200:
            return FakeResponse(self.ping_status)
        if path == f"{TRANSCODE}/ping":
            return FakeResponse(200)
        if path == f"{TRANSCODE}/stop":
            return FakeResponse(self.stop_status)
        if method == "GET" and path == TIMELINE:
            return FakeResponse(self.report_status)
        if path == "/transcode/sessions":
            return FakeResponse(
                200, json.dumps({"MediaContainer": {"TranscodeSession": self.sessions}}).encode()
            )
        prefix = f"{TRANSCODE}/session/"
        if path.startswith(prefix):
            sid, _, name = path[len(prefix) :].partition("/base/")
            if name == "index.m3u8":
                self.child_read.add(sid)
                return FakeResponse(200, self.child_playlist.encode())
            if sid not in self.child_read:
                return FakeResponse(404)
            if self.fail_segments:
                self.fail_segments -= 1
                return FakeResponse(502)
            return FakeResponse(200, f"segment {name}".encode())
        return FakeResponse(404)

    def paths(self) -> list[str]:
        return [urlsplit(c["url"]).path for c in self.calls]

    def calls_to(self, action: str) -> list[dict]:
        return [c for c in self.calls if urlsplit(c["url"]).path == f"{TRANSCODE}/{action}"]


def _selected_by(selection: tuple[str, str], params: dict) -> tuple[str, str]:
    """The selection after a PUT with *params*: a field it leaves out stays as it was."""
    return (
        params.get("audioStreamID", selection[0]),
        params.get("subtitleStreamID", selection[1]),
    )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _safe_resolve(monkeypatch):
    monkeypatch.setattr(
        plex_stream,
        "resolve_safe_outbound_url",
        lambda url, **kwargs: (True, "plex.test", ("203.0.113.5",)),
    )


@pytest.fixture
def plex() -> FakePlex:
    return FakePlex()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def manager(plex, clock) -> StreamManager:
    return StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock)


def _start(manager: StreamManager, user: str = "alice", **kwargs) -> str:
    args = {"rating_key": "123", "quality": "best", "burn_subtitles": False} | kwargs
    return manager.start(user, **args)


def _whole(manager: StreamManager, read: SegmentRead, name: str) -> tuple[bytes, str]:
    """A segment as the route serves it: its body read to its end."""
    segment = manager.segment(read, name)
    try:
        return b"".join(segment.chunks), segment.content_type
    finally:
        segment.close()


def _segment(manager: StreamManager, stream_id: str, user: str, name: str) -> tuple[bytes, str]:
    read = SegmentRead(stream_id, user)
    manager.claim_read(read)
    try:
        return _whole(manager, read, name)
    finally:
        manager.release_read(read)


def test_decision_comes_before_start_with_the_same_session(manager, plex):
    _start(manager)

    assert plex.paths()[:2] == [f"{TRANSCODE}/decision", f"{TRANSCODE}/start.m3u8"]
    decision, start = plex.calls[0], plex.calls[1]
    session = decision["params"]["session"]
    assert session.startswith("mediaman-")
    assert start["params"]["session"] == session
    assert decision["headers"]["X-Plex-Session-Identifier"] == session
    assert start["headers"]["X-Plex-Session-Identifier"] == session


def test_child_playlist_is_read_before_any_segment(manager, plex):
    stream_id = _start(manager)

    body, content_type = _segment(manager, stream_id, "alice", "00001.ts")

    assert body == b"segment 00001.ts"
    assert content_type == "video/mp2t"
    paths = plex.paths()
    child = next(i for i, p in enumerate(paths) if p.endswith("/index.m3u8"))
    first_segment = next(i for i, p in enumerate(paths) if p.endswith(".ts"))
    assert child < first_segment


def test_rewritten_playlist_names_only_mediaman_segment_routes(manager):
    stream_id = _start(manager)

    text = manager.playlist(stream_id, "alice")

    assert "plex.test" not in text
    assert TOKEN not in text
    assert "session" not in text
    uris = [line for line in text.splitlines() if not line.startswith("#")]
    # Relative to the playlist, so that one playlist serves the page's and a ticket's address.
    assert uris == ["seg/00000.ts", "seg/00001.ts"]
    assert "#EXTINF:8.000000," in text
    assert "#EXTINF:3.5," in text
    assert text.splitlines()[-1] == "#EXT-X-ENDLIST"


@pytest.mark.parametrize(
    "bad_line",
    [
        f"{PLEX_URL}{TRANSCODE}/session/x/base/00002.ts",
        f"{TRANSCODE}/session/x/base/00002.ts",
        "../00002.ts",
        "base/00002.ts",
        f"00002.ts?X-Plex-Token={TOKEN}",
        f'#EXT-X-MAP:URI="{PLEX_URL}/init.mp4"',
        f'#EXT-X-KEY:METHOD=AES-128,URI="{PLEX_URL}/key"',
    ],
)
def test_playlist_with_an_unservable_uri_is_refused_without_leaking_it(manager, plex, bad_line):
    stream_id = _start(manager)
    plex.child_playlist = CHILD_PLAYLIST.replace("#EXT-X-ENDLIST", f"{bad_line}\n#EXT-X-ENDLIST")

    with pytest.raises(PlexUnavailable) as excinfo:
        manager.playlist(stream_id, "alice")

    assert "plex.test" not in str(excinfo.value)
    assert TOKEN not in str(excinfo.value)


@pytest.mark.parametrize(
    "name",
    ["../index.m3u8", "00001.ts/../../x", "index.m3u8", "1234567.ts", "00001.ts\n", "00001.exe"],
)
def test_segment_name_that_is_not_a_plain_segment_is_refused_before_plex(manager, plex, name):
    stream_id = _start(manager)
    calls_before = len(plex.calls)

    with pytest.raises(ValueError):
        _segment(manager, stream_id, "alice", name)

    assert len(plex.calls) == calls_before


def test_another_users_stream_is_indistinguishable_from_an_unknown_one(manager):
    stream_id = _start(manager, user="alice")

    with pytest.raises(StreamGone) as unknown:
        manager.playlist("no-such-stream", "bob")
    for attempt in (
        lambda: manager.playlist(stream_id, "bob"),
        lambda: _segment(manager, stream_id, "bob", "00000.ts"),
        lambda: manager.get(stream_id, "bob"),
        lambda: manager.stop(stream_id, "bob"),
    ):
        with pytest.raises(StreamGone) as other:
            attempt()
        assert str(other.value) == str(unknown.value)

    assert manager.get(stream_id, "alice").rating_key == "123"


def test_get_returns_what_the_caller_attached(manager):
    stream_id = _start(manager, info={"duration_s": 5400.0, "media_item_id": "77"})

    stream = manager.get(stream_id, "alice")

    assert stream.info == {"duration_s": 5400.0, "media_item_id": "77"}
    assert stream.quality == "best"


def test_stop_stops_the_plex_session_and_forgets_the_stream(manager, plex):
    stream_id = _start(manager)
    session = plex.calls[0]["params"]["session"]

    manager.stop(stream_id, "alice")

    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [session]
    with pytest.raises(StreamGone):
        manager.playlist(stream_id, "alice")


def test_reap_stops_idle_streams_on_plex_and_keeps_active_ones(manager, plex, clock):
    idle = _start(manager)
    idle_session = plex.calls[0]["params"]["session"]
    clock.now += 100
    active = _start(manager, rating_key="456")
    active_session = plex.calls_to("decision")[-1]["params"]["session"]
    clock.now += 81

    assert manager.reap(clock.now) == 1

    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [idle_session]
    assert [c["params"]["session"] for c in plex.calls_to("ping")] == [active_session]
    with pytest.raises(StreamGone):
        manager.playlist(idle, "alice")
    manager.playlist(active, "alice")


def test_access_keeps_a_stream_from_being_reaped(manager, clock):
    stream_id = _start(manager)
    clock.now += 170
    _segment(manager, stream_id, "alice", "00000.ts")
    clock.now += 170

    assert manager.reap(clock.now) == 0


def test_a_failed_start_is_retried_once_with_a_fresh_session(manager, plex):
    plex.fail_decisions = 1

    stream_id = _start(manager)

    sessions = [c["params"]["session"] for c in plex.calls_to("decision")]
    assert len(sessions) == 2
    assert sessions[0] != sessions[1]
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [sessions[0]]
    _segment(manager, stream_id, "alice", "00000.ts")


def test_start_gives_up_after_the_retry(manager, plex):
    plex.fail_decisions = 2

    with pytest.raises(PlexUnavailable):
        _start(manager)

    assert len(plex.calls_to("decision")) == 2


DOLBY_VISION_5 = (
    'generalDecisionCode="2000" generalDecisionText="Neither direct play nor conversion is'
    ' available." transcodeDecisionCode="2003" transcodeDecisionText="File is unplayable. DoVi'
    ' (Profile 5) color space is not supported."'
)
UNPLAYABLE = 'generalDecisionCode="2000" transcodeDecisionCode="2003"'


@pytest.mark.parametrize(
    ("refusal", "cause"), [(DOLBY_VISION_5, "dolby_vision_5"), (UNPLAYABLE, None)]
)
@pytest.mark.parametrize("quality", ["best", "original"])
def test_a_file_plex_cannot_play_is_not_started_nor_retried(manager, plex, refusal, cause, quality):
    plex.decision = f"<MediaContainer {refusal}/>".encode()

    with pytest.raises(FileUnplayable) as raised:
        _start(manager, quality=quality, fallback="720p-4000")

    assert raised.value.cause == cause
    assert len(plex.calls_to("decision")) == 1
    assert plex.calls_to("start.m3u8") == []
    session = plex.calls_to("decision")[0]["params"]["session"]
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [session]


@pytest.mark.parametrize(
    "codes",
    [
        'generalDecisionCode="1001" transcodeDecisionCode="1001"',
        'generalDecisionCode="2000" transcodeDecisionCode="2002"',
    ],
)
def test_a_decision_that_can_pass_still_starts(manager, plex, codes):
    plex.decision = f"<MediaContainer {codes}/>".encode()

    stream_id = _start(manager)

    _segment(manager, stream_id, "alice", "00000.ts")


@pytest.mark.parametrize(
    ("quality", "resolution", "bitrate"),
    [("best", "1920x1080", "8000"), ("medium", "1280x720", "4000"), ("low", "854x480", "1500")],
)
def test_quality_preset_sets_resolution_and_bitrate(manager, plex, quality, resolution, bitrate):
    _start(manager, quality=quality)

    for call in plex.calls_to("decision") + plex.calls_to("start.m3u8"):
        assert call["params"]["videoResolution"] == resolution
        assert call["params"]["maxVideoBitrate"] == bitrate
        assert call["params"]["offset"] == "0"
        assert call["params"]["path"] == "/library/metadata/123"


@pytest.mark.parametrize(("burn", "expected"), [(True, "burn"), (False, "none")])
def test_subtitles_are_burned_only_when_asked(manager, plex, burn, expected):
    _start(manager, burn_subtitles=burn)

    assert plex.calls_to("start.m3u8")[0]["params"]["subtitles"] == expected


def test_a_player_s_stream_asks_for_its_tracks_without_the_tv_s_conversion(manager, plex):
    plex.decision = (
        b'<MediaContainer><Media><Stream id="7" streamType="2" selected="1"/>'
        b'<Stream id="9" streamType="3" decision="burn"/></Media></MediaContainer>'
    )
    _start(manager, burn_subtitles=True, tracks=plex_stream.Tracks(audio="7", subtitle="9"))

    for call in plex.calls_to("decision") + plex.calls_to("start.m3u8"):
        params = call["params"]
        assert (params["audioStreamID"], params["subtitleStreamID"]) == ("7", "9")
        assert params["directStream"] == "1"
        assert "X-Plex-Client-Profile-Extra" not in params


def test_a_player_s_audio_track_plex_ignores_is_refused_and_its_session_stopped(manager, plex):
    plex.decision = b'<MediaContainer><Media><Stream id="6" streamType="2" selected="1"/></Media></MediaContainer>'

    with pytest.raises(plex_stream.TrackUnavailable):
        _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.calls_to("start.m3u8") == []
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [
        plex.calls_to("decision")[0]["params"]["session"]
    ]


def _selections_at(plex: FakePlex, action: str) -> list[tuple[str, str]]:
    """The tracks selected on Plex at each call to *action*, as the fake saw them in order."""
    seen, selection = [], ("6", "0")
    for call in plex.calls:
        if call["method"] == "PUT":
            selection = _selected_by(selection, call["params"])
        elif urlsplit(call["url"]).path == f"{TRANSCODE}/{action}":
            seen.append(selection)
    return seen


@pytest.mark.parametrize("kind", [plex_stream.Tracks, plex_stream.TvTracks])
def test_tracks_other_than_plex_s_are_selected_for_the_decision_and_then_put_back(
    manager, plex, kind
):
    plex.decides_by_selection = True

    _start(manager, burn_subtitles=True, **{_kind_arg(kind): kind(audio="7", subtitle="9")})

    assert _selections_at(plex, "decision") == [("7", "9")]
    assert _selections_at(plex, "start.m3u8") == [("6", "0")]
    assert plex.selections == [("7", "9"), ("6", "0")]


def _kind_arg(kind: type) -> str:
    return "tv" if kind is plex_stream.TvTracks else "tracks"


@pytest.mark.parametrize(
    ("tracks", "selected"),
    [
        (plex_stream.Tracks(audio="6"), ("6", "0")),
        (plex_stream.Tracks(audio="6", subtitle="9"), ("6", "9")),
        # Without a subtitle none is burned, whatever Plex has selected.
        (plex_stream.Tracks(audio="6"), ("6", "10")),
        (plex_stream.Tracks(), ("7", "9")),
        (None, ("7", "9")),
    ],
)
def test_tracks_plex_already_plays_are_not_written(manager, plex, tracks, selected):
    plex.selection = selected
    plex.decides_by_selection = True

    _start(manager, burn_subtitles=bool(tracks and tracks.subtitle), tracks=tracks)

    assert [c for c in plex.calls if c["method"] == "PUT"] == []
    assert plex.selection == selected


def test_the_subtitles_plex_selected_are_left_alone_when_only_the_audio_changes(manager, plex):
    plex.selection = ("6", "10")
    plex.decides_by_selection = True

    _start(manager, tracks=plex_stream.Tracks(audio="7"))

    puts = [c["params"] for c in plex.calls if c["method"] == "PUT"]
    assert puts == [{"audioStreamID": "7"}, {"audioStreamID": "6"}]
    assert plex.selection == ("6", "10")


def test_a_decision_plex_refuses_puts_the_selection_back(manager, plex):
    plex.fail_decisions = 2

    with pytest.raises(PlexUnavailable):
        _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.selections == [("7", "0"), ("6", "0")] * 2


@pytest.mark.parametrize("error", [requests.Timeout, requests.ConnectionError])
def test_a_decision_that_times_out_or_fails_puts_the_selection_back(manager, plex, error):
    def fail(path):
        if path == f"{TRANSCODE}/decision":
            raise error("no answer")

    plex.on_call = fail

    with pytest.raises(PlexUnavailable):
        _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.selection == ("6", "0")
    assert plex.selections[-1] == ("6", "0")


def test_a_start_given_up_during_its_decision_still_puts_the_selection_back(manager, plex):
    with manager.starting("alice", "123") as start:

        def give_up(path):
            if path == f"{TRANSCODE}/decision":
                start.give_up(TooManyStarts("the start hung"))

        plex.on_call = give_up
        with pytest.raises(TooManyStarts):
            _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.selections == [("7", "0"), ("6", "0")]


def test_a_start_given_up_while_it_selects_its_tracks_still_puts_the_selection_back(manager, plex):
    with manager.starting("alice", "123") as start:

        def give_up(path):
            if path == "/library/parts/55":
                plex.on_call = None
                start.give_up(TooManyStarts("the start hung"))

        plex.on_call = give_up
        with pytest.raises(TooManyStarts):
            _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.selection == ("6", "0")
    assert manager._held == {}


def test_an_original_plex_would_not_copy_still_puts_the_selection_back(manager, plex):
    plex.decision = b'<MediaContainer><Media><Stream streamType="1" decision="transcode"/></Media></MediaContainer>'

    with pytest.raises(PlexUnavailable):
        _start(manager, quality="original", tracks=plex_stream.Tracks(audio="7"))

    assert plex.selection == ("6", "0")
    assert plex.selections == [("7", "0"), ("6", "0")] * 2


def test_a_file_plex_cannot_play_still_puts_the_selection_back(manager, plex):
    plex.decision = f"<MediaContainer {UNPLAYABLE}/>".encode()

    with pytest.raises(FileUnplayable):
        _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.selections == [("7", "0"), ("6", "0")]
    assert manager._held == {}


def test_putting_the_selection_back_is_tried_once_more_and_logged(manager, plex, caplog):
    plex.decides_by_selection = True

    def fail_the_first_put_back(path):
        if path == f"{TRANSCODE}/decision":
            plex.fail_puts = 1

    plex.on_call = fail_the_first_put_back

    with caplog.at_level(logging.WARNING):
        _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert plex.selection == ("6", "0")
    assert any(
        "putting back" in r.getMessage() and "audio 6" in r.getMessage() for r in caplog.records
    )


def test_a_selection_that_cannot_be_put_back_does_not_stop_the_stream(manager, plex, caplog):
    plex.decides_by_selection = True

    def fail_put_backs(path):
        if path == f"{TRANSCODE}/decision":
            plex.fail_puts = 2

    plex.on_call = fail_put_backs

    with caplog.at_level(logging.WARNING):
        stream_id = _start(manager, tracks=plex_stream.Tracks(audio="7"))

    assert manager.get(stream_id, "alice").rating_key == "123"
    assert sum("putting back" in r.getMessage() for r in caplog.records) == 2


def test_tracks_plex_refuses_to_select_are_unavailable_and_plex_s_own_stay(manager, plex):
    plex.decides_by_selection = True
    plex.fail_puts = 1

    with pytest.raises(plex_stream.TrackUnavailable):
        _start(manager, tracks=plex_stream.Tracks(audio="7"))

    # Plex answered, so it changed nothing and nothing is written back.
    assert len([c for c in plex.calls if c["method"] == "PUT"]) == 1
    assert plex.calls_to("decision") == []
    _start(manager, tracks=plex_stream.Tracks())
    assert plex.decided_on == [("6", "0")]


def _leave_a_selection_on_plex(manager: StreamManager, plex: FakePlex) -> None:
    """Start with audio 7 while Plex refuses both tries to put its own back."""
    plex.decides_by_selection = True

    def fail_put_backs(path):
        if path == f"{TRANSCODE}/decision":
            plex.fail_puts = 2
            plex.on_call = None

    plex.on_call = fail_put_backs
    _start(manager, tracks=plex_stream.Tracks(audio="7"))
    assert plex.selection == ("7", "0")


@pytest.mark.parametrize(
    ("tracks", "decided"),
    [
        (plex_stream.Tracks(), ("6", "0")),
        # Asking for what was left selected still puts Plex's own back afterwards.
        (plex_stream.Tracks(audio="7"), ("7", "0")),
        (plex_stream.Tracks(subtitle="9"), ("6", "9")),
    ],
)
def test_a_selection_left_on_plex_is_put_right_at_the_item_s_next_start(
    manager, plex, tracks, decided
):
    _leave_a_selection_on_plex(manager, plex)

    _start(manager, burn_subtitles=tracks.subtitle is not None, tracks=tracks)

    assert plex.decided_on[-1] == decided
    assert plex.selection == ("6", "0")
    assert manager._held == {}


def test_a_selection_a_stopped_run_left_on_plex_is_put_back_at_startup(plex, clock, conn):
    def run() -> StreamManager:
        return StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock, db=lambda: conn)

    _leave_a_selection_on_plex(run(), plex)
    held = (
        "SELECT rating_key, part_id, audio_stream_id, subtitle_stream_id FROM plex_held_selections"
    )
    assert [tuple(r) for r in conn.execute(held)] == [("123", "55", "6", None)]

    assert run().put_back_held() == 1

    assert plex.selection == ("6", "0")
    assert conn.execute(held).fetchall() == []


def test_a_selection_the_caller_read_is_not_read_again_unless_one_was_written_since(manager, plex):
    plex.decides_by_selection = True
    seen = plex_stream.Seen("55", "6", "0", manager.selection_mark())

    _start(manager, tracks=plex_stream.Tracks(audio="7", seen=seen))
    assert plex.paths().count("/library/metadata/123") == 0

    _start(manager, tracks=plex_stream.Tracks(audio="7", seen=seen))
    assert plex.paths().count("/library/metadata/123") == 1
    assert plex.selections == [("7", "0"), ("6", "0")] * 2


def test_two_starts_of_one_item_take_turns_with_its_selection(manager, plex):
    plex.decides_by_selection = True
    in_decision, go_on = threading.Event(), threading.Event()

    def hold_the_first_decision(path):
        if path == f"{TRANSCODE}/decision" and not in_decision.is_set():
            in_decision.set()
            assert go_on.wait(5)

    plex.on_call = hold_the_first_decision
    errors: list[BaseException] = []

    def start_bob():
        try:
            _start(manager, "bob", tracks=plex_stream.Tracks(audio="7"))
        except BaseException as exc:
            errors.append(exc)

    bob = threading.Thread(target=start_bob)
    bob.start()
    assert in_decision.wait(5)
    carol = threading.Thread(
        target=lambda: _start(manager, "carol", tracks=plex_stream.Tracks(audio="6"))
    )
    carol.start()
    deadline = time.monotonic() + 5
    while manager._deciding["123"][1] != [2] and time.monotonic() < deadline:
        time.sleep(0.001)
    # Carol's start waits for Bob's decision and so never sees his tracks as Plex's own.
    assert len(plex.calls_to("decision")) == 1
    assert plex.paths().count("/library/metadata/123") == 1
    go_on.set()
    bob.join(5)
    carol.join(5)

    assert errors == []
    assert _selections_at(plex, "decision") == [("7", "0"), ("6", "0")]
    assert plex.selections == [("7", "0"), ("6", "0")]
    assert manager._deciding == {}


@pytest.mark.parametrize(("quality", "rating_key"), [("ultra", "123"), ("best", "1&path=/x")])
def test_start_refuses_unknown_quality_or_malformed_key(manager, plex, quality, rating_key):
    with pytest.raises(ValueError):
        manager.start("alice", rating_key, quality, False)

    assert plex.calls == []


def test_tidy_orphans_stops_only_mediaman_sessions(manager, plex):
    plex.sessions = [
        {"key": "mediaman-abc"},
        {"key": "/transcode/sessions/mediaman-def"},
        {"key": "plexweb-xyz"},
        {"key": "/transcode/sessions/tv-mediaman-ghi"},
    ]

    assert manager.tidy_orphans() == 2

    stopped = [c["params"]["session"] for c in plex.calls_to("stop")]
    assert stopped == ["mediaman-abc", "mediaman-def"]


def test_tidy_leaves_a_session_that_is_still_being_opened(manager, plex):
    tidied: list[int] = []

    def tidy_while_opening(session: str) -> None:
        plex.sessions = [{"key": session}]
        tidied.append(manager.tidy_orphans())

    plex.on_start = tidy_while_opening
    _start(manager)

    assert tidied == [0]
    assert plex.calls_to("stop") == []


def test_viewing_time_carries_across_a_restart_of_the_stream(manager, clock):
    first = _start(manager)
    clock.now += 280
    manager.get(first, "alice")
    second = _start(manager)  # the player restarts at its position
    clock.now += 20

    assert manager.get(second, "alice").elapsed_s == 300


def test_viewing_time_starts_over_after_a_long_gap(manager, clock):
    _start(manager)
    clock.now += plex_stream.VIEWING_KEEP_SECONDS + 1
    second = _start(manager)
    clock.now += 5

    assert manager.get(second, "alice").elapsed_s == 5


def test_tidy_orphans_reports_zero_when_plex_is_down(manager, plex, caplog):
    plex.unreachable = True

    with caplog.at_level(logging.WARNING, logger=plex_stream.__name__):
        assert manager.tidy_orphans() == 0
    assert caplog.records


def test_tidy_orphans_asks_nothing_and_warns_of_nothing_while_plex_is_not_set(plex, caplog):
    manager = StreamManager(lambda: None, session=plex)

    with caplog.at_level(logging.WARNING, logger=plex_stream.__name__):
        assert manager.tidy_orphans() == 0
    assert (caplog.records, plex.calls) == ([], [])


def test_tidy_orphans_still_warns_of_a_plex_address_that_is_not_http(plex, caplog):
    manager = StreamManager(lambda: ("ftp://plex.test", TOKEN), session=plex)

    with caplog.at_level(logging.WARNING, logger=plex_stream.__name__):
        assert manager.tidy_orphans() == 0
    assert caplog.records


def test_whole_lifecycle_tells_plex_no_place_and_sends_the_token_only_in_a_header(
    manager, plex, clock
):
    plex.sessions = [{"key": "mediaman-old"}]
    stream_id = _start(manager)
    manager.playlist(stream_id, "alice")
    _segment(manager, stream_id, "alice", "00001.ts")
    manager.get(stream_id, "alice")
    manager.reap(clock.now)
    manager.tidy_orphans()
    manager.stop(stream_id, "alice")

    for call in plex.calls:
        assert call["method"] == "GET"
        path = urlsplit(call["url"]).path
        if path == TIMELINE:
            assert set(call["params"]) == {"ratingKey", "key", "state", "time"}
            assert call["params"]["time"] == "0"
        else:
            assert path.startswith((f"{TRANSCODE}/", "/transcode/sessions"))
        assert TOKEN not in call["url"]
        assert TOKEN not in json.dumps(call["params"])
        assert call["headers"]["X-Plex-Token"] == TOKEN
        assert call["headers"]["User-Agent"].startswith("mediaman/")
        assert call["headers"]["Accept-Encoding"] == "identity"


@pytest.mark.parametrize("failure", ["unreachable", "bad_status"])
def test_plex_failure_leaks_no_address_or_token(manager, plex, caplog, failure):
    stream_id = _start(manager)
    if failure == "unreachable":
        plex.unreachable = True
    else:
        plex.request = lambda *a, **k: FakeResponse(503)
    caplog.set_level(logging.DEBUG)

    with pytest.raises(PlexUnavailable) as excinfo:
        manager.playlist(stream_id, "alice")
    manager.stop(stream_id, "alice")

    for text in (str(excinfo.value), repr(excinfo.value), caplog.text):
        assert "plex.test" not in text
        assert TOKEN not in text
    error = excinfo.value
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


def test_refused_plex_address_sends_nothing(manager, plex, monkeypatch):
    monkeypatch.setattr(
        plex_stream, "resolve_safe_outbound_url", lambda url, **kwargs: (False, None, None)
    )

    with pytest.raises(PlexUnavailable):
        _start(manager)

    assert plex.calls == []


@pytest.mark.parametrize("creds", [None, ("", TOKEN), (PLEX_URL, ""), ("ftp://plex.test", TOKEN)])
def test_missing_or_bad_credentials_mean_not_configured(plex, creds):
    manager = StreamManager(lambda: creds, session=plex)

    with pytest.raises(PlexNotConfigured):
        _start(manager)

    assert plex.calls == []


def test_a_user_cannot_hold_more_than_the_per_user_limit(manager, plex):
    for key in range(MAX_STREAMS_PER_USER):
        _start(manager, rating_key=str(key + 1))
    starts = len(plex.calls_to("start.m3u8"))

    with pytest.raises(TooManyStreams):
        _start(manager, rating_key="99")

    assert len(plex.calls_to("start.m3u8")) == starts
    _start(manager, user="bob", rating_key="99")


def _session_of(plex, n: int) -> str:
    return plex.calls_to("start.m3u8")[n]["params"]["session"]


def test_at_the_limit_a_new_start_ends_the_person_s_stream_silent_longest(manager, plex, clock):
    ids = [_start(manager, rating_key=str(k + 1)) for k in range(MAX_STREAMS_PER_USER)]
    clock.now += plex_stream.REPLACEABLE_AFTER_SECONDS + 1
    for kept in ids[1:]:
        manager.get(kept, "alice")
    clock.now += 5

    new = _start(manager, rating_key="99")

    assert manager.get(new, "alice")
    with pytest.raises(StreamGone):
        manager.get(ids[0], "alice")
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [_session_of(plex, 0)]
    for kept in ids[1:]:
        assert manager.get(kept, "alice")


def test_at_the_limit_streams_still_in_use_are_never_ended(manager, plex, clock):
    ids = [_start(manager, rating_key=str(k + 1)) for k in range(MAX_STREAMS_PER_USER)]
    clock.now += plex_stream.REPLACEABLE_AFTER_SECONDS - 1

    with pytest.raises(TooManyStreams):
        _start(manager, rating_key="99")

    assert plex.calls_to("stop") == []
    for kept in ids:
        assert manager.get(kept, "alice")


def test_a_person_s_start_never_ends_another_person_s_silent_stream(manager, plex, clock):
    for n in range(MAX_STREAMS_TOTAL):
        _start(manager, user=f"user{n}")
    clock.now += plex_stream.IDLE_TIMEOUT_SECONDS - 1

    with pytest.raises(TooManyStreams):
        _start(manager, user="one-more")

    assert plex.calls_to("stop") == []


def test_a_tv_s_paused_stream_is_not_ended_for_a_new_start(manager, plex, clock):
    tv = _start(manager, rating_key="1", tv=plex_stream.TvTracks())
    manager.playlist(tv, "alice")
    others = [_start(manager, rating_key=str(k + 2)) for k in range(MAX_STREAMS_PER_USER - 1)]
    # A paused TV reads nothing, and the phone that is its remote may be asleep.
    clock.now += 20 * 60
    for kept in others:
        manager.get(kept, "alice")

    with pytest.raises(TooManyStreams):
        _start(manager, rating_key="99")

    assert manager.get(tv, "alice")


def test_at_the_limit_a_tv_paused_over_half_an_hour_gives_way_to_a_new_start(manager, plex, clock):
    tv = _start(manager, rating_key="1", tv=plex_stream.TvTracks())
    manager.playlist(tv, "alice")
    others = [_start(manager, rating_key=str(k + 2)) for k in range(MAX_STREAMS_PER_USER - 1)]
    clock.now += 31 * 60
    for kept in others:
        manager.get(kept, "alice")

    assert manager.get(_start(manager, rating_key="99"), "alice")

    with pytest.raises(StreamGone):
        manager.get(tv, "alice")
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [_session_of(plex, 0)]


def test_a_paused_tv_s_stream_is_kept_alive_on_plex_for_two_hours_then_stopped(
    manager, plex, clock
):
    tv = _start(manager, tv=plex_stream.TvTracks())
    manager.playlist(tv, "alice")
    session = _session_of(plex, 0)
    for _ in range(4):
        clock.now += 29 * 60
        assert manager.reap() == 0
    assert plex.calls_to("stop") == []
    assert [c["params"]["session"] for c in plex.calls_to("ping")] == [session] * 4

    clock.now += 5 * 60

    assert manager.reap() == 1
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [session]


def test_the_limit_frees_up_when_a_stream_is_stopped(manager):
    ids = [_start(manager, rating_key=str(k + 1)) for k in range(MAX_STREAMS_PER_USER)]

    manager.stop(ids[0], "alice")

    _start(manager, rating_key="99")


def test_restarting_the_same_item_replaces_the_old_stream_and_stops_it_on_plex(manager, plex):
    first = _start(manager)
    first_session = plex.calls_to("start.m3u8")[0]["params"]["session"]

    for _ in range(MAX_STREAMS_PER_USER + 2):
        second = _start(manager, quality="low")

    with pytest.raises(StreamGone):
        manager.get(first, "alice")
    assert manager.get(second, "alice").quality == "low"
    stopped = [c["params"]["session"] for c in plex.calls_to("stop")]
    assert first_session in stopped


def test_total_streams_are_capped_across_users(manager):
    for n in range(MAX_STREAMS_TOTAL):
        _start(manager, user=f"user{n}")

    with pytest.raises(TooManyStreams):
        _start(manager, user="one-more")


def test_a_start_that_loses_a_race_for_the_last_slot_gives_its_session_back(manager, plex):
    for key in range(MAX_STREAMS_PER_USER - 1):
        _start(manager, rating_key=str(key + 1))
    real_open = manager._open_session
    raced = []

    def open_then_other_start_wins(*args):
        child = real_open(*args)
        if not raced:
            raced.append(True)
            _start(manager, rating_key="77")
        return child

    manager._open_session = open_then_other_start_wins
    loser_index = len(plex.calls_to("start.m3u8"))

    with pytest.raises(TooManyStreams):
        _start(manager, rating_key="88")

    last_stop = plex.calls_to("stop")[-1]["params"]["session"]
    assert last_stop == plex.calls_to("start.m3u8")[loser_index]["params"]["session"]


def test_of_two_starts_of_the_same_item_racing_the_later_plays_and_the_other_is_stopped(
    manager, plex
):
    real_open = manager._open_session
    raced = []
    inner = []

    def open_then_same_item_starts(*args):
        child = real_open(*args)
        if not raced:
            raced.append(True)
            inner.append(_start(manager))
        return child

    manager._open_session = open_then_same_item_starts

    outer = _start(manager)

    assert len(manager._streams) == 1
    assert manager.get(inner[0], "alice")
    with pytest.raises(StreamReplaced):
        manager.get(outer, "alice")
    sessions = [c["params"]["session"] for c in plex.calls_to("start.m3u8")]
    stopped = [c["params"]["session"] for c in plex.calls_to("stop")]
    assert stopped == [sessions[0]]


def test_plex_served_under_a_path_prefix_keeps_the_prefix(plex):
    plex.prefix = "/plex"
    manager = StreamManager(lambda: (f"{PLEX_URL}/plex/", TOKEN), session=plex)

    stream_id = _start(manager)
    manager.playlist(stream_id, "alice")
    _segment(manager, stream_id, "alice", "00000.ts")
    manager.stop(stream_id, "alice")

    assert plex.calls
    assert all(urlsplit(c["url"]).path.startswith("/plex/video/") for c in plex.calls)


@pytest.mark.parametrize("hosts", [frozenset({"plex.test"}), lambda: frozenset({"plex.test"})])
def test_the_allowed_hosts_reach_the_outbound_safety_check(plex, monkeypatch, hosts):
    seen = []

    def resolve(url, **kwargs):
        seen.append(kwargs.get("allowed_hosts"))
        return True, "plex.test", ("203.0.113.5",)

    monkeypatch.setattr(plex_stream, "resolve_safe_outbound_url", resolve)
    manager = StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, allowed_hosts=hosts)

    _start(manager)

    assert seen
    assert all(h == frozenset({"plex.test"}) for h in seen)


def test_init_stream_manager_passes_the_allowed_hosts_on(monkeypatch):
    monkeypatch.setattr(plex_stream, "_manager", None)
    manager = init_stream_manager(lambda: None, allowed_hosts=frozenset({"plex.test"}))

    assert manager._allowed_hosts == frozenset({"plex.test"})


def test_stream_errors_are_the_plex_watch_errors(plex):
    manager = StreamManager(lambda: None, session=plex)

    with pytest.raises(PlexNotConfigured) as excinfo:
        _start(manager)

    assert isinstance(excinfo.value, PlexError)
    assert PlexUnavailable is plex_stream.PlexUnavailable


def test_a_rating_key_of_eighteen_digits_is_accepted(manager, plex):
    _start(manager, rating_key="1" * 18)

    assert plex.calls_to("start.m3u8")[0]["params"]["path"] == f"/library/metadata/{'1' * 18}"


def test_stop_survives_plex_credentials_going_away(plex):
    creds: list = [(PLEX_URL, TOKEN)]
    manager = StreamManager(lambda: creds[0], session=plex)
    stream_id = _start(manager)
    creds[0] = None

    manager.stop(stream_id, "alice")


def test_the_default_session_has_a_wide_connection_pool():
    manager = StreamManager(lambda: None)

    adapter = manager._session.get_adapter("https://plex.test/")

    assert adapter._pool_maxsize == 32


def test_a_failure_that_is_not_a_plex_error_still_gives_the_session_back(manager, plex):
    def explode(session):
        raise RuntimeError("boom")

    plex.on_start = explode

    with pytest.raises(RuntimeError):
        _start(manager)

    session = plex.calls_to("decision")[0]["params"]["session"]
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [session]
    assert plex.calls_to("decision")[1:] == []


def test_a_failing_cleanup_does_not_hide_the_original_error(manager, plex, monkeypatch):
    def explode(session):
        raise RuntimeError("boom")

    plex.on_start = explode
    monkeypatch.setattr(plex_stream, "resolve_safe_outbound_url", _refuse_after_the_first_calls())

    with pytest.raises(RuntimeError, match="boom"):
        _start(manager)


def _refuse_after_the_first_calls():
    calls = []

    def resolve(url, **kwargs):
        calls.append(url)
        if url.endswith("/stop"):
            raise ValueError("bad host")
        return True, "plex.test", ("203.0.113.5",)

    return resolve


def test_a_start_that_runs_past_its_deadline_fails_before_the_next_plex_call(manager, plex, clock):
    plex.on_call = lambda path: setattr(clock, "now", clock.now + 25)

    with pytest.raises(PlexUnavailable):
        _start(manager)

    # decision at 0 s, start at 25 s, then the child playlist would begin at 50 s, past 45 s
    assert len(plex.calls_to("decision")) == 1
    assert len(plex.calls_to("stop")) == 1
    assert not any(p.endswith("index.m3u8") for p in plex.paths())


def test_a_slow_plex_is_not_retried_once_the_deadline_has_passed(manager, plex, clock):
    plex.fail_decisions = 2
    plex.on_call = lambda path: setattr(clock, "now", clock.now + 50)

    with pytest.raises(PlexUnavailable):
        _start(manager)

    assert len(plex.calls_to("decision")) == 1


def test_a_start_with_the_ask_s_deadline_gets_no_fresh_time_of_its_own(manager, plex, clock):
    plex.on_call = lambda path: setattr(clock, "now", clock.now + 25)

    with pytest.raises(PlexUnavailable):
        _start(manager, deadline=clock.now + 10)

    # decision at 0 s ran to 25 s, past the ask's 10 s: start.m3u8 is never asked for
    assert len(plex.calls_to("decision")) == 1
    assert plex.calls_to("start.m3u8") == []


def test_a_start_asked_once_the_ask_s_deadline_has_passed_asks_plex_nothing(manager, plex, clock):
    with pytest.raises(PlexUnavailable):
        _start(manager, deadline=clock.now)

    assert plex.calls == []


def _segment_calls(plex: FakePlex) -> int:
    return sum(p.endswith(".ts") for p in plex.paths())


def test_a_tv_s_segment_plex_fails_once_is_asked_for_again(manager, plex, monkeypatch):
    monkeypatch.setattr(plex_stream, "SEGMENT_RETRY_SECONDS", 0)
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    manager.playlist(stream_id, "alice", by_tv=True)
    plex.fail_segments = 1

    read = SegmentRead(stream_id, "alice", by_tv=True)
    manager.claim_read(read)
    body, _ = _whole(manager, read, "00001.ts")

    assert body == b"segment 00001.ts"
    assert _segment_calls(plex) == 2


def test_a_tv_s_segment_plex_fails_twice_fails(manager, plex, monkeypatch):
    monkeypatch.setattr(plex_stream, "SEGMENT_RETRY_SECONDS", 0)
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    manager.playlist(stream_id, "alice", by_tv=True)
    plex.fail_segments = 2

    read = SegmentRead(stream_id, "alice", by_tv=True)
    manager.claim_read(read)
    with pytest.raises(PlexUnavailable):
        _whole(manager, read, "00001.ts")
    assert _segment_calls(plex) == 2


def test_a_page_s_segment_plex_fails_is_not_asked_for_again(manager, plex):
    stream_id = _start(manager)
    manager.playlist(stream_id, "alice")
    plex.fail_segments = 1

    with pytest.raises(PlexUnavailable):
        _segment(manager, stream_id, "alice", "00001.ts")
    assert _segment_calls(plex) == 1


def test_pings_use_a_short_timeout(manager, plex, clock):
    _start(manager)

    manager.reap(clock.now)

    assert plex.calls_to("ping")[0]["timeout"][1] <= 5


def test_a_ping_plex_answers_404_drops_the_stream_once_without_a_stop(manager, plex, clock, caplog):
    tv = _start(manager, tv=plex_stream.TvTracks())
    manager.playlist(tv, "alice")
    plex.ping_status = 404

    with caplog.at_level(logging.INFO):
        manager.reap(clock.now)
        manager.reap(clock.now)

    assert len(plex.calls_to("ping")) == 1
    assert plex.calls_to("stop") == []
    with pytest.raises(StreamGone):
        manager.get(tv, "alice")
    gone = [r for r in caplog.records if "no longer on Plex" in r.getMessage()]
    assert [r.levelno for r in gone] == [logging.INFO]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("status", [500, 502])
def test_a_ping_plex_fails_with_a_server_error_keeps_the_stream(manager, plex, clock, status):
    stream_id = _start(manager)
    plex.ping_status = status

    manager.reap(clock.now)

    manager.get(stream_id, "alice")


def test_a_ping_that_times_out_keeps_the_stream(manager, plex, clock):
    stream_id = _start(manager)
    plex.unreachable = True

    manager.reap(clock.now)

    manager.get(stream_id, "alice")


def test_a_404_ping_for_a_stream_stopped_meanwhile_does_not_fail(manager, plex, clock):
    stream_id = _start(manager)
    plex.ping_status = 404
    plex.on_call = lambda path: manager.stop(stream_id, "alice") if path.endswith("/ping") else None

    manager.reap(clock.now)

    with pytest.raises(StreamGone):
        manager.get(stream_id, "alice")


def test_a_404_ping_does_not_drop_the_stream_that_replaced_it(manager, plex, clock):
    first = _start(manager)
    plex.ping_status = 404
    replaced: list[str] = []

    def replace(path: str) -> None:
        if path.endswith("/ping") and not replaced:
            plex.ping_status = 200
            manager.stop(first, "alice")
            replaced.append(_start(manager))

    plex.on_call = replace

    manager.reap(clock.now)

    manager.get(replaced[0], "alice")


def test_a_reaper_round_stops_pinging_when_plex_is_slow(manager, plex, clock):
    for key in ("1", "2", "3"):
        _start(manager, rating_key=key)
    plex.on_call = lambda path: (
        setattr(clock, "now", clock.now + 40) if path.endswith("/ping") else None
    )

    manager.reap(clock.now)

    assert len(plex.calls_to("ping")) == 2


def test_stop_all_stops_every_live_stream_on_plex(manager, plex):
    _start(manager, rating_key="1")
    _start(manager, user="bob", rating_key="2")

    manager.stop_all()

    assert len(plex.calls_to("stop")) == 2
    assert manager.reap() == 0
    assert plex.calls_to("ping") == []


def test_stop_all_gives_up_waiting_on_a_hung_plex(manager, plex):
    release = threading.Event()
    finished = []
    _start(manager)

    def hang(path):
        if path.endswith("/stop"):
            release.wait(10)
            finished.append(True)

    plex.on_call = hang

    manager.stop_all(budget=0.2)
    still_held = not finished  # returned while Plex's answer was still held
    release.set()

    assert still_held


def test_a_two_hour_pause_still_credits_the_whole_viewing(manager, clock):
    first = _start(manager)
    clock.now += 240
    manager.get(first, "alice")
    clock.now += 7200  # paused for two hours; the player then starts a new stream
    second = _start(manager)
    clock.now += 120

    assert manager.get(second, "alice").elapsed_s >= 5 * 60


def _decision(video: str = "copy", extra: str = "") -> bytes:
    return (
        '<MediaContainer><Video><Media selected="1"><Part decision="transcode">'
        f'<Stream streamType="1" decision="{video}"/><Stream streamType="2" decision="transcode"/>'
        f"{extra}</Part></Media></Video></MediaContainer>"
    ).encode()


def test_an_original_plex_copies_is_asked_for_without_a_size_or_bitrate(manager, plex):
    plex.decision = _decision()

    stream_id = _start(manager, quality="original", fallback="720p-4000")

    assert manager.get(stream_id, "alice").quality == "original"
    for call in plex.calls_to("decision") + plex.calls_to("start.m3u8"):
        assert call["params"]["directStream"] == "1"
        assert not {"videoResolution", "maxVideoBitrate"} & call["params"].keys()


def _not_copied(plex):
    plex.decision = _decision("transcode")


def _unservable(plex):
    plex.decision = _decision()
    playlist = CHILD_PLAYLIST.replace("#EXTINF:8", '#EXT-X-MAP:URI="header"\n#EXTINF:8')
    plex.child_playlist = playlist
    plex.on_call = lambda path: (
        setattr(plex, "child_playlist", CHILD_PLAYLIST) if path.endswith("/stop") else None
    )


def _start_fails(plex):
    plex.decision = _decision()
    plex.fail_decisions = 1


@pytest.mark.parametrize("failure", [_not_copied, _unservable, _start_fails])
def test_an_original_that_fails_starts_the_fallback_and_gives_its_session_back(
    manager, plex, failure
):
    failure(plex)

    stream_id = _start(manager, quality="original", fallback="720p-4000")

    assert manager.get(stream_id, "alice").quality == "720p-4000"
    last = plex.calls_to("start.m3u8")[-1]["params"]
    assert (last["videoResolution"], last["maxVideoBitrate"]) == ("1280x720", "4000")
    first = plex.calls_to("decision")[0]["params"]["session"]
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [first]


OTHER_VERSION = b'<Media><Part><Stream streamType="1" codec="hevc"/></Part></Media>'


@pytest.mark.parametrize(
    ("body", "copied"),
    [
        (_decision(), True),
        (_decision("transcode"), False),
        (_decision(extra='<Stream streamType="3" decision="burn"/>'), False),
        (_decision().replace(b"<Video>", b"<Video>" + OTHER_VERSION), True),
        (b"<MediaContainer/>", False),
        (b"not xml", False),
        (b'<!DOCTYPE a [<!ENTITY b "c">]><MediaContainer>&b;</MediaContainer>', False),
    ],
    ids=["copy", "transcode", "burned", "other version", "no media", "unreadable", "entities"],
)
def test_the_decision_says_whether_the_video_is_copied(manager, plex, body, copied):
    plex.decision = body

    assert manager.copies_video("123", "file") is copied

    assert plex.paths() == [f"{TRANSCODE}/decision", f"{TRANSCODE}/stop"]
    decision, stop = plex.calls
    assert stop["params"]["session"] == decision["params"]["session"]
    assert {c["method"] for c in plex.calls} == {"GET"}
    assert stop["timeout"] == plex_stream._QUIET_TIMEOUT


def test_the_copy_verdict_is_asked_once_per_file_until_it_is_old(manager, plex, clock):
    plex.decision = _decision()
    for _ in range(3):
        assert manager.copies_video("123", "file") is True
    assert len(plex.calls_to("decision")) == 1

    plex.decision = _decision("transcode")
    assert manager.copies_video("123", "replaced file") is False
    clock.now += 3601
    assert manager.copies_video("123", "file") is False


def test_a_failed_question_is_no_copy_and_is_asked_again_after_a_minute(manager, plex, clock):
    plex.decision = _decision()
    plex.fail_decisions = 1

    assert manager.copies_video("123", "file") is False
    clock.now += 59
    assert manager.copies_video("123", "file") is False
    assert len(plex.calls_to("decision")) == 1
    clock.now += 2
    assert manager.copies_video("123", "file") is True


def test_a_failed_question_keeps_the_answer_plex_gave_before(manager, plex, clock):
    plex.decision = _decision()
    assert manager.copies_video("123", "file") is True
    clock.now += 3601
    plex.fail_decisions = 1

    assert manager.copies_video("123", "file") is True
    assert manager.copies_video("123", "file") is True
    assert len(plex.calls_to("decision")) == 2


def test_a_restart_reuses_the_answer_the_viewing_began_with(manager, plex, clock):
    plex.decision = _decision()
    assert manager.copies_video("123", "file", "alice") is True
    stream_id = _start(manager)
    clock.now += 3601
    manager.playlist(stream_id, "alice")
    manager.stop(stream_id, "alice")

    assert manager.copies_video("123", "file", "alice") is True
    assert len(plex.calls_to("decision")) == 2  # the first question and the start's own
    assert manager.copies_video("123", "file", "bob") is True
    assert len(plex.calls_to("decision")) == 3


def _unreadable_start(plex):
    plex.decision = _decision()
    plex.variant = "http://elsewhere/index.m3u8"
    plex.on_call = lambda path: setattr(plex, "variant", None) if path.endswith("/stop") else None


def _unreachable(plex):
    plex.decision = _decision()
    plex.unreachable = True
    plex.on_call = lambda path: (
        setattr(plex, "unreachable", False) if path.endswith("/stop") else None
    )


@pytest.mark.parametrize(
    "failure", [_not_copied, _unservable, _unreadable_start, _start_fails, _unreachable]
)
def test_an_original_that_failed_to_start_is_not_offered_again(manager, plex, failure):
    plex.decision = _decision()
    assert manager.copies_video("123", "file") is True
    assert manager.copies_video("456", "file") is True
    failure(plex)
    _start(manager, quality="original", fallback="720p-4000")

    assert manager.copies_video("123", "file", "alice") is False
    assert manager.copies_video("123", "file", "bob") is True
    assert manager.copies_video("456", "file", "alice") is True


@pytest.mark.parametrize("failure", [_not_copied, _unservable, _unreadable_start])
def test_an_original_that_cannot_be_played_is_held_off_for_an_hour(manager, plex, clock, failure):
    plex.decision = _decision()
    manager.copies_video("123", "file")
    failure(plex)
    _start(manager, quality="original", fallback="720p-4000")
    plex.decision = _decision()

    clock.now += 3599
    assert manager.copies_video("123", "file", "alice") is False
    clock.now += 2
    assert manager.copies_video("123", "file", "alice") is True


@pytest.mark.parametrize("failure", [_start_fails, _unreachable])
def test_an_original_plex_only_failed_to_start_is_asked_about_again_after_a_minute(
    manager, plex, clock, failure
):
    plex.decision = _decision()
    manager.copies_video("123", "file")
    failure(plex)
    _start(manager, "alice", quality="original", fallback="720p-4000")

    clock.now += 59
    assert manager.copies_video("123", "file", "alice") is False
    clock.now += 2
    # Even for the viewing that met the failure.
    assert manager.copies_video("123", "file", "alice") is True


def test_an_original_is_still_offered_after_plex_could_start_nothing(manager, plex):
    plex.decision = _decision()
    assert manager.copies_video("123", "file") is True
    plex.fail_decisions = 2
    with pytest.raises(PlexUnavailable):
        _start(manager, quality="original", fallback="720p-4000")

    assert manager.copies_video("123", "file") is True


def test_peeking_at_a_stream_does_not_keep_it_from_being_reaped(manager, clock):
    stream_id = _start(manager)
    clock.now += 170
    assert manager.peek(stream_id, "alice").rating_key == "123"
    clock.now += 170

    assert manager.reap(clock.now) == 1
    with pytest.raises(StreamGone):
        manager.peek(stream_id, "alice")


def test_someone_elses_stream_cannot_be_peeked_at(manager):
    stream_id = _start(manager, user="alice")

    with pytest.raises(StreamGone):
        manager.peek(stream_id, "bob")


def _fill(manager: StreamManager, stream_id: str, user: str, *, by_tv: bool = False) -> list:
    reads = []
    with contextlib.suppress(TooManyReads):
        while len(reads) < 100:
            read = SegmentRead(stream_id, user, by_tv=by_tv)
            manager.claim_read(read)
            reads.append(read)
    return reads


def test_a_stream_reads_two_segments_at_once_and_goes_on_once_one_is_given_back(manager):
    stream_id = _start(manager)
    reads = _fill(manager, stream_id, "alice")
    assert len(reads) == MAX_READS_PER_STREAM == 2

    manager.release_read(reads[0])
    manager.release_read(reads[0])

    assert len(_fill(manager, stream_id, "alice")) == 1


def test_a_tv_that_reads_each_segment_twice_gets_both_reads_of_two_segments(manager):
    stream_id = _start(manager)
    assert len(_fill(manager, stream_id, "alice", by_tv=True)) == 4


def test_a_tvs_reads_still_count_against_its_persons_limit(manager):
    held = len(_fill(manager, _start(manager, rating_key="1"), "alice", by_tv=True))
    held += len(_fill(manager, _start(manager, rating_key="2"), "alice", by_tv=True))
    assert held == MAX_READS_PER_USER


def test_a_full_stream_leaves_the_same_persons_other_titles_and_other_people_alone(manager):
    for key in range(MAX_STREAMS_PER_USER):
        assert len(_fill(manager, _start(manager, rating_key=str(key)), "alice")) == 2
    assert len(_fill(manager, _start(manager, user="bob"), "bob")) == 2


def test_starting_anew_does_not_lift_the_limit_while_the_old_reads_are_held(manager):
    held = 0
    for _ in range(MAX_READS_PER_USER):
        held += len(_fill(manager, _start(manager), "alice"))
    assert held == MAX_READS_PER_USER

    assert len(_fill(manager, _start(manager, user="bob"), "bob")) == 2


def test_reads_in_all_stay_well_below_the_threads_the_pages_share(manager):
    held = sum(
        len(_fill(manager, _start(manager, user=f"user{n}"), f"user{n}"))
        for n in range(MAX_STREAMS_TOTAL)
    )
    assert held == MAX_READS_TOTAL <= anyio.run(_default_threads) // 2


async def _default_threads() -> float:
    return anyio.to_thread.current_default_thread_limiter().total_tokens


def _body_of(plex, chunks):
    """Make the fake Plex answer every later call with *chunks*, read one by one."""
    response = FakeResponse(200)
    response.iter_content = lambda chunk_size: chunks
    plex.request = lambda *args, **kwargs: response


@pytest.mark.parametrize("why", ["stopped", "unwanted"])
def test_a_read_ends_midway_once_its_stream_is_stopped_or_nobody_wants_it(manager, plex, why):
    stream_id = _start(manager)
    read = SegmentRead(stream_id, "alice")

    def chunks():
        yield b"one"
        if why == "stopped":
            manager.stop(stream_id, "alice")
        else:
            read.cancel()
        yield b"two"
        pytest.fail("read on")

    _body_of(plex, chunks())

    with pytest.raises(StreamGone):
        _whole(manager, read, "00001.ts")


def test_an_unwanted_read_never_asks_plex(manager, plex):
    stream_id = _start(manager)
    read = SegmentRead(stream_id, "alice")
    read.cancel()
    asked = len(plex.calls)

    with pytest.raises(StreamGone):
        _whole(manager, read, "00001.ts")
    assert len(plex.calls) == asked


def test_a_segment_that_trickles_in_is_given_up(manager, plex, clock):
    stream_id = _start(manager)
    read = SegmentRead(stream_id, "alice")

    def chunks():
        for _ in range(10):
            clock.now += 20
            yield b"drop"
        pytest.fail("read on")

    _body_of(plex, chunks())

    with pytest.raises(PlexUnavailable):
        _whole(manager, read, "00001.ts")


def test_a_start_that_fails_leaves_the_one_before_gone_and_not_replaced(manager, plex):
    stream_id = _start(manager)
    plex.unreachable = True
    with pytest.raises(PlexUnavailable):
        _start(manager)

    with pytest.raises(StreamGone) as caught:
        manager.get(stream_id, "alice")
    assert not isinstance(caught.value, StreamReplaced)


def test_a_tv_s_track_change_plex_refuses_leaves_its_stream_playing(manager, plex):
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    session = plex.calls_to("start.m3u8")[0]["params"]["session"]
    plex.decides_by_selection = True
    plex.fail_puts = 1

    with pytest.raises(plex_stream.TrackUnavailable):
        _start(manager, tv=plex_stream.TvTracks(audio="7"))

    assert manager.get(stream_id, "alice").rating_key == "123"
    assert _segment(manager, stream_id, "alice", "00001.ts")
    assert session not in [c["params"]["session"] for c in plex.calls_to("stop")]


def test_a_tv_s_new_stream_replaces_the_old_once_it_has_started(manager, plex):
    # At the limit, the stream it takes the place of leaves room for it.
    for key in range(MAX_STREAMS_PER_USER - 1):
        _start(manager, rating_key=str(key + 1))
    first = _start(manager, tv=plex_stream.TvTracks())
    session = plex.calls_to("start.m3u8")[-1]["params"]["session"]
    real_open = manager._open_session
    while_opening = []

    def open_while_the_old_still_plays(*args):
        while_opening.append(manager.get(first, "alice").rating_key)
        return real_open(*args)

    manager._open_session = open_while_the_old_still_plays
    second = _start(manager, tv=plex_stream.TvTracks())

    assert while_opening == ["123"]
    with pytest.raises(StreamReplaced):
        manager.get(first, "alice")
    assert manager.get(second, "alice").rating_key == "123"
    assert session in [c["params"]["session"] for c in plex.calls_to("stop")]


def test_a_failed_start_never_hides_that_another_start_replaced_the_stream(manager, plex):
    stream_id = _start(manager)
    real_open = manager._open_session
    opening = []

    def another_starts_then_this_fails(*args):
        if opening:
            return real_open(*args)
        opening.append(True)
        _start(manager)
        raise RuntimeError("failed")

    manager._open_session = another_starts_then_this_fails
    with pytest.raises(RuntimeError):
        _start(manager)

    with pytest.raises(StreamReplaced):
        manager.get(stream_id, "alice")


@pytest.mark.parametrize("succeeds", [True, False])
def test_a_failed_start_leaves_it_to_a_later_one_still_opening_whether_the_stream_is_replaced(
    manager, succeeds
):
    stream_id = _start(manager)
    real_open = manager._open_session
    begun, failed = [], threading.Event()
    outcomes = []

    def later_opens_meanwhile(*args):
        begun.append(True)
        if len(begun) == 1:
            later.start()
            _wait_until(lambda: len(begun) == 2)
            raise RuntimeError("failed")
        assert failed.wait(5)
        with pytest.raises(StreamReplaced):
            manager.get(stream_id, "alice")
        if not succeeds:
            raise RuntimeError("failed")
        return real_open(*args)

    def start_later():
        with contextlib.suppress(RuntimeError):
            _start(manager)
        with pytest.raises(StreamGone) as caught:
            manager.get(stream_id, "alice")
        outcomes.append(isinstance(caught.value, StreamReplaced))

    later = threading.Thread(target=start_later, daemon=True)
    manager._open_session = later_opens_meanwhile
    with pytest.raises(RuntimeError):
        _start(manager)
    failed.set()
    later.join(5)

    assert outcomes == [succeeds]


def _wait_until(condition) -> None:
    for _ in range(1000):
        if condition():
            return
        time.sleep(0.005)
    pytest.fail("never came true")


def test_a_start_held_open_past_the_beginning_of_a_later_one_makes_way_for_it(manager, plex):
    real_open = manager._open_session
    outer, inner = [], []
    second_opens, first_stored = threading.Event(), threading.Event()

    def open_in_turn(*args):
        if not outer:
            outer.append(True)
            later.start()
            assert second_opens.wait(5)
        else:
            second_opens.set()
            assert first_stored.wait(5)
        return real_open(*args)

    later = threading.Thread(target=lambda: inner.append(_start(manager)), daemon=True)
    manager._open_session = open_in_turn

    first = _start(manager)
    assert manager.get(first, "alice")
    first_stored.set()
    later.join(5)

    assert manager.get(inner[0], "alice")
    with pytest.raises(StreamReplaced):
        manager.get(first, "alice")
    sessions = [c["params"]["session"] for c in plex.calls_to("start.m3u8")]
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [sessions[0]]
    assert len(manager._streams) == 1


def test_a_stopped_stream_is_gone_and_not_replaced(manager):
    stopped = _start(manager)
    manager.stop(stopped, "alice")
    _start(manager)

    assert not _is_replaced(manager, stopped)


def _is_replaced(manager, stream_id, user="alice") -> bool:
    with pytest.raises(StreamGone) as caught:
        manager.get(stream_id, user)
    return isinstance(caught.value, StreamReplaced)


def _reap_one_idle(manager, clock) -> None:
    clock.now += plex_stream.IDLE_TIMEOUT_SECONDS + 1
    assert manager.reap() == 1


def test_a_reaped_stream_is_replaced_once_the_item_was_started_anew(manager, clock):
    idle = _start(manager)
    _reap_one_idle(manager, clock)
    clock.now += plex_stream.REAPED_KEEP_SECONDS + 1
    manager.reap()
    later = _start(manager)

    assert _is_replaced(manager, idle)
    manager.stop(later, "alice")
    assert _is_replaced(manager, idle)
    assert not _is_replaced(manager, idle, "bob")


def test_a_reaped_stream_is_only_gone_where_its_person_has_not_started_the_item_since(
    manager, clock
):
    _start(manager)
    idle = _start(manager)
    _reap_one_idle(manager, clock)
    _start(manager, rating_key="7")
    _start(manager, user="bob")

    assert not _is_replaced(manager, idle)


def test_a_reaped_stream_is_only_gone_while_a_start_of_the_item_opens_and_after_it_failed(
    manager, plex, clock
):
    idle = _start(manager)
    _reap_one_idle(manager, clock)
    seen = []

    def look_then_fail(*args):
        seen.append(_is_replaced(manager, idle))
        raise RuntimeError("failed")

    manager._open_session = look_then_fail
    with pytest.raises(RuntimeError):
        _start(manager)

    assert seen == [False]
    assert not _is_replaced(manager, idle)


def test_a_reaped_stream_is_forgotten_once_its_viewing_is_over(manager, clock):
    idle = _start(manager)
    _reap_one_idle(manager, clock)
    clock.now += plex_stream.VIEWING_KEEP_SECONDS + 1
    manager.reap()
    _start(manager)

    assert not _is_replaced(manager, idle)
    assert not manager._reaped


def _replaced_by(manager, stream_id, user="alice") -> str | None:
    with pytest.raises(StreamReplaced) as caught:
        manager.get(stream_id, user)
    return caught.value.by


def test_a_start_a_page_makes_by_itself_leaves_the_title_to_the_page_asked_later(
    manager, plex, clock
):
    phone = _start(manager, page="phone-page")
    clock.now += 10
    tv = _start(manager, page="tv-page")
    clock.now += 5
    stops = len(plex.calls_to("stop"))

    with pytest.raises(StreamReplaced) as refused:
        _start(manager, page="phone-page", asked_ago=15.0)

    assert (refused.value.by, _replaced_by(manager, phone)) == ("tv-page", "tv-page")
    assert manager.get(tv, "alice")
    assert len(plex.calls_to("stop")) == stops
    assert len(plex.calls_to("start.m3u8")) == 2


def test_a_press_always_takes_the_title_and_so_does_a_try_of_a_press_made_later(manager, clock):
    tv = _start(manager, page="tv-page")
    clock.now += 10
    # Pressed five seconds ago on the phone, after the television: only now does it get through.
    phone = _start(manager, page="phone-page", asked_ago=5.0)
    assert (_replaced_by(manager, tv), bool(manager.get(phone, "alice"))) == ("phone-page", True)

    again = _start(manager, page="tv-page")
    assert (_replaced_by(manager, phone), bool(manager.get(again, "alice"))) == ("tv-page", True)


def test_a_page_s_own_later_start_and_a_start_with_no_page_replace_as_before(manager, clock):
    first = _start(manager, page="phone-page")
    clock.now += 60
    second = _start(manager, page="phone-page", asked_ago=60.0)
    assert _replaced_by(manager, first) == "phone-page"

    clock.now += 60
    third = _start(manager)
    assert _replaced_by(manager, second) is None
    # What has no page was asked for as it came: later than the phone's own press.
    with pytest.raises(StreamReplaced):
        _start(manager, page="phone-page", asked_ago=120.0)
    assert manager.get(third, "alice")


def test_a_start_made_by_itself_makes_way_for_a_later_press_that_is_still_opening(manager, clock):
    _start(manager, page="phone-page")
    clock.now += 30
    real_open = manager._open_session
    refused = []

    def phone_tries_meanwhile(*args):
        manager._open_session = real_open
        with pytest.raises(StreamReplaced) as caught:
            _start(manager, page="phone-page", asked_ago=30.0)
        refused.append(caught.value.by)
        return real_open(*args)

    manager._open_session = phone_tries_meanwhile
    tv = _start(manager, page="tv-page")

    assert refused == ["tv-page"]
    assert manager.get(tv, "alice")


def test_a_reaped_stream_names_the_page_that_started_the_item_since(manager, clock):
    idle = _start(manager, page="phone-page")
    _reap_one_idle(manager, clock)
    _start(manager, page="tv-page")

    assert _replaced_by(manager, idle) == "tv-page"


class SlowPlex:
    """A real server that gives each request the next of *answers*, and keeps its connections."""

    def __init__(self, answers: list[bytes], cert: Path | None = None) -> None:
        self._answers = iter(answers)
        self._tls = None
        if cert is not None:
            self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._tls.load_cert_chain(cert)
        self._listener = socket.create_server(("127.0.0.1", 0))
        scheme = "https" if cert else "http"
        self.url = f"{scheme}://plex.test:{self._listener.getsockname()[1]}"
        self.latest: socket.socket
        self.asked = threading.Semaphore(0)
        self.hung_up = threading.Semaphore(0)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                conn = self._listener.accept()[0]
                threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with contextlib.suppress(OSError):
            conn.settimeout(10)
            if self._tls:
                conn = self._tls.wrap_socket(conn, server_side=True)
            with conn:
                # A hang-up with bytes still on their way to the client arrives as a reset.
                with contextlib.suppress(ConnectionError):
                    while self._read_request(conn):
                        conn.sendall(next(self._answers))
                        self.latest = conn
                        self.asked.release()
                self.hung_up.release()

    def _read_request(self, conn: socket.socket) -> bool:
        request = b""
        while b"\r\n\r\n" not in request:
            more = conn.recv(65536)
            if not more:
                return False
            request += more
        return True

    def close(self) -> None:
        self._listener.close()


def _answer(body: bytes, length: int | None = None) -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (
        len(body) if length is None else length,
        body,
    )


@pytest.fixture(scope="module")
def cert(tmp_path_factory) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "plex.test")])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(datetime(2000, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2100, 1, 1, tzinfo=UTC))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("plex.test")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path_factory.mktemp("plex") / "plex.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    return path


@pytest.fixture
def slow_plex(plex, monkeypatch, request):
    """Start a SlowPlex: ``(server, manager, stream id)``, the stream's segments read from it."""
    monkeypatch.setattr(
        plex_stream,
        "resolve_safe_outbound_url",
        lambda url, **kwargs: (True, "plex.test", ("127.0.0.1",)),
    )

    def start(answers: list[bytes], cert: Path | None = None):
        server = SlowPlex(answers, cert)
        request.addfinalizer(server.close)
        manager = StreamManager(lambda: (server.url, TOKEN), session=plex)
        stream_id = _start(manager)
        manager._session = StreamManager(lambda: None)._session
        manager._session.verify = str(cert) if cert else True
        request.addfinalizer(manager._session.close)
        return server, manager, stream_id

    return start


def _in_thread(call):
    """Run *call* in a thread; the function returned waits for it and gives back its outcome."""
    outcome = []

    def run():
        try:
            outcome.append(call())
        except Exception as exc:
            outcome.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def wait():
        thread.join(2)
        assert outcome, "still waiting"
        return outcome[0]

    return wait


@pytest.mark.parametrize("tls", [False, True], ids=["http", "https"])
@pytest.mark.parametrize(
    "sent", [b"", _answer(b"some", length=999999)], ids=["headers", "body of a kept connection"]
)
def test_cancelling_a_read_hangs_up_on_plex_whatever_it_waits_for(
    slow_plex, cert, caplog, sent, tls
):
    server, manager, stream_id = slow_plex([sent], cert if tls else None)
    read = SegmentRead(stream_id, "alice")
    ended = _in_thread(lambda: _whole(manager, read, "00001.ts"))
    assert server.asked.acquire(timeout=5)
    if sent:
        # Past the headers, into the wait for the rest of the body.
        time.sleep(0.05)

    read.cancel()

    outcome = ended()
    assert isinstance(outcome, StreamGone)
    assert outcome.__context__ is None
    assert server.hung_up.acquire(timeout=2)
    assert "could not reach Plex" not in caplog.text


def test_a_late_cancel_leaves_the_next_request_of_the_same_thread_alone(slow_plex):
    _, manager, stream_id = slow_plex([_answer(b"video"), _answer(CHILD_PLAYLIST.encode())])
    read = SegmentRead(stream_id, "alice")
    assert _whole(manager, read, "00001.ts")[0] == b"video"

    read.cancel()

    assert "#EXTINF" in manager.playlist(stream_id, "alice")


def test_a_late_cancel_leaves_another_readers_connection_alone(slow_plex):
    server, manager, stream_id = slow_plex([_answer(b"video"), _answer(b"some", length=8)])
    early = SegmentRead(stream_id, "alice")
    assert _whole(manager, early, "00001.ts")[0] == b"video"
    assert server.asked.acquire(timeout=5)
    later = _in_thread(lambda: _whole(manager, SegmentRead(stream_id, "alice"), "00002.ts"))
    assert server.asked.acquire(timeout=5)

    early.cancel()

    with contextlib.suppress(OSError):
        server.latest.sendall(b"rest")
    assert later()[0] == b"somerest"


def test_an_answer_given_up_on_is_hung_up(slow_plex, monkeypatch):
    server, manager, stream_id = slow_plex([b"HTTP/1.1 500 No\r\nContent-Length: 9\r\n\r\nsome"])
    real = manager._session.request
    # Held here, or its collection would hang up.
    responses = []

    def request(*args, **kwargs):
        responses.append(real(*args, **kwargs))
        return responses[-1]

    monkeypatch.setattr(manager._session, "request", request)
    with pytest.raises(PlexUnavailable):
        _whole(manager, SegmentRead(stream_id, "alice"), "00001.ts")

    assert server.hung_up.acquire(timeout=2)


def _hold(manager, held, count: int, user: str = "alice", **kwargs) -> list:
    """*count* starts under way of *user*'s, each of a title of its own."""
    keys = [str(len(manager._starting) + 50 + n) for n in range(count)]
    return [held.enter_context(manager.starting(user, key, **kwargs)) for key in keys]


def test_a_person_s_starts_at_once_are_bounded_and_one_that_ends_makes_room(manager):
    with contextlib.ExitStack() as held:
        _hold(manager, held, MAX_STARTS_PER_USER - 1)
        with (
            manager.starting("alice", "1"),
            pytest.raises(TooManyStarts),
            manager.starting("alice", "2"),
        ):
            pass
        with manager.starting("alice", "2"), manager.starting("bob", "2"):
            pass


def test_starts_at_once_leave_threads_to_the_pages(manager):
    with contextlib.ExitStack() as held:
        for n in range(MAX_STARTS_TOTAL):
            _hold(manager, held, 1, f"user{n}")
        with pytest.raises(TooManyStarts), manager.starting("one-more", "1"):
            pass
    assert anyio.run(_default_threads) * 2 / 3 >= MAX_STARTS_TOTAL + MAX_READS_TOTAL


@pytest.mark.parametrize("hangs", [False, True])
def test_presses_past_the_limit_give_up_only_the_person_s_oldest_start_and_only_if_it_hangs(
    manager, clock, hangs
):
    with contextlib.ExitStack() as held:
        starts = _hold(manager, held, 1)
        clock.now += 0.5
        starts += _hold(manager, held, MAX_STARTS_PER_USER - 1)
        clock.now += plex_stream.HUNG_START_SECONDS if hangs else 1
        for n in range(3):
            # Refused, but for those that take the place of the one given up.
            with contextlib.suppress(TooManyStarts), manager.starting("alice", str(n)):
                pass
            # All of them hang by now.
            clock.now += hangs

        assert [s.unwanted for s in starts] == [hangs, False, False]


def test_a_start_is_not_given_up_while_one_of_the_person_s_still_ends(manager, clock):
    with contextlib.ExitStack() as held:
        starts = _hold(manager, held, MAX_STARTS_PER_USER - 1)
        clock.now += 1
        starts += [held.enter_context(manager.starting("alice", "7")) for _ in range(2)]
        clock.now += plex_stream.HUNG_START_SECONDS
        with pytest.raises(TooManyStarts), manager.starting("alice", "2"):
            pass

        assert sum(s.unwanted for s in starts) == 1


def test_a_press_refused_for_the_total_alone_gives_up_nothing(manager, clock):
    with contextlib.ExitStack() as held:
        [own] = _hold(manager, held, 1)
        for n in range(MAX_STARTS_TOTAL - 1):
            _hold(manager, held, 1, f"user{n}")
        clock.now += plex_stream.HUNG_START_SECONDS
        with pytest.raises(TooManyStarts), manager.starting("alice", "1"):
            pass
        with pytest.raises(TooManyStarts), manager.starting("alice", own.rating_key):
            pass

        assert not own.unwanted


def test_a_newer_press_for_a_title_gives_up_the_earlier_ones_which_no_longer_count(manager):
    with contextlib.ExitStack() as held:
        made = [
            held.enter_context(manager.starting("alice", "7", "phone-page"))
            for _ in range(plex_stream.MAX_STARTS_HELD)
        ]

        assert [s.unwanted for s in made] == [True] * (len(made) - 1) + [False]
        # They hold threads all the same until they end.
        with pytest.raises(TooManyStarts), manager.starting("alice", "7", "phone-page"):
            pass
        assert not made[-1].unwanted


def test_a_start_made_by_itself_does_not_give_up_another_page_s_later_press(manager):
    with (
        manager.starting("alice", "7", "tv-page") as press,
        manager.starting("bob", "7", "bob-page"),
        manager.starting("alice", "7", "phone-page", 5.0) as by_itself,
    ):
        assert (press.unwanted, by_itself.unwanted) == (False, False)
        with manager.starting("alice", "7", "den-page"):
            assert (press.unwanted, by_itself.unwanted) == (True, True)
        with pytest.raises(StreamReplaced) as caught:
            press.check()
        assert caught.value.by == "den-page"


def test_a_start_given_up_before_it_opened_leaves_the_newer_stream_playing(manager, plex):
    with manager.starting("alice", "123") as old:
        old.give_up(StreamReplaced("newer"))
        thread = _in_thread(lambda: _start(manager))
        playing = thread()
        with pytest.raises(StreamReplaced):
            _start(manager)

    assert manager.get(playing, "alice")
    assert plex.calls_to("stop") == []


def test_giving_up_a_start_that_is_through_leaves_its_stream_playing(manager):
    with manager.starting("alice", "123") as start:
        playing = _start(manager)
        start.give_up(StreamReplaced("newer"))

    assert manager.get(playing, "alice")
    # Nor does it end what the same thread does next.
    assert "#EXTINF" in manager.playlist(playing, "alice")


def test_a_start_can_still_be_given_up_once_it_gave_a_session_back(manager, plex):
    _start(manager)
    with manager.starting("alice", "123") as start:
        plex.on_call = lambda path: (
            start.give_up(TooManyStarts("hung")) if path.endswith("/decision") else None
        )
        # The stream before is stopped on Plex first.
        with pytest.raises(TooManyStarts):
            _start(manager)

    assert len(plex.calls_to("decision")) == 2


def test_giving_up_a_start_hangs_up_on_plex_and_still_gives_the_session_back(slow_plex):
    server, manager, _ = slow_plex([b"", _answer(b"")])

    def hung():
        with manager.starting("alice", "7"):
            return _start(manager, rating_key="7")

    ended = _in_thread(hung)
    assert server.asked.acquire(timeout=5)
    [start] = manager._starting

    start.give_up(TooManyStarts("hung"))

    assert isinstance(ended(), TooManyStarts)
    assert server.asked.acquire(timeout=2)
    assert not manager._starting


def test_a_start_made_by_itself_goes_through_once_the_page_asked_later_stopped_its_stream(
    manager, clock
):
    clock.now += 10
    phone = _start(manager, page="phone-page")
    manager.stop(phone, "alice")
    clock.now += 5

    assert manager.get(_start(manager, page="tv-page", asked_ago=15.0), "alice")


def test_stopping_a_stream_leaves_the_title_to_a_later_press_still_opening(manager, clock):
    real_open = manager._open_session
    phone = _start(manager, page="phone-page")
    clock.now += 1
    refused = []

    def tv_tries_meanwhile(*args):
        manager._open_session = real_open
        with contextlib.suppress(StreamGone):
            manager.stop(phone, "alice")
        with pytest.raises(StreamReplaced) as caught:
            _start(manager, page="tv-page", asked_ago=5.0)
        refused.append(caught.value.by)
        return real_open(*args)

    manager._open_session = tv_tries_meanwhile
    _start(manager, page="den-page")

    assert refused == ["den-page"]


def test_a_start_made_by_itself_goes_through_once_the_later_page_s_stream_was_reaped(
    manager, clock
):
    # The phone took the episode, then was locked and went silent.
    phone = _start(manager, page="phone-page")
    _reap_one_idle(manager, clock)
    with pytest.raises(StreamGone):
        manager.stop(phone, "alice")

    laptop = _start(manager, page="laptop-page", asked_ago=500.0)

    assert manager.get(laptop, "alice")


def test_a_start_made_by_itself_goes_through_once_the_later_page_s_stream_was_ended(manager, clock):
    phone = _start(manager, page="phone-page")
    clock.now += 1
    manager.end(phone, "alice")

    laptop = _start(manager, page="laptop-page", asked_ago=5.0)

    assert manager.get(laptop, "alice")


def test_a_stream_ended_to_make_room_keeps_its_late_save_and_gives_up_its_claim(manager, clock):
    phone = _start(manager, rating_key="1", page="phone-page")
    others = [_start(manager, rating_key=str(k + 2)) for k in range(MAX_STREAMS_PER_USER - 1)]
    clock.now += plex_stream.REPLACEABLE_AFTER_SECONDS + 1
    for kept in others:
        manager.get(kept, "alice")
    manager.stop(_start(manager, rating_key="99"), "alice")

    assert manager.reaped(phone, "alice").rating_key == "1"
    laptop = _start(manager, rating_key="1", page="laptop-page", asked_ago=200.0)
    assert manager.get(laptop, "alice")


def test_starts_at_once_against_one_silent_stream_take_its_place_only_once(manager, plex, clock):
    silent = _start(manager, rating_key="1")
    live = [_start(manager, rating_key=str(k + 2)) for k in range(MAX_STREAMS_PER_USER - 1)]
    clock.now += plex_stream.REPLACEABLE_AFTER_SECONDS + 1
    for kept in live:
        manager.get(kept, "alice")
    live_sessions = {_session_of(plex, n) for n in (1, 2)}
    starts = 3
    # Every start is inside Plex before any is stored, so all of them passed the first check.
    opened = threading.Barrier(starts, timeout=5)
    plex.on_start = lambda session: opened.wait()
    results: list[object] = [None] * starts

    def start(n: int) -> None:
        try:
            results[n] = _start(manager, rating_key=str(90 + n))
        except TooManyStreams as exc:
            results[n] = exc

    threads = [threading.Thread(target=start, args=(n,)) for n in range(starts)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    started = [r for r in results if isinstance(r, str)]
    assert len(started) == 1
    assert sum(isinstance(r, TooManyStreams) for r in results) == starts - 1
    for kept in [*live, *started]:
        assert manager.get(kept, "alice")
    with pytest.raises(StreamGone):
        manager.get(silent, "alice")
    stopped = {c["params"]["session"] for c in plex.calls_to("stop")}
    assert not stopped & live_sessions


def test_with_the_server_full_a_person_s_start_takes_their_own_silent_stream_s_place(
    manager, plex, clock
):
    silent = _start(manager, rating_key="1")
    live = [_start(manager, rating_key=str(k + 2)) for k in range(MAX_STREAMS_PER_USER - 1)]
    for n in range(MAX_STREAMS_TOTAL - MAX_STREAMS_PER_USER):
        _start(manager, user=f"user{n}")
    clock.now += plex_stream.REPLACEABLE_AFTER_SECONDS + 1
    for kept in live:
        manager.get(kept, "alice")

    new = _start(manager, rating_key="99")

    assert manager.get(new, "alice")
    with pytest.raises(StreamGone):
        manager.get(silent, "alice")
    assert [c["params"]["session"] for c in plex.calls_to("stop")] == [_session_of(plex, 0)]


def test_a_players_stream_a_tv_reads_waits_as_long_as_a_tvs(manager, plex, clock):
    tv_read = _start(manager, rating_key="1")
    own = _start(manager, rating_key="2")
    manager.playlist(tv_read, "alice", by_tv=True)
    manager.playlist(own, "alice")
    _segment(manager, own, "alice", "00000.ts")
    clock.now += plex_stream.IDLE_TIMEOUT_SECONDS + 1
    assert manager.reap() == 1
    assert manager.get(tv_read, "alice")
    with pytest.raises(plex_stream.StreamGone):
        manager.get(own, "alice")


@pytest.mark.parametrize("read", ["playlist", "segment"])
def test_a_stream_back_from_a_tv_to_its_player_waits_as_a_players_again(manager, plex, clock, read):
    stream_id = _start(manager)
    manager.playlist(stream_id, "alice", by_tv=True)
    if read == "playlist":
        manager.playlist(stream_id, "alice")
    else:
        _segment(manager, stream_id, "alice", "00000.ts")
    clock.now += plex_stream.IDLE_TIMEOUT_SECONDS + 1
    assert manager.reap() == 1


class AddingPlex(FakePlex):
    """Plex's on-demand subtitles as observed: the PUT answers at once, and the new track shows
    among the part's streams, selected for every client, a few reads of the item later. Late,
    Plex selects it once more after the first selection written since."""

    def __init__(self, shows_after: int | None, selects_late: bool = False) -> None:
        super().__init__()
        self.shows_after = shows_after
        self.selects_late = selects_late
        self.reads_since_add: int | None = None
        self.added_with: dict | None = None
        #: The add's PUT gets no answer, though Plex goes on with it.
        self.add_unanswered = False
        #: Reads of the item after the add that cannot reach Plex.
        self.failing_reads = 0
        #: Plex shows and selects the track before the add's PUT is answered.
        self.selects_at_once = False

    def finish_late(self) -> None:
        """Plex ends the add on its own: the track shows, selected for everyone."""
        self.shows_after = self.reads_since_add or 0
        self.selection = (self.selection[0], "11")

    def _shown(self) -> bool:
        return (
            self.reads_since_add is not None
            and self.shows_after is not None
            and self.reads_since_add >= self.shows_after
        )

    def metadata(self) -> bytes:
        if self.reads_since_add is not None:
            self.reads_since_add += 1
            if self.reads_since_add == self.shows_after:
                self.selection = (self.selection[0], "11")
        body = super().metadata()
        if self._shown():
            sel = ' selected="1"' if self.selection[1] == "11" else ""
            body = body.replace(
                b"</Part>", f'<Stream id="11" streamType="3"{sel}/></Part>'.encode()
            )
        return body

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        path = urlsplit(url).path
        if method == "PUT" and path == "/library/metadata/123/subtitles":
            self.calls.append({"method": method, "url": url, "params": dict(params or {})})
            self.added_with = dict(params or {})
            self.reads_since_add = 0
            if self.selects_at_once:
                self.finish_late()
            if self.add_unanswered:
                raise requests.ReadTimeout("no answer")
            return FakeResponse(200)
        if (
            self.failing_reads
            and self.reads_since_add is not None
            and path.startswith("/library/metadata/")
        ):
            self.failing_reads -= 1
            raise requests.ConnectionError("cannot connect")
        answer = super().request(method, url, params=params, headers=headers, **kwargs)
        if method == "PUT" and path == "/library/parts/55" and self.selects_late and self._shown():
            self.selects_late = False
            self.selection = (self.selection[0], "11")
        return answer


@pytest.fixture
def no_poll_wait(monkeypatch):
    monkeypatch.setattr(plex_stream, "_ADD_POLL_SECONDS", 0)


@pytest.mark.parametrize("selects_late", [False, True])
def test_an_added_subtitle_is_given_back_and_plex_s_own_selection_put_back(
    no_poll_wait, clock, selects_late
):
    plex = AddingPlex(shows_after=2, selects_late=selects_late)
    plex.selection = ("7", "9")
    manager = StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock)

    assert manager.add_subtitle("123", "/sub/key/1") == "11"

    assert plex.added_with == {"key": "/sub/key/1"}
    # Nobody else's subtitles changed: Plex selects for every client.
    assert plex.selection == ("7", "9")
    assert manager._held == {}


def _adder(plex: AddingPlex, clock: Clock, conn) -> StreamManager:
    plex.selection = ("7", "9")
    plex.on_call = lambda path: setattr(clock, "now", clock.now + 5)
    return StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock, db=lambda: conn)


HELD = "SELECT rating_key, part_id, subtitle_stream_id FROM plex_held_selections"


@pytest.mark.parametrize("how", ["not shown in time", "add unanswered", "reads failing"])
def test_an_add_that_ends_short_puts_plex_s_selection_back_and_again_once_plex_finishes(
    no_poll_wait, clock, conn, how
):
    plex = AddingPlex(shows_after=None)
    plex.add_unanswered = how == "add unanswered"
    plex.failing_reads = 100 if how == "reads failing" else 0
    manager = _adder(plex, clock, conn)

    if how == "not shown in time":
        assert manager.add_subtitle("123", "/sub/key/1") is None
    else:
        with pytest.raises(PlexUnavailable):
            manager.add_subtitle("123", "/sub/key/1")

    assert plex.selection == ("7", "9")
    # Held meanwhile, so that a start or the next run puts it back too.
    assert [tuple(r) for r in conn.execute(HELD)] == [("123", "55", "9")]

    plex.failing_reads = 0
    plex.finish_late()
    assert manager.reap() == 0
    assert plex.selection == ("7", "9")
    assert conn.execute(HELD).fetchall() == []
    assert manager._adding == {}


def test_an_add_plex_never_finishes_is_put_back_and_let_go_when_its_watch_ends(
    no_poll_wait, clock, conn
):
    plex = AddingPlex(shows_after=None)
    manager = _adder(plex, clock, conn)
    manager.add_subtitle("123", "/sub/key/1")

    manager.watch_adds()
    assert "123" in manager._adding

    clock.now += plex_stream.ADD_WATCH_SECONDS
    manager.watch_adds()
    assert manager._adding == {}
    assert conn.execute(HELD).fetchall() == []


def test_an_added_subtitle_not_put_back_is_tried_again_until_its_watch_ends(
    no_poll_wait, clock, conn
):
    plex = AddingPlex(shows_after=None)
    manager = _adder(plex, clock, conn)
    assert manager.add_subtitle("123", "/sub/key/1") is None
    plex.finish_late()
    plex.fail_puts = 2

    manager.watch_adds()

    assert "123" in manager._adding
    assert plex.selection == ("7", "11")

    plex.fail_puts = 0
    assert manager.watch_adds() == 1
    assert manager._adding == {}
    assert plex.selection == ("7", "9")


@pytest.mark.parametrize(
    "body",
    [
        b'<!DOCTYPE a [<!ENTITY b "c">]><MediaContainer>&b;</MediaContainer>',
        b'<?xml version="1.0" encoding="nope"?><MediaContainer/>',
    ],
    ids=["entities", "unknown encoding"],
)
def test_metadata_xml_the_parser_refuses_is_item_not_found(clock, body):
    class BadMetadata(FakePlex):
        def metadata(self):
            return body

    manager = StreamManager(lambda: (PLEX_URL, TOKEN), session=BadMetadata(), clock=clock)
    with pytest.raises(PlexItemNotFound):
        manager.add_subtitle("123", "/sub/key/1")


def test_a_track_plex_selected_before_an_add_ended_short_is_put_back_at_once(
    no_poll_wait, clock, conn
):
    plex = AddingPlex(shows_after=None)
    plex.add_unanswered = plex.selects_at_once = True
    manager = _adder(plex, clock, conn)

    with pytest.raises(PlexUnavailable):
        manager.add_subtitle("123", "/sub/key/1")

    assert plex.selection == ("7", "9")


def test_the_reaper_puts_the_selection_back_again_when_plex_selects_its_track_once_more(
    no_poll_wait, clock, conn
):
    plex = AddingPlex(shows_after=None)
    manager = _adder(plex, clock, conn)
    assert manager.add_subtitle("123", "/sub/key/1") is None
    plex.finish_late()
    plex.selects_late = True

    manager.watch_adds()

    assert plex.selection == ("7", "9")
    assert manager._adding == {}


def _tail(segment: bytes) -> tuple[bytes, ...]:
    # A few bytes, as the real warm-up is, so that keeping it costs the test nothing.
    return (b"tail of " + segment[:64],)


class FakeLeveller:
    """Levels a segment by marking it; *on_level* runs inside each levelling."""

    def __init__(self) -> None:
        self.calls: list[tuple[bytes, tuple[bytes, ...]]] = []
        self.on_level = None
        self.fails = False
        self.waits_out = False

    def level(self, segment, warm_up=(), hold=None, heard=None):
        self.calls.append((segment, tuple(warm_up)))
        if heard:
            heard(_tail(segment))
        if self.on_level:
            self.on_level(segment, hold)
        if self.fails:
            raise LevelError("exit", 234)
        if self.waits_out:
            return Levelled(segment, _tail(segment), waited_out=True)
        return Levelled(b"levelled " + segment, _tail(segment))


@pytest.fixture
def leveller() -> FakeLeveller:
    return FakeLeveller()


@pytest.fixture
def levelling(plex, clock, leveller) -> StreamManager:
    return StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock, leveller=leveller)


_AUDIO_PARAMS = ("directStreamAudio", "audioChannelCount", "X-Plex-Client-Profile-Extra")


def test_a_levelled_web_start_asks_for_aac_stereo_and_still_copies_the_video(levelling, plex):
    _start(levelling, level=True)

    params = plex.calls_to("decision")[-1]["params"]
    assert params["directStream"] == "1"
    assert params["directStreamAudio"] == "0"
    assert params["audioChannelCount"] == "2"
    assert "audioCodec=aac" in params["X-Plex-Client-Profile-Extra"]


@pytest.mark.parametrize("level", [True, False])
def test_a_tv_start_asks_plex_the_same_levelled_or_not(levelling, plex, level):
    _start(levelling, tv=plex_stream.TvTracks(), level=level)

    params = plex.calls_to("decision")[-1]["params"]
    assert params["X-Plex-Client-Profile-Extra"] == plex_stream._TV_PROFILE


def test_a_start_not_levelled_leaves_plex_its_own_audio(levelling, plex):
    stream_id = _start(levelling)

    params = plex.calls_to("decision")[-1]["params"]
    assert not any(name in params for name in _AUDIO_PARAMS)
    assert _segment(levelling, stream_id, "alice", "00000.ts")[0] == b"segment 00000.ts"
    assert levelling.get(stream_id, "alice").loud == "off"


def test_ts_segments_are_levelled_each_warmed_up_by_the_one_before(levelling, leveller):
    stream_id = _start(levelling, level=True)

    first = _segment(levelling, stream_id, "alice", "00000.ts")
    second = _segment(levelling, stream_id, "alice", "00001.ts")

    assert first == (b"levelled segment 00000.ts", "video/mp2t")
    assert second[0] == b"levelled segment 00001.ts"
    assert [warm for _, warm in leveller.calls] == [(), (b"tail of segment 00000.ts",)]
    assert levelling.get(stream_id, "alice").loud == "on"


@pytest.mark.parametrize("name", ["00001.vtt", "00001.m4s"])
def test_segments_other_than_ts_pass_through_unlevelled(levelling, leveller, name):
    stream_id = _start(levelling, level=True)

    body, _ = _segment(levelling, stream_id, "alice", name)

    assert body == f"segment {name}".encode()
    assert leveller.calls == []


def test_a_failed_levelling_serves_plex_bytes_for_that_segment_only(levelling, leveller, caplog):
    stream_id = _start(levelling, level=True)
    leveller.fails = True

    with caplog.at_level(logging.WARNING):
        body, _ = _segment(levelling, stream_id, "alice", "00000.ts")
        leveller.fails = False
        later, _ = _segment(levelling, stream_id, "alice", "00001.ts")

    assert (body, later) == (b"segment 00000.ts", b"levelled segment 00001.ts")
    assert levelling.get(stream_id, "alice").loud == "on"
    said = [r.getMessage() for r in caplog.records if "levelling" in r.getMessage()]
    assert len(said) == 1
    assert "exit" in said[0] and "234" in said[0]
    assert TOKEN not in said[0] and "plex.test" not in said[0] and "/" not in said[0]


def test_three_levellings_failing_in_a_row_leave_the_stream_unlevelled(levelling, leveller, caplog):
    stream_id = _start(levelling, level=True)
    leveller.fails = True

    with caplog.at_level(logging.WARNING):
        for number in range(3):
            _segment(levelling, stream_id, "alice", f"0000{number}.ts")
        leveller.fails = False
        later, _ = _segment(levelling, stream_id, "alice", "00003.ts")

    assert later == b"segment 00003.ts"
    assert len(leveller.calls) == 3
    assert levelling.get(stream_id, "alice").loud == "failed"
    assert levelling.peek(stream_id, "alice").loud == "failed"
    # one line for the kind of failure, one for the stream giving up
    assert sum("levelling" in r.getMessage() for r in caplog.records) == 2


def test_a_levelling_that_works_starts_the_count_of_failures_again(levelling, leveller):
    stream_id = _start(levelling, level=True)

    for number, fails in enumerate([True, True, False, True, True]):
        leveller.fails = fails
        _segment(levelling, stream_id, "alice", f"0000{number}.ts")

    assert levelling.get(stream_id, "alice").loud == "on"


def test_a_segment_whose_turn_never_came_leaves_the_count_of_failures_alone(levelling, leveller):
    stream_id = _start(levelling, level=True)
    leveller.fails = True
    for number in range(2):
        _segment(levelling, stream_id, "alice", f"0000{number}.ts")
    leveller.fails, leveller.waits_out = False, True
    _segment(levelling, stream_id, "alice", "00002.ts")
    assert levelling.get(stream_id, "alice").loud == "on"

    leveller.fails, leveller.waits_out = True, False
    _segment(levelling, stream_id, "alice", "00003.ts")

    assert levelling.get(stream_id, "alice").loud == "failed"


def test_two_levellings_failing_at_once_are_logged_once(levelling, leveller, caplog):
    stream_id = _start(levelling, level=True)
    leveller.fails = True

    def another_fails_meanwhile(segment, hold):
        if segment == b"segment 00000.ts":
            _segment(levelling, stream_id, "alice", "00005.ts")

    leveller.on_level = another_fails_meanwhile
    with caplog.at_level(logging.WARNING):
        _segment(levelling, stream_id, "alice", "00000.ts")

    assert len(leveller.calls) == 2
    assert sum("levelling" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.parametrize(
    "playlist",
    [
        CHILD_PLAYLIST.replace("#EXT-X-VERSION:3\n", '#EXT-X-VERSION:7\n#EXT-X-MAP:URI="0.mp4"\n'),
        CHILD_PLAYLIST.replace(".ts", ".m4s"),
    ],
    ids=["init section", "fmp4 segments"],
)
def test_a_stream_whose_segments_are_not_ts_cannot_be_levelled(levelling, plex, leveller, playlist):
    plex.child_playlist = playlist
    stream_id = _start(levelling, level=True)

    assert levelling.get(stream_id, "alice").loud == "unavailable"
    _segment(levelling, stream_id, "alice", "00000.ts")
    assert leveller.calls == []


def test_without_a_leveller_a_levelled_start_is_unavailable(manager, plex):
    stream_id = _start(manager, level=True)

    assert manager.peek(stream_id, "alice").loud == "unavailable"
    # nothing would level it, so Plex keeps its own audio (5.1 stays 5.1)
    params = plex.calls_to("decision")[-1]["params"]
    assert not any(name in params for name in _AUDIO_PARAMS)
    assert _segment(manager, stream_id, "alice", "00000.ts")[0] == b"segment 00000.ts"


def _stop(manager, stream_id, clock):
    manager.stop(stream_id, "alice")


def _reap(manager, stream_id, clock):
    _reap_one_idle(manager, clock)


def _replace(manager, stream_id, clock):
    _start(manager, level=True)


def _replace_on_tv(manager, stream_id, clock):
    _start(manager, tv=plex_stream.TvTracks())


def _stop_all(manager, stream_id, clock):
    manager.stop_all()


@pytest.mark.parametrize("drop", [_stop, _reap, _replace, _stop_all])
def test_a_stream_that_ends_keeps_nothing_of_its_levelling(levelling, clock, drop):
    stream_id = _start(levelling, level=True)
    _segment(levelling, stream_id, "alice", "00000.ts")
    stream = levelling._streams[stream_id]
    stream.levelling[7] = 1
    assert stream.tails

    drop(levelling, stream_id, clock)

    assert stream.tails == {} and stream.levelling == {}


def test_a_segment_levelled_as_its_stream_ends_leaves_no_warm_up_behind(levelling, leveller):
    stream_id = _start(levelling, level=True)
    stream = levelling._streams[stream_id]
    leveller.on_level = lambda segment, hold: levelling.stop(stream_id, "alice")

    _segment(levelling, stream_id, "alice", "00000.ts")

    assert stream.tails == {} and stream.levelling == {}


class FakeProcess:
    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True


@pytest.mark.parametrize(
    ("drop", "told"),
    [
        (_stop, StreamStopped),
        (_reap, StreamGone),
        (_replace, StreamReplaced),
        (_stop_all, StreamGone),
    ],
)
def test_a_stream_that_ends_cancels_its_own_reads_and_no_other(
    levelling, leveller, clock, drop, told
):
    stream_id = _start(levelling, level=True)
    others = _start(levelling, "bob", level=True)
    read, bystander = SegmentRead(stream_id, "alice"), SegmentRead(others, "bob")
    levelling.claim_read(bystander)
    levelling.claim_read(read)
    process = FakeProcess()

    def ended_while_levelling(segment, hold):
        hold(process)
        # Only the first viewer's stream is to be idle when the reaper comes.
        levelling._streams[others].last_access += plex_stream.IDLE_TIMEOUT_SECONDS + 1
        drop(levelling, stream_id, clock)
        assert process.killed
        raise LevelError("exit", -9)

    leveller.on_level = ended_while_levelling
    with pytest.raises(told):
        _whole(levelling, read, "00000.ts")

    assert bystander.unwanted is (drop is _stop_all)


@pytest.mark.parametrize("cancel_first", [False, True])
def test_cancelling_a_read_kills_its_ffmpeg_and_does_not_count_as_a_failure(
    levelling, leveller, cancel_first
):
    stream_id = _start(levelling, level=True)
    read = SegmentRead(stream_id, "alice")
    process = FakeProcess()

    def cancelled_while_levelling(segment, hold):
        if cancel_first:
            read.cancel()
        hold(process)
        if not cancel_first:
            read.cancel()
        assert process.killed
        raise LevelError("exit", -9)

    leveller.on_level = cancelled_while_levelling
    with pytest.raises(StreamGone):
        _whole(levelling, read, "00000.ts")

    assert process.killed
    assert levelling.get(stream_id, "alice").loud == "on"


def _level_in_turn(levelling, leveller, stream_id):
    """Start levelling segment 0 in a thread and hold it there; return its release."""
    release, holding = threading.Event(), threading.Event()

    def hold_the_first(segment, hold):
        if segment == b"segment 00000.ts":
            holding.set()
            assert release.wait(5)

    leveller.on_level = hold_the_first
    first = threading.Thread(
        target=_segment, args=(levelling, stream_id, "alice", "00000.ts"), daemon=True
    )
    first.start()
    assert holding.wait(5)
    return release, first


def test_a_segment_waits_for_the_one_before_it_to_be_levelled_and_warms_up_from_it(
    levelling, leveller
):
    stream_id = _start(levelling, level=True)
    release, first = _level_in_turn(levelling, leveller, stream_id)
    second = threading.Thread(
        target=_segment, args=(levelling, stream_id, "alice", "00001.ts"), daemon=True
    )
    second.start()
    time.sleep(0.05)
    release.set()
    first.join(5)
    second.join(5)

    assert leveller.calls[1] == (b"segment 00001.ts", (b"tail of segment 00000.ts",))


def test_a_segment_done_waiting_for_the_one_before_it_still_warms_up_from_it(
    levelling, leveller, monkeypatch
):
    monkeypatch.setattr(plex_stream, "WARM_UP_WAIT_SECONDS", 0.05)
    stream_id = _start(levelling, level=True)
    release, first = _level_in_turn(levelling, leveller, stream_id)

    body, _ = _segment(levelling, stream_id, "alice", "00001.ts")
    release.set()
    first.join(5)

    assert body == b"levelled segment 00001.ts"
    assert leveller.calls[1] == (b"segment 00001.ts", (b"tail of segment 00000.ts",))


def test_two_reads_levelling_one_segment_keep_the_next_segment_waiting_until_both_finish(
    plex, clock
):
    release = [threading.Event() for _ in range(3)]
    entered = [threading.Event() for _ in range(3)]
    counter, counter_lock = [0], threading.Lock()

    class GatedLeveller(FakeLeveller):
        def level(self, segment, warm_up=(), hold=None, heard=None):
            with counter_lock:
                at = counter[0]
                counter[0] += 1
            entered[at].set()
            assert release[at].wait(5)
            return super().level(segment, warm_up, hold, heard)

    leveller = GatedLeveller()
    manager = StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock, leveller=leveller)
    stream_id = _start(manager, level=True)
    first = threading.Thread(
        target=_segment, args=(manager, stream_id, "alice", "00000.ts"), daemon=True
    )
    second = threading.Thread(
        target=_segment, args=(manager, stream_id, "alice", "00000.ts"), daemon=True
    )
    third = threading.Thread(
        target=_segment, args=(manager, stream_id, "alice", "00001.ts"), daemon=True
    )
    try:
        first.start()
        assert entered[0].wait(5)
        second.start()
        assert entered[1].wait(5)
        release[0].set()
        first.join(5)
        third.start()
        assert not entered[2].wait(0.3), "the next segment did not wait for the second read"
        release[1].set()
        second.join(5)
        assert entered[2].wait(5)
        release[2].set()
        third.join(5)
    finally:
        for gate in release:
            gate.set()
    assert [segment for segment, _warm in leveller.calls] == [
        b"segment 00000.ts",
        b"segment 00000.ts",
        b"segment 00001.ts",
    ]


@pytest.mark.parametrize("container", ["mpegts", "mp4"])
def test_a_tvs_original_has_plex_copy_its_video_in_the_container_the_tv_plays(
    manager, plex, container
):
    plex.decision = _decision()

    stream_id = _start(
        manager, quality="original", fallback="best", tv=plex_stream.TvTracks(container=container)
    )

    assert manager.get(stream_id, "alice").quality == "original"
    params = plex.calls_to("decision")[-1]["params"]
    assert params["directStream"] == "1"
    assert not {"videoResolution", "maxVideoBitrate"} & params.keys()
    profile = params["X-Plex-Client-Profile-Extra"]
    assert f"container={container}&videoCodec=h264,hevc&audioCodec=aac" in profile
    # The sound is a TV's, which also lets it be levelled.
    assert (params["directStreamAudio"], params["audioChannelCount"]) == ("0", "2")


def test_an_original_copied_as_the_device_decodes_it_lets_plex_copy_10_bit_hevc(manager, plex):
    plex.decision = _decision()

    _start(manager, quality="original", fallback="best", tracks=plex_stream.Tracks(container="mp4"))

    profile = plex.calls_to("decision")[-1]["params"]["X-Plex-Client-Profile-Extra"]
    assert (
        "add-limitation(scope=videoCodec&scopeName=hevc&type=upperBound"
        "&name=video.bitDepth&value=10&replace=true)" in profile.split("+")
    )


def test_a_tvs_original_plex_would_not_copy_plays_as_every_tv_does(manager, plex):
    plex.decision = _decision("transcode")

    stream_id = _start(manager, quality="original", fallback="best", tv=plex_stream.TvTracks())

    assert manager.get(stream_id, "alice").quality == "best"
    last = plex.calls_to("start.m3u8")[-1]["params"]
    assert (last["directStream"], last["X-Plex-Client-Profile-Extra"]) == (
        "0",
        plex_stream._TV_PROFILE,
    )


def test_a_tv_container_mediaman_does_not_know_is_refused(manager, plex):
    with pytest.raises(ValueError):
        _start(manager, quality="original", tv=plex_stream.TvTracks(container="mkv"))
    assert plex.calls == []


class _Chunked(FakeResponse):
    """A segment Plex sends in *chunks*, saying it is *length* bytes long."""

    def __init__(self, chunks: list[bytes], length: int) -> None:
        super().__init__(200)
        self.headers["Content-Length"] = str(length)
        self.chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        yield from self.chunks

    def close(self) -> None:
        self.closed = True


def _segments_are(plex, monkeypatch, answer: _Chunked) -> None:
    real = plex.request

    def request(method, url, **kwargs):
        return answer if "/base/0000" in url else real(method, url, **kwargs)

    monkeypatch.setattr(plex, "request", request)


def test_a_segment_not_levelled_is_passed_on_as_plex_sends_it_whatever_its_size(
    manager, plex, monkeypatch
):
    plex.decision = _decision()
    stream_id = _start(manager, quality="original")
    manager.playlist(stream_id, "alice")
    answer = _Chunked([b"one", b"two", b"three"], length=500 * 1024 * 1024)
    _segments_are(plex, monkeypatch, answer)

    segment = manager.segment(SegmentRead(stream_id, "alice"), "00000.ts")

    assert (next(segment.chunks), answer.closed) == (b"one", False)
    assert list(segment.chunks) == [b"two", b"three"]
    assert (answer.closed, segment.content_type) == (True, "video/mp2t")
    assert segment.length == 500 * 1024 * 1024


def test_a_levelled_originals_segment_may_be_bigger_than_a_conversions(
    levelling, plex, monkeypatch
):
    plex.decision = _decision()
    big = plex_stream._SEGMENT_MAX_BYTES + 1
    original = _start(levelling, quality="original", level=True)
    converted = _start(levelling, "bob", level=True)
    for stream_id, user in ((original, "alice"), (converted, "bob")):
        levelling.playlist(stream_id, user)
    _segments_are(plex, monkeypatch, _Chunked([b"segment"], length=big))

    assert _segment(levelling, original, "alice", "00000.ts")[0] == b"levelled segment"
    # Too big to hold, it plays as it is rather than not at all.
    assert _segment(levelling, converted, "bob", "00000.ts")[0] == b"segment"


def test_a_segment_too_big_to_level_that_did_not_say_so_plays_unlevelled_whole(
    levelling, plex, monkeypatch, caplog
):
    monkeypatch.setattr(plex_stream, "_SEGMENT_MAX_BYTES", 8)
    stream_id = _start(levelling, level=True)
    levelling.playlist(stream_id, "alice")
    answer = _Chunked([b"12345", b"67890", b"ab"], length=0)
    answer.headers.clear()
    _segments_are(plex, monkeypatch, answer)

    assert _segment(levelling, stream_id, "alice", "00000.ts")[0] == b"1234567890ab"
    assert _segment(levelling, stream_id, "alice", "00001.ts")[0] == b"1234567890ab"
    said = [r for r in caplog.records if "could not be levelled (too_big)" in r.getMessage()]
    assert len(said) == 1


def test_a_segment_is_held_once_while_it_is_levelled_and_sent_whole(
    levelling, leveller, plex, monkeypatch
):
    piece, pieces = plex_stream._SEGMENT_CHUNK_BYTES, 32
    stream_id = _start(levelling, level=True)
    levelling.playlist(stream_id, "alice")
    answer = _Chunked([], length=piece * pieces)
    answer.chunks = (bytes([i]) * piece for i in range(pieces))
    _segments_are(plex, monkeypatch, answer)
    held: list[int] = []
    leveller.on_level = lambda *_: held.append(tracemalloc.get_traced_memory()[0])

    tracemalloc.start()
    try:
        segment = levelling.segment(SegmentRead(stream_id, "alice"), "00000.ts")
    finally:
        tracemalloc.stop()
    sent = list(segment.chunks)

    assert held[0] < piece * pieces * 1.5
    assert len(sent) == 1
    # Compared outside the assertion: pytest would spell out how megabytes differ.
    same = sent[0] == b"levelled " + b"".join(bytes([i]) * piece for i in range(pieces))
    assert same


def _held_after(leave) -> int:
    """The memory still taken once *leave* is over, while what it gives back is kept."""
    tracemalloc.start()
    try:
        kept = leave()
        held = tracemalloc.get_traced_memory()[0]
        del kept
        return held
    finally:
        tracemalloc.stop()


def test_a_whole_segment_is_let_go_of_though_what_was_sent_is_still_referred_to(
    levelling, leveller, plex, monkeypatch
):
    stream_id = _start(levelling, level=True)
    levelling.playlist(stream_id, "alice")
    answer = _Chunked([], length=8 << 20)
    answer.chunks = (bytes(1 << 18) for _ in range(32))
    _segments_are(plex, monkeypatch, answer)

    def leave_half_way():
        segment = levelling.segment(SegmentRead(stream_id, "alice"), "00000.ts")
        sent = next(segment.chunks)
        assert len(sent) > 8 << 20
        segment.close()
        segment.drop()
        leveller.calls.clear()
        # Kept, as the frames of a cancelled send keep it until the cycle collector runs.
        return sent

    assert _held_after(leave_half_way) < 1 << 20


def test_a_segment_can_be_dropped_while_the_server_still_sends_its_end(levelling):
    stream_id = _start(levelling, level=True)
    levelling.playlist(stream_id, "alice")
    segment = levelling.segment(SegmentRead(stream_id, "alice"), "00000.ts")

    with memoryview(next(segment.chunks)) as sending:
        segment.drop()

        assert sending == b"levelled segment 00000.ts"


@pytest.mark.parametrize("levelled", [True, False], ids=["while levelled", "while Plex sends"])
def test_a_client_that_leaves_before_the_first_byte_leaves_nothing_of_the_segment_in_memory(
    levelling, leveller, plex, monkeypatch, levelled
):
    stream_id = _start(levelling, level=True)
    levelling.playlist(stream_id, "alice")
    read = SegmentRead(stream_id, "alice")
    answer = _Chunked([], length=8 << 20)

    def chunks():
        for _ in range(32):
            yield bytes(1 << 18)
        if not levelled:
            read.cancel()
            yield b"more"

    answer.chunks = chunks()
    _segments_are(plex, monkeypatch, answer)
    leveller.on_level = lambda *_: read.cancel()
    leveller.fails = True

    def leave():
        with pytest.raises(StreamGone) as gone:
            levelling.segment(read, "00000.ts")
        leveller.calls.clear()
        # Kept, as a cycle keeps it until the cycle collector runs.
        return gone

    assert _held_after(leave) < 1 << 20


def test_a_levelled_originals_room_is_held_until_its_segment_is_sent(levelling, plex, monkeypatch):
    plex.decision = _decision()
    monkeypatch.setattr(plex_stream, "WARM_UP_WAIT_SECONDS", 0.01)
    stream_id = _start(levelling, quality="original", level=True)
    levelling.playlist(stream_id, "alice")
    held = [
        levelling.segment(SegmentRead(stream_id, "alice"), "00000.ts")
        for _ in range(plex_stream.MAX_LEVELLED_ORIGINAL_READS)
    ]
    assert all(b"".join(h.chunks).startswith(b"levelled") for h in held)

    # Read but not yet sent, they still hold their room: the next plays as Plex sent it.
    assert _segment(levelling, stream_id, "alice", "00000.ts")[0] == b"segment 00000.ts"
    held[0].close()
    held[0].close()
    assert _segment(levelling, stream_id, "alice", "00000.ts")[0].startswith(b"levelled")
    held[1].close()


@pytest.fixture
def estimates(manager, monkeypatch) -> list[tuple[str, str, float, float, bool]]:
    """The places the manager saves by itself, as (user, item, place, played, whether the TV
    read the last segment)."""
    saved: list[tuple[str, str, float, float, bool]] = []

    def save(user, stream, position_s, played_s, finished):
        saved.append((user, stream.rating_key, position_s, played_s, finished))

    monkeypatch.setattr(manager, "_place_saver", save)
    return saved


def _tv_reads(manager: StreamManager, stream_id: str, *names: str) -> None:
    for name in names:
        read = SegmentRead(stream_id, "alice", by_tv=True)
        manager.claim_read(read)
        try:
            _whole(manager, read, name)
        finally:
            manager.release_read(read)


def _ten_second_segments(count: int) -> str:
    return (
        "#EXTM3U\n#EXT-X-TARGETDURATION:10\n"
        + "".join(f"#EXTINF:10.0,\n{n:05d}.ts\n" for n in range(count))
        + "#EXT-X-ENDLIST\n"
    )


def _tv_read_after_a_save(
    manager: StreamManager, plex, clock, saved_s: float, wall_s: float, *names: str
) -> None:
    """A TV's stream whose page saved at *saved_s*, then *wall_s* later the TV read *names*,
    and was reaped."""
    plex.child_playlist = _ten_second_segments(100)
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    manager.note_saved("alice", manager.get(stream_id, "alice"), saved_s, saved_s)
    clock.now += wall_s
    _tv_reads(manager, stream_id, *names)
    clock.now += plex_stream.TV_IDLE_TIMEOUT_SECONDS + 1
    assert manager.reap() == 1


def test_a_tv_s_place_is_a_buffer_short_of_its_last_read_and_a_seek_back_lowers_it(
    manager, plex, clock, estimates
):
    _tv_read_after_a_save(manager, plex, clock, 0.0, 1000, "00050.ts", "00010.ts")

    # The last read starts 100 seconds in, and the TV may hold 30 of them ahead.
    assert estimates == [("alice", "123", 70.0, 70.0, False)]


def test_a_tv_s_place_goes_no_further_than_the_time_since_the_last_save(
    manager, plex, clock, estimates
):
    _tv_read_after_a_save(manager, plex, clock, 10.0, 100, "00050.ts")

    assert estimates == [("alice", "123", 110.0, 110.0, False)]


def test_a_tv_s_place_is_never_behind_the_last_save(manager, plex, clock, estimates):
    _tv_read_after_a_save(manager, plex, clock, 400.0, 1000, "00010.ts")

    assert estimates == [("alice", "123", 400.0, 400.0, False)]


def test_a_tv_that_read_the_title_s_last_segment_is_said_to_have(manager, plex, clock, estimates):
    _tv_read_after_a_save(manager, plex, clock, 0.0, 2000, "00099.ts")

    assert estimates == [("alice", "123", 960.0, 960.0, True)]


def test_a_tv_s_stream_gone_quiet_has_its_place_saved_once_and_plays_on(
    manager, plex, clock, estimates
):
    plex.child_playlist = _ten_second_segments(100)
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    manager.note_saved("alice", manager.get(stream_id, "alice"), 0.0, 0.0)
    clock.now += 1000
    _tv_reads(manager, stream_id, "00050.ts")
    clock.now += 5 * 60

    assert manager.reap() == 0
    clock.now += 60
    manager.reap()

    assert estimates == [("alice", "123", 470.0, 470.0, False)]
    assert manager.get(stream_id, "alice").rating_key == "123"


def test_saving_the_places_keeps_where_a_live_tv_s_stream_read_to(manager, plex, clock, estimates):
    plex.child_playlist = _ten_second_segments(100)
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    manager.note_saved("alice", manager.get(stream_id, "alice"), 0.0, 0.0)
    clock.now += 1000
    _tv_reads(manager, stream_id, "00050.ts")

    manager.save_places()

    assert estimates == [("alice", "123", 470.0, 470.0, False)]
    assert manager.get(stream_id, "alice").rating_key == "123"


def test_an_ended_stream_a_tv_read_is_saved_as_a_reaped_one(manager, clock, estimates):
    stream_id = _start(manager)
    manager.playlist(stream_id, "alice", by_tv=True)
    _tv_reads(manager, stream_id, "00001.ts")

    manager.end(stream_id, "alice")

    assert estimates == [("alice", "123", 0.0, 0.0, True)]


def test_a_stream_whose_page_saved_as_the_tv_read_keeps_the_page_s_place(manager, clock, estimates):
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    _tv_reads(manager, stream_id, "00001.ts")
    clock.now += 5
    manager.note_saved("alice", manager.get(stream_id, "alice"), 4.0, 4.0)
    clock.now += plex_stream.TV_IDLE_TIMEOUT_SECONDS + 1

    manager.reap()

    assert estimates == []


def test_a_stream_its_own_player_read_saves_no_place_by_itself(manager, clock, estimates):
    stream_id = _start(manager)
    _segment(manager, stream_id, "alice", "00001.ts")
    clock.now += plex_stream.IDLE_TIMEOUT_SECONDS + 1

    manager.reap()

    assert estimates == []


@pytest.mark.parametrize("container", ["mpegts", "mp4"])
def test_an_original_for_a_player_that_decodes_dolby_sound_keeps_its_channels(
    manager, plex, container
):
    plex.decision = _decision()

    _start(
        manager,
        quality="original",
        tv=plex_stream.TvTracks(container=container, surround=("eac3", "ac3")),
    )

    params = plex.calls_to("decision")[-1]["params"]
    profile = params["X-Plex-Client-Profile-Extra"]
    assert f"container={container}&videoCodec=h264,hevc&audioCodec=eac3,ac3,aac" in profile
    assert "audio.channels" not in profile and "audioChannelCount" not in params
    assert params["directStreamAudio"] == "1"
    assert (
        "add-limitation(scope=videoCodec&scopeName=hevc&type=upperBound"
        "&name=video.bitDepth&value=10&replace=true)" in profile.split("+")
    )


def test_an_original_whose_sound_is_levelled_stays_stereo_where_dolby_sound_plays(levelling, plex):
    plex.decision = _decision()

    _start(
        levelling,
        quality="original",
        tv=plex_stream.TvTracks(surround=("eac3",)),
        level=True,
    )

    params = plex.calls_to("decision")[-1]["params"]
    assert (params["directStreamAudio"], params["audioChannelCount"]) == ("0", "2")
    assert "audioCodec=aac&" in params["X-Plex-Client-Profile-Extra"]


def test_the_keys_of_every_users_streams_are_playing_keys(manager, plex):
    _start(manager, "alice", rating_key="123")
    _start(manager, "bob", rating_key="456")

    assert manager.playing_keys() == {"123", "456"}


def test_each_users_streams_are_told_with_whose_they_are(manager, plex):
    _start(manager, "alice", rating_key="123")
    _start(manager, "bob", rating_key="456")

    assert manager.playing_items() == {("alice", "123"), ("bob", "456")}


FMP4_PLAYLIST = CHILD_PLAYLIST.replace(
    "#EXT-X-VERSION:3\n", '#EXT-X-VERSION:7\n#EXT-X-MAP:URI="header"\n'
)


def _profile(plex: FakePlex) -> str:
    return plex.calls_to("start.m3u8")[-1]["params"]["X-Plex-Client-Profile-Extra"]


def test_a_converted_tv_play_asks_for_h264_in_ts_unless_hevc_is_asked(manager, plex):
    _start(manager, tv=plex_stream.TvTracks())

    profile = _profile(plex)
    assert "container=mpegts&videoCodec=h264" in profile
    assert "hevc" not in profile


def test_an_hevc_tv_play_asks_for_fmp4_hevc_with_the_same_step_limits(manager, plex):
    plex.decision = _decision("transcode")
    plex.child_playlist = FMP4_PLAYLIST

    _start(manager, quality="720p-4000", tv=plex_stream.TvTracks(), hevc=True)

    params = plex.calls_to("start.m3u8")[-1]["params"]
    assert "container=mp4&videoCodec=hevc" in params["X-Plex-Client-Profile-Extra"]
    assert (params["videoResolution"], params["maxVideoBitrate"]) == ("1280x720", "4000")
    assert params["directStream"] == "0"


@pytest.mark.parametrize("video", ["ignore", "copy", ""])
def test_hevc_that_plex_does_not_transcode_is_signalled_and_leaves_no_session(manager, plex, video):
    plex.decision = _decision(video) if video else b"<MediaContainer/>"
    plex.child_playlist = FMP4_PLAYLIST

    with pytest.raises(plex_stream.HevcNotTranscoded):
        _start(manager, tv=plex_stream.TvTracks(), hevc=True)

    assert len(plex.calls_to("stop")) == 1
    assert not plex.calls_to("start.m3u8")


def test_hevc_is_refused_when_the_decision_says_the_video_goes_out_as_h264(manager, plex):
    plex.decision = _decision("transcode", '<TranscodeSession videoCodec="h264" container="mp4"/>')
    plex.child_playlist = FMP4_PLAYLIST

    with pytest.raises(plex_stream.HevcNotTranscoded):
        _start(manager, tv=plex_stream.TvTracks(), hevc=True)

    assert len(plex.calls_to("stop")) == 1


def test_hevc_is_refused_when_the_master_playlist_names_an_h264_codec(manager, plex):
    plex.decision = _decision("transcode")
    plex.child_playlist = FMP4_PLAYLIST
    plex.master_codecs = ',CODECS="avc1.640028,mp4a.40.2"'

    with pytest.raises(plex_stream.HevcNotTranscoded):
        _start(manager, tv=plex_stream.TvTracks(), hevc=True)


@pytest.mark.parametrize(
    ("decided", "codecs"),
    [
        ('<TranscodeSession videoCodec="hevc"/>', ""),
        ("", ',CODECS="hvc1.1.6.L120.90,mp4a.40.2"'),
        ("", ',CODECS="hev1.1.6.L120.90,mp4a.40.2"'),
    ],
)
def test_hevc_that_the_playlists_name_as_hevc_starts(manager, plex, decided, codecs):
    plex.decision = _decision("transcode", decided)
    plex.child_playlist = FMP4_PLAYLIST
    plex.master_codecs = codecs

    _start(manager, tv=plex_stream.TvTracks(), hevc=True)


def test_an_hevc_start_whose_output_cannot_be_served_is_signalled_without_a_retry(manager, plex):
    plex.decision = _decision("transcode")
    plex.child_playlist = FMP4_PLAYLIST.replace('URI="header"', 'URI="/etc/header"')

    with pytest.raises(plex_stream.HevcNotTranscoded):
        _start(manager, tv=plex_stream.TvTracks(), hevc=True)

    assert len(plex.calls_to("start.m3u8")) == 1
    assert len(plex.calls_to("stop")) == 1


def test_hevc_with_a_playlist_that_is_not_fmp4_is_signalled(manager, plex):
    plex.decision = _decision("transcode")

    with pytest.raises(plex_stream.HevcNotTranscoded):
        _start(manager, tv=plex_stream.TvTracks(), hevc=True)

    assert len(plex.calls_to("stop")) == 1


@pytest.mark.parametrize(
    "kwargs", [{}, {"tv": plex_stream.TvTracks(), "quality": "original"}], ids=["no tv", "original"]
)
def test_hevc_is_refused_where_nothing_is_converted(manager, kwargs):
    with pytest.raises(ValueError):
        _start(manager, hevc=True, **kwargs)


def test_an_hevc_play_serves_its_init_section_and_fragments_as_mp4(manager, plex):
    plex.decision = _decision("transcode")
    plex.child_playlist = FMP4_PLAYLIST
    stream_id = _start(manager, tv=plex_stream.TvTracks(), hevc=True)

    text = manager.playlist(stream_id, "alice")
    header = _segment(manager, stream_id, "alice", "header")
    fragment = _segment(manager, stream_id, "alice", "00001.ts")

    assert '#EXT-X-MAP:URI="seg/header"' in text
    assert header[1] == fragment[1] == "video/mp4"


def test_an_h264_play_keeps_serving_ts_as_mpeg_ts(manager):
    stream_id = _start(manager, tv=plex_stream.TvTracks())

    assert _segment(manager, stream_id, "alice", "00000.ts")[1] == "video/mp2t"


def test_an_init_section_is_refused_in_a_playlist_that_is_not_hevc(manager, plex):
    stream_id = _start(manager)
    plex.child_playlist = FMP4_PLAYLIST

    with pytest.raises(PlexUnavailable):
        manager.playlist(stream_id, "alice")


def _reports(plex: FakePlex) -> list[tuple[str, str]]:
    """The session and state of each report sent to Plex, in order."""
    return [
        (c["headers"]["X-Plex-Session-Identifier"], c["params"]["state"])
        for c in plex.calls
        if urlsplit(c["url"]).path == TIMELINE
    ]


def _told_stream(manager: StreamManager, plex: FakePlex, clock: Clock, **kwargs) -> tuple[str, str]:
    """A stream the reaper told Plex of once, and its Plex session."""
    stream_id = _start(manager, **kwargs)
    session = plex.calls_to("decision")[-1]["params"]["session"]
    manager.reap(clock.now)
    assert _reports(plex)[-1] == (session, "playing")
    return stream_id, session


def test_a_report_names_the_session_the_item_and_the_player_and_never_a_place(
    manager, plex, clock, estimates
):
    plex.child_playlist = _ten_second_segments(100)
    stream_id = _start(manager, tv=plex_stream.TvTracks())
    manager.note_saved("alice", manager.get(stream_id, "alice"), 600.0, 600.0)
    clock.now += 120
    _tv_reads(manager, stream_id, "00070.ts")

    manager.reap()
    manager.stop(stream_id, "alice")

    session = _session_of(plex, 0)
    reports = [c for c in plex.calls if urlsplit(c["url"]).path == TIMELINE]
    assert [c["params"] for c in reports] == [
        {"ratingKey": "123", "key": "/library/metadata/123", "state": state, "time": "0"}
        for state in ("playing", "stopped")
    ]
    started = plex.calls_to("start.m3u8")[0]["headers"]
    for report in reports:
        headers = report["headers"]
        assert report["method"] == "GET"
        assert headers["X-Plex-Session-Identifier"] == session
        assert headers["X-Plex-Client-Identifier"] == started["X-Plex-Client-Identifier"]
        assert headers["X-Plex-Device-Name"] == "mediaman"
        assert report["timeout"][1] <= 5


@pytest.mark.parametrize("by_tv", [False, True])
def test_a_stream_plays_until_five_minutes_after_its_last_segment_and_is_then_paused(
    manager, plex, clock, by_tv
):
    stream_id = _start(manager, tv=plex_stream.TvTracks() if by_tv else None)

    def state_after(seconds: float) -> str:
        clock.now += seconds
        # Its page saves on while paused, which is no sign of playing.
        manager.get(stream_id, "alice")
        manager.reap()
        return _reports(plex)[-1][1]

    assert state_after(300) == "playing"
    assert state_after(1) == "paused"
    read = SegmentRead(stream_id, "alice", by_tv=by_tv)
    _whole(manager, read, "00001.ts")
    assert state_after(300) == "playing"
    assert state_after(1) == "paused"


def test_a_session_plex_no_longer_has_is_told_stopped_once_and_nothing_else(manager, plex, clock):
    _, session = _told_stream(manager, plex, clock)
    plex.ping_status = 404

    manager.reap(clock.now)
    manager.reap(clock.now)

    assert _reports(plex) == [(session, "playing"), (session, "stopped")]


def _end(manager, stream_id, clock):
    manager.end(stream_id, "alice")


def _refuse(manager, stream_id, clock):
    manager.allow(stream_id, "alice", lambda: False)
    assert manager.reap() == 1


def _crowd_out(manager, stream_id, clock):
    others = [_start(manager, rating_key=str(k + 1)) for k in range(MAX_STREAMS_PER_USER - 1)]
    clock.now += plex_stream.REPLACEABLE_AFTER_SECONDS + 1
    for kept in others:
        manager.get(kept, "alice")
    _start(manager, rating_key="99")


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize(
    "way_out", [_stop, _end, _reap, _refuse, _replace, _replace_on_tv, _crowd_out, _stop_all]
)
def test_a_session_plex_was_told_of_is_told_stopped_once_after_its_stop_and_no_other_is(
    manager, plex, clock, way_out, told
):
    if told:
        stream_id, session = _told_stream(manager, plex, clock)
    else:
        stream_id, session = _start(manager), _session_of(plex, 0)

    way_out(manager, stream_id, clock)

    ends = [
        urlsplit(c["url"]).path
        for c in plex.calls
        if (c["params"].get("session") == session and c["url"].endswith("/stop"))
        or c["params"].get("state") == "stopped"
    ]
    assert ends == [f"{TRANSCODE}/stop", *([TIMELINE] if told else [])]
    assert _reports(plex) == ([(session, "playing"), (session, "stopped")] if told else [])
    # Nothing of an ended session is kept.
    assert manager._told == {}


def test_failed_starts_and_copy_questions_are_never_reported(manager, plex, clock):
    manager.copies_video("123", "/films/a.mkv")
    plex.fail_decisions = 2
    with pytest.raises(PlexUnavailable):
        _start(manager)

    manager.reap(clock.now)

    assert len(plex.calls_to("stop")) == 3
    assert _reports(plex) == []


def test_a_stop_that_cannot_reach_plex_is_not_followed_by_a_report(manager, plex, clock):
    stream_id, session = _told_stream(manager, plex, clock)
    plex.unreachable = True

    manager.stop(stream_id, "alice")

    assert _reports(plex) == [(session, "playing")]
    assert manager._told == {}


def test_a_stop_plex_answers_with_an_error_is_still_followed_by_a_report(manager, plex, clock):
    stream_id, session = _told_stream(manager, plex, clock)
    plex.stop_status = 404

    manager.stop(stream_id, "alice")

    assert _reports(plex) == [(session, "playing"), (session, "stopped")]


@pytest.mark.parametrize("failure", ["timeout", 400, 404, 500])
def test_a_report_that_fails_keeps_the_stream_and_the_round_going_and_names_nothing(
    manager, plex, clock, caplog, failure
):
    streams = [_start(manager, rating_key=key) for key in ("1", "2")]

    def hang(path):
        if path == TIMELINE:
            raise requests.ReadTimeout(f"{PLEX_URL}{path}?X-Plex-Token={TOKEN}")

    if failure == "timeout":
        plex.on_call = hang
    else:
        plex.report_status = failure

    with caplog.at_level(logging.DEBUG):
        assert manager.reap(clock.now) == 0

    assert len(_reports(plex)) == 2
    for stream_id in streams:
        manager.get(stream_id, "alice")
    assert "timeline" in caplog.text
    for secret in ("plex.test", TOKEN, _session_of(plex, 0)):
        assert secret not in caplog.text


@pytest.mark.parametrize("slow", ["/ping", TIMELINE])
def test_a_slow_plex_is_sent_no_ping_or_report_once_the_round_is_over(manager, plex, clock, slow):
    for key in ("1", "2", "3"):
        _start(manager, rating_key=key)
    began = clock.now
    sent_at = []

    def answer_slowly(path):
        sent_at.append(clock.now)
        if path.endswith(slow):
            clock.now += 40

    plex.on_call = answer_slowly

    manager.reap(clock.now)

    assert max(sent_at) - began <= plex_stream.REAP_PING_BUDGET_SECONDS


def test_slow_reports_keep_no_stream_from_being_pinged(manager, plex, clock):
    for key in range(MAX_STREAMS_TOTAL):
        _start(manager, user=f"user{key}")

    def answer_slowly(path):
        if path == TIMELINE:
            clock.now += 5

    plex.on_call = answer_slowly

    manager.reap(clock.now)

    assert len(plex.calls_to("ping")) == MAX_STREAMS_TOTAL
    assert _reports(plex)


def test_a_stream_stopped_as_it_is_pinged_is_not_reported(manager, plex, clock):
    stream_id = _start(manager)
    plex.on_call = lambda path: manager.stop(stream_id, "alice") if path.endswith("/ping") else None

    manager.reap(clock.now)

    assert _reports(plex) == []


def test_a_stream_stopped_as_it_is_reported_is_told_stopped_last_and_once(manager, plex, clock):
    stream_id = _start(manager)
    session = _session_of(plex, 0)
    seen_while_reporting = []

    def stop_meanwhile(path):
        if path == TIMELINE and not seen_while_reporting:
            seen_while_reporting.append(True)
            manager.stop(stream_id, "alice")
            # The report still on its way must not be overtaken.
            seen_while_reporting.append(_reports(plex))

    plex.on_call = stop_meanwhile

    manager.reap(clock.now)

    assert seen_while_reporting[1] == [(session, "playing")]
    assert _reports(plex) == [(session, "playing"), (session, "stopped")]


def test_stop_all_gives_up_waiting_on_a_hung_report(manager, plex, clock):
    _told_stream(manager, plex, clock)
    release = threading.Event()
    finished = []

    def hang(path):
        if path == TIMELINE:
            release.wait(10)
            finished.append(True)

    plex.on_call = hang

    manager.stop_all(budget=0.2)
    still_held = not finished
    release.set()

    assert still_held


class TwoVersions(FakePlex):
    """A title with two files of which the first is gone, which Plex says only when asked."""

    def __init__(self) -> None:
        super().__init__()
        self.checked = False

    def metadata(self) -> bytes:
        one = super().metadata().decode()
        gone = ' exists="0" accessible="0"' if self.checked else ""
        first = f'<Media><Part id="54"{gone}><Stream id="3" streamType="2" selected="1"/></Part></Media>'
        return one.replace("<Media>", first + "<Media>", 1).encode()

    def request(self, method, url, **kwargs):
        self.checked = (kwargs.get("params") or {}).get("checkFiles") == "1"
        return super().request(method, url, **kwargs)


def test_the_version_whose_file_is_there_is_played_and_has_its_tracks_selected(monkeypatch, clock):
    monkeypatch.setattr(plex_stream, "_versions", {})
    plex = TwoVersions()
    plex.decides_by_selection = True
    manager = StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock)
    plex.checked = True
    plex_stream.note_version("123", ET.fromstring(plex.metadata())[0])

    _start(manager, tracks=plex_stream.Tracks(audio="7"))

    sent = {c["params"]["mediaIndex"] for c in plex.calls if "mediaIndex" in c["params"]}
    assert sent == {"1"}
    assert plex.selections == [("7", "0"), ("6", "0")]


def test_a_version_noted_is_forgotten_once_the_first_file_is_back(monkeypatch):
    monkeypatch.setattr(plex_stream, "_versions", {})
    away = '<Video><Media><Part exists="0"/></Media><Media><Part/></Media></Video>'

    plex_stream.note_version("123", ET.fromstring(away))
    plex_stream.note_version("123", ET.fromstring(away.replace('exists="0"', 'exists="1"')))

    assert plex_stream._session_params("s", "123", "best", False)["mediaIndex"] == "0"
