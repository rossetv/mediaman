"""tv.js under node: a text subtitle the TV draws over the picture, read in windows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_subtitles_harness.js"
VTT = "/api/cast/t/subtitles/31.vtt?from="


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_tv_says_it_draws_and_reads_the_window_it_plays_in_then_the_next_and_after_a_seek():
    out = _run("windows")

    assert out["told"] is True
    assert out["first"] == [VTT + "0", VTT + "300"]
    assert out["cues"] == [[1, "At 0."], [301, "At 300."]]
    assert (out["mode"], out["label"]) == ("showing", "English")
    assert out["after"] == [VTT + "1800", VTT + "2100"]
    assert out["count"] == 4


def test_a_busy_server_is_asked_again_after_the_wait_it_names():
    out = _run("busy")

    assert out["soon"] == 1
    assert out["later"] == [VTT + "0", VTT + "0", VTT + "300"]
    assert out["count"] == 2


def test_a_subtitle_the_server_cannot_read_has_the_play_asked_for_again_once():
    out = _run("unreadable")

    assert out["asks"] == [{"play_id": "p1", "what": "again", "paused": False}]
    assert (out["mode"], out["vtt"]) == ("disabled", 1)


@pytest.mark.parametrize("how", ["burned", "old"])
def test_a_subtitle_burned_in_or_from_a_server_that_draws_none_is_not_drawn(how):
    assert _run("burned", how) == {"vtt": 0, "tracks": 0}


def test_another_subtitle_of_the_same_play_is_drawn_without_loading_the_video_again():
    out = _run("swapped")

    assert out["loads"] == 0
    assert out["other"]["asked"] == ["/api/cast/t/subtitles/32.vtt"]
    assert out["other"]["shown"] == [["English", "disabled"], ["Français", "showing"]]
    assert out["off"] == [["English", "disabled"], ["Français", "disabled"]]
