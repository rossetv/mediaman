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


def test_two_speed_stalls_more_than_a_minute_apart_do_not() -> None:
    assert go({"start": adapt()}, {"play": 10}, {"stall": 2}, {"play": 70}, {"stall": 2}) == []


def test_one_long_speed_stall_steps_down() -> None:
    assert what(go({"start": adapt()}, {"play": 10}, {"stall": 6}))[0][0] == "down"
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
    assert what(out)[0][0] == "down"


def test_down_target_is_the_first_step_that_fits_the_measured_speed() -> None:
    out = go({"start": adapt()}, {"speed": 5000}, {"play": 5}, {"stall": 6})
    # 5000 * 0.8 = 4000: medium fits, 1080p-5000 does not
    assert out[0]["to"] == "medium" and out[0]["kbps"] == 5000


def test_down_target_is_the_lowest_when_nothing_fits_and_the_next_without_an_estimate() -> None:
    assert go({"start": adapt()}, {"speed": 500}, {"play": 5}, {"stall": 6})[0]["to"] == "low"
    # under six seconds since the restart: no estimate yet
    out = go(
        {"start": adapt("medium")},
        {"restarted": True},
        {"play": 1},
        {"stall": 2},
        {"play": 1},
        {"stall": 2},
    )
    assert out[0]["kbps"] is None and out[0]["to"] == "720p-2000"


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
    # an Original of unknown bitrate has no native estimate: the top converted step
    out = go(
        {"start": adapt("original", file_kbps=None, **{"from": "original"})},
        {"play": 5},
        {"stall": 6},
    )
    assert out[0]["to"] == "best" and out[0]["kbps"] is None


def test_hls_estimate_wins_over_the_native_one() -> None:
    out = go({"start": adapt()}, {"play": 10}, {"speed": 2600}, {"play": 3}, {"stall": 6})
    assert out[0]["kbps"] == 2600 and out[0]["to"] == "720p-2000"


def test_a_dead_link_drops_to_the_lowest_step() -> None:
    # 10 s in hand runs out and nothing more comes
    out = go({"start": adapt()}, {"play": 10, "ahead": 10, "grow": -1, "cap": 10}, {"stall": 8})
    assert what(out) == [("down", "low")] and out[0]["kbps"] == 0


def test_a_link_drop_with_only_short_freezes_steps_down_to_a_step_that_fits() -> None:
    # 1 s segments at 0.7x of 8000 kbps: the picture keeps freezing for under a second
    out = go(
        {"start": adapt()},
        {"restarted": True},
        {"net": {"secs": 60, "delay": 0, "rate": 2, "seg": 1, "cap": 30}},
        {"net": {"secs": 120, "delay": 0, "rate": 0.7, "seg": 1, "cap": 30}},
    )
    assert what(out) == [("down", "medium")] and 4800 <= out[0]["kbps"] <= 6400, out


def test_a_native_collapse_in_long_segments_skips_steps_on_the_way_down() -> None:
    # 6 s segments come one at a time, so the 15 s measure reads 0.4x or 0: either is well down
    out = go(
        {"start": adapt()},
        {"restarted": True},
        {"net": {"secs": 60, "delay": 0, "rate": 2, "seg": 6, "cap": 30}},
        {"net": {"secs": 200, "delay": 0, "rate": 0.3, "seg": 6, "cap": 30}},
    )
    assert what(out) in ([("down", "low")], [("down", "720p-2000")]), out
    assert out[0]["kbps"] <= 3300, out


def test_an_empty_buffer_report_measures_the_picture_moving_over_wall_time() -> None:
    # 0.75 s of picture each second: 6000 kbps of 8000
    out = go({"start": adapt()}, {"stutter": 60, "freeze": 0.25, "ahead": 0})
    assert what(out) == [("down", "medium")] and out[0]["kbps"] == 6000, out


def test_a_buffer_reported_as_the_whole_film_still_steps_down_on_stalls_and_freezes() -> None:
    whole = {"start": adapt()}, {"play": 30, "buffered": 3000}
    assert what(go(*whole, {"stall": 20, "ahead": 2900}))[0][0] == "down"
    out = go(*whole, {"stutter": 60, "freeze": 0.25, "ahead": 2900})
    assert what(out)[0][0] == "down"


