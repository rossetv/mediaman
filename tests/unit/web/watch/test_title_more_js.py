"""title/more.js under node: what the More sheet says of another copy and of the languages, and
what it sends."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "title_more_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_one_press_gets_another_copy_and_it_is_asked_after_only_while_seen() -> None:
    out = _run("poor")
    assert out["subs"] == ["English · no subtitles", "Get another copy"]
    assert (out["said"], out["sent"]) == ("Another copy is coming", 1)
    assert out["askedAfterShut"] == 0


def test_a_new_copy_is_said_once_with_play_first_and_can_be_pressed_as_no_good() -> None:
    out = _run("done")
    assert out["said"].count("new copy") == 1
    assert out["play"][:2] == ["Play", "/watch/play/42"] and "btn--primary" in out["play"][2]
    assert (out["other"], out["sent"]) == ("That one didn’t play either", 2)
    assert out["then"] == "Looking for another copy"


def test_a_press_after_a_swap_that_is_over_starts_another() -> None:
    assert _run("again") == {
        step: ["Looking for another copy", 1] for step in ("done", "waiting", "limit")
    }


def test_where_there_is_no_other_copy_that_is_all_that_is_said() -> None:
    assert _run("none") == {
        "said": "There’s no other copy to get right now. The one here stays.",
        "pressable": False,
    }


def test_the_languages_take_the_sheets_place_and_what_they_add_reaches_the_line() -> None:
    out = _run("languages")
    assert out["log"] == ["sheet closed", "chooser by the opener"]
    assert out["before"] == "English · no subtitles"
    assert out["after"] == "English · subtitles in English"


def test_a_season_has_its_languages_alone_for_all_its_episodes() -> None:
    out = _run("season")
    assert out["rows"] == ["Languages and subtitles"]
    assert out["lost"] == ["Not found in Plex."]
    # No copy is swapped for a season, so none is asked after.
    assert out["asked"] == 0
    assert out["log"] == ["sheet closed", "chooser by the opener"]
    assert out["given"] == {"name": "Season 3", "keys": ["42", "43"]}


def test_only_the_last_titles_opened_are_kept() -> None:
    assert _run("many") == {"kept": 60}
