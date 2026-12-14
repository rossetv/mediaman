"""Up and Down in a wrapped row of chips with two equally near, and presses that come faster than
the frames (static/js/tv/focus.js), under node."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_focus_harness.js"


def _run(scenario: str) -> str:
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("scenario", "lands_on"),
    [
        ("upEqual", "S10"),
        ("upSubPixel", "S10"),
        ("downEqual", "S10"),
        ("upClearlyRight", "S11"),
        ("upClearlyLeft", "S10"),
    ],
)
def test_two_chips_equally_near_give_the_left_one_and_a_clearly_nearer_one_still_wins(
    scenario: str, lands_on: str
) -> None:
    assert _run(scenario) == lands_on


@pytest.mark.parametrize(
    ("scenario", "lands_on", "pressed"),
    [
        ("threeRightsInAFrame", "D", []),
        ("rightLeftRightInAFrame", "C", []),
        ("okAfterTwoRightsInAFrame", "C", ["C"]),
    ],
)
def test_presses_faster_than_the_frames_each_move_and_ok_presses_where_they_took_the_focus(
    scenario: str, lands_on: str, pressed: list[str]
) -> None:
    assert _run(scenario) == {"at": lands_on, "clicked": pressed}


@pytest.mark.parametrize(
    ("scenario", "lands_on"),
    [
        # A key held through a slow frame moves once and once more for its repeats, not once each.
        ("heldRightInAFrame", "C"),
        # Each press of its own still moves, and the repeats among them count once.
        ("rightsAndARepeatInAFrame", "E"),
        # Presses not yet moved when the screen changes do not move on the new one.
        ("rightsBeforeAScreenChange", "A"),
    ],
)
def test_a_held_key_moves_at_most_once_more_a_frame_and_a_new_screen_drops_what_waits(
    scenario: str, lands_on: str
) -> None:
    assert _run(scenario) == {"at": lands_on, "clicked": []}
