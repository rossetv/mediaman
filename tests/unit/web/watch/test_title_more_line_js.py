"""The line that says a film's languages on its page, and the More sheet of an episode
(static/js/title/more.js), under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "title_more_line_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.replace("\xa0", " "))


def test_many_audio_and_subtitle_languages_are_counted_once_each() -> None:
    # A commentary is no language to hear the film in, and signs and songs are no subtitles.
    assert _run("counted") == [
        "Audio in 4 languages · subtitles in 3",
        "English and French · subtitles in 4 languages",
        "English · subtitles in French",
    ]


def test_audio_with_no_language_is_named_as_plex_names_it_or_said_to_be_unmarked() -> None:
    assert _run("unmarked") == [
        "Audio language not marked · no subtitles",
        "Audio language not marked · no subtitles",
        "Klingon · no subtitles",
    ]


def test_the_line_is_there_saying_it_reads_before_plex_has_answered() -> None:
    assert _run("loading") == {
        "before": "Reading its languages…",
        "after": "English · no subtitles",
    }


def test_try_again_asks_once_says_it_is_reading_and_keeps_the_focus() -> None:
    assert _run("tryAgain") == {
        "failed": "Couldn’t load the languages. Try again",
        "waiting": {"words": "Reading its languages…", "asked": 2, "failed": False},
        "askedTwice": 2,
        "came": "English · no subtitles",
        "focused": True,
    }


def test_a_film_plex_does_not_have_says_so_and_offers_no_try_again() -> None:
    assert _run("notInPlex") == "Not found in Plex."


def test_an_episode_s_more_sheet_is_of_that_episode_and_only_an_admin_s_has_its_file() -> None:
    out = _run("episode")
    assert out["head"] == "E2 · Low Water"
    assert out["read"] == "/api/watch/tracks/7002"
    assert out["admin"] == [
        ["Languages and subtitles", "English · no subtitles"],
        ["It won’t play properly", "Get another copy"],
        ["The file", "HD 1080p · 2.6 GB"],
    ]
    assert out["file"] == "file"
    # The languages take the sheet's place, and speak of an episode of the show.
    assert out["sheetClosed"] == 1
    assert out["chooser"] == [["7002", "Harbour Lights", True]]
    assert out["viewer"] == ["Languages and subtitles", "It won’t play properly"]


def test_a_pick_is_kept_and_a_put_back_that_is_refused_says_so() -> None:
    assert _run("kept") == {
        "sent": [
            ["PUT", "/api/watch/tracks/42", {"audio": "7"}],
            ["DELETE", "/api/watch/tracks/42", None],
        ],
        "after": "French · no subtitles",
        "still": "French · no subtitles",
        "refused": ["Couldn’t keep that choice. Try again."],
        "kept": 1,
    }
