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


def test_the_second_tap_of_a_double_tap_is_too_soon_on_a_button_just_drawn_and_a_later_one_is_not():
    assert _out()["drawn"] == {
        "second": [True, True, True],
        "meant": False,
        "notPlaced": False,
        "elsewhere": False,
    }


def test_a_button_that_slid_under_the_finger_waits_and_one_that_stayed_where_it_was_does_not():
    out = _out()["slides"]
    assert out["midway"] == [False, True]
    assert out["after"] == [False, True]
    assert (out["later"], out["added"]) == (False, False)


def test_a_key_pressed_afresh_acts_at_once_and_one_held_down_never_until_it_is_let_go():
    assert _out()["keys"] == {"afresh": False, "held": True, "heldLong": True, "again": False}


def test_a_click_with_no_press_of_its_own_is_not_dead_for_good():
    assert _out()["reader"] is False
