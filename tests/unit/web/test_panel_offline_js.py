"""What the panel does while mediaman does not answer (panel/offline.js), run under node with the
real core/reach.js against the fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_offline_harness.js"


_run = partial(run_harness, HARNESS, timeout=60)


def test_what_changes_something_sends_nothing_until_mediaman_answers_again() -> None:
    out = _run("nothingIsSent")
    # A button drawn before, one drawn during, a dialog's yes and a message's Undo, by press and
    # by Ctrl+Z; what only looks is still pressed.
    assert out["resting"]["pressed"] == [0, 0, "none", 0, 1]
    assert out["resting"]["off"] == [True, True, True, True, False]
    assert out["after"] == {"pressed": [1, 1, True, 1], "off": [None, None]}


def test_enter_space_change_and_submit_go_no_further_but_tab_and_escape_do() -> None:
    out = _run("keysChangesAndSubmits")
    assert out["resting"] == {
        "enter": True,
        "space": True,
        "tab": False,
        "escape": False,
        "change": True,
        "submit": True,
        "other": False,
        "typing": True,
    }
    assert not any(out["after"].values())


def test_a_number_changed_as_mediaman_went_silent_shows_what_is_saved_and_words_are_kept() -> None:
    out = _run("changedAsItWentSilent")
    # "typed" would keep the page from drawing the field anew.
    assert out == {"shows": {"number": "500", "limit": "500", "words": "77"}, "typed": False}


def test_a_control_at_rest_for_another_reason_stays_so_and_a_finished_wait_does_not_wake_one() -> (
    None
):
    out = _run("restForAnotherReason")
    assert out == {"resting": ["true", "true"], "after": ["true", None]}


def test_a_rest_asked_for_or_given_up_meanwhile_holds_once_mediaman_answers() -> None:
    out = _run("restAskedForDuringIt")
    assert out["during"] == ["true", "true", True]
    assert out["after"] == {"taken": ["true", "true", True], "freed": [None, None, False]}
    assert out["later"] == [None, None, False]


def test_the_line_stands_over_the_page_with_the_time_of_what_is_shown_until_an_answer() -> None:
    out = _run("theLine")
    assert out["early"] is False
    assert out["said"] == {
        "first": True,
        "words": ["mediaman isn’t answering", "Everything here is as it was at 20:13."],
        "button": "Try again",
    }
    assert (out["later"], out["count"]) == ("Everything here is as it was at 20:13.", 1)
    assert (out["gone"], out["reread"]) == (True, 1)


def test_a_page_left_for_hours_is_marked_with_the_time_of_its_last_answer() -> None:
    assert _run("leftForHours") == "Everything here is as it was at 21:13."
