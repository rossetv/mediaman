"""tv.js under node: a stream that never starts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_start_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("how", ["back", "stop", "app"])
def test_back_or_stop_while_a_film_is_starting_stops_it(how) -> None:
    out = _run("stopWhileStarting", how)
    assert "is starting it" in out["starting"]
    assert out["asks"] == ["stop"]
    assert "is starting it" not in out["then"]


def test_a_start_that_takes_long_offers_stop_and_ok_stops_it() -> None:
    out = _run("slowStart")
    assert out["early"]["buttons"] == []
    assert out["late"]["buttons"] == ["Stop"]
    assert out["asks"] == ["stop"]


def test_a_stream_that_never_starts_is_given_up_on_within_about_two_minutes() -> None:
    out = _run("neverStarts")
    assert out["gaveUp"] is not None and out["gaveUp"] <= 125
    assert out["error"] == "not_coming"
    assert "didn&rsquo;t start" in out["says"] and out["buttons"] == ["Try again", "Back"]
