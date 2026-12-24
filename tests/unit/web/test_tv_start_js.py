"""tv.js under node: a stream that never starts, a picture hls.js fails to decode, a stream that
ends early, a Stop nobody answered, and a step back or on held down."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_start_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("how", ["back", "stop", "app"])
def test_back_or_stop_while_a_film_is_starting_stops_it(how) -> None:
    out = _run("stopWhileStarting", how)
    assert "is starting it" in out["starting"]
    assert out["asks"] == ["stop"]
    assert "is starting it" not in out["then"]


def test_back_between_episodes_stops_the_play_while_the_next_one_is_starting() -> None:
    out = _run("stopBetweenEpisodes")
    assert "is starting it" in out["starting"]
    assert out["asks"] == ["next", "stop"]


def test_a_start_that_takes_long_offers_stop_and_ok_stops_it() -> None:
    out = _run("slowStart")
    assert out["early"]["buttons"] == []
    assert out["late"]["buttons"] == ["Stop"]
    assert out["asks"] == ["stop"]


def test_a_stream_that_never_starts_is_given_up_on_within_about_two_minutes() -> None:
    out = _run("neverStarts")
    assert out["gaveUp"] is not None and out["gaveUp"] <= 125
    assert out["error"] == "not_coming"
    assert "didn&rsquo;t start" in out["says"] and out["buttons"] == ["Try again", "Back"]


def test_a_decoding_error_is_mended_in_place_before_the_stream_is_loaded_anew() -> None:
    out = _run("mediaError")
    first, swap, second = out["calls"]
    # The first is mended where it stood, the second with the audio codec swapped, as hls.js advises.
    assert first == f"recover@{out['at']}" and swap == "swap"
    assert second.startswith("recover@") and int(second.split("@")[1]) >= out["at"]
    assert out["streams"] == 1 and out["asks"] == [] and out["errors"] == []
    # Attached anew, the video is played on.
    assert out["resumed"]


def test_a_pick_up_after_a_restart_that_never_starts_is_asked_again_not_given_up_on() -> None:
    out = _run("slowPickUp")
    assert "is starting it" in out["starting"]
    assert out["errors"] == 0 and "didn&rsquo;t start" not in out["says"]
    assert out["asks"][0] == "resume" and out["asks"].count("again") >= 2
    assert out["buttons"] == ["Stop"]


def test_decoding_errors_the_mends_cannot_cure_load_the_stream_anew_before_the_error_page() -> None:
    out = _run("mediaError", "more")
    assert out["streams"] == 2 and "error" not in out["reports"]


def test_hls_lets_go_of_what_played_beyond_thirty_seconds() -> None:
    assert _run("mediaError")["config"]["backBufferLength"] == 30


def test_a_stream_that_ends_far_from_the_films_end_is_loaded_anew_not_ended() -> None:
    out = _run("endsAt", "30")
    assert "ended" not in out["states"] and out["loads"] >= 2


def test_a_stream_that_ends_at_the_films_end_ends_it() -> None:
    assert "ended" in _run("endsAt", "2878")["states"]


@pytest.mark.parametrize(
    ("how", "said"),
    [
        ("silent", "mediaman didn’t answer. Press Stop again."),
        ("crash", "That didn’t work. Press Stop again."),
    ],
)
def test_back_after_a_stop_that_was_not_taken_sends_stop_again(how, said) -> None:
    out = _run("stopUnanswered", *(["crash"] if how == "crash" else []))
    assert said in out["said"]
    assert out["asks"] == ["stop", "stop"]
    assert "is ready" in out["then"]


def test_a_step_held_down_shows_where_it_goes_and_seeks_there_once_it_is_let_go() -> None:
    out = _run("heldStep")
    # The first step goes at once; its repeats only move the place shown.
    assert len(out["whileHeld"]) <= 1
    assert len(out["after"]) == len(out["whileHeld"]) + 1
    shown = [int(m) * 60 + int(s) for m, s in (t.split(":") for t in out["shown"])]
    assert shown == sorted(shown) and shown[-1] - shown[0] >= 40
    assert out["after"][-1] - out["from"] >= 100 and abs(out["at"] - out["after"][-1]) < 3
