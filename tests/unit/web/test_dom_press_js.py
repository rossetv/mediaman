"""Which presses core/dom.js lets through to what has just come under the finger."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "dom_press_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_double_tap_does_not_press_what_its_first_tap_drew_and_the_next_press_does():
    out = _out()["drawn"]
    assert out["next"] == [False, False, False, True]
    assert out["notDrawn"] is True
    # The page under what closed was in sight all along: only the double tap is kept from it.
    assert out["under"] == [False, True]


def test_what_is_drawn_by_itself_is_not_pressed_before_it_could_be_read():
    assert _out()["drawn"]["itself"] == [False, False, True]


def test_a_row_an_answer_brings_under_the_finger_waits_a_moment_once_still_however_late():
    out = _out()["answered"]
    assert out["late"] == [False, False, True]
    assert out["soon"] == [False, True]


def test_only_the_buttons_that_moved_wait():
    out = _out()
    assert out["answered"]["above"] is True
    assert out["sliding"]["midway"] == [True, False]
    assert out["sliding"]["anew"] == [True, False, False]


def test_a_list_that_moves_in_a_box_makes_nothing_beside_the_box_wait():
    assert _out()["boxed"] == [True, True, False]


def test_a_list_drawn_again_with_nothing_moved_starts_no_new_wait():
    assert _out()["polled"] is True


def test_one_press_of_a_key_acts_once_wherever_the_focus_goes_until_it_is_let_go():
    out = _out()["keys"]
    assert (out["opened"], out["held"], out["afresh"]) == (True, [False, False], True)
    assert out["rows"] == [True, False, False, True]
    assert out["tapAfterKey"] is True


def test_a_key_let_go_where_the_page_does_not_hear_it_blocks_no_click_that_no_key_made():
    assert _out()["releaseUnheard"] == {"repeated": False, "click": True, "later": True}


def test_a_stepper_and_typing_go_on_while_the_key_is_down_and_nothing_else_does():
    out = _out()["keys"]
    assert out["stepper"] == [True, True, True, False]
    assert out["typed"] == 3


def test_a_question_takes_no_click_of_the_double_click_that_asked_it_however_slow():
    assert _out()["question"] == {"doubled": [False, False, False], "own": True}


def test_quick_steady_taps_wait_once_and_not_for_ever():
    assert _out()["steady"] == [False, True, True, True]


def test_a_third_quick_tap_is_timed_from_the_one_that_was_heard():
    assert _out()["triple"] == [False, False, True]


def test_what_settles_for_good_and_came_under_the_finger_waits_for_the_taps_to_stop():
    out = _out()["settles"]
    assert out["four"] == {"during": [False, False, False], "after": True}
    assert out["three"] == out["between"] == {"during": [False, False], "after": True}
    assert out["anew"] is False


def test_only_what_settles_for_good_waits_that_long_and_no_key_does():
    out = _out()["settles"]
    assert out["ordinary"]["during"] == [False, False, True]
    assert (out["key"], out["stayed"]) == (True, True)


def test_what_only_unfolds_makes_nobody_wait_but_a_double_tap():
    out = _out()["unfolded"]
    assert out["mine"] == [False, True, True]
    assert (out["answer"], out["opener"]) == (False, True)


def test_a_click_with_no_press_of_its_own_is_not_dead_for_good():
    assert _out()["reader"] is True


def test_a_press_waits_from_when_the_button_last_moved_however_long_the_view_is_held():
    midway, let_go, soon, again = _out()["held"]

    # A person's press half a second after a scroll is taken, held as the view still is.
    assert (midway, let_go) == (True, True)
    # Right after the scroll, or after a jump late on, it is not.
    assert (soon, again) == (False, False)
