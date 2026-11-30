"""tv.js under node: a film whose stream fails as it waits on the network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("film", ["ok", "plain"])
def test_a_stream_lost_in_a_wait_is_started_again_from_its_place_and_its_format_not_kept(
    film,
) -> None:
    out = _run("waitFails", film)
    assert out["kept"] is None
    assert "error" not in out["reports"]
    # Asked once, playing on from where it was, with nothing said of what this TV decodes.
    assert out["asked"] == [{"play_id": "p1", "what": "again", "paused": False}]
    assert 100 <= out["start"] < 102 and out["src"]
    assert out["waiting"] == out["says"] == "Waiting for the network"


def test_a_stream_lost_in_a_wait_that_cannot_reach_plex_says_so() -> None:
    out = _run("waitFails", "unreachable")
    assert "error" not in out["reports"] and out["kept"] is None
    assert "couldn’t reach Plex" in out["says"] and "open the picture" not in out["says"]


def test_a_wait_with_plex_out_of_reach_says_so_and_goes_on_trying_until_it_starts() -> None:
    out = _run("waitFails", "down")
    assert out["down"].startswith("mediaman couldn’t reach Plex")
    assert "Trying again by itself" in out["down"]
    assert (out["again"], out["back"]) == (2, 3)
    assert "error" not in out["reports"] and out["src"]
    assert out["says"].startswith("Waiting for the network")
