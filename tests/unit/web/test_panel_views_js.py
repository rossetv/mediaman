"""The frame of a panel page with views of its own, run under node against a small fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_views_harness.js"


_run = partial(run_harness, HARNESS)


def test_a_view_opens_over_the_one_below_and_going_back_takes_it_away_and_redraws_that_one() -> (
    None
):
    got = _run("opensAndComesBack")

    below, top = got["deeper"]
    assert below["under"] and below["inert"]
    assert not top["under"] and top["heading"] == "library 2"
    assert got["back"] == [{"under": False, "inert": False, "heading": "Libraries"}]
    assert got["drawn"] == ["draw home", "draw library", "gone library", "redraw home back"]


def test_a_reload_deep_down_draws_every_view_above_and_leaving_takes_them_away() -> None:
    got = _run("reloadedDeep")

    assert [v["under"] for v in got["three"]] == [True, True, False]
    assert got["three"][2]["heading"] == "library 2"
    for panels in (got["back"], got["another"]):
        assert len(panels) == 1 and not panels[0]["inert"]


def test_an_id_that_is_gone_leads_to_the_first_view_and_another_scripts_place_is_left_alone() -> (
    None
):
    got = _run("nowhere")

    assert got["own"] == [["settings/libraries", "replace"]] * 2
    assert got["others"] == [] and got["title"] == ""


def test_the_panel_is_given_each_views_title() -> None:
    assert _run("titles") == ["Libraries", "library 2", "turned"]


def test_told_of_the_view_again_it_reads_anew_and_keeps_what_is_open_scrolled_and_typed() -> None:
    got = _run("readAgain")

    assert got["plain"] == 0
    assert got["again"] == ["redraw home data", "redraw library data"]
    assert got["kept"] == [True, "typed", 40, 2]


def test_a_read_asked_for_while_one_is_under_way_lands_after_it() -> None:
    assert _run("readsOvertaken") == [1, 2]


def test_a_read_that_failed_says_so_and_try_again_reads_and_draws() -> None:
    got = _run("failsThenReads")

    assert "didn’t load" in got["failed"]
    assert got["then"] == ["draw home"]


def test_the_switch_and_the_choice_answer_the_keyboard_and_a_click_and_a_fold_opens() -> None:
    assert _run("parts") == {
        "heard": [False, "anime"],
        "none": True,
        "lit": ["false", "true"],
        "tog": "false",
        "label": 'Keep "looking"',
        "row": "Sub",
        "open": True,
        "changes": True,
    }
