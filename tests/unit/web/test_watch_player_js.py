"""The Watch player, run under node against a stand-in for the page, hls.js, Safari's video element
and the server: AirPlay and Play on."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_player_harness.js"


_run = partial(run_harness, HARNESS)


def test_an_airplay_tv_refused_during_a_restart_asks_again_until_the_server_answers() -> None:
    out = _run("airplayRefused")
    # A failed fetch, a proxy's page and a 503 are asked past; the 410 starts a new stream.
    assert out == {"asked": 4, "starts": 2}


def test_an_airplay_tv_refused_by_proxies_or_a_hung_ask_asks_again() -> None:
    # A 504, Cloudflare's 520 and 530, and an ask that never ends are asked past.
    assert _run("airplayRefusedByProxies") == {"asked": 5, "starts": 2}


def test_an_airplay_tv_s_server_is_asked_for_two_minutes_and_no_longer() -> None:
    out = _run("airplayNeverAnswered")
    assert 100_000 < out["last"] <= 120_000
    assert out["asks"] > 5


def test_a_cast_is_asked_for_while_the_stream_here_is_still_stopping() -> None:
    out = _run("castWhileStopping")
    assert out == {"castAskedBeforeStopEnded": True, "castAsked": 1}


def test_a_drawn_subtitle_is_burned_in_once_an_airplay_tv_is_chosen() -> None:
    assert _run("airplaySubtitle") == [{"text_subtitles": True}, {"text_subtitles": False}]


def test_an_airplay_tv_chosen_while_the_stream_starts_gets_the_subtitle_burned_in() -> None:
    assert _run("airplayChosenWhileStarting") == [
        {"text_subtitles": True},
        {"text_subtitles": False},
    ]
