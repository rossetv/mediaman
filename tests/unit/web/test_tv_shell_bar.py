"""The TV app's top bar and pointer tip (static/js/tv/shell.js), run beside the real tv.js under
node, against a fake TV browser."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_shell_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("typed", ["", "1"])
@pytest.mark.parametrize("code", ["27", "8", "461", "10009"])
def test_back_from_search_leaves_the_focus_drawn_on_its_tab_and_down_goes_on_to_home(
    code, typed
) -> None:
    out = _run("backFromSearch", code, typed)
    assert out["onSearch"] == "search"
    assert out["back"] == {"top": "home", "focused": "tva-search", "drawn": True, "lit": False}
    assert out["down"] == "h1"
    assert out["errors"] == []


def test_a_new_screen_opened_while_the_tip_is_new_leaves_it_up_and_one_after_puts_it_away() -> None:
    out = _run("tipCarried")
    assert out["shown"] == 1
    assert out["early"] == {"top": "detail", "tips": 1}
    assert out["later"] == {"top": "home", "tips": 0}
    assert out["errors"] == []


def test_the_tip_comes_back_at_a_cold_open_only_until_it_has_been_read() -> None:
    # Put away by a toast before it is read, it comes at the next open; once read through, no
    # session after it shows it, nor does an arrow key bring it.
    assert _run("tipColdOpens") == {"seen": [1, 0, 1, 0, 0]}


def test_a_wheel_turn_or_an_arrow_key_never_brings_the_tip_and_a_pointers_move_does() -> None:
    # An arrow, a sideways and an upright wheel turn, then a pointer's move.
    assert _run("tipWheel") == {"seen": [0, 0, 0, 1], "errors": []}


def test_a_tv_that_put_the_old_tip_away_shows_the_corrected_one_once_more() -> None:
    assert _run("tipWheel", "old") == {"seen": [0, 0, 0, 1], "errors": []}


def test_a_pointer_resting_at_a_screens_foot_keeps_scrolling_it_until_it_hides() -> None:
    out = _run("restPaging")
    assert out["errors"] == []
    # A rest of 0.4 s, then a page about each 0.35 s: well past three pages before the pointer hides.
    assert (out["early"], out["first"]) == (0, 1)
    assert out["second"] >= 3 and out["shown"] >= 7
    assert out["later"] == out["shown"]


@pytest.mark.parametrize(
    ("how", "gap"), [("repeat", "30"), ("fast", "30"), ("fast", "60"), ("fast", "100")]
)
def test_a_held_back_goes_up_one_level_not_several(how, gap) -> None:
    out = _run("heldBack", how, gap)
    assert out["errors"] == []
    assert out["prevented"] is True
    # Three levels deep: the held key took one off, the press after it another.
    assert (out["held"], out["then"], out["top"]) == (2, 1, "home")


@pytest.mark.parametrize("gap", ["200", "300"])
def test_back_pressed_twice_quickly_goes_up_two_levels(gap) -> None:
    out = _run("heldBack", "twice", gap)
    assert out["errors"] == []
    # From two screens over Home, both presses went up a level.
    assert out["after"] == ["home", 1]


@pytest.mark.parametrize("gap", ["150", "300"])
def test_back_tapped_twice_after_a_keyup_that_came_before_its_keydown_goes_up_two_levels(
    gap,
) -> None:
    out = _run("earlyUp", gap)
    assert out["errors"] == []
    assert out["after"] == ["home", 1]


def test_a_held_back_with_keyups_but_no_repeat_flag_goes_up_one_level() -> None:
    out = _run("backUps", "held")
    assert out["errors"] == []
    # Its first repeat 450 ms on, then every 70 ms, none with a keyup: one level off, then the next
    # press another.
    assert (out["after"], out["then"]) == (["detail", 2], ["home", 1])


@pytest.mark.parametrize("gap", ["180", "250"])
def test_back_tapped_twice_with_keyups_goes_up_two_levels(gap) -> None:
    out = _run("backUps", "twice", gap)
    assert out["errors"] == []
    assert out["after"] == ["home", 1]


def test_back_tapped_twice_on_a_tv_with_keyups_for_arrows_alone_goes_up_two_levels() -> None:
    out = _run("arrowUps", "300")
    assert out["errors"] == []
    assert out["after"] == ["home", 1]


@pytest.mark.parametrize("how", ["keys", "pointer", "wheel", "phone"])
def test_the_app_put_away_reloads_only_once_keys_and_pointer_stop_and_no_phone_is_typing(
    how,
) -> None:
    assert _run("errorBusy", how) == {"during": 0, "reloads": 1}


def test_three_errors_within_a_minute_put_the_app_away_and_reload_the_page_once_it_is_idle() -> (
    None
):
    out = _run("errorBurst", "burst")
    assert out == {"hidden": True, "up": False, "reloads": 1, "crashes": out["crashes"]}
    assert out["crashes"]


def test_errors_spread_over_minutes_leave_the_app_up() -> None:
    out = _run("errorBurst", "spread")
    assert (out["up"], out["reloads"], out["crashes"]) == (True, 0, None)


def test_the_page_is_not_reloaded_under_a_film() -> None:
    out = _run("errorBurst", "film")
    assert (out["hidden"], out["during"], out["reloads"]) == (True, 0, 1)


def test_a_page_that_keeps_failing_is_reloaded_twice_and_then_left_as_the_plain_page() -> None:
    assert _run("errorLoop") == {"reloads": [1, 1, 0, 0]}


def test_a_browser_with_no_session_storage_is_not_reloaded_in_a_loop() -> None:
    out = _run("errorNoSession")
    assert "on" not in out["hidden"].split() and out["reloads"] == 0


def test_down_from_a_rows_first_item_lands_on_the_first_item_lined_up_under_it() -> None:
    out = _run("firstDown")
    assert out["errors"] == []
    # From the first wide episode the first face, not the one whose centre is nearer; from the
    # second episode, the nearest as before.
    assert out["at"] == ["e1", "p1", "p3"]


def test_a_rows_one_wide_item_and_up_from_a_first_item_land_under_the_centre() -> None:
    out = _run("wideFirst")
    assert out["errors"] == []
    # Down from the full-width field and Up from Space: the key under each one's centre, not the
    # first key.
    assert out["at"] == ["field", "k3", "space", "k2"]


def test_up_into_a_row_wrapped_onto_several_lines_lands_on_its_last_line_by_the_centre() -> None:
    out = _run("upIntoWrapped")
    assert out["errors"] == []
    # From Ask and from Cancel under the seasons' chips: the chip of the last line nearest each.
    assert out["at"] == ["s8", "s8"]


def test_up_and_down_in_a_wrapped_row_go_to_the_nearest_chip_of_the_next_line() -> None:
    out = _run("chipLines")
    assert out["errors"] == []
    # Down from s4 by the lines to Ask; Up back; above the top line is the bar; Cancel up to the last line.
    assert out["at"] == ["s6", "s8", "ask", "s8", "s6", "s2", "tva-home", "s8"]


def test_down_and_up_in_a_wrapped_row_still_leave_the_line_when_the_focused_chip_is_scaled_up() -> (
    None
):
    out = _run("liftedChips")
    assert out["errors"] == []
    # The focus scale lifts the focused chip's rect by a couple of pixels: still line by line, then Ask.
    assert out["at"] == ["s6", "s8", "ask", "s8", "s6"]


def test_back_while_the_screen_under_still_fades_out_brings_it_straight_back() -> None:
    out = _run("backWhileGoing")
    assert out["was"] == "tv-scr is-going"
    # Back up from where its fade had got to, never cut to nothing first.
    assert out["looks"] == ["tv-scr is-back"]
    assert (out["top"], out["focused"], out["errors"]) == ("home", "h2", [])


def _box(set_: str) -> tuple[float, float, float]:
    # A part's drawn box from its width and transform: its centre, width and height.
    width, x, y, sx, sy = (
        float(v)
        for v in re.fullmatch(
            r"([\d.]+)px translate\((-?[\d.]+)px,(-?[\d.]+)px\) scale\(([\d.]+),([\d.]+)\)", set_
        ).groups()
    )
    return round(x + width / 2, 1), round(sx * width, 1), round(sy * 60, 1)


@pytest.mark.parametrize(("calm", "grow"), [("", 1.06), ("1", 1.0)])
def test_the_tabs_focus_flows_from_where_it_is_drawn_to_the_whole_next_tab(calm, grow) -> None:
    out = _run("tabGlide", calm)
    assert out["errors"] == []
    assert out["tabs"] == "tva-tabs has-glide"
    home, search, below = out["seen"]
    # Up onto Home it lights round all of Home (8 + 146 wide), grown as the tab is.
    assert (home["focused"], home["shape"]) == ("tva-home", "tva-glide is-on")
    for sets in home["sets"]:
        assert _box(sets[-1]) == (81.0, round(146 * grow, 1), round(60 * grow, 1))
    # Right to Search each part sets off from Home's box and ends round all of Search (160 + 170 wide).
    assert search["focused"] == "tva-search"
    for sets in search["sets"]:
        assert _box(sets[0]) == (81.0, round(146 * grow, 1), round(60 * grow, 1))
        assert _box(sets[-1]) == (245.0, round(170 * grow, 1), round(60 * grow, 1))
    # Down off the tabs it fades where it stands.
    assert (below["focused"], below["shape"]) == ("h1", "tva-glide")
    assert len(below["sets"]) == 6 and not any(below["sets"])


def test_a_long_toast_takes_two_lines_and_stays_long_enough_to_read() -> None:
    classes = _run("longToast").split()
    assert "long" in classes and "on" in classes
