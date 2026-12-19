"""The stream proxy's sound: a segment left unlevelled warms up the next, the log of a levelled
stream, any 2xx from Plex's track selection, and whether this server can level at all."""

from __future__ import annotations

import logging

import pytest

from mediaman.domain.library.metadata import plex_level, plex_stream
from mediaman.domain.library.metadata.plex_stream import StreamManager, init_stream_manager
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
)
from tests.unit.domain.library.metadata.test_ts_audio import TICKS_48K, frames, segment

RAW = frames(60)
RAW_SEGMENT = segment([(126000, RAW[:30]), (126000 + 30 * TICKS_48K, RAW[30:])])


class SoundPlex(FakePlex):
    """Serves real TS segments; answers track selections with *put_status*."""

    def __init__(self) -> None:
        super().__init__()
        self.put_status = 200

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        answer = super().request(method, url, params=params, headers=headers, **kwargs)
        if method == "PUT" and answer.status_code == 200:
            return FakeResponse(self.put_status)
        if answer.status_code == 200 and url.endswith("00000.ts"):
            return FakeResponse(200, RAW_SEGMENT)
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
