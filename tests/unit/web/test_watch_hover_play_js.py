"""The small muted player a card's hover uses, run under node against a fake DOM, a fake clock and
a fake hls.js."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_hover_play_harness.js"

# Ended with nothing shown: no video, and the server told once, in a way that outlives the page.
STOPPED = {"videos": 0, "stops": [[True, True]]}


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_start_names_itself_and_the_title_and_fetches_hls_without_waiting() -> None:
    out = _run("asks")
    assert re.fullmatch(r"[A-Za-z0-9_-]{22,}", out.pop("id"))
    assert out == {
        "url": "/api/watch/hover",
        "key": "41",
        "resume": True,
        "stay": True,
        "other": ["7", False],
        "scripts": ["/static/hls.js?v=1"],
    }


def test_an_address_that_is_not_a_play_address_asks_nothing_and_is_gone_after_the_call() -> None:
    assert _run("badHref") == [[0, 1, 0, 0]] * 5


def test_a_bad_address_stopped_at_once_is_never_reported() -> None:
    assert _run("badHrefStopped") == 0


def test_the_video_is_muted_without_controls_and_plays_the_answered_stream_lightly() -> None:
    out = _run("video")
    config = out.pop("config")
    assert out == {
        "cls": "pv__frame",
        "muted": True,
        "played": [True],
        "controls": False,
        "attrs": ["", "", "-1", "true", "", ""],
        "source": "/api/watch/hover/x/index.m3u8",
        "attached": True,
    }
    assert config["workerPath"] == "/static/worker.js?v=2"
    assert (config["enableWorker"], config["preferManagedMediaSource"]) == (True, True)
    assert config["startPosition"] == 600
    # hls.js otherwise reads far past maxBufferLength at a low bitrate.
    assert (config["maxBufferLength"], config["maxMaxBufferLength"]) == (10, 10)
    assert config["backBufferLength"] <= 10


def test_playing_is_told_once_and_only_when_the_picture_moves_past_the_start() -> None:
    assert _run("playingOnce") == [0, 0, 0, 1, 1]


def test_sound_is_turned_on_and_off_and_the_next_hover_starts_muted() -> None:
    assert _run("mute") == [True, False, True, True]


def test_sound_asked_for_before_the_video_is_there_is_kept() -> None:
    assert _run("muteEarly") is False


def test_a_stop_before_the_answer_aborts_tells_the_server_and_starts_nothing_later() -> None:
    out = _run("stopBeforeAnswer")
    assert out["now"] == {"gone": 0, "destroyed": [], **STOPPED}
    assert out["after"] == out["now"]
    assert (out["aborted"], out["hls"]) == (True, 0)


def test_a_stop_while_hls_is_loading_starts_nothing_later() -> None:
    assert _run("stopWhileScriptLoads") == {"gone": 0, "destroyed": [], "hls": 0, **STOPPED}


def test_a_second_stop_does_nothing_and_neither_says_it_is_gone() -> None:
    assert _run("stopTwice") == {"gone": 0, "destroyed": [1], "src": False, **STOPPED}


def test_a_frozen_hover_keeps_its_frame_ends_its_stream_and_nothing_brings_it_back() -> None:
    out = _run("freeze")
    ended = {"gone": 0, "stops": [[True, True]]}
    assert out["held"] == {
        "inPlace": True,
        "paused": True,
        "loadStopped": 1,
        "videos": 1,
        "destroyed": [0],
        **ended,
    }
    assert out["late"] == {"inPlace": True, "played": 1, "videos": 1, "destroyed": [0], **ended}
    assert out["stopped"] == {"videos": 0, "destroyed": [1], **ended}


def test_a_hover_frozen_before_its_answer_starts_nothing_later() -> None:
    out = _run("freezeBeforeTheAnswer")
    assert out == {"gone": 0, "hls": 0, "aborted": True, "destroyed": [], **STOPPED}


@pytest.mark.parametrize(
    "failure",
    [
        "refused",
        "emptyAnswer",
        "script",
        "scriptEmpty",
        "unsupported",
        "noRow",
        "fatal",
        "play",
        "nothingAnswers",
        "noMovingPicture",
        "stall",
    ],
)
def test_every_way_of_failing_is_said_once_and_leaves_nothing_running(failure: str) -> None:
    out = _run("failures")[failure]
    destroyed = out.pop("destroyed")
    assert out == {"gone": 1, **STOPPED}
    assert destroyed in ([], [1])


def test_the_title_ending_ends_the_hover_at_once() -> None:
    assert _run("endsAtOnce") == {"gone": 1, "destroyed": [1], **STOPPED}


def test_a_picture_that_keeps_moving_is_left_alone_and_eight_still_seconds_end_it() -> None:
    assert _run("keepsGoing") == [0, 1]


def test_a_picture_that_says_it_plays_and_stays_still_is_stepped_on_twice_at_most() -> None:
    out = _run("still")
    # The step's own seek is no playing, and does not put off the end of a picture that stays still.
    assert out == {"places": [600.1, 600.2, 600.2, 600.2], "told": 0, "gone": 1}


def test_a_picture_that_moves_on_after_its_step_is_playing() -> None:
    assert _run("stillThenMoves") == [0, 1]


def test_a_picture_that_keeps_moving_is_never_stepped_on() -> None:
    assert _run("keepsMoving") == 0


def test_a_picture_that_is_paused_starved_or_frozen_is_not_stepped_on() -> None:
    assert _run("leftStill") == {"paused": 600, "starved": 600, "nothingPast": 600, "frozen": 600}


def test_a_segment_answered_as_gone_ends_the_hover_without_waiting_for_hls() -> None:
    assert _run("segmentGone") == {"gone": 1, "destroyed": [1], **STOPPED}


def test_an_error_hls_gets_over_itself_ends_nothing() -> None:
    assert _run("hlsNonFatal") == 0


def test_a_second_start_stops_the_first() -> None:
    assert _run("second") == {
        "firstLeft": {"gone": 0, "destroyed": [1], **STOPPED},
        "inFirst": 0,
        "inOther": 1,
        "scripts": 1,
    }


def test_two_starts_while_hls_loads_fetch_it_once_and_only_the_second_plays() -> None:
    assert _run("secondWhileLoading") == {
        "scripts": 1,
        "first": 0,
        "second": 1,
        "hls": 1,
        "gone": 0,
    }


def test_a_script_that_did_not_come_is_fetched_by_a_later_hover() -> None:
    assert _run("scriptTriedAgain") == {"scripts": 1, "hls": 1, "gone": 1}


def test_a_browser_that_cannot_play_a_stream_is_known_before_one_is_asked_for() -> None:
    assert _run("can") == {"neither": False, "managed": True, "media": True, "hlsSaysNo": False}


def test_hls_already_on_the_page_is_not_fetched_again() -> None:
    assert _run("loadedAlready") == {"scripts": 0, "hls": 1}
