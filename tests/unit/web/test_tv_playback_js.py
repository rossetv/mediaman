"""tv.js under node: how a play gets going again by itself, and starts where it should."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "playback", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_plex_out_of_reach_is_tried_again_by_itself_further_apart_for_about_three_minutes() -> None:
    out = _run("unreachable", "down")
    assert "couldn’t reach Plex" in out["trying"] and "Trying again by itself" in out["trying"]
    assert out["asks"] == ["again"] * 6
    gaps = [b - a for a, b in zip([0, *out["times"]], out["times"], strict=False)]
    for gap, wanted in zip(gaps, [5, 10, 20, 40, 40, 40], strict=True):
        assert wanted <= gap <= wanted + 2, gaps
    # Its tries spent, it waits for a press and says so.
    assert "Try again in a moment" in out["then"] and "by itself" not in out["then"]


def test_a_key_pressed_while_plex_is_out_of_reach_stops_the_tries_by_itself() -> None:
    out = _run("unreachable", "key")
    assert out["asks"] == ["again"]
    assert "Try again in a moment" in out["then"] and "by itself" not in out["then"]


def test_an_ask_with_no_answer_is_given_up_before_a_proxy_would_cut_it_off() -> None:
    out = _run("askUnanswered")
    assert out["asked"] == ["again"]
    # mediaman's own deadline comes first: still waiting at 90 s.
    assert out["waiting"] == "Starting"
    assert "isn’t answering" in out["then"]
