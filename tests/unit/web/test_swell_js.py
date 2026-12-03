"""core/swell.js run under node against a fake DOM: the liquid swell an island grows round its items."""

from __future__ import annotations

import json
import subprocess
from itertools import pairwise
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "swell_harness.js"


def _run(scenario: str, **opts) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario, json.dumps(opts)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _peaks(values: list[float]) -> int:
    return sum(
        1 for (a, b), c in zip(pairwise(values), values[2:], strict=False) if b > a and b > c
    )


def test_the_swell_wraps_the_whole_item_the_pointer_is_on() -> None:
    # Items 0-60, 100-260 and 260-300, in a swell 50 tall that rises 5 past each end.
    at = dict(zip(range(-20, 321), _run("aim")["at"], strict=True))
    for p in (0, 30, 60):
        assert at[p] == {"x": 30, "w": 70}
    # Along a wide item it holds on its middle, as wide as all of it.
    for p in (100, 110, 180, 250, 260):
        assert at[p] == {"x": 180, "w": 170}
    for p in (261, 300):
        assert at[p] == {"x": 280, "w": 50}
    # Past the island's ends it stays round the end items.
    assert at[-20] == at[0]
    assert at[320] == at[300]


def test_across_a_gap_the_swell_eases_to_the_next_item_and_never_back() -> None:
    out = _run("aim")
    gap = out["at"][20 + 60 : 20 + 101]
    mids = [a["x"] for a in gap]
    widths = [a["w"] for a in gap]
    assert mids[0] == 30 and mids[-1] == 180
    assert all(b >= a for a, b in pairwise(mids))
    # No pixel of the pointer in the gap moves it by much more than its share of the way.
    assert max(b - a for a, b in pairwise(mids)) < 150 / 40 * 1.5
    assert max(abs(b - a) for a, b in pairwise(widths)) < 100 / 40 * 1.5


def test_a_wide_item_under_the_pointer_is_wrapped_end_to_end_on_the_page() -> None:
    rest = _run("wide")["rest"]
    # The middle item runs 100-260: the drawn swell takes all of it and its rise each side.
    assert abs(rest["mid"] - 180) < 0.1
    assert rest["left"] <= 95.01 and rest["right"] >= 264.99


def test_the_swell_flows_to_a_new_place_with_one_small_overshoot_and_rests() -> None:
    out = _run("move")
    flow = [s["mid"] for s in out["flow"]]
    assert abs(flow[-1] - 280) < 0.1
    # It trails the pointer over several frames rather than jumping there.
    assert flow[0] < 120
    # Past its place once, by little, and never back past it again by as much.
    assert max(flow) - 280 < 250 * 0.08
    # (Pressed against the island's end, the drawn middle may ripple by a fraction of a pixel.)
    assert _peaks([max(m, 280.5) for m in flow]) <= 1
    assert len(out["flow"]) * 1000 / 60 < 900


def test_at_rest_the_swell_asks_for_no_frame() -> None:
    out = _run("move")
    assert out["again"] == 0
    # Once sunk back, it is gone and nothing runs.
    assert not out["sink"][-1]["on"]
    assert out["after"] == 0


def test_a_sunk_swell_takes_no_room_on_the_page() -> None:
    # Round the island (300 by 40) it is only as big as the swell's reach, 6 px each side, so in a
    # scroller it adds nothing to scroll; gone, its layer is nothing wide or tall.
    out = _run("move")
    assert out["flow"][-1]["room"] == ["312.00px", "52.00px"]
    assert out["sink"][-1]["room"] == ["0px", "0px"]


def test_a_flick_presses_against_the_island_s_end_and_never_runs_past_its_rise() -> None:
    out = _run("flick")
    # The island runs 0-300; the swell stands out 5 px past either end at most.
    assert max(s["right"] for s in out["there"]) <= 305.01
    assert min(s["left"] for s in out["back"]) >= -5.01
    assert abs(out["there"][-1]["mid"] - 280) < 0.1


def test_a_mouse_s_swell_leans_with_its_speed_and_the_keyboard_s_does_not() -> None:
    mouse = _run("move")["flow"]
    assert max(abs(s["lean"]) for s in mouse) > 0.05
    keys = _run("keys")["flow"]
    assert abs(keys[-1]["mid"] - 280) < 0.1
    assert all(s["lean"] == 0 for s in keys)


def test_it_rises_out_of_the_island_and_sinks_back_into_it() -> None:
    out = _run("move")
    tall = [s["tall"] for s in out["rise"]]
    # From inside the island (40 tall) to past its edge, over frames.
    assert tall[0] < 40 < tall[-1]
    assert len([t for t in tall if t < 49]) >= 3
    sink = [s["tall"] for s in out["sink"] if s["on"]]
    assert len(sink) >= 3 and sink == sorted(sink, reverse=True)


def test_it_drains_back_into_the_island_about_as_slowly_as_it_rose() -> None:
    out = _run("move")
    # Frames it stands out past the island's edge (40 tall) on its way up, and on its way back.
    rising = next(i for i, s in enumerate(out["rise"]) if s["tall"] >= 49)
    draining = sum(1 for s in out["sink"] if s["on"] and s["tall"] > 40)
    assert draining >= rising * 0.8
    assert draining * 1000 / 60 <= 160


def test_a_lone_pill_s_swell_sinks_back_as_the_same_pill_never_a_narrower_one() -> None:
    out = _run("pill")
    assert out["rise"][-1]["tall"] > 40
    # Standing out past the island's edge (40 tall), it is never narrower than the island (300).
    standing = [s for s in out["sink"] if s["on"] and s["tall"] > 40]
    assert len(standing) >= 3
    assert all(s["right"] - s["left"] >= 300 for s in standing)


def test_a_finger_s_press_lights_its_item_briefly_and_lets_go() -> None:
    out = _run("press")
    assert out["lit"][-1]["on"] and abs(out["lit"][-1]["mid"] - 180) < 0.1
    assert out["wait"] and out["wait"][0] < 400
    assert not out["sink"][-1]["on"]


def test_with_reduced_motion_nothing_swells_and_no_frame_runs_on() -> None:
    out = _run("move", reduced=True)
    for step in ("rise", "flow", "sink"):
        assert len(out[step]) <= 1
        assert not any(s["on"] for s in out[step])
