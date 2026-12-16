"""Recommended's hero of top picks, run under node against a fake DOM: how it turns by itself,
what makes it wait, what stops it, and how it is named to a screen reader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_spotlight_harness.js"


def _run(scenario: str) -> Any:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_it_turns_one_round_by_itself_then_rests_on_the_first_and_says_so() -> None:
    steps = _run("turns")

    assert [s["at"] for s in steps] == [0, 1, 2, 0, 0]
    assert [s["running"] for s in steps] == [True, True, True, False, False]
    # A turn of its own is not read out; once it rests, a turn the person makes is.
    assert [s["live"] for s in steps[:3]] == ["off"] * 3
    assert steps[3]["live"] == "polite"
    assert steps[3]["pause"] == "Play the top picks"
    assert all(s["shown"] == 1 for s in steps)
    assert steps[1]["focusable"] == [-1, 0, -1]


def test_it_waits_under_a_mouse_the_focus_a_hidden_page_or_an_open_menu() -> None:
    out = _run("holds")

    assert (out["mouse"], out["mouseGone"], out["touch"]) == (True, False, False)
    assert (out["focus"], out["focusWithin"], out["focusGone"]) == (True, True, False)
    assert out["hidden"] is True
    assert out["menu"] is True
    assert out["menuShut"]["held"] is False and out["menuShut"]["running"] is True
    assert out["title"] is True


def test_choosing_acting_or_pausing_stops_it_for_good_and_play_starts_it_again() -> None:
    out = _run("takenOver")

    assert (out["chose"]["at"], out["chose"]["running"]) == (2, False)
    assert out["chose"]["live"] == "polite"
    assert out["afterFill"] == 2
    assert out["acted"] == [False, ["pick-1"]]
    assert out["paused"]["running"] is False
    assert out["paused"]["pause"] == "Play the top picks"
    assert out["played"]["running"] is True
    assert out["played"]["pause"] == "Pause the top picks"


def test_with_motion_reduced_it_never_turns_by_itself_and_offers_no_pause() -> None:
    before, after = _run("reduced")

    assert before["running"] is False and before["pause"] is None
    assert after["at"] == 0


def test_the_arrows_move_along_the_strip_round_from_either_end_with_the_focus() -> None:
    out = _run("keys")

    assert out["moves"] == [
        ["ArrowLeft", 2, True],
        ["ArrowRight", 0, True],
        ["Home", 0, True],
        ["End", 2, True],
        ["ArrowDown", 2, True],
    ]
    assert out["running"] is False


def test_it_is_named_a_carousel_and_each_pick_its_place_among_them() -> None:
    out = _run("names")

    assert (out["role"], out["label"]) == ("carousel", "Top picks for you")
    assert out["slides"] == [["tabpanel", "slide", f"{n} of 3"] for n in (1, 2, 3)]
    assert out["controls"] == [True, True, True]
    assert out["count"] == "1 of 3"
    assert out["kicker"] == "Top pick1 of 3"


def test_the_rest_of_the_pictures_wait_for_the_first_and_previews_for_their_turn() -> None:
    out = _run("pictures")

    assert out["before"][1:] == [None, None]
    assert all(out["after"])
    # The pick shown and the next are ready; the one after is asked for when it is next.
    assert out["previews"] == ["/api/watch/preview/pick-1", "/api/watch/preview/pick-2"]
    assert out["later"] == ["/api/watch/preview/pick-3"]


def test_one_pick_is_the_hero_alone_and_none_is_no_hero() -> None:
    out = _run("single")

    assert out["strip"] is False and out["role"] is None
    assert out["labelledBy"] == "Pick 1"
    assert out["kicker"] == "Top pick"
    assert out["none"] is None


def test_a_swipe_across_a_pick_goes_on_or_back_and_a_short_or_upward_one_does_not() -> None:
    out = _run("swipes")

    assert (out["left"], out["right"], out["again"]) == (1, 0, 2)
    assert (out["short"], out["up"], out["strip"]) == (2, 2, 2)
    assert out["running"] is False
