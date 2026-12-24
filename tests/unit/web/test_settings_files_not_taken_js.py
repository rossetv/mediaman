"""Copies not taken, run under node against a small fake DOM, over the page's real frame of views."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "settings_files_not_taken_harness.js"


def _run(*scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), *scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("count", "row", "rows", "grouped", "searched"),
    [
        (0, None, 0, False, False),
        (1, "1 title is missing because of a setting", 1, False, False),
        (12, "12 titles are missing because of a setting", 12, True, False),
        (300, "300 titles are missing because of a setting", 6, True, True),
    ],
)
def test_the_row_and_the_view_grow_with_the_number_of_titles(
    count, row, rows, grouped, searched
) -> None:
    got = _run("counted", str(count))

    assert got["row"] == row
    view = got["view"]
    assert (view["rows"], bool(view["groups"]), view["search"], view["all"]) == (
        rows,
        grouped,
        int(searched),
        int(searched),
    )
    if not count:
        assert view["line"] == "No title is missing because of a setting."
    if searched:
        assert (got["opened"], got["found"]) == (300, ["Film 300"])


def test_a_press_sends_once_names_the_title_and_is_taken_back_by_undo() -> None:
    got = _run("pressedTwice")

    assert got["spoken"] == "Allow 4K for Film 1"
    allowed = got["allowed"]
    assert allowed["posts"] == [
        ["allow", {"ref": "tmdb-movie-1", "rule": "hi", "quality": "WEBDL-2160p", "words": []}]
    ]
    assert allowed["said"] == "4K allowed for Film 1. Looking for it now."
    assert (allowed["button"], allowed["line"][:8]) == ("Undo", "1 title ")
    assert got["back"]["posts"] == [["undo", {"ref": "tmdb-movie-1", "made": 9}]]
    assert (got["back"]["button"], got["back"]["line"][:8]) == ("Allow 4K", "2 titles")
    # The first view counts again, wherever the Undo was pressed.
    assert got["back"]["counted"] == 1


def test_titles_kept_out_by_their_own_quality_are_counted_apart_from_the_library() -> None:
    got = _run("own")

    assert got["one"] == [
        "Film 10’s own quality · Only in Dolby Vision",
        "settings/files/not-taken/title-movie-10",
    ]
    assert got["several"] == ["Titles with their own quality · Only in Dolby Vision", None]


def test_the_button_names_every_word_it_allows() -> None:
    got = _run("words")

    assert got == {"label": "Allow “hindi” and “dubbed”", "sent": ["hindi", "dubbed"]}


@pytest.mark.parametrize(
    ("coming", "said"),
    [
        ("true", ["Film 1 is as before. The copy already found still arrives."]),
        ("here", ["Film 1 is as before. The copy that came stays."]),
        ("false", []),
    ],
)
def test_undo_says_so_only_where_a_copy_already_found_still_arrives_or_is_here(
    coming, said
) -> None:
    assert _run("undone", coming) == said


def test_a_refused_press_says_why_and_reads_the_list_again() -> None:
    got = _run("refused")

    assert got["errors"] == ["Film 1 isn’t missing any more."]
    assert (got["reads"], got["view"]["rows"]) == (2, 0)


def test_a_setting_s_ladder_opens_below_the_list_so_back_returns_to_it() -> None:
    assert _run("ladder") == {"to": "settings/files/not-taken/library-1", "views": 3}


def test_undo_takes_its_message_away_and_allowing_again_shows_one() -> None:
    assert _run("messages") == [1, 0, 1, 0]


def test_the_heading_keeps_the_focus_when_the_list_arrives() -> None:
    assert _run("focused") is True
