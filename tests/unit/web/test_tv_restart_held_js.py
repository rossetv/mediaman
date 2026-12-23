"""tv.js under node: a film goes on from what the TV holds of it as mediaman restarts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(how: str):
    result = run_node(
        HARNESS, "adapting", "restartHeld", how, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["errors"] == []
    return out


@pytest.mark.parametrize("how", ["on", "error"])
def test_a_restart_plays_on_what_the_tv_holds_and_loads_the_new_stream_where_that_ends(
    how: str,
) -> None:
    out = _run(how)
    # 20 s were held: all but the last moments are played, and nothing of the film is skipped.
    assert out["waited"] >= 16 and 0 <= out["held"] <= 3, out
    # mediaman hears of its own play meanwhile, no controls show, and the last picture is held
    # over the change of streams.
    assert out["reported"] == "playing"
    assert not out["controls"] and "on" in out["picture"], out


def test_a_film_that_freezes_on_what_it_holds_loads_the_new_stream_at_once() -> None:
    assert 3 <= _run("stuck")["waited"] <= 6


def test_a_seek_past_what_is_held_loads_the_new_stream_there() -> None:
    out = _run("seek")
    assert out["loadedAt"] == 900 and out["waited"] <= 6, out


def test_a_change_made_on_a_phone_does_not_wait_for_what_is_held() -> None:
    assert _run("picked")["waited"] <= 2
