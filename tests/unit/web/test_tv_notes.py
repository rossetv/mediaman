"""The TV player's notes over the film: how long each stays, and what gives way to what."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node
from tests.unit.web._css import style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def test_the_note_that_reduce_loud_sounds_is_not_working_stays_long_enough_to_read() -> None:
    result = run_node(HARNESS, "loudKept", node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"came": True, "later": True, "after": False}


def test_the_paused_chip_gives_way_to_the_seek_bubble() -> None:
    seeking = style(".ov.paused.seeking .pz > div", "tv.css")
    assert seeking["opacity"] == "0" and seeking["visibility"] == "hidden"
    still = style(".ov.paused.seeking .pz > div", "tv.css", "(prefers-reduced-motion: reduce)")
    assert still["transition"] == "none"


def test_a_server_that_cannot_reduce_loud_sounds_puts_no_note_over_each_film() -> None:
    result = run_node(
        HARNESS, "loudBroken", "unavailable", "no", node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert (out["first"]["shown"], out["polled"], out["again"]) == (False, 0, 0)


def test_a_stream_this_server_could_not_level_is_said_once_like_a_failed_one() -> None:
    result = run_node(
        HARNESS, "loudBroken", "unavailable", node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert (out["first"]["shown"], out["polled"], out["again"]) == (True, 1, 2)
