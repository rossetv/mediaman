"""tv.js under node: how a play gets going again by itself, and starts where it should."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "playback", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_plex_out_of_reach_is_tried_again_by_itself_further_apart_for_about_three_minutes() -> None:
    out = _run("unreachable", "down")
    assert "couldn’t reach Plex" in out["trying"] and "Trying again by itself" in out["trying"]
    assert out["asks"] == ["again"] * 6
    gaps = [b - a for a, b in zip([0, *out["times"]], out["times"], strict=False)]
    for gap, wanted in zip(gaps, [5, 10, 20, 40, 40, 40], strict=True):
        assert wanted <= gap <= wanted + 2, gaps
    # Its tries spent, it waits for a press and says so.
    assert "Try again in a moment" in out["then"] and "by itself" not in out["then"]


def test_a_key_pressed_while_plex_is_out_of_reach_stops_the_tries_by_itself() -> None:
    out = _run("unreachable", "key")
    assert out["asks"] == ["again"]
    assert "Try again in a moment" in out["then"] and "by itself" not in out["then"]


def test_another_title_after_the_tries_were_stopped_is_tried_again_by_itself() -> None:
    out = _run("unreachable", "other")
    # One try for the first title, stopped by a key; the next title gets its own six.
    assert out["asks"] == ["again"] * 7
    assert "Try again in a moment" in out["then"]


def test_a_title_started_from_a_phone_while_a_try_waits_gets_its_own_six_tries() -> None:
    out = _run("unreachable", "phone")
    # One try for the first title; the other title is tried six times from the start.
    assert out["asks"] == ["again"] * 7


@pytest.mark.parametrize("error", ["unreachable", "not_coming"])
def test_the_last_try_by_itself_says_it_is_trying_till_its_own_play_fails(error) -> None:
    out = _run("lastTry", error)
    assert "Try again in a moment" not in out["asking"]
    assert "Trying again by itself" in out["answered"]
    assert "Try again in a moment" in out["then"] and "by itself" not in out["then"]
    assert out["asks"] == (6 if error == "unreachable" else 3)


@pytest.mark.parametrize("error", ["unreachable", "not_coming"])
def test_a_last_try_answered_with_no_new_play_gives_up_within_about_a_poll(error) -> None:
    out = _run("lastTry", error, "none")
    assert out["gaveUp"] <= 5, out
    assert "by itself" not in out["then"]
    assert out["asks"] == (6 if error == "unreachable" else 3)


@pytest.mark.parametrize("error", ["unreachable", "not_coming"])
def test_a_last_try_never_answered_gives_up_once_its_ask_times_out(error) -> None:
    out = _run("lastTry", error, "silent")
    assert "Starting" in out["at90"] or "Trying again by itself" in out["at90"]
    assert 95 <= out["gaveUp"] <= 100, out
    assert "by itself" not in out["then"]
    assert out["asks"] == (6 if error == "unreachable" else 3)


def test_an_ask_with_no_answer_is_given_up_before_a_proxy_would_cut_it_off() -> None:
    out = _run("askUnanswered")
    assert out["asked"] == ["again"]
    # mediaman's own deadline comes first: still waiting at 90 s.
    assert out["waiting"] == "Starting"
    assert "mediaman didn’t answer" in out["then"]


def test_a_native_stream_is_given_its_place_before_the_browser_fetches_anything() -> None:
    out = _run("startsAtPlace", "native")
    assert out["first"]["src"] and out["first"]["sets"] == [1200]
    # Loaded anew after an error, it is put back where it was at once, too.
    assert out["src"] and out["again"][:1] == [0]


def test_hls_js_is_still_given_its_place_as_its_start() -> None:
    out = _run("startsAtPlace", "hls")
    assert out["first"]["start"] == [1200] and out["first"]["sets"] == []


@pytest.mark.parametrize(("held", "loads"), [("none", 1), ("ahead", 0)])
def test_a_native_stream_starved_mid_play_is_loaded_anew_at_its_place_within_ten_seconds(
    held: str, loads: int
) -> None:
    out = _run("starvedReload", held)
    assert len(out["loads"]) == loads and out["asks"] == 0
    if loads:
        assert 8 <= out["loads"][0] <= 11
        assert out["src"] == "/api/cast/t/index.m3u8" and abs(out["put"]) <= 1
    # Once: a stream that stays starved is not loaded anew every ten seconds.
    assert out["later"] == loads


def test_a_stream_still_seeking_into_what_plex_has_not_made_is_not_loaded_anew() -> None:
    assert _run("starvedReload", "seeking")["loads"] == []


def test_a_slow_seek_shows_the_wait_within_a_second_and_keeps_the_controls() -> None:
    out = _run("slowSeek")
    assert out["during"]["pill"] == "nw on" and "hide" not in out["during"]["ov"]
    assert out["after"] == "nw"
    # The pill stands where the title is: the title steps aside while it shows, and comes back.
    assert out["during"]["title"] == "hidden" and not out["title"]


def test_a_tv_without_hls_of_its_own_fetches_hls_js_once_home_has_settled_and_only_once() -> None:
    out = _run("hlsAhead", "mse")
    assert (out["early"], out["soon"], out["playing"]) == (0, 1, 1)
    assert out["start"] == [100]


def test_hls_js_that_came_empty_is_fetched_again_for_the_next_film() -> None:
    assert _run("hlsEmpty") == {"first": 1, "then": 2}


def test_a_tv_that_plays_hls_itself_never_fetches_hls_js() -> None:
    assert _run("hlsAhead", "native") == {"early": 0, "soon": 0}


def test_a_film_the_server_started_again_after_a_restart_plays_on_with_nothing_pressed() -> None:
    out = _run("serverResumes")
    assert out["asks"] == 0 and out["loaded"] and out["played"] and out["playing"]
    assert abs(out["put"] - out["at"]) <= 1
    assert out["report"]["play_id"] == "p2" and out["report"]["state"] == "playing"
    assert not out["up"] and not out["asksPress"] and out["errors"] == []
