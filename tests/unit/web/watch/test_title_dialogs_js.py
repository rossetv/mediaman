"""What becomes of a dialog opened from a title as the title closes, changes or is drawn anew."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "title_dialogs_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_back_closes_a_dialog_with_the_title_it_was_opened_from() -> None:
    assert _run("back") == {
        "closed": 1,
        "inert": False,
        "at": "show-300",
        "forward": "primary",
    }


def test_back_to_the_title_before_closes_a_dialog_of_the_one_after() -> None:
    assert _run("backToTitle") == {"closed": 1, "title": "Brightwater", "in": True}


def _deleted(tmdb: str, path: str) -> dict:
    return {"taken": ["own", "continue"], "at": "other", "badges": 0, "links": [[tmdb, path]] * 2}


def test_a_title_deleted_from_its_page_leaves_the_rows_and_its_other_cards_say_not_in_library() -> (
    None
):
    assert _run("deleted") == {
        "movie-120": _deleted("tmdb-movie-77", "/movie/glass-coast-2026-tmdb77"),
        "show-300": _deleted("tmdb-tv-77", "/show/glass-coast-tmdb77"),
    }


def test_a_deleted_title_s_cards_are_found_by_the_title_their_path_names() -> None:
    assert _run("deletedByPath") == {
        "movie-120": _deleted("tmdb-movie-77", "/movie/glass-coast-2026-tmdb77"),
        "show-300": _deleted("tmdb-tv-77", "/show/glass-coast-tmdb77"),
    }


def test_a_title_deleted_after_it_was_closed_leaves_the_page_and_forward_says_it_is_gone() -> None:
    for ref, out in _run("deletedAfterClosing").items():
        assert out["taken"] == ["banner", "own"], ref
        assert out["at"] == "ttl-title", ref
        assert out["forward"] == "This title is not available any more.", ref


def test_a_search_counts_what_is_left_of_it_and_the_last_one_leaves_the_focus_to_its_field() -> (
    None
):
    assert _run("deletedResult") == [["1 title", "movie-9"], ["No title matches", "watch-search"]]


def test_a_deleted_title_leaves_the_search_s_best_match_and_its_groups_by_the_search_s_own_way() -> (
    None
):
    assert _run("deletedMatch") == ["results-top", "watch-card"]


def test_a_deleted_title_s_banner_above_the_screen_goes_without_moving_what_is_on_it() -> None:
    assert _run("bannerAbove") == {
        "folded": 0,
        "by": [-436],
        "at": 541,
        "closed": True,
        "there": False,
    }
