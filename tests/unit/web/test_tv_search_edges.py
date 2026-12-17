"""The TV app's Search at its edges (static/js/tv/search.js), run beside tv.js under node."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_search_edges_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_delete_takes_a_whole_emoji_and_the_library_is_asked_of_what_is_left() -> None:
    out = _run("deleteEmoji")
    assert out["value"] == [ord("a")]
    assert out["after"][-1:] == ["app/search?q=a&only=library"]
    assert out["stale"] == [False] and out["cards"] == ["Alpha"] and out["errors"] == []


def test_words_left_with_half_an_emoji_still_search() -> None:
    out = _run("loneHalf")
    assert out["searches"][-1:] == ["app/search?q=a&only=library"]
    assert out["stale"] == [False] and out["cards"] == ["Alpha"] and out["errors"] == []


def test_the_words_sent_with_the_phone_ask_are_cut_without_splitting_an_emoji() -> None:
    out = _run("cutEmoji")
    assert out == {"length": 199, "lone": False, "whole": True}


def test_words_typed_on_the_tv_go_to_its_phones_once_typing_rests_and_theirs_are_not_sent_back():
    out = _run("phoneTyped")
    assert out == {"mine": ["du"], "field": "dune", "after": ["du"]}


def test_a_poll_sent_before_the_tvs_words_were_answered_does_not_bring_back_the_old_words() -> None:
    # The one search after is the far one, asked as typing rests.
    assert _run("phoneOvertaken") == {"seen": ["dune"], "again": ["app/search?q=dune"]}


def test_a_poll_in_flight_does_not_undo_the_phone_ask_and_running_out_says_so() -> None:
    out = _run("phoneStale")
    assert out["first"] == "Stop typing on your phone"
    assert out["stale"] == {"label": "Stop typing on your phone", "toast": ""}
    assert out["asked"] == "Stop typing on your phone"
    assert out["ranOut"] == {
        "label": "Type on your phone",
        "toast": "Typing on your phone timed out.",
    }


def test_a_poll_landing_as_stop_finishes_is_not_taken_for_the_ask_running_out() -> None:
    out = _run("phoneStop")
    assert out["during"] == {"label": "Stop typing on your phone", "toast": ""}
    assert out["stopped"] == {"label": "Type on your phone", "toast": ""}


@pytest.mark.parametrize(
    ("status", "error", "said"),
    [
        (409, "unavailable", "Ask isn’t available right now."),
        (429, "limit", "You’ve used all of today’s questions."),
        (429, "limit_everyone", "Everyone’s questions for today are used up."),
        (429, "busy", "Ask is busy right now. Try again in a moment."),
        (429, "too_many_requests", "Too many questions. Wait a moment."),
        (409, "running", "Still answering your last question. Try again in a moment."),
        (409, "stopping", "Still answering your last question. Try again in a moment."),
        (400, "too_short", "Add a few more words to ask."),
        (409, "paused", "AI answers are paused until 1 January. Search still works."),
        (0, "", "Can’t reach mediaman. Try again."),
        (500, "boom", "Ask isn’t working right now. Try again."),
    ],
)
def test_each_way_asking_fails_says_so_in_its_own_words(status, error, said) -> None:
    out = _run("askFails", str(status), error, "1 January")
    assert out["toast"] == said
    assert out["label"].startswith("Ask:") and out["again"] is False


@pytest.mark.parametrize(
    ("how", "said"),
    [
        ("failed", "Ask couldn’t answer that. Try again."),
        ("endless", "Ask is taking too long. Try again."),
        ("paused", "AI answers are paused until 1 January. Search still works."),
    ],
)
def test_a_run_that_fails_or_never_ends_says_so(how, said) -> None:
    out = _run("runFails", how)
    assert out["toast"] == said and out["label"].startswith("Ask:")


def test_back_stops_an_ask_in_flight_and_its_late_answer_shows_nothing() -> None:
    out = _run("askBack")
    assert out["during"] == {"busy": True, "label": "Asking…“space films”"}
    assert out["after"] == {
        "top": "search",
        "busy": False,
        "label": "Ask:“space films”",
        "onAsk": True,
    }
    assert out["pollsLater"] == 0 and out["shown"] == []
    # Asked again after, the answer is shown.
    assert out["rows"] == ["Ideas for “space films”"] and out["asks"] == 2
    assert out["errors"] == []


def test_a_film_database_that_cannot_be_reached_is_not_nothing_found() -> None:
    down = _run("filmsDown", "none")
    assert "film database" in down["note"] and "Nothing found" not in down["note"]
    assert down["rows"] == []


def test_with_the_library_found_a_film_database_down_adds_a_note_and_keeps_the_rows() -> None:
    out = _run("filmsDown", "library")
    assert "film database" in out["note"]
    assert out["rows"] == ["In your library"] and out["stale"] == [False]


def test_a_search_that_found_nothing_says_so_where_the_film_database_answered() -> None:
    assert _run("filmsDown", "fine")["note"] == "Nothing found for “zzz”."


def test_up_from_any_card_of_the_first_results_row_goes_to_the_search_tab() -> None:
    out = _run("upFromRow")
    assert out["cards"] == 3 and out["where"] == [True, True, True]


def test_new_words_keep_the_last_note_dimmed_till_the_answer_replaces_it() -> None:
    out = _run("noteHeld")
    said = "Nothing found for “zzz”."
    assert out["first"] == {"text": said, "stale": False}
    assert out["waiting"] == {"text": said, "stale": True}
    assert out["answered"] == {"text": "Nothing found for “zzzz”.", "stale": False}
    assert out["ghosts"] == 0


def test_a_note_the_answer_does_not_replace_fades_out_as_a_copy_where_it_stood() -> None:
    out = _run("noteFades")
    assert out["nothing"]["text"] == "Nothing found for “zzz”."
    assert out["going"] == {
        "note": {"text": "", "stale": False},
        "ghost": "Nothing found for “zzz”.",
        "top": out["stood"],
    }
    assert out["after"] == 1 and out["errors"] == []


def test_rows_an_answer_replaces_fade_out_where_they_stood_and_cannot_be_reached() -> None:
    out = _run("rowsFade")
    assert out["going"] == {"count": 1, "reach": [0], "shown": ["Abd"], "kept": True}
    assert out["after"] == 1 and out["gone"] is True
    assert out["errors"] == []


def test_the_librarys_nothing_with_the_whole_answer_still_to_come_keeps_the_dimmed_note() -> None:
    out = _run("noteBlink")
    assert out["near"] == {"text": "Nothing found for “zzz”.", "stale": True}
    assert out["ghosts"] == 0
    assert out["answered"] == {"text": "Nothing found for “zzzz”.", "stale": False}


def test_keys_of_a_physical_keyboard_type_into_search_and_back_still_leaves() -> None:
    out = _run("physicalKeys")
    assert out["afterTyping"] == "dune &" and all(out["prevented"])
    assert out["afterBackspace"] == "dune "
    assert out["ctrlTyped"] is False and out["ctrlPrevented"] is False
    assert out["arrow"] == "dune " and out["onScreen"] == "dune q"
    assert out["left"] != "search" and out["errors"] == []


def test_a_film_playing_over_search_keeps_the_keyboards_space_and_backspace() -> None:
    out = _run("playerUp")
    assert out["top"] == "search" and out["shown"] != "idle"
    assert out["afterSpace"] == "dune" and out["field"] == "dune"
    assert out["errors"] == []
