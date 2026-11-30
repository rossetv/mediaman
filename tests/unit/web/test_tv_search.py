"""The TV app's Search (static/js/tv/search.js and keyboard.js), run beside tv.js under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node
from tests.unit.web._css import style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, "search", scenario, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_tab_opens_search_whose_field_takes_the_browsers_focus_only_on_ok() -> None:
    out = _run("opens")
    assert (out["tab"], out["top"], out["onField"]) == (None, "search", True)
    # Moved in, not left halfway.
    assert out["shown"] == "tv-scr"
    assert (out["type"], out["inputmode"]) == ("search", "none")
    assert (out["heldBefore"], out["heldAfter"]) == (False, True)
    # Arrowing away lets it go, so a TV's own keyboard closes.
    assert out["letGo"] and out["focused"] == "A"


def test_the_keyboard_asks_the_library_each_key_and_tmdb_once_typing_rests() -> None:
    out = _run("keyboard")
    assert out["typed"]["value"] == "abc"
    assert out["typed"]["searches"] == [
        "app/search?q=a&only=library",
        "app/search?q=ab&only=library",
        "app/search?q=abc&only=library",
    ]
    assert out["searches"][-1] == "app/search?q=abc" and len(out["searches"]) == 4
    assert out["rows"] == ["In your library", "Not in your library"]
    assert out["cards"] == ["Abc", "Abcde", "Abcdef"]
    assert out["crossed"].startswith("tv-sc") and out["back"] == "F"
    assert out["deleted"] == "ab"
    assert out["cleared"] == {"value": "", "rows": []}
    assert out["errors"] == []


def test_dictated_words_search_as_they_come_and_enter_asks_tmdb_at_once() -> None:
    out = _run("dictated")
    assert out["before"] == ["app/search?q=dune&only=library"]
    assert out["after"] == ["app/search?q=dune&only=library", "app/search?q=dune"]
    assert out["held"] is False and out["cards"] == ["Dune"]


def test_a_phone_types_the_search_until_it_runs_out_and_leaving_stops_the_ask() -> None:
    out = _run("phone")
    assert out["asked"] == {"body": {"on": True, "text": ""}, "label": "Stop typing on your phone"}
    assert out["typed"] == {"value": "ali", "searches": ["app/search?q=ali&only=library"]}
    assert out["ranOut"] == "Type on your phone"
    out_stop = out["stopped"]
    assert out["top"] == "home" and out_stop == {"on": False}


def test_the_ai_row_shows_where_the_tv_may_ask_and_its_run_ends_in_a_row_of_titles() -> None:
    out = _run("ai")
    assert out["hidden"] is True
    assert out["shown"] == {"hidden": False, "words": "Ask:“space films”"}
    assert out["asked"] == {"q": "space films"}
    # Asking keeps the focus ring, and says it asks.
    assert out["busy"] == {"focused": True, "busy": True, "words": "Asking…“space films”"}
    assert out["nothing"] == "Nothing found for “space films”." and out["note"] == ""
    assert out["rows"][0] == "Ideas for “space films”"
    # Titles are text, never markup.
    assert out["cards"] == ["Moon", "<b>Solaris</b>"]
    assert out["errors"] == []


def test_a_row_brought_up_under_the_top_bar_fades_the_rows_it_passed() -> None:
    out = _run("lifts")
    assert out["lifted"] == [True, False]
    assert out["back"] == [False, False]


def test_ask_hidden_under_the_focus_hands_the_focus_to_what_is_left() -> None:
    assert _run("askHides") == {"hidden": True, "focused": "field"}


def test_phone_typing_keeps_the_tvs_words_till_a_phone_types_and_says_so_without_moving_results() -> (
    None
):
    assert _run("phoneKeeps") == {
        "sent": {"on": True, "text": "dun"},
        "kept": "dun",
        "still": True,
        "hint": "Type in mediaman on a phone paired with this TV",
    }


def test_new_cards_for_a_row_keep_the_focus_on_its_card() -> None:
    out = _run("keepsFocus")
    assert out["focused"] == "Abd"
    assert out["rows"] == ["In your library", "Not in your library"]


def test_results_for_old_words_are_dimmed_open_nothing_and_go_as_new_ones_come() -> None:
    out = _run("stale")
    assert out["before"] == {
        "rows": ["In your library", "Not in your library"],
        "stale": [False, False],
    }
    assert out["slowly"] == {"note": "Searching…", "stale": [True, True]}
    assert out["opened"] == "search"
    # Under three characters nothing comes from outside the library.
    assert out["short"] == ["In your library"]
    assert out["after"] == {
        "rows": ["In your library"],
        "stale": [False],
        "note": "",
        "cards": ["Ab"],
    }


def test_a_late_library_answer_leaves_nothing_found() -> None:
    assert _run("lateNear") == {
        "first": "Nothing found for “zzz”.",
        "after": "Nothing found for “zzz”.",
    }


def test_back_comes_to_the_field_first_and_search_opens_again_on_the_last_words() -> None:
    out = _run("backKeeps")
    assert out["first"] == {"top": "search", "focused": "field", "value": "abc"}
    assert out["left"] == "home"
    assert out["again"] == {"value": "abc", "rows": ["In your library", "Not in your library"]}
    assert out["other"] == ""


def test_a_result_with_no_poster_or_a_broken_one_shows_its_title_once_on_its_stand_in() -> None:
    # Each card is readied to stand in in its title's tint, a show's with the show glyph.
    assert _run("noPicture") == [[True, True, False], [True, True, True], [False, True, False]]
    assert style(".tv-sc-pic.is-none ~ .tv-sc-t", "tv-search.css")["visibility"] == "hidden"


def test_the_years_under_a_row_of_results_line_up_whatever_the_titles_length() -> None:
    title = style(".tv-sc-t", "tv-search.css")
    # Two lines' room for every title, one line long, two or hidden on a stand-in.
    lines = float(title["line-height"]) * float(title["font-size"].removesuffix("px"))
    assert title["height"] == f"{2 * lines:g}px"
