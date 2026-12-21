"""tv/adapt.js: when an automatic TV stream steps down, climbs back and counts a step as proven."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_adapt_harness.js"

LADDER = [
    {"id": "best", "label": "", "height": 1080, "kbps": 8000},
    {"id": "1080p-5000", "label": "", "height": 1080, "kbps": 5000},
    {"id": "medium", "label": "", "height": 720, "kbps": 4000},
    {"id": "720p-2000", "label": "", "height": 720, "kbps": 2000},
    {"id": "low", "label": "", "height": 480, "kbps": 1500},
]


def adapt(step: str = "best", run: str = "r1", **over) -> dict:
    base = {
        "from": "auto",
        "step": step,
        "run": run,
        "ladder": LADDER,
        "file_kbps": 20000,
        "original_ok": True,
        "hevc": False,
    }
    return {**base, **over}


def go(*steps: dict) -> list[dict]:
    result = run_node(HARNESS, json.dumps(list(steps)), timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def what(out: list[dict]) -> list[tuple]:
    return [(d["what"], d["to"]) for d in out]


def test_no_adapt_payload_decides_nothing() -> None:
    assert go({"start": None}, {"play": 30}, {"stall": 20}) == []


def test_two_speed_stalls_within_a_minute_step_down() -> None:
    out = go({"start": adapt()}, {"play": 10}, {"stall": 2}, {"play": 20}, {"stall": 2})
    assert what(out) == [("down", "1080p-5000")]
    assert out[0]["kbps"] is None


def test_two_speed_stalls_more_than_a_minute_apart_do_not() -> None:
    assert go({"start": adapt()}, {"play": 10}, {"stall": 2}, {"play": 70}, {"stall": 2}) == []


def test_one_long_speed_stall_steps_down() -> None:
    out = go({"start": adapt()}, {"play": 10}, {"stall": 6})
    assert what(out) == [("down", "1080p-5000")]
    assert go({"start": adapt()}, {"play": 10}, {"stall": 5}) == []


def test_a_decision_is_returned_once() -> None:
    assert len(go({"start": adapt()}, {"play": 5}, {"stall": 20})) == 1


def test_stalls_with_buffer_ahead_are_decode_stalls_and_ignored() -> None:
    assert go({"start": adapt()}, {"play": 5}, {"stall": 20, "ahead": 5}) == []


def test_start_up_and_seek_stalls_never_count() -> None:
    assert go({"start": adapt()}, {"stall": 20}) == []
    assert go({"start": adapt()}, {"play": 5}, {"stall": 20, "seeking": True}) == []
    assert go({"start": adapt()}, {"play": 5}, {"restarted": True}, {"stall": 20}) == []
    # once playing again after a seek, stalls count
    out = go({"start": adapt()}, {"play": 5}, {"restarted": True}, {"play": 2}, {"stall": 6})
    assert what(out) == [("down", "1080p-5000")]


def test_down_target_is_the_first_step_that_fits_the_measured_speed() -> None:
    out = go({"start": adapt()}, {"speed": 5000}, {"play": 5}, {"stall": 6})
    # 5000 * 0.8 = 4000: medium fits, 1080p-5000 does not
    assert out[0]["to"] == "medium" and out[0]["kbps"] == 5000


def test_down_target_is_the_lowest_when_nothing_fits_and_the_next_without_an_estimate() -> None:
    assert go({"start": adapt()}, {"speed": 500}, {"play": 5}, {"stall": 6})[0]["to"] == "low"
    assert go({"start": adapt("medium")}, {"play": 5}, {"stall": 6})[0]["to"] == "720p-2000"


def test_down_never_goes_below_the_lowest_step() -> None:
    assert go({"start": adapt("low")}, {"speed": 100}, {"play": 5}, {"stall": 30}) == []


def test_down_from_original_uses_the_whole_ladder() -> None:
    out = go(
        {"start": adapt("original", file_kbps=None, **{"from": "original"})},
        {"speed": 7000},
        {"play": 5},
        {"stall": 6},
    )
    assert out[0]["to"] == "1080p-5000"
    out = go({"start": adapt("original", **{"from": "original"})}, {"play": 5}, {"stall": 6})
    assert out[0]["to"] == "best"


def test_hls_estimate_wins_over_the_native_one() -> None:
    out = go(
        {"start": adapt()},
        {"buffer": 0},
        {"play": 10},
        {"buffer": 100},
        {"speed": 2600},
        {"play": 3},
        {"stall": 6},
    )
    assert out[0]["kbps"] == 2600 and out[0]["to"] == "720p-2000"


def test_native_estimate_is_downloaded_media_over_wall_time() -> None:
    # 2 s segments at 3x the 4000 kbps step: the climb carries 12000 kbps
    out = go(
        {"start": adapt("medium")},
        {"restarted": True},
        {"net": {"secs": 400, "delay": 0, "rate": 3, "seg": 2, "cap": 30}},
    )
    assert what(out) == [("up", "1080p-5000")] and 10000 <= out[0]["kbps"] <= 14000, out


def test_native_estimate_ignores_landings_too_close_together() -> None:
    # one segment landed 4 s before the second stall: too short a span to measure
    out = go(
        {"start": adapt("medium")},
        {"restarted": True},
        {"play": 2, "ahead": 3, "grow": 1, "cap": 5, "sample": True},
        {"stall": 2},
        {"play": 1, "ahead": 1, "sample": True},
        {"stall": 2},
    )
    assert out[0]["kbps"] is None and out[0]["to"] == "720p-2000"


def test_climbs_after_300_clean_seconds_with_enough_speed() -> None:
    out = go({"start": adapt("medium")}, {"speed": 7500}, {"play": 299})
    assert out == []
    out = go({"start": adapt("medium")}, {"speed": 7500}, {"play": 300})
    assert what(out) == [("up", "1080p-5000")] and out[0]["at"] == 300


def test_no_climb_without_headroom_without_an_estimate_or_near_the_end() -> None:
    assert go({"start": adapt("medium")}, {"speed": 7499}, {"play": 400}) == []
    assert go({"start": adapt("medium")}, {"play": 400}) == []
    assert go({"start": adapt("medium")}, {"speed": 9000}, {"play": 400, "left": 119}) == []


def test_a_speed_stall_restarts_the_wait() -> None:
    out = go(
        {"start": adapt("medium")}, {"speed": 9000}, {"play": 200}, {"stall": 2}, {"play": 299}
    )
    assert out == []
    out = go(
        {"start": adapt("medium")}, {"speed": 9000}, {"play": 200}, {"stall": 2}, {"play": 300}
    )
    assert what(out) == [("up", "1080p-5000")]


def test_no_climb_from_the_top_unless_original_is_allowed_and_fast_enough() -> None:
    assert go({"start": adapt("best")}, {"speed": 99999}, {"play": 400}) == []
    own = {"from": "original"}
    assert (
        go({"start": adapt("best", original_ok=False, **own)}, {"speed": 99999}, {"play": 400})
        == []
    )
    assert (
        go({"start": adapt("best", file_kbps=None, **own)}, {"speed": 99999}, {"play": 400}) == []
    )
    assert go({"start": adapt("best", **own)}, {"speed": 29999}, {"play": 400}) == []
    out = go({"start": adapt("best", **own)}, {"speed": 30000}, {"play": 400})
    assert what(out) == [("up", "original")]


def test_original_never_climbs() -> None:
    assert (
        go({"start": adapt("original", **{"from": "original"})}, {"speed": 99999}, {"play": 400})
        == []
    )


def test_a_stall_soon_after_a_climb_goes_straight_back_and_doubles_the_wait() -> None:
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 30},
        {"stall": 2},
    )
    assert what(out) == [("up", "1080p-5000"), ("down", "medium")]
    # the wait is now 600 s, kept across the restart
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 30},
        {"stall": 2},
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 599},
    )
    assert what(out) == [("up", "1080p-5000"), ("down", "medium")]
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 30},
        {"stall": 2},
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 600},
    )
    assert what(out)[-1] == ("up", "1080p-5000")


def test_the_wait_doubles_up_to_an_hour_and_no_further() -> None:
    cycle = [{"start": adapt("medium")}, {"speed": 99999}]
    bad = [{"play": 4000}, {"start": adapt("1080p-5000")}, {"play": 10}, {"stall": 2}]
    steps = []
    for _ in range(6):
        steps += cycle + bad
    out = go(*steps)
    ups = [d for d in out if d["what"] == "up"]
    assert len(ups) == 6
    # 300, 600, 1200, 2400, 3600 (capped), 3600
    waits = [d["at"] for d in ups]
    assert waits == [300, 600, 1200, 2400, 3600, 3600]


def test_a_new_run_starts_over() -> None:
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 30},
        {"stall": 2},
        {"start": adapt("medium", run="r2")},
        {"speed": 9000},
        {"play": 300},
    )
    assert what(out) == [("up", "1080p-5000"), ("down", "medium"), ("up", "1080p-5000")]


def test_a_climb_that_stays_clean_is_proven_once_after_120_seconds() -> None:
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 119},
        {"play": 200},
    )
    assert what(out) == [("up", "1080p-5000"), ("proven", "1080p-5000")]
    assert out[1]["at"] == 120


def test_seek_stalls_during_a_climb_do_not_send_it_back() -> None:
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 20},
        {"stall": 9, "seeking": True},
        {"play": 130},
    )
    assert what(out) == [("up", "1080p-5000"), ("proven", "1080p-5000")]


def test_a_restart_with_the_same_run_keeps_the_stall_free_wait_fresh_but_the_run_state() -> None:
    # a step down restart: the new play begins its own clean count
    out = go(
        {"start": adapt()},
        {"play": 5},
        {"stall": 6},
        {"start": adapt("1080p-5000")},
        {"speed": 99999},
        {"play": 300},
    )
    assert what(out) == [("down", "1080p-5000"), ("up", "best")]


def test_a_proven_step_still_steps_down_on_later_stalls() -> None:
    out = go(
        {"start": adapt("medium")},
        {"speed": 9000},
        {"play": 300},
        {"start": adapt("1080p-5000")},
        {"play": 130},
        {"stall": 2},
        {"play": 20},
        {"stall": 2},
    )
    assert what(out) == [("up", "1080p-5000"), ("proven", "1080p-5000"), ("down", "medium")]


def _net(rate: float, *, delay: int = 0, seg: int = 2, step: str = "medium", secs: int = 500):
    return go(
        {"start": adapt(step)},
        {"restarted": True},
        {"net": {"secs": secs, "delay": delay, "rate": rate, "seg": seg, "cap": 30}},
    )


def test_native_fast_fill_climbs_even_after_a_slow_start() -> None:
    # 4x the 4000 kbps step is 16000: the next step (5000) needs 7500
    for delay in (0, 4, 6):
        assert what(_net(4, delay=delay)) == [("up", "1080p-5000")], delay


def test_native_fast_fill_in_long_segments_climbs() -> None:
    # 8 s and 10 s segments arrive seconds apart; 2.5x is 10000 kbps, above the 7500 needed
    for seg in (8, 10):
        assert what(_net(2.5, seg=seg)) == [("up", "1080p-5000")], seg


def test_native_slow_fill_does_not_climb() -> None:
    # 1.1x is ~4400 kbps: below 1.5 x 5000
    assert _net(1.1) == []


def test_native_down_estimate_follows_a_speed_drop() -> None:
    out = go(
        {"start": adapt("best")},
        {"restarted": True},
        {"net": {"secs": 60, "delay": 0, "rate": 1.5, "seg": 2, "cap": 30}},
        # the connection collapses to 0.5x of 8000 kbps; the buffer drains and the TV stalls
        {"net": {"secs": 80, "delay": 0, "rate": 0.5, "seg": 2, "cap": 30}},
    )
    assert out and (out[0]["what"], out[0]["to"]) == ("down", "720p-2000")
    assert 3000 <= out[0]["kbps"] <= 5000


def test_a_speed_stall_forgets_the_fast_fill() -> None:
    fast = {"net": {"secs": 40, "delay": 0, "rate": 4, "seg": 2, "cap": 30}}
    slow = {"net": {"secs": 300, "delay": 0, "rate": 1.1, "seg": 2, "cap": 30}}
    start = [{"start": adapt("medium")}, {"restarted": True}]
    # without a stall, the early fast fill still allows the climb later
    assert what(go(*start, fast, slow)) == [("up", "1080p-5000")]
    # a speed stall in between wipes it
    stall = {"stall": 2, "ahead": 0}
    assert go(*start, fast, {"play": 5, "ahead": 20, "sample": True}, stall, slow) == []


def _phases(*phases: tuple[float, int], seg: int, skew: float = 0, **start) -> list[dict]:
    """A native stream that downloads at each (rate x playback) for (secs) in turn."""
    net = [
        {"net": {"secs": s, "delay": 0, "rate": r, "seg": seg, "cap": 30, "skew": skew}}
        for r, s in phases
    ]
    return go({"start": adapt(**start)}, {"restarted": True}, *net)


def test_native_long_segments_at_link_speed_do_not_climb_to_original() -> None:
    # 10 s segments arrive one at a time: two of them inside a short window are not 2x the link
    own = {"step": "best", "file_kbps": 8500, "from": "original"}
    assert _phases((1.02, 600), seg=10, **own) == []
    assert _phases((1.05, 600), seg=10, step="medium") == []


def test_native_long_segments_well_above_link_speed_climb() -> None:
    assert what(_phases((2.5, 600), seg=10, step="medium")) == [("up", "1080p-5000")]


def test_native_collapse_steps_down_to_a_step_that_fits() -> None:
    # after a fast start the link falls to 0.3x or 0.7x of the 8000 kbps step
    for seg in (6, 10):
        out = _phases((2, 60), (0.3, 200), seg=seg)
        assert what(out) == [("down", "low")], seg
        assert 1800 <= out[0]["kbps"] <= 2600, (seg, out)
    out = _phases((2, 60), (0.7, 300), seg=6)
    assert what(out) == [("down", "medium")]
    assert 4800 <= out[0]["kbps"] <= 6000, out


def test_native_rate_is_still_known_after_a_stall_that_drained_the_buffer() -> None:
    # 0.6x of 8000 kbps: each 6 s segment plays out to a dry stall before the next lands
    out = _phases((0.6, 200), seg=6)
    assert what(out) == [("down", "720p-2000")] and 4300 <= out[0]["kbps"] <= 5300, out


def test_native_media_held_at_a_restart_is_no_download() -> None:
    # sought inside what was held: 20 s in hand, then nothing more comes before it runs dry
    out = go(
        {"start": adapt()},
        {"restarted": True},
        {"play": 20, "ahead": 20, "grow": -1, "cap": 20, "sample": True},
        {"stall": 6, "ahead": 0},
    )
    assert out[0]["kbps"] is None and out[0]["to"] == "1080p-5000"


def test_native_played_count_slipping_as_the_picture_stops_is_no_landing() -> None:
    # half a second counted at each dry stall, between real segments 20 s apart
    out = _phases((2, 60), (0.3, 200), seg=6, skew=0.5)
    assert what(out) == [("down", "low")] and 1800 <= out[0]["kbps"] <= 2600, out
