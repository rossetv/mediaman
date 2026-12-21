"""The stream proxy's sound: a segment left unlevelled warms up the next, the log of a levelled
stream, any 2xx from Plex's track selection, and whether this server can level at all."""

from __future__ import annotations

import logging

import pytest

from mediaman.domain.library.metadata import plex_level, plex_stream
from mediaman.domain.library.metadata.plex_stream import (
    NoPicture,
    SegmentRead,
    StreamManager,
    init_stream_manager,
)
from tests.unit.domain.library.metadata.test_plex_stream import (
    PLEX_URL,
    TOKEN,
    Clock,
    FakeLeveller,
    FakePlex,
    FakeResponse,
    _safe_resolve,  # noqa: F401
    _segment,
    _start,
    _whole,
)
from tests.unit.domain.library.metadata.test_ts_audio import (
    AUDIO_PID,
    TICKS_48K,
    frames,
    segment,
)

RAW = frames(60)
RAW_SEGMENT = segment([(126000, RAW[:30]), (126000 + 30 * TICKS_48K, RAW[30:])])


class SoundPlex(FakePlex):
    """Serves real TS segments; answers track selections with *put_status*."""

    def __init__(self) -> None:
        super().__init__()
        self.put_status = 200
        self.bodies = {"00000.ts": RAW_SEGMENT}

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        answer = super().request(method, url, params=params, headers=headers, **kwargs)
        if method == "PUT" and answer.status_code == 200:
            return FakeResponse(self.put_status)
        name = url.rsplit("/", 1)[-1]
        if answer.status_code == 200 and name in self.bodies:
            return FakeResponse(200, self.bodies[name])
        return answer


@pytest.fixture
def plex() -> SoundPlex:
    return SoundPlex()


@pytest.fixture
def leveller() -> FakeLeveller:
    return FakeLeveller()


@pytest.fixture
def levelling(plex, leveller) -> StreamManager:
    return StreamManager(lambda: (PLEX_URL, TOKEN), session=plex, clock=Clock(), leveller=leveller)


def test_a_segment_left_unlevelled_warms_up_the_levelling_of_the_next(levelling, leveller):
    stream_id = _start(levelling, level=True)
    leveller.fails = True
    body, _ = _segment(levelling, stream_id, "alice", "00000.ts")
    leveller.fails = False

    _segment(levelling, stream_id, "alice", "00001.ts")

    assert body == RAW_SEGMENT
    assert leveller.calls[-1][1] == tuple(RAW[-plex_level.WARM_UP_FRAMES :])


@pytest.mark.parametrize("status", [201, 204])
def test_any_success_from_plex_s_track_selection_plays_the_tracks_picked(levelling, plex, status):
    plex.put_status = status
    plex.decides_by_selection = True

    stream_id = _start(levelling, tracks=plex_stream.Tracks(audio="7"))

    assert levelling.get(stream_id, "alice").rating_key == "123"
    assert plex.decided_on == [("7", "0")]


def test_a_levelled_stream_says_once_that_it_levels_and_from_what_audio(levelling, plex, caplog):
    plex.decision = (
        b'<MediaContainer><Media><Stream id="6" streamType="2" selected="1" codec="eac3"/>'
        b"</Media></MediaContainer>"
    )

    with caplog.at_level(logging.INFO, logger=plex_stream.logger.name):
        _start(levelling, level=True)
        _start(levelling, rating_key="124")

    said = [r for r in caplog.records if "reducing loud sounds" in r.getMessage()]
    assert [r.levelname for r in said] == ["INFO"]
    assert "eac3" in said[0].getMessage()
    assert TOKEN not in said[0].getMessage()


def test_the_server_can_level_only_with_a_leveller(leveller, monkeypatch):
    monkeypatch.setattr(plex_stream, "_manager", None)
    assert plex_stream.loud_available() is False
    init_stream_manager(lambda: (PLEX_URL, TOKEN), leveller=None)
    without = plex_stream.loud_available()
    init_stream_manager(lambda: (PLEX_URL, TOKEN), leveller=leveller)

    assert (without, plex_stream.loud_available()) == (False, True)


@pytest.mark.parametrize(("decision", "sent"), [("copy", "eac3"), ("transcode", None)])
def test_a_stream_says_the_codec_of_its_sound_only_where_plex_sends_it_as_it_is(
    levelling, plex, decision, sent
):
    plex.decision = (
        f'<MediaContainer><Media><Stream id="6" streamType="2" selected="1" codec="eac3"'
        f' decision="{decision}"/></Media></MediaContainer>'
    ).encode()

    stream_id = _start(levelling)

    assert levelling.get(stream_id, "alice").sound_copied == sent


# Plex's segments once a file's picture has ended before its sound: one TS packet, no PAT.
PAST_THE_PICTURE = bytes([0x47, 0x40 | (AUDIO_PID >> 8), AUDIO_PID & 0xFF, 0x10]).ljust(
    188, b"\xff"
)


def _tv_segment(manager: StreamManager, level: bool, name: str) -> bytes:
    stream_id = _start(manager, level=level, tv=plex_stream.TvTracks())
    manager.playlist(stream_id, "alice", by_tv=True)
    read = SegmentRead(stream_id, "alice", by_tv=True)
    manager.claim_read(read)
    try:
        return _whole(manager, read, name)[0]
    finally:
        manager.release_read(read)


def test_a_tv_s_segment_with_a_picture_is_passed_on_whole(levelling):
    assert _tv_segment(levelling, False, "00000.ts") == RAW_SEGMENT


def test_a_tv_s_levelled_segment_with_a_picture_is_levelled_whole(levelling, leveller):
    assert _tv_segment(levelling, True, "00000.ts") == b"levelled " + RAW_SEGMENT
    assert leveller.calls[-1][0] == RAW_SEGMENT


def test_a_tv_s_segment_too_big_to_level_is_passed_on_whole(levelling, leveller, monkeypatch):
    monkeypatch.setattr(plex_stream, "_SEGMENT_MAX_BYTES", 1000)
    assert _tv_segment(levelling, True, "00000.ts") == RAW_SEGMENT
    assert leveller.calls == []


@pytest.mark.parametrize("level", [False, True], ids=["unlevelled", "levelled"])
def test_a_tv_s_segment_past_the_end_of_the_picture_says_where_the_picture_ends(
    levelling, plex, leveller, level
):
    plex.bodies["00001.ts"] = PAST_THE_PICTURE

    with pytest.raises(NoPicture) as raised:
        _tv_segment(levelling, level, "00001.ts")

    assert (raised.value.last_s, raised.value.first_s) == (0.0, 8.0)
    assert leveller.calls == []


def test_a_page_s_segment_past_the_end_of_the_picture_is_passed_on_as_plex_sent_it(levelling, plex):
    plex.bodies["00001.ts"] = PAST_THE_PICTURE
    stream_id = _start(levelling)
    levelling.playlist(stream_id, "alice")

    assert _segment(levelling, stream_id, "alice", "00001.ts")[0] == PAST_THE_PICTURE
