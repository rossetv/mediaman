"""The label of a fold (core/dom.js) swaps with its state, run under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "dom_fold_harness.js"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_fold_s_label_swaps_at_the_press_not_when_the_animation_ends() -> None:
    assert _run("pressed") == {
        "opening": "Fewer settings",
        "shutting": "More settings",
        "stillOpen": True,
        "shut": "More settings",
        "open": False,
    }


def test_a_fold_s_label_swaps_under_reduced_motion_too() -> None:
    assert _run("reduced") == {"opening": "Fewer settings", "shutting": "More settings"}


def test_a_fold_opened_by_script_reads_as_open() -> None:
    assert _run("script") == {"words": "Fewer settings"}


def test_a_fold_opened_by_script_while_it_shuts_ends_open() -> None:
    assert _run("refusedWhileShutting") == {
        "shutting": "More settings",
        "open": True,
        "words": "Fewer settings",
        "shutCls": False,
    }
