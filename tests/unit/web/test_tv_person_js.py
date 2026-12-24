"""The TV app's person screen (static/js/tv/person.js): which row each title is filed under, and
what it says of how many titles there are."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_person_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["errors"] == []
    return out


def test_a_title_held_outside_plex_is_filed_with_the_library_titles() -> None:
    rows = _run("held")["rows"]
    assert sorted(rows["In your library"]) == ["Film 2", "Film 3", "Film 4"]
    assert sorted(rows["Not in your library"]) == ["Film 1", "Film 5"]


def test_a_crash_of_mediamans_own_is_not_blamed_on_the_film_database() -> None:
    assert _run("crashed")["why"] == "Something went wrong. Try again in a moment."


def test_a_longer_list_says_how_many_of_all_its_titles_are_shown() -> None:
    assert _run("shown")["kick"] == "Acting · Showing 60 of 143 titles"


def test_a_list_shown_whole_says_its_count() -> None:
    assert _run("all")["kick"] == "Acting · 3 titles"


def test_a_short_name_that_wraps_at_the_big_size_is_drawn_smaller() -> None:
    assert "is-long" in _run("wraps")["name"].split()


def test_a_short_name_on_one_line_keeps_the_big_size() -> None:
    assert "is-long" not in _run("all")["name"].split()


def test_the_person_is_dimmed_only_when_scrolled_away_not_by_the_move_that_fits_a_row() -> None:
    out = _run("scrolled")
    assert out["first"] == {"moved": "translateY(-23px)", "deep": False}
    assert out["second"]["deep"] is True
    assert out["back"] == out["first"]
