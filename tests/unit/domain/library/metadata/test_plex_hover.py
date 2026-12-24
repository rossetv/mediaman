"""Tests for the hover streams, apart from the player's, against a fake Plex."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from urllib.parse import urlsplit

import pytest
import requests

from mediaman.domain.library.metadata import plex_stream
from mediaman.domain.library.metadata.plex_hover import (
    IDLE_SECONDS,
    MAX_SECONDS,
    START_SECONDS,
    HoverGone,
    HoverStreams,
    HoverTaken,
    TooManyHovers,
)
from mediaman.domain.library.metadata.plex_stream import (
    MAX_STREAMS_PER_USER,
    StreamManager,
    TooManyReads,
    TooManyStreams,
)
from mediaman.domain.library.metadata.plex_watch import PlexError

PLEX_URL = "http://plex.test:32400"
TOKEN = "SECRET-TOKEN-123"
TRANSCODE = "/video/:/transcode/universal"
CHILD = "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n00000.ts\n#EXT-X-ENDLIST\n"
#: A decision that would copy the video, as an original needs.
COPIES = b'<MediaContainer><Media><Stream streamType="1" decision="copy"/></Media></MediaContainer>'


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._body = body

    def iter_content(self, chunk_size: int = 65536):
        yield self._body

    def close(self) -> None:
        pass


class Held:
    """One Plex call that waits until the test lets it go."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.go = threading.Event()

    def wait(self) -> None:
        self.reached.set()
        assert self.go.wait(5)


