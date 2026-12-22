"""The views, parts and bar of Quality & Files, run under node against a small fake DOM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_views_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_view_opens_over_the_one_below_and_going_back_takes_it_away_and_redraws_that_one() -> (
    None
):
    got = _run("opensAndComesBack")

    below, top = got["deeper"]
    assert below["under"] and below["inert"]
    assert not top["under"] and top["up"] == "Quality & Files"
    assert got["went"] == [["up"]]
    assert got["back"][0] == {
        "under": False,
        "inert": False,
        "heading": "Quality & Files",
        "up": "",
    }
    assert got["drawn"] == ["draw home", "draw library", "gone library", "redraw home back"]


def test_going_back_to_a_view_that_lay_over_another_shows_it_again() -> None:
    assert _run("backToAViewOverAView") == {"on": True, "under": False}


def test_a_reload_deep_down_draws_every_view_above_and_leaving_the_section_takes_them_away() -> (
    None
):
    got = _run("reloadedDeep")

    assert [v["under"] for v in got["three"]] == [True, True, False]
    assert got["three"][2]["heading"] == "library 2" and got["three"][2]["up"] == "turned"
    assert len(got["after"]) == 1 and not got["after"][0]["under"]
    assert got["bars"]["files"] is False


def test_an_id_that_is_gone_and_a_view_there_is_not_lead_to_the_first_one() -> None:
    assert _run("nowhere") == [["settings/files", "replace"], ["settings/files", "replace"]]


def test_a_read_that_failed_says_so_and_try_again_reads_and_draws() -> None:
    got = _run("failsThenReads")

    assert "didn’t load" in got["failed"]
    assert got["then"] == ["draw home"]


def test_the_general_bar_stands_aside_for_the_pages_own_and_takes_none_of_its_fields() -> None:
    got = _run("bars")

    assert got["typedInAView"] == {"files": False, "general": False, "told": False}
    assert got["onFiles"] == {"files": True, "general": False, "told": False}
    assert got["changed"] == {"files": True, "general": False, "told": True}
    assert got["left"] == {"files": False, "general": True, "told": True}


def test_the_switch_and_the_choice_answer_the_keyboard_and_a_click_and_a_fold_opens() -> None:
    assert _run("parts") == {
        "heard": [False, "anime"],
        "none": True,
        "lit": ["false", "true"],
        "tog": "false",
        "label": 'Keep "looking"',
        "row": "Sub",
        "open": True,
    }