def test_a_buffer_reaching_the_end_of_the_film_is_no_buffer_ahead() -> None:
    assert go({"start": adapt()}, {"play": 30}, {"stall": 20, "ahead": 90}) == []
    out = go({"start": adapt()}, {"play": 30}, {"stall": 20, "ahead": 90, "left": 90})
    assert what(out)[0][0] == "down"


def test_an_hls_buffer_reaching_the_end_of_the_film_is_real() -> None:
    end = [{"play": 20, "ahead": 30, "left": 30}, {"stall": 20, "ahead": 30, "left": 30}]
    out = go({"start": adapt()}, {"speed": 0}, {"play": 40, "ahead": 30}, *end)
    assert out == []


def test_a_buffer_turning_unknown_measures_the_speed_afresh() -> None:
    # without fresh readings the held media reads flat and the speed 0
    end = [{"play": 20, "ahead": 30, "left": 30}, {"stall": 6, "ahead": 30, "left": 30}]
    out = go({"start": adapt()}, {"play": 40, "ahead": 30}, *end)
    assert what(out)[0][0] == "down" and out[0]["kbps"] >= 2500, out
    out = go(
        {"start": adapt()},
        {"play": 60, "ahead": 10, "grow": 3, "cap": 200},
        {"stall": 6, "ahead": 200},
    )
    assert what(out)[0][0] == "down" and out[0]["kbps"] >= 2500, out


def test_repeated_short_freezes_step_down_within_a_minute() -> None:
    out = go({"start": adapt()}, {"play": 30}, {"stutter": 60, "freeze": 0.25})
    assert what(out)[0][0] == "down" and out[0]["at"] <= 30 + 60, out


def test_one_short_hiccup_a_pause_or_a_seek_is_no_stall() -> None:
    # little in hand throughout, as when short freezes are the connection's
    low = {"ahead": 1}
    hiccup = go(
        {"start": adapt()},
        {"play": 30, **low},
        {"stutter": 1, "freeze": 1},
        {"play": 25, **low},
        {"stutter": 1, "freeze": 1},
        {"play": 60, **low},
    )
    paused = go(
        {"start": adapt()},
        {"play": 30, **low},
        {"play": 20, "paused": True, **low},
        {"play": 60, **low},
    )
    back = go({"start": adapt()}, {"play": 60, **low}, {"seek": -40}, {"play": 60, **low})
    assert hiccup == paused == back == []


def test_a_short_freeze_after_a_stall_does_not_add_the_stall_to_the_freeze() -> None:
    low = {"ahead": 1}
    out = go(
        {"start": adapt()},
        {"play": 10, **low},
        {"stall": 2},
        {"play": 10, **low},
        {"stutter": 1, "freeze": 1},
        {"play": 30, **low},
    )
    assert out == []


def test_short_freezes_count_only_within_thirty_seconds_of_each_other() -> None:
    low = {"ahead": 1}
    hiccup = [{"stutter": 1, "freeze": 1}]
    out = go(
        {"start": adapt()},
        {"play": 30, **low},
        *hiccup,
        {"play": 40, **low},
        *hiccup,
        {"play": 40, **low},
        *hiccup,
        {"play": 20, **low},
        {"stall": 2},
    )
    assert out == []


def test_climbs_after_300_clean_seconds_with_enough_speed() -> None:
    out = go({"start": adapt("medium")}, {"speed": 7500}, {"play": 299})
    assert out == []
    out = go({"start": adapt("medium")}, {"speed": 7500}, {"play": 300})
    assert what(out) == [("up", "1080p-5000")] and out[0]["at"] == 300


def test_without_an_estimate_the_climb_is_a_try() -> None:
    out = go({"start": adapt("medium")}, {"play": 300})
    assert what(out) == [("up", "1080p-5000")] and out[0]["kbps"] is None


def test_no_climb_without_headroom_or_near_the_end() -> None:
    assert go({"start": adapt("medium")}, {"speed": 7499}, {"play": 400}) == []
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
    # with no estimate, back to Original is a try
    out = go({"start": adapt("best", **own)}, {"play": 400})
    assert what(out) == [("up", "original")] and out[0]["kbps"] is None


def test_original_never_climbs() -> None:
    assert (
        go({"start": adapt("original", **{"from": "original"})}, {"speed": 99999}, {"play": 400})
        == []
    )


CLIMB = [{"start": adapt("medium")}, {"play": 300}, {"start": adapt("1080p-5000")}]