class HoverPlex:
    """Plex's transcoder, keeping which sessions are open."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        #: Sessions started and not stopped.
        self.open: set[str] = set()
        #: action -> the calls of it that wait, in turn.
        self.holds: dict[str, list[Held]] = {}
        self.fail = False
        #: How many of the decisions to come are answered 400.
        self.refusals = 0
        #: What a decision raises instead of answering.
        self.silent: type[requests.RequestException] | None = None
        #: Set, a stop is answered 404: Plex does not know the session.
        self.unknown = False
        #: Set, a start is not answered in time: it is run, then the call gives up.
        self.too_slow: Callable[[], None] | None = None
        #: Sessions Plex has yet to open.
        self.opening: list[str] = []
        self.master = "session/{}/base/index.m3u8"

    def open_late(self) -> None:
        """What Plex was still opening is open now."""
        self.open.update(self.opening)
        self.opening.clear()

    def stops(self) -> int:
        return sum(action == "stop" for action, _ in self.calls)

    def hold(self, action: str) -> Held:
        held = Held()
        self.holds.setdefault(action, []).append(held)
        return held

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        path = urlsplit(url).path
        params = dict(params or {})
        action = path.rsplit("/", 1)[-1]
        self.calls.append((action, params))
        if self.holds.get(action):
            self.holds[action].pop(0).wait()
        if self.fail:
            return FakeResponse(500)
        if action == "decision" and self.silent:
            raise self.silent
        if action == "decision" and self.refusals:
            self.refusals -= 1
            return FakeResponse(400)
        session = params.get("session", "")
        if path == f"{TRANSCODE}/start.m3u8":
            if self.too_slow:
                self.opening.append(session)
                self.too_slow()
                raise requests.ReadTimeout
            self.open.add(session)
            return FakeResponse(200, f"#EXTM3U\n{self.master.format(session)}\n".encode())
        if path == f"{TRANSCODE}/stop":
            self.open.discard(session)
            if self.unknown:
                return FakeResponse(404)
        if action == "index.m3u8":
            return FakeResponse(200, CHILD.encode())
        if action.endswith(".ts"):
            return FakeResponse(200, b"video bytes")
        return FakeResponse(200, COPIES)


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
def plex() -> HoverPlex:
    return HoverPlex()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def manager(plex, clock) -> StreamManager:
    return StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=clock)


@pytest.fixture
def hovers(manager) -> HoverStreams:
    return HoverStreams(manager)


def _id(n: int) -> str:
    return f"hover-{n:0>20}"


def _hover(hovers, user: str = "alice", n: int = 1, rating_key: str = "123") -> str:
    with hovers.starting(user, _id(n)) as hover:
        hovers.open(hover, rating_key, 40, hovers.now() + 8)
    return _id(n)


def _play(manager, user: str = "alice") -> str:
    return manager.start(user, "123", "best", False)


class Background:
    """A call on a thread of its own, its outcome kept."""

    def __init__(self, call) -> None:
        self.error: BaseException | None = None
        self.result = None

        def run() -> None:
            try:
                self.result = call()
            except BaseException as exc:
                self.error = exc

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def join(self) -> None:
        self.thread.join(5)
        assert not self.thread.is_alive()


def test_a_hover_is_one_light_session_from_the_place_with_no_tracks_touched(hovers, plex):
    _hover(hovers)
    hovers.wait(5)

    assert [action for action, _ in plex.calls] == ["decision", "start.m3u8", "index.m3u8"]
    params = plex.calls[1][1]
    assert params["offset"] == "40"
    assert params["secondsPerSegment"] == "2"
    assert params["videoResolution"] == "854x480"
    assert params["subtitles"] == "none"
    assert "audioStreamID" not in params
    assert params["session"].startswith("mediaman-")
    assert hovers.playlist("alice", _id(1)).count("seg/00000.ts") == 1
    assert hovers.segment("alice", _id(1), "00000.ts") == (b"video bytes", "video/mp2t")


def test_a_hover_stuck_in_plex_neither_delays_nor_refuses_a_play_of_the_same_title(
    manager, hovers, plex
):
    held = plex.hold("decision")
    hover = Background(lambda: _hover(hovers))
    assert held.reached.wait(5)

    stream_id = _play(manager)

    assert manager.get(stream_id, "alice")
    assert hover.thread.is_alive()
    held.go.set()
    hover.join()
    hovers.wait(5)
    assert isinstance(hover.error, HoverGone)
    assert len(plex.open) == 1
    manager.get(stream_id, "alice")


def test_a_real_start_ends_every_hover_and_none_starts_while_it_opens(manager, hovers, plex):
    _hover(hovers, "alice", 1)
    _hover(hovers, "bob", 2)
    held = plex.hold("decision")
    play = Background(lambda: _play(manager, "carol"))
    assert held.reached.wait(5)

    with pytest.raises(TooManyHovers):
        _hover(hovers, "dave", 3)
    for user, n in (("alice", 1), ("bob", 2)):
        with pytest.raises(HoverGone):
            hovers.playlist(user, _id(n))

    held.go.set()
    play.join()
    hovers.wait(5)
    assert len(plex.open) == 1
    _hover(hovers, "dave", 4)


def test_a_hover_leaves_a_real_play_of_the_title_as_it_was_and_shows_no_play(manager, hovers, plex):
    stream_id = _play(manager)
    playing = manager.playing_keys()

    _hover(hovers)
    _hover(hovers, "bob", 2, rating_key="456")

    assert manager.get(stream_id, "alice")
    assert manager.playing_keys() == playing
    assert not manager.plays("bob", "456")
    assert not [p for action, p in plex.calls if action == "stop"]


def test_a_person_at_the_stream_limit_may_hover_and_is_no_nearer_past_it(manager, hovers):
    for n in range(MAX_STREAMS_PER_USER):
        manager.start("alice", str(100 + n), "best", False)

    _hover(hovers)

    with pytest.raises(TooManyStreams):
        manager.start("alice", "999", "best", False)


def test_a_newer_hover_ends_the_persons_one_before(hovers, plex):
    _hover(hovers, n=1)
    _hover(hovers, n=2)
    hovers.wait(5)

    with pytest.raises(HoverGone):
        hovers.playlist("alice", _id(1))
    assert hovers.playlist("alice", _id(2))
    assert len(plex.open) == 1


def test_a_newer_hover_ends_one_still_starting(hovers, plex):
    held = plex.hold("start.m3u8")
    first = Background(lambda: _hover(hovers, n=1))
    assert held.reached.wait(5)

    _hover(hovers, n=2)
    held.go.set()
    first.join()
    hovers.wait(5)

    assert isinstance(first.error, HoverGone)
    assert len(plex.open) == 1


def test_a_fourth_persons_hover_is_refused_while_starting_ones_count(hovers, plex):
    _hover(hovers, "alice", 1)
    _hover(hovers, "bob", 2)
    held = plex.hold("decision")
    third = Background(lambda: _hover(hovers, "carol", 3))
    assert held.reached.wait(5)

    with pytest.raises(TooManyHovers):
        _hover(hovers, "dave", 4)
    _hover(hovers, "alice", 5)

    held.go.set()
    third.join()


def test_an_id_in_use_by_anyone_is_refused(hovers):
    _hover(hovers, "alice", 1)

    with pytest.raises(HoverTaken):
        _hover(hovers, "bob", 1)
    assert hovers.playlist("alice", _id(1))


@pytest.mark.parametrize("action", ["decision", "start.m3u8", "index.m3u8"])
def test_a_stop_while_a_start_is_under_way_leaves_no_session_on_plex(hovers, plex, action):
    held = plex.hold(action)
    hover = Background(lambda: _hover(hovers))
    assert held.reached.wait(5)

    hovers.stop("alice", _id(1))
    held.go.set()
    hover.join()
    hovers.wait(5)

    assert isinstance(hover.error, HoverGone)
    assert plex.open == set()


def test_a_stop_that_comes_before_its_start_keeps_it_from_opening(hovers, plex):
    hovers.stop("alice", _id(1))

    with pytest.raises(HoverGone):
        _hover(hovers)
    assert plex.calls == []


def test_only_so_many_early_stops_are_remembered(hovers):
    for n in range(1, 101):
        hovers.stop("alice", _id(n))

    _hover(hovers, n=1)


def test_another_persons_hover_cannot_be_read_or_stopped(hovers):
    _hover(hovers)

    hovers.stop("bob", _id(1))
    with pytest.raises(HoverGone):
        hovers.playlist("bob", _id(1))
    with pytest.raises(HoverGone):
        hovers.segment("bob", _id(1), "00000.ts")
    assert hovers.playlist("alice", _id(1))


def test_a_hover_unread_for_a_while_is_ended(hovers, plex, clock):
    _hover(hovers)
    clock.now += IDLE_SECONDS - 1
    hovers.segment("alice", _id(1), "00000.ts")
    clock.now += IDLE_SECONDS - 1
    assert hovers.reap() == 0

    clock.now += 1
    assert hovers.reap() == 1
    hovers.wait(5)

    assert plex.open == set()
    with pytest.raises(HoverGone):
        hovers.playlist("alice", _id(1))


def test_a_hover_still_being_read_is_ended_five_minutes_after_it_began(hovers, plex, clock):
    _hover(hovers)
    for _ in range(int(MAX_SECONDS / 10) - 1):
        clock.now += 10
        hovers.segment("alice", _id(1), "00000.ts")
        assert hovers.reap() == 0

    clock.now += 10
    hovers.segment("alice", _id(1), "00000.ts")
    assert hovers.reap() == 1
    hovers.wait(5)

    assert MAX_SECONDS == 300
    assert plex.open == set()
    with pytest.raises(HoverGone):
        hovers.segment("alice", _id(1), "00000.ts")


def test_shutdown_ends_every_hover_one_still_starting_included(hovers, plex):
    _hover(hovers, "alice", 1)
    held = plex.hold("index.m3u8")
    starting = Background(lambda: _hover(hovers, "bob", 2))
    assert held.reached.wait(5)

    hovers.close()
    hovers.wait(5)

    assert plex.open == set()
    with pytest.raises(TooManyHovers):
        _hover(hovers, "carol", 3)
    held.go.set()
    starting.join()


@pytest.mark.parametrize("break_it", ["plex", "playlist"])
def test_a_start_that_fails_is_tried_once_and_gives_its_session_back(hovers, plex, break_it):
    if break_it == "plex":
        plex.fail = True
    else:
        plex.master = "http://elsewhere.test/{}"

    with pytest.raises(PlexError):
        _hover(hovers)
    hovers.wait(5)

    actions = [action for action, _ in plex.calls]
    assert actions.count("decision") == 1
    assert actions[-1] == "stop"
    assert plex.open == set()


def test_a_start_plex_takes_too_long_over_is_given_up(hovers, plex, clock):
    held = plex.hold("decision")
    hover = Background(lambda: _hover(hovers))
    assert held.reached.wait(5)

    clock.now += 9
    held.go.set()
    hover.join()

    assert isinstance(hover.error, PlexError)


def _given_up(hovers, plex, clock, n: int = 1, meanwhile: Callable[[], None] | None = None) -> None:
    """A hover whose start Plex does not answer in time."""

    def too_slow() -> None:
        if meanwhile:
            meanwhile()
        clock.now += START_SECONDS + 1

    plex.too_slow = too_slow
    with pytest.raises((PlexError, HoverGone)):
        _hover(hovers, n=n)
    plex.too_slow = None
    hovers.wait(5)


@pytest.mark.parametrize("stopped_meanwhile", [False, True], ids=["waited for", "left meanwhile"])
def test_a_session_plex_opens_after_its_start_was_given_up_is_stopped(
    hovers, plex, clock, stopped_meanwhile
):
    leave = (lambda: hovers.stop("alice", _id(1))) if stopped_meanwhile else None
    _given_up(hovers, plex, clock, meanwhile=leave)
    plex.open_late()

    clock.now += 5
    hovers.reap()
    hovers.wait(5)

    assert plex.open == set()


def test_the_stop_of_a_given_up_start_is_sent_again_for_about_a_minute_only(hovers, plex, clock):
    _given_up(hovers, plex, clock)

    for _ in range(14):
        clock.now += 5
        hovers.reap()
        hovers.wait(5)
    sent = plex.stops()
    hovers.reap()
    hovers.wait(5)

    assert sent > 10
    assert plex.stops() == sent


def test_no_new_stop_is_sent_while_the_last_one_is_under_way(hovers, plex, clock):
    _given_up(hovers, plex, clock)
    sent = plex.stops()
    held = plex.hold("stop")
    hovers.reap()
    assert held.reached.wait(5)

    hovers.reap()
    clock.now += 90
    hovers.reap()
    held.go.set()
    hovers.wait(5)
    assert plex.stops() == sent + 1

    # The minute ran out while Plex hung: the stop still goes once more.
    hovers.reap()
    hovers.wait(5)
    assert plex.stops() == sent + 2


def test_a_hover_stop_plex_does_not_know_is_no_warning_but_a_play_s_is(
    manager, hovers, plex, caplog
):
    plex.unknown = True
    _hover(hovers)
    hovers.stop("alice", _id(1))
    hovers.wait(5)

    assert plex.stops() == 1
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    manager.stop(_play(manager), "alice")

    assert any(r.levelno >= logging.WARNING and "404" in r.getMessage() for r in caplog.records)


def test_only_so_many_given_up_starts_are_remembered(hovers, plex, clock):
    for n in range(20):
        _given_up(hovers, plex, clock, n=n)
    sent = plex.stops()

    hovers.reap()
    hovers.wait(5)

    assert plex.stops() - sent == 16


def test_shutdown_stops_a_given_up_start_once_more_and_forgets_it(hovers, plex, clock):
    _given_up(hovers, plex, clock)
    plex.open_late()

    hovers.close()
    hovers.wait(5)
    assert plex.open == set()

    sent = plex.stops()
    hovers.reap()
    hovers.wait(5)
    assert plex.stops() == sent


def test_a_start_plex_answered_is_not_stopped_again(hovers, plex):
    plex.refusals = 1
    with pytest.raises(PlexError):
        _hover(hovers)
    hovers.wait(5)
    sent = plex.stops()

    hovers.reap()
    hovers.wait(5)

    assert plex.stops() == sent == 1


def test_two_segments_are_read_at_once_and_no_more_and_an_end_gives_them_up(hovers, plex):
    _hover(hovers)
    held = [plex.hold("00000.ts"), plex.hold("00000.ts")]
    reads = [Background(lambda: hovers.segment("alice", _id(1), "00000.ts")) for _ in held]
    assert all(h.reached.wait(5) for h in held)

    with pytest.raises(TooManyReads):
        hovers.segment("alice", _id(1), "00000.ts")

    hovers.stop("alice", _id(1))
    for h in held:
        h.go.set()
    for read in reads:
        read.join()
        assert isinstance(read.error, HoverGone)


def _play_original(manager) -> str:
    return manager.start("alice", "123", "original", False, fallback="720p-4000")


def _still_open(hovers, plex, clock) -> None:
    _hover(hovers, "bob")


def _just_stopped(hovers, plex, clock) -> None:
    """As the browser does on a click: it stops the hover, then asks for the play."""
    _hover(hovers, "bob")
    hovers.stop("bob", _id(1))


def _failed_to_start(hovers, plex, clock) -> None:
    plex.fail = True
    with pytest.raises(PlexError):
        _hover(hovers)
    plex.fail = False


@pytest.mark.parametrize("hover", [_still_open, _just_stopped, _failed_to_start])
def test_a_play_refused_once_after_a_hover_of_its_title_keeps_its_quality(
    manager, hovers, plex, clock, hover
):
    hover(hovers, plex, clock)
    plex.refusals = 1

    stream_id = _play_original(manager)

    assert manager.get(stream_id, "alice").quality == "original"
    assert not manager.failed_original("123", "alice")


def test_a_play_keeps_its_quality_when_the_hover_of_its_title_is_still_opening(
    manager, hovers, plex
):
    held = plex.hold("start.m3u8")
    hover = Background(lambda: _hover(hovers))
    assert held.reached.wait(5)
    hovers.stop("alice", _id(1))
    plex.refusals = 1

    stream_id = _play_original(manager)

    held.go.set()
    hover.join()
    assert manager.get(stream_id, "alice").quality == "original"


def test_a_play_refused_twice_after_a_hover_falls_back_as_any_other(manager, hovers, plex):
    _hover(hovers)
    plex.refusals = 2

    stream_id = _play_original(manager)

    assert manager.get(stream_id, "alice").quality == "720p-4000"
    assert manager.failed_original("123", "alice")


def _of_another_title(hovers, plex, clock) -> None:
    _hover(hovers, rating_key="456")


def _stopped_long_ago(hovers, plex, clock) -> None:
    _just_stopped(hovers, plex, clock)
    clock.now += 60


@pytest.mark.parametrize("hover", [_of_another_title, _stopped_long_ago])
def test_another_title_s_hover_or_an_old_one_earns_a_play_no_further_try(
    manager, hovers, plex, clock, hover
):
    hover(hovers, plex, clock)
    plex.refusals = 1

    stream_id = _play_original(manager)

    assert manager.get(stream_id, "alice").quality == "720p-4000"
    assert manager.failed_original("123", "alice")


def test_a_copy_question_plex_refuses_once_after_a_hover_is_asked_again(manager, hovers, plex):
    _hover(hovers)
    plex.refusals = 1

    assert manager.copies_video("123", "file")


@pytest.mark.parametrize("silence", [requests.ReadTimeout, requests.ConnectionError])
def test_a_copy_question_plex_does_not_answer_is_not_asked_again_after_a_hover(
    manager, hovers, plex, silence
):
    _hover(hovers)
    hovers.stop("alice", _id(1))
    hovers.wait(5)
    asked = len(plex.calls)
    plex.silent = silence

    assert not manager.copies_video("123", "file")

    assert [action for action, _ in plex.calls[asked:]] == ["decision"]
