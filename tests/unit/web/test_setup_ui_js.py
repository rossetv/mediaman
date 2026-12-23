"""What every part of setup is built on (static/js/setup/ui.js), driven with a made-up part."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_ui_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_keyboard_parked_on_a_row_while_it_reads_goes_on_to_what_was_read():
    assert _out()["onward"] == ["Use these", "elsewhere"]


def test_outside_a_row_a_stage_with_nothing_to_press_keeps_the_keyboard_on_its_heading():
    assert _out()["heading"] == ["Choose one", "-1"]


def test_a_part_opens_at_its_start_stage_and_a_button_takes_it_to_another():
    assert (_out()["first"], _out()["second"]) == ("ask", "done")


def test_a_refusal_is_said_under_the_field_and_what_was_typed_stays_until_it_is_edited():
    assert _out()["refused"] == {"kept": "typed", "invalid": "true", "help": "Not that one."}
    assert _out()["cleared"] == {"invalid": None, "help": ""}


def test_a_stage_left_behind_hears_of_nothing_more():
    seen = _out()["seen"]
    assert seen["watched"] == [1, 2]
    assert seen["ran"] == []
    assert seen["late"] == [True]
    assert _out()["stale"] is False


def test_a_part_that_is_connected_tells_the_page_and_its_row_shuts():
    assert _out()["seen"]["done"] == [["plex", "Connected"]]
    assert _out()["shut"] == {"open": False, "expanded": "false"}


def test_a_button_held_off_at_work_gets_the_keyboard_back_unless_the_person_moved_on():
    assert _out()["focus"] == {"lost": True, "movedOn": False}


def test_with_its_first_button_off_a_stage_hands_the_keyboard_to_the_rows_heading():
    assert _out()["offButton"] is True
