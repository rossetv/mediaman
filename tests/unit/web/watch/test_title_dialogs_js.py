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
        "forward": "admin-delete",
    }


def test_back_to_the_title_before_closes_a_dialog_of_the_one_after() -> None:
    assert _run("backToTitle") == {"closed": 1, "title": "Brightwater", "in": True}


def test_a_dialog_gives_the_focus_back_to_its_button_as_drawn_since_or_to_the_title() -> None:
    assert _run("redrawn") == [["admin-delete", True], ["ttl-title", True]]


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


def test_a_deleted_title_s_banner_above_the_screen_goes_without_moving_what_is_on_it() -> None:
    assert _run("bannerAbove") == {
        "folded": 0,
        "by": [-436],
        "at": 541,
        "closed": True,
        "there": False,
    }


def test_add_a_language_speaks_of_a_film_as_a_film_and_looks_for_a_show_s_whole_season() -> None:
    out = _run("languages")
    film, show = out["film"], out["show"]
    assert "episode" not in film["foot"] + film["lede"]
    assert film["search"] == ["/api/watch/languages/120/audio?language=pt&scope=movie"]
    assert show["foot"].startswith("Its next episode has")
    assert show["search"] == ["/api/watch/languages/41/audio?language=pt&scope=season"]


def test_audio_with_no_language_code_is_named_as_its_track_is_or_said_to_be_unmarked() -> None:
    assert _run("languagesUnmarked") == {
        "label": [
            "English audio · no\u00a0subtitles",
            "This film has English audio, and no subtitles.",
        ],
        "named": [
            "Français audio · English\u00a0subtitles",
            "This film has Français audio, and English subtitles.",
        ],
        "none": [
            "Audio language not marked · English and Spanish\u00a0subtitles",
            "This film’s audio has no language marked, and it has English and Spanish subtitles.",
        ],
        "bare": [
            "Audio language not marked · no\u00a0subtitles",
            "This film’s audio has no language marked, and it has no subtitles.",
        ],
    }


def test_add_a_language_counts_many_subtitles_and_names_them_all_only_when_asked() -> None:
    out = _run("languagesMany")
    assert out["foot"] == "This film has English audio and subtitles in 6 languages."
    assert out["all"] == ["Show all", "false"]
    assert out["shown"] == [
        "This film has English audio and subtitles in 6 languages:",
        ["English", "French", "German", "Spanish", "Italian", "Portuguese"],
        True,
    ]


def test_show_all_pressed_from_the_keyboard_leaves_the_focus_on_what_it_shows() -> None:
    out = _run("languagesShowAllKeys")
    assert out["at"] == "player-av-foot-text"
    assert out["list"] == ["English", "French", "German", "Spanish", "Italian", "Portuguese"]
    # Still in the dialog, Escape closes it.
    assert out["open"] is False


def test_a_copy_asked_for_from_a_title_page_speaks_of_nothing_playing_and_goes_back_there() -> None:
    out = _run("languagesAsked")
    onway = out["back"]["onway"]
    assert onway["back"] == "Back to Add a language"
    assert "Keep watching" not in " ".join(onway["facts"])
    assert onway["facts"][0] == "What you have plays until the new copy is in."
    # Back, and Done, go to the page's first view, never to the player's menu.
    assert out["back"]["after"] == out["done"]["after"] == "Add a language"


def test_languages_that_fail_to_come_say_so_quietly_and_come_on_a_try_again() -> None:
    out = _run("languagesFailed")
    failed, again, came = out["failedTwice"]
    assert failed["shown"] and failed["again"] and not failed["add"]
    assert failed["words"] == "Couldn’t load the languages."
    # Failing again, the button stays where the focus is.
    assert again["again"] and "lp-langs-again" in again["focus"]
    assert came["words"] == "English audio · Spanish\u00a0subtitles"
    assert came["add"] and not came["again"]
    # The focus goes on to Add a language, not to the page.
    assert "lp-langs-add" in came["focus"]
    # A title Plex has nothing to play of keeps its line, saying so, with nothing to press.
    gone = {"shown": True, "words": "Not found in Plex.", "add": False, "again": False}
    assert out["gone"] == [gone]
    # As does one a Try again finds gone.
    assert {k: out["goneOnRetry"][-1][k] for k in gone} == gone
    # And the focus that was on its Try again lands on the title, not the page.
    assert out["goneOnRetry"][-1]["focus"] == "ttl__title"


def test_a_film_s_languages_line_counts_audio_past_three_languages_as_it_does_subtitles() -> None:
    many, few = _run("languagesManyAudio")
    assert many == "Audio in 10 languages · subtitles in 7\u00a0languages"
    assert few == "English, French and Spanish audio · English\u00a0subtitles"


def test_a_try_again_says_at_once_that_the_languages_are_loading_and_keeps_the_focus() -> None:
    out = _run("languagesRetryWaits")
    waiting = out["waiting"]
    assert waiting["busy"] == "true" and waiting["bar"] and "Loading" in waiting["words"]
    assert "Couldn’t" not in waiting["words"] and not waiting["again"]
    # The focus waits on the line, then goes on to Add a language.
    assert "lp-langs-words" in waiting["focus"]
    assert out["came"]["busy"] is None and not out["came"]["bar"]
    assert "lp-langs-add" in out["came"]["focus"]


def test_try_again_pressed_twice_asks_for_the_languages_once() -> None:
    # The first load, then one more however many presses come before its answer.
    assert _run("languagesAgainTwice")["asked"] == 2


def test_a_language_choice_put_back_that_is_refused_says_so() -> None:
    assert _run("languagesResetRefused")["toasts"] == [
        {"error": "Couldn’t keep that choice. Try again."}
    ]
