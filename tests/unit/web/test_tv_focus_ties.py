"""Up and Down in a wrapped row of chips with two equally near (static/js/tv/focus.js), under node."""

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
