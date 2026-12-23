"""Downloading's draft, bar, reads and saves, and what the pane asks before a step throws edits
away, run under node against a small fake DOM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_downloading_core_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_what_came_with_the_page_is_drawn_at_once_and_not_asked_for_again() -> None:
    got = _run("sentWithThePage")

    assert got["sent"] == ["what http://sent.example was known", 0]
    assert got["not"] == ["the card, asking", 1]


def test_the_bar_is_up_while_the_view_differs_from_what_was_read_and_goes_with_the_view() -> None:
    assert _run("draftAndBar") == {
        "clean": [None, False],
        "typed": [["Unsaved changes", ""], True, True, False],
        "typedBack": [None, False],
        "discarded": ["http://one.example", False, None],
        "steppedAway": [False, None],
    }


def test_a_save_draws_the_view_from_a_new_read_and_only_then_takes_its_next_step() -> None:
    got = _run("saves")

    assert got["sent"] == [
        "GET /api/engine/downloading",
        ["PUT /api/engine/clients/1", {"url": "http://two.example"}],
        "GET /api/engine/downloading",
    ]
    assert got["shows"] == "http://stored.example"
    assert (got["bar"], got["dirty"]) == (["Saved", ""], False)
    assert got["stepped"] == ["after the save"]


def test_a_refused_save_says_why_and_keeps_what_was_typed() -> None:
    assert _run("refusedSave") == {
        "shows": "http://two.example",
        "bar": ["Not saved", "That address is not allowed."],
        "dirty": True,
        "stepped": [],
    }


def test_a_save_after_the_session_ended_says_how_to_go_on() -> None:
    said, note = _run("sessionEnded")

    assert said == "Not saved"
    assert "Log in again in a new tab" in note


def test_a_save_that_fails_after_the_view_was_left_is_still_told() -> None:
    assert _run("leftWhileSaving") == {"toasts": 1, "bar": None}


def test_an_answer_drawn_while_a_field_is_being_edited_leaves_the_field_alone() -> None:
    assert _run("answeredWhileTyping") == {
        "shows": "http://two.example",
        "read": "http://three.example",
        "bar": ["Unsaved changes", ""],
    }


def test_a_read_that_comes_late_does_not_take_the_place_of_a_newer_answer() -> None:
    assert _run("lateRead") == "http://new.example"


def test_a_view_s_own_waiting_shows_until_the_first_read_and_gives_way_when_it_fails() -> None:
    assert _run("beforeTheFirstRead") == {"asking": "the card, asking", "failed": True}


def test_a_step_within_settings_throws_away_only_downloading_s_edits_and_leaving_all() -> None:
    got = _run("guard")

    assert got["within"] == {
        "asks": True,
        "title": "Discard your changes?",
        "thrown": ["downloading"],
    }
    assert got["leaving"] == {
        "asks": True,
        "title": "Discard unsaved changes?",
        "thrown": ["downloading", "general", "files"],
    }
    assert got["generalAlone"] is False


def test_a_folder_still_being_checked_is_asked_about_until_it_answers_or_a_minute_is_up() -> None:
    seen = _run("stillChecking")

    # Asked again while on show, not while the page is hidden, and no more once answered.
    assert seen["onShow"] == 3
    assert seen["hidden"] == 3
    assert seen["answered"] == 4
    # Never answered: every few seconds, given up after about a minute.
    assert 45_000 <= seen["waited"] <= 75_000
    assert 2_000 <= seen["waited"] / seen["again"] <= 10_000
