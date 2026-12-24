"""Home's pictures and its rows read again (static/js/tv/home.js, rows.js), under node, beside
the real tv.js: what is asked for first, the hero shown once decoded with its neighbours fetched
ahead, and Home kept up to date while it is open."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_home_fresh_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_first_home_asks_for_the_heros_picture_before_any_poster() -> None:
    assert _run("first")["asked"][0] == "/art/c1"


def test_the_hero_cross_fades_only_once_its_picture_is_decoded() -> None:
    out = _run("decode")
    assert out["loaded"] == ["tvh-art is-new"]
    assert out["decoded"] == ["tvh-art"]
    # A browser with no decode() shows it as it loads.
    assert out["old"] == ["tvh-art"]
    assert out["errors"] == []


def test_the_next_cards_backdrop_is_fetched_ahead_once_the_heros_own_is_in() -> None:
    out = _run("ahead")
    assert out["before"] == ["/art/f1"]
    # The hero on f1, f2 ahead; rested on f6 going right, f7; on f4 going left, f3.
    assert out["after"] == ["/art/f1", "/art/f2", "/art/f6", "/art/f7", "/art/f4", "/art/f3"]
    # Fetched ahead, never drawn: the screen holds the hero's own picture alone.
    assert out["shown"] == ["/art/f4"]
    assert out["errors"] == []


def test_home_read_again_with_nothing_in_it_drops_its_rows_and_says_it_is_empty() -> None:
    out = _run("emptied")
    assert out["heads"] == [] and out["hero"] is None
    assert out["said"] == ["Nothing to watch yet"]
    assert not out["focusOnCard"] and out["focused"] is not None
    assert out["errors"] == []


def test_an_idle_home_is_read_again_keeping_its_focus_and_unchanged_cards() -> None:
    out = _run("idle")
    assert (out["early"], out["read"]) == (out["first"], out["first"] + 1)
    assert out["focused"] == "c2" and out["same"]
    assert out["downloads"][0] == "Almost ready" and out["films"] == 13
    assert out["errors"] == []


def test_home_is_not_read_again_while_keys_are_pressed_but_is_on_waking() -> None:
    out = _run("idle")
    assert out["busy"] == out["read"]
    assert out["still"] == out["busy"] + 1
    assert out["back"] == out["still"] + 1


def test_a_row_paged_by_a_pointer_stays_paged_as_home_is_read_again() -> None:
    out = _run("paged")
    assert out["homes"] == 2
    assert out["was"] != "translateX(0px)" and out["now"] == out["was"]
    assert out["errors"] == []


def test_a_card_a_pointer_lies_on_stays_under_it_as_home_is_read_again() -> None:
    out = _run("hovered")
    assert out["homes"] == 2 and out["errors"] == []
    assert out["focus"] == "f4" and out["focused"] == "f4"
    assert out["now"] == out["was"]


def test_a_card_a_pointer_lies_on_stays_under_it_when_a_new_card_comes_at_the_rows_front() -> None:
    out = _run("hoveredFront")
    assert out["homes"] == 2 and out["errors"] == []
    assert out["focus"] == "f4" and out["focused"] == "f4" and out["at"] == 4
    # The card moved one place along, and the row one step with it: it stays where it was drawn.
    assert (out["was"], out["now"]) == ("", "translateX(-268px)")


def test_a_home_that_came_up_empty_shows_the_rows_that_come_later() -> None:
    out = _run("fromEmpty")
    assert out["said"] == ["Nothing to watch yet"]
    assert out["heads"] == ["Continue watching", "Downloads", "Films"]
    assert "is-off" in out["msg"]
    assert out["errors"] == []


@pytest.mark.parametrize("front", ["", "1"])
def test_a_row_fetched_past_its_first_page_keeps_its_cards_and_focus_as_home_is_read_again(
    front: str,
) -> None:
    out = _run("deep", front)
    assert out["homes"] == 2 and out["errors"] == []
    assert out["focused"] == "f33" and out["unique"]
    # Every card fetched stays; three new ones come at the start.
    assert out["count"] == (63 if front else 60)
    # The focus keeps its slot: unmoved, or moved at once by the three new cards, never slid.
    assert out["moves"] == ([["translateX(-9112px)", "none"]] if front else [])
    # The next page is asked for from where the row had got to, and keys slide it again.
    assert out["next"] == 1 and out["keyMove"][1] == ""


def test_a_rows_page_answered_after_home_is_read_again_is_dropped_and_the_row_pages_on() -> None:
    out = _run("lateRowPage")
    assert out["homes"] == 2 and out["asked"] == 1 and out["errors"] == []
    # The late page, from the old first page's end, is not added: no title shows twice. The row
    # asks again from where Home now has it, and takes that page in.
    assert (out["count"], out["unique"]) == (24, True)
    assert (out["next"], out["now"]) == (1, 24)


def test_a_row_focused_on_its_last_card_pages_on_after_its_late_page_is_dropped() -> None:
    out = _run("lateAtEnd")
    assert out["homes"] == 2 and out["errors"] == []
    assert (out["next"], out["now"]) == (1, 24)


def test_a_pointer_paged_row_keeps_showing_its_cards_when_new_ones_come_at_its_start() -> None:
    out = _run("pagedFront")
    assert out["homes"] == 2 and out["errors"] == []
    # Paged on six cards; three more before them move the row three cards along, at once.
    assert (out["was"], out["now"]) == ("translateX(-1608px)", "translateX(-2412px)")
    assert out["moves"] == [["translateX(-2412px)", "none"]]
    assert out["focused"] == out["focusedBefore"]


def test_home_back_from_a_long_stay_under_another_screen_waits_for_keys_to_stop() -> None:
    out = _run("under")
    assert out["top"] == "home" and out["errors"] == []
    assert out["busy"] == out["first"]
    assert out["still"] == out["first"] + 1


def test_backdrops_fetched_ahead_are_fetched_again_after_home_is_read_again() -> None:
    out = _run("aheadAgain")
    assert out["homes"] == 2 and out["errors"] == []
    assert (out["before"], out["after"]) == (1, 2)


def test_a_card_opens_its_title_page_with_its_name_and_kind_to_show_at_once() -> None:
    out = _run("open")
    assert out["errors"] == []
    assert out["args"] == {"ref": "d1", "title": "Title d1", "kind": "movie"}


def test_home_whose_late_rows_all_failed_says_it_did_not_load_and_tries_again() -> None:
    out = _run("lateFailed", "failed")
    assert out["said"] == ["Home didn’t load"] and out["focused"] == "Try again"
    assert out["again"] == 1 and out["heads"] == ["Continue watching", "Downloads", "Films"]
    assert out["errors"] == []


def test_home_whose_late_rows_all_came_empty_says_the_library_is_empty() -> None:
    out = _run("lateFailed", "empty")
    assert out["said"] == ["Nothing to watch yet"]
    assert out["errors"] == []


@pytest.mark.parametrize("order", ["old", "new"])
def test_the_hero_never_shows_one_cards_picture_under_anothers_words(order: str) -> None:
    # Rested on f2, then on f3 while f2's picture was still coming; either picture comes first.
    out = _run("heroRace", order)
    assert not any("/art/f2" in look for look in out["looks"][1:])
    assert out["looks"][-1] == "Title f3 /art/f3"
    assert out["layers"] == 1 and out["errors"] == []


def test_home_read_again_lowers_no_count_it_cannot_tell_whole() -> None:
    out = _run("countKept")
    assert out["homes"] >= 3 and out["errors"] == []
    assert (out["first"], out["unwhole"], out["whole"]) == ("2", "2", "1")


@pytest.mark.parametrize(
    ("how", "reads"),
    [("listed", 1), ("late", 2), ("never", 2), ("first", 1), ("busy", 2), ("none", 0)],
)
def test_back_on_home_after_a_get_the_downloads_row_alone_is_read_at_once(how, reads) -> None:
    out = _run("due", how)
    assert (out["under"], out["atOnce"], out["later"]) == (0, min(reads, 1), reads)
    assert out["homes"] == 1 and out["errors"] == []
    assert out["focused"] == ("f2" if how == "first" else "c2")
    assert out["heads"] == ["Continue watching", "Downloads", "Films"]
    assert ("tmdb-movie-9" in out["downloads"]) == (how in ("listed", "late", "first"))


@pytest.mark.parametrize("how", ["home", "gone", "row"])
def test_an_older_answer_never_brings_the_old_downloads_row_back(how) -> None:
    out = _run("older", how)
    assert out["errors"] == []
    assert "tmdb-movie-9" in out["downloads"]
    assert out["heads"] == ["Continue watching", "Downloads", "Films"] == out["newer"]
    # The other rows of a Home that comes late are taken all the same.
    assert out["films"] == (12 if how == "row" else 13)


def test_a_late_downloads_row_is_not_put_over_a_newer_home_that_has_none() -> None:
    out = _run("older", "late")
    assert out["errors"] == []
    assert out["heads"] == ["Continue watching", "Films"] == out["newer"]
