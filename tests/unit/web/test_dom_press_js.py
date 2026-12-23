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


def test_a_list_drawn_again_with_nothing_moved_starts_no_new_wait():
    assert _out()["polled"] is True


def test_a_key_pressed_afresh_acts_at_once_and_one_held_down_not_on_what_it_brought():
    out = _out()["keys"]
    assert (out["opened"], out["held"], out["afresh"]) == (True, [False, False], True)
    assert out["stepper"] == [True, True]
    assert out["tapAfterKey"] is True


def test_a_click_with_no_press_of_its_own_is_not_dead_for_good():
    assert _out()["reader"] is True
