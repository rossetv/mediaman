"""tv.js under node: an automatic stream steps down when it stalls for want of speed, and only then."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "adapting", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_stalled_automatic_play_asks_for_the_next_step_down_within_six_seconds() -> None:
    out = _run("stall", "auto")
    assert [s["what"] for s in out["steps"]] == ["down"]
    assert out["steps"][0]["to"] in {"1080p-5000", "medium", "720p-2000", "low"}
    assert out["steps"][0]["play_id"] == "p1"


def test_repeated_short_freezes_of_an_automatic_play_step_it_down() -> None:
    assert [s["what"] for s in _run("stutter", "auto")["steps"]] == ["down"]
    assert _run("stutter", "null")["steps"] == []


def test_a_hand_picked_play_never_steps() -> None:
    assert _run("stall", "null")["steps"] == []


def test_a_stall_after_a_seek_is_not_the_connections_nor_the_copys() -> None:
    out = _run("copyStalls", "seek")
    assert out["steps"] == [] and out["asks"] == []


def test_a_stall_with_the_picture_held_still_converts_the_copy() -> None:
    out = _run("copyStalls", "held")
    assert out["steps"] == [] and "again" in out["asks"]


def test_stalls_with_nothing_held_step_down_and_do_not_convert_the_copy() -> None:
    out = _run("copyStalls", "speed")
    assert [s["what"] for s in out["steps"]] == ["down"]
    assert "again" not in out["asks"]


@pytest.mark.parametrize("how", ["blank", "error"])
def test_an_hevc_stream_with_no_picture_goes_back_to_h264_once(how: str) -> None:
    steps = _run("hevc", how)["steps"]
    assert [(s["what"], s["to"]) for s in steps] == [("nohevc", "best")]


def test_an_hevc_stream_that_shows_a_picture_is_left_alone() -> None:
    assert _run("hevc", "fine")["steps"] == []


def test_a_hand_picked_hevc_stream_goes_back_to_h264_too() -> None:
    steps = _run("hevcPicked")["steps"]
    assert [(s["what"], s["to"]) for s in steps] == [("nohevc", "best")]


def test_an_hevc_answer_that_is_a_no_leaves_the_stream_to_the_usual_mending() -> None:
    for how in ("409", "none"):
        out = _run("hevcAnswered", how)
        assert [s["what"] for s in out["steps"]] == ["nohevc"], how
        assert out["mended"], how


def test_an_hevc_answer_that_is_a_yes_leaves_the_mending_to_the_server() -> None:
    out = _run("hevcAnswered", "ok")
    assert not out["mended"]


def test_a_fatal_media_error_on_an_hevc_play_whose_nohevc_is_refused_is_mended() -> None:
    out = _run("hevcRefused", "media")
    assert [s["what"] for s in out["steps"]] == ["nohevc"]
    assert out["mended"]


def test_a_hand_picked_hevc_play_with_no_picture_whose_nohevc_is_refused_is_mended_once() -> None:
    out = _run("hevcRefused", "picked")
    assert [(s["what"], s["to"]) for s in out["steps"]] == [("nohevc", "best")]
    assert out["mended"] > 0


def test_an_error_the_tick_sees_first_is_mended_once_when_nohevc_is_refused() -> None:
    out = _run("hevcRefused", "tick")
    assert [s["what"] for s in out["steps"]] == ["nohevc"]
    # The same single mend as when the error event is the one that comes first.
    assert out["mended"] == _run("hevcRefused", "event")["mended"] > 0


def test_an_errored_video_that_is_also_stalled_is_not_stepped_down() -> None:
    assert _run("stallErrored")["steps"] == []