def test_a_stall_soon_after_a_climb_goes_straight_back_and_doubles_the_wait() -> None:
    out = go(*CLIMB, {"play": 30}, {"stall": 2})
    assert what(out) == [("up", "1080p-5000"), ("down", "medium")]
    again = [{"start": adapt("medium")}]
    assert what(go(*CLIMB, {"play": 30}, {"stall": 2}, *again, {"play": 599}))[-1][0] == "down"
    assert what(go(*CLIMB, {"play": 30}, {"stall": 2}, *again, {"play": 600}))[-1] == (
        "up",
        "1080p-5000",
    )


def test_a_stall_during_a_climb_goes_back_whatever_is_buffered() -> None:
    out = go(*CLIMB, {"play": 30}, {"stall": 2, "ahead": 20})
    assert what(out) == [("up", "1080p-5000"), ("down", "medium")]


def test_short_freezes_during_a_climb_send_it_back_and_it_is_never_proven() -> None:
    out = go(*CLIMB, {"play": 10}, {"stutter": 200, "freeze": 0.25, "ahead": 20}, {"stored": True})
    assert what(out) == [("up", "1080p-5000"), ("down", "medium"), ("stored", "600")]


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


def test_the_wait_is_kept_by_the_tv_across_plays() -> None:
    failed = [*CLIMB, {"play": 30}, {"stall": 2}]
    later = [{"start": adapt("medium", run="r2")}, {"play": 599}]
    assert what(go(*failed, *later))[-1][0] == "down"
    assert what(go(*failed, *later, {"play": 1}))[-1] == ("up", "1080p-5000")
    # what the TV holds is read when a play starts, as on a page loaded anew
    out = go(
        {"storage": {"mediaman.tv.upAfter": "1200"}}, {"start": adapt("medium")}, {"play": 1199}
    )
    assert out == []
    out = go(
        {"storage": {"mediaman.tv.upAfter": "1200"}}, {"start": adapt("medium")}, {"play": 1200}
    )
    assert what(out) == [("up", "1080p-5000")]


def test_a_stored_wait_that_cannot_be_overwritten_is_dropped() -> None:
    out = go(
        {"storage": {"mediaman.tv.upAfter": "3600"}, "readonly": True},
        {"start": adapt("medium")},
        {"play": 3600},
        {"start": adapt("1080p-5000")},
        {"play": 30},
        {"stall": 2},
        {"start": adapt("medium", run="r2")},
        {"play": 300},
    )
    assert [d["what"] for d in out] == ["up", "down", "up"]


def test_storage_that_fails_waits_five_minutes_each_play() -> None:
    failed = [{"storage": "throw"}, *CLIMB, {"play": 30}, {"stall": 2}]
    out = go(*failed, {"start": adapt("medium", run="r2")}, {"play": 300})
    assert what(out) == [("up", "1080p-5000"), ("down", "medium"), ("up", "1080p-5000")]


def test_a_climb_that_stays_clean_is_proven_once_after_120_seconds() -> None:
    out = go(*CLIMB, {"play": 119}, {"play": 100})
    assert what(out) == [("up", "1080p-5000"), ("proven", "1080p-5000")]
    assert out[1]["at"] == 120


def test_a_climb_kept_ten_minutes_sets_the_wait_back_to_five_minutes() -> None:
    climb = [
        {"storage": {"mediaman.tv.upAfter": "2400"}},
        {"start": adapt("medium")},
        {"play": 2400},
        {"start": adapt("1080p-5000")},
    ]
    out = go(*climb, {"play": 599}, {"stored": True})
    assert what(out) == [("up", "1080p-5000"), ("proven", "1080p-5000"), ("stored", "2400")]
    assert what(go(*climb, {"play": 600}, {"stored": True}))[-1] == ("stored", "300")


def test_a_step_down_within_ten_minutes_of_a_proven_climb_doubles_the_wait() -> None:
    out = go(
        {"storage": {"mediaman.tv.upAfter": "600"}},
        {"start": adapt("medium")},
        {"play": 600},
        {"start": adapt("1080p-5000")},
        {"play": 300},
        {"stall": 6},
        {"stored": True},
    )
    assert [d["what"] for d in out] == ["up", "proven", "down", "stored"]
    assert out[-1]["to"] == "1200"


