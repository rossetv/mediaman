"""A pointer in the TV app (static/js/tv/shell.js, rows.js, home.js), as a TV's browser in pointer
mode drives it: run beside the real tv.js under node, against a fake TV browser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node
from tests.unit.web._css import px, style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "appPointer", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_pointer_mode_comes_with_a_real_move_and_goes_at_an_arrow_key() -> None:
    out = _run("mode")
    # Where the pointer merely is as the page loads takes nothing.
    assert out["first"] == {"on": False, "focused": out["first"]["was"], "was": out["first"]["was"]}
    assert out["moved"] == {"on": True, "focused": "h2"}
    # The arrow moves the focus as ever, and the pointer hides.
    assert out["keyed"] == {"on": False, "still": True, "focused": "h1"}
    # A few pixels from where the pointer lay at the key is a drift; real travel takes the focus.
    assert out["drifted"] == {"on": False, "focused": "h1"}
    assert out["again"] == {"on": True, "focused": "h3"} and out["errors"] == []


def test_over_a_film_a_pointer_hides_until_it_really_moves_then_after_a_rest_or_at_an_arrow() -> (
    None
):
    out = _run("film")
    assert out["app"] is False
    assert (out["rests"], out["untouched"]) == (True, True)
    assert (out["moved"], out["soon"], out["left"]) == (False, False, True)
    assert (out["again"], out["keyed"], out["errors"]) == (False, True, [])


def test_small_steps_at_each_arrow_add_up_to_a_move_and_a_pointer_at_rest_starts_anew() -> None:
    assert _run("arrowSteps") == {"added": False, "rested": True, "errors": []}


def test_small_adjustments_keep_a_shown_pointer_up_and_drift_does_not() -> None:
    # Once hidden, the same small step does not bring it back.
    assert _run("nudges") == {"adjusted": False, "drifted": True, "after": True, "errors": []}


def test_a_tv_that_gives_one_screen_position_for_every_move_still_shows_its_pointer() -> None:
    assert _run("oneScreenPlace") == {"hides": False, "errors": []}


@pytest.mark.parametrize("key", ["", "arrow"])
def test_the_browsers_bars_going_unannounced_do_not_count_as_the_pointer_moving(key) -> None:
    out = _run("bars", *((key,) if key else ()))
    assert out == {"drifted": True, "moved": False, "errors": []}


def test_back_shows_to_a_pointer_only_above_the_first_level_and_a_click_on_it_goes_back() -> None:
    out = _run("back")
    assert out["home"] == "tva-bar is-root"
    assert out["pushed"] == {"top": "detail", "bar": "tva-bar"}
    assert out["back"] == {"top": "home", "bar": "tva-bar is-root"} and out["errors"] == []
    hidden = style("html.tv-ptr .tva-bar.is-root .tva-back", "tv-app.css")
    assert hidden["visibility"] == "hidden"


GENERIC = "Tip: switch your remote to arrow mode to move from poster to poster."
LEAD = "Tip: to move from poster to poster with the arrows, "


@pytest.mark.parametrize(
    ("agent", "words"),
    [
        ("", GENERIC),
        (
            "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.0) SamsungBrowser/4.0 TV Safari/537.36",
            LEAD + "press the middle button of the remote to leave pointer mode.",
        ),
        ("Mozilla/5.0 (Web0S; Linux/SmartTV) Chrome/79.0", LEAD + "press any arrow on the remote."),
        (
            "Mozilla/5.0 (Linux; Android 9) TV Bro/1.8",
            LEAD + "turn on direct navigation in TV Bro’s menu.",
        ),
    ],
)
def test_the_pointer_shows_a_tip_in_the_tvs_own_words_and_a_got_it_puts_it_away(
    agent, words
) -> None:
    out = _run("tip", *((agent,) if agent else ()))
    assert out["before"] == []
    assert out["shown"] == [["tvx-tip on", words + "Got it"]]
    assert (out["dismissed"], out["again"]) == ([], [])


@pytest.mark.parametrize("how", ["click", "screen", "film", "toast"])
def test_the_tip_goes_with_a_click_anywhere_a_new_screen_a_film_or_a_toast(how) -> None:
    out = _run("tipGoes", how)
    assert out["shown"] == 1 and out["left"] == 0 and out["errors"] == []


def test_a_click_in_the_tips_first_moments_leaves_it_up_to_be_read() -> None:
    out = _run("tipGoes", "early")
    assert out["shown"] == 1 and out["left"] == 1


@pytest.mark.parametrize("where", ["home", "title", "tiles", "search"])
@pytest.mark.parametrize("how", ["still", "drift"])
def test_a_pointer_held_over_a_card_cut_at_a_rows_end_moves_neither_the_focus_nor_the_row(
    where, how
) -> None:
    out = _run("heldAtEdge", f"{where}:{how}")
    assert out["cut"] == [True, True] and out["errors"] == []
    for end in ("right", "left"):
        assert out[end]["focus"] == [out[end]["was"]], end
        assert out[end]["xs"] == [out["start"]], end


@pytest.mark.parametrize("where", ["home", "title", "tiles", "search"])
def test_a_drifting_pointer_takes_no_focus_from_the_card_keys_moved_it_to(where) -> None:
    out = _run("heldAtEdge", f"{where}:keyed")
    assert out["errors"] == []
    for end in ("right", "left"):
        assert out[end]["focus"] == [out[end]["was"]], end
        assert len(out[end]["xs"]) == 1, end


@pytest.mark.parametrize("where", ["home", "title"])
def test_a_drifting_pointer_over_a_card_an_arrow_paged_under_it_leaves_the_focus_where_it_is(
    where,
) -> None:
    out = _run("heldAtEdge", f"{where}:paged")
    assert out["errors"] == []
    for end in ("right", "left"):
        assert out[end]["focus"] == [out[end]["was"]], end


def test_a_pointer_drifting_at_a_screens_foot_scrolls_it_until_it_hides_and_then_stops() -> None:
    # The pointer hides 3 s after its last real move: a rest of 0.4 s and a page each 0.35 s fit eight.
    assert _run("edgeDrift") == {"scrolls": 8, "errors": []}


def test_a_pointer_drifting_on_a_rows_arrow_pages_it_until_it_hides_and_then_stops() -> None:
    assert _run("arrowDrift") == {"pages": 8, "errors": []}


def test_home_rests_under_a_pointer_that_only_drifts() -> None:
    assert _run("homeDrift") == {"resting": True, "errors": []}


def test_an_arrow_key_puts_the_tip_away() -> None:
    assert _run("tipKey") == 0


def test_a_row_stays_still_under_a_pointer_and_its_arrows_page_it_rested_on_or_clicked() -> None:
    out = _run("rows")
    assert out["start"] == {"x": "", "sides": ["can-r"]}
    assert out["hovered"] == {"focused": "f3", "x": "", "sides": ["can-r"]}
    # A rest before it pages, then a page of six posters each 0.35 s while the pointer stays.
    assert out["soon"] == ""
    # The focus, gone out of sight, comes to the first card that shows whole.
    assert out["rested"] == {
        "x": "translateX(-1608px)",
        "sides": ["can-l", "can-r"],
        "focused": "f7",
    }
    assert out["twice"]["x"] == "translateX(-4824px)" and out["twice"]["lit"] == 1
    # Off the arrow, it stops; a click on the other pages back at once.
    assert out["off"] == {"focused": "f14", "x": "translateX(-4824px)"}
    assert out["clicked"]["x"] == "translateX(-3216px)" and out["errors"] == []


def test_a_pointer_resting_at_the_foot_or_top_of_home_scrolls_it_a_row_the_focus_kept_in_sight() -> (
    None
):
    out = _run("edges")
    assert out["soon"] == "tvh"
    assert out["down"] == {"deep": "tvh is-deep", "focused": "d1"}
    assert (out["still"], out["up"], out["focused"], out["errors"]) == (
        "tvh is-deep",
        "tvh",
        "c1",
        [],
    )


def test_rows_passed_take_no_pointer_and_arrows_show_only_in_pointer_mode() -> None:
    assert style(".tvr.is-past", "tv-rows.css")["visibility"] == "hidden"
    assert style(".tva .tvr-pg", "tv-rows.css")["visibility"] == "hidden"
    shown = style("html.tv-ptr .tvr.can-l .tvr-pg-l", "tv-rows.css")
    assert shown["visibility"] == "inherit"


def test_a_titles_row_stays_still_under_a_pointer_and_its_arrows_page_it_as_homes_do() -> None:
    out = _run("titleRow")
    assert out["hovered"] == {"x": "translateX(0px)", "sides": ["can-r"], "focused": "Person 3"}
    # A pointer drifting a pixel at a time still rests: a page of eight faces, the focus on the first whole.
    assert out["paged"] == {
        "x": "translateX(-1648px)",
        "sides": ["can-l", "can-r"],
        "focused": "Person 9",
    }
    assert out["end"] == {
        "x": "translateX(-2366px)",
        "sides": ["can-l"],
        "focused": "Person 13",
        "lit": 1,
    }
    assert out["clicked"]["x"] == "translateX(-618px)" and out["clicked"]["focused"] == "Person 11"
    assert out["errors"] == []


def test_a_pointer_hidden_at_the_foot_stops_scrolling_the_screen() -> None:
    out = _run("edgeHides")
    # Scrolls for the one move until the pointer hides, then none, though it stays at the foot.
    assert out["shown"] == 8
    assert out["later"] == 8 and out["hidden"] is True


def test_a_pointer_resting_at_the_foot_moves_nothing_in_a_panel_over_the_screen() -> None:
    assert _run("edgeLayer") == {"before": "m1", "after": "m1", "errors": []}


def test_a_titles_arrows_sit_over_its_pictures_and_show_only_in_pointer_mode() -> None:
    assert style(".tvt-strip", "tv-title.css")["position"] == "relative"
    shown = style("html.tv-ptr .tvt-strip.can-r .tvr-pg-r", "tv-title.css")
    assert shown["visibility"] == "inherit"


def test_a_row_rested_on_pages_no_further_once_back_opens_a_dialog_over_it() -> None:
    out = _run("restBehind")
    assert out["paged"] == "translateX(-1608px)" and out["dialog"] == 1
    # Neither the rest under way nor a drift back onto the arrow pages it behind the dialog.
    assert (out["behind"], out["drifted"], out["errors"]) == (out["paged"], out["paged"], [])


def test_back_to_homes_first_row_leaves_a_row_rested_on_where_it_was() -> None:
    out = _run("restHomeBack")
    assert out["paged"] == "translateX(-1608px)"
    assert (out["deep"], out["focused"]) == ("tvh", "c1")
    assert (out["x"], out["errors"]) == (out["paged"], [])


def test_a_screen_closed_by_back_leaves_its_rested_row_where_it_was() -> None:
    out = _run("restPopped")
    assert out["paged"] == "translateX(-1648px)"
    assert (out["top"], out["x"], out["errors"]) == ("home", out["paged"], [])


def test_a_rest_at_homes_foot_brings_a_focus_it_hides_to_the_row_in_view_nearest_across() -> None:
    out = _run("edgeFocus")
    assert out["before"] == "c2"
    assert out["rested"] == {"deep": "tvh is-deep", "focused": "f3"}
    # The pointer hidden, the next arrow moves on in the row in view, and Home stays down.
    assert out["keyed"] == {"deep": "tvh is-deep", "focused": "f4"} and out["errors"] == []


def test_a_dialog_closed_under_a_pointer_gives_the_focus_back_with_nothing_sliding() -> None:
    out = _run("dialogBack")
    assert out["before"] == {"focused": "f6", "x": "", "deep": "tvh"}
    assert out["after"] == out["before"] and out["errors"] == []


def test_a_pointer_resting_at_the_top_stops_once_the_focus_can_go_no_higher() -> None:
    assert _run("edgeStops") == {"focused": "tva-home", "tries": 2, "errors": []}


def test_the_tip_is_one_line_on_the_toasts_line_clear_of_the_overscan() -> None:
    tip = style(".tvx-tip", "tv-app.css")
    assert tip["white-space"] == "nowrap"
    # On the toast's line, inside the 54px a TV may crop at its foot.
    assert px(tip["bottom"]) == px(style(".tvx-toast", "tv-app.css")["bottom"]) == 54
    assert px(style(".tvx .tvx-tip-x", "tv-app.css")["height"]) <= 48
