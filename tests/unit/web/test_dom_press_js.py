"""Which presses core/dom.js lets through to a button that has just come under the finger."""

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
    assert (out["second"], out["next"]) == ([True] * 3, [False] * 2)


def test_what_is_drawn_by_itself_is_not_pressed_before_it_could_be_read():
    assert _out()["drawn"]["itself"] == [True, True, False]


def test_a_button_that_only_begins_to_slide_waits_and_not_one_that_stays_or_has_all_but_come():
    assert _out()["slides"]["midway"] == [False, True, False]


def test_a_list_is_worked_down_at_a_quick_pace_and_a_double_tap_takes_one_row():
    double, quick, slower = _out()["slides"]["down"]
    assert double[:2] == [False, True]
    assert quick == slower == [False, False, False]


def test_a_list_drawn_again_meanwhile_starts_no_new_wait_and_ends_none():
    double, quick = _out()["slides"]["redrawn"]
    assert double[:2] == [False, True]
    assert quick == [False, False, False]


def test_a_key_pressed_afresh_acts_at_once_and_one_held_down_never_until_it_is_let_go():
    assert _out()["keys"] == {"afresh": False, "held": True, "heldLong": True, "again": False}


def test_a_click_with_no_press_of_its_own_is_not_dead_for_good():
    assert _out()["reader"] is False