def test_a_pause_during_a_climb_is_not_taken_for_freezes() -> None:
    out = go(*CLIMB, {"play": 30}, {"play": 20, "paused": True}, {"play": 130})
    assert what(out) == [("up", "1080p-5000"), ("proven", "1080p-5000")]


def test_seek_stalls_during_a_climb_do_not_send_it_back() -> None:
    out = go(*CLIMB, {"play": 20}, {"stall": 9, "seeking": True}, {"play": 130})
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
    assert what(out)[0][0] == "down" and what(out)[1] == ("up", "best")


def test_a_proven_step_still_steps_down_on_later_stalls() -> None:
    out = go(*CLIMB, {"play": 130}, {"stall": 2}, {"play": 20}, {"stall": 2})
    assert what(out)[:2] == [("up", "1080p-5000"), ("proven", "1080p-5000")]
    assert [d["what"] for d in out[2:]] == ["down"]


def downs(out: list[dict]) -> int:
    return sum(d["what"] == "down" for d in out)


def test_a_step_down_the_server_did_not_take_is_asked_again_after_a_wait() -> None:
    refused = [{"start": adapt()}, {"play": 5}, {"answers": "refuse"}]
    # Not at once: the wait after the first no is ten seconds.
    assert downs(go(*refused, {"stall": 9})) == 1
    assert downs(go(*refused, {"stall": 9}, {"stall": 9})) == 2
    assert downs(go({"start": adapt()}, {"play": 5}, {"stall": 100})) == 1


def test_the_wait_after_each_no_doubles_and_stops_growing_at_two_minutes() -> None:
    refused = [{"start": adapt()}, {"play": 5}, {"answers": "refuse"}]
    # Asked at 6, 16, 36, 76 s into the stall, the gaps doubling.
    assert downs(go(*refused, {"stall": 100})) == 4
    # Then 156, 276, 396, 516: the gap stays at 120 s.
    assert downs(go(*refused, {"stall": 600})) == 8


def test_a_step_up_the_server_did_not_take_is_asked_again_after_a_wait() -> None:
    refused = [{"start": adapt("medium")}, {"answers": "refuse"}]
    assert [d["what"] for d in go(*refused, {"play": 309})] == ["up"]
    assert [d["what"] for d in go(*refused, {"play": 310})] == ["up", "up"]


def test_a_no_because_the_play_does_not_adapt_ends_the_asking_for_good() -> None:
    assert downs(go({"start": adapt()}, {"play": 5}, {"answers": "final"}, {"stall": 600})) == 1
    out = go({"start": adapt("medium")}, {"answers": "final"}, {"play": 3000})
    assert [d["what"] for d in out] == ["up"]


def test_a_fresh_play_starts_asking_without_any_wait_left_from_a_no() -> None:
    out = go(
        {"start": adapt()},
        {"play": 5},
        {"answers": "refuse"},
        {"stall": 6},
        {"start": adapt(run="r2")},
        {"play": 5},
        {"stall": 6},
    )
    assert downs(out) == 2


def test_the_wait_before_the_next_climb_doubles_only_once_the_step_down_is_taken() -> None:
    refused = [*CLIMB, {"play": 30}, {"answers": "refuse"}, {"stall": 2}, {"stored": True}]
    assert what(go(*refused)) == [("up", "1080p-5000"), ("down", "medium"), ("stored", None)]
    taken = [*refused, {"answers": "accept"}, {"stall": 15}, {"stored": True}]
    assert what(go(*taken))[-1] == ("stored", "600")


def test_the_wait_doubles_when_the_answer_lands_after_the_restart() -> None:
    out = go(
        *CLIMB,
        {"play": 30},
        {"answers": "none"},
        {"stall": 2},
        {"start": adapt("medium")},
        {"accept": "down"},
        {"stored": True},
    )
    assert what(out)[-1] == ("stored", "600")


def test_a_step_down_from_a_proven_climb_doubles_the_wait_only_once_taken() -> None:
    proven = [
        {"storage": {"mediaman.tv.upAfter": "600"}},
        {"start": adapt("medium")},
        {"play": 600},
        {"start": adapt("1080p-5000")},
        {"play": 300},
        {"answers": "refuse"},
        {"stall": 6},
        {"stored": True},
    ]
    assert what(go(*proven))[-1] == ("stored", "600")
    assert what(go(*proven, {"answers": "accept"}, {"stall": 15}, {"stored": True}))[-1] == (
        "stored",
        "1200",
    )
