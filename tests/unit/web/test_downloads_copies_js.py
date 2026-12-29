"""downloads/copies.js run under node: every copy on offer of a title, and picking one by hand."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "downloads_copies_harness.js"


@cache
def _run(scenario: str):
    return run_harness(HARNESS, scenario)


def test_a_search_is_sent_once_and_leaving_drops_it() -> None:
    told = _run("looks")
    assert told["member"] == 0
    assert told["got"] == [
        ["/api/downloads/tv-9/copies?season=2&episode=5", True],
        ["/api/downloads/movie-7/copies", True],
    ]
    assert told["waiting"] == ["Looking for copies…"]
    assert told["dropped"] is True
    assert told["drawn"] == 0


def test_the_list_is_summed_up_and_can_be_filtered_by_what_is_in_the_way() -> None:
    told = _run("list")
    assert told["best"] == ["mediaman takes the best that fits your rules."]
    # The line stands while a copy is coming, and only goes where none fits.
    assert told["bestElsewhere"] == [told["best"], []]
    assert told["sum"] == [
        "9 copies, 2 fit your rules. For most of the others: larger than the maximum size."
    ]
    assert told["pills"] == ["All", "Too large 5", "Wrong language 2"]
    assert told["all"] == ["c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8"]
    assert told["filtered"] == ["c7", "c8"]
    assert told["notes"] == [
        "Not every source could be asked. Beacon didn’t answer.",
        "3 more copies are not listed.",
    ]


def test_a_reason_s_button_is_the_server_s_short_word() -> None:
    told = _run("labels")
    assert told["pills"] == ["All", "Too large 3", "Too small 2", "No room 2", "Something new 1"]
    assert told["unnamed"] == ["c8"]
    assert told["room"] == ["c6", "c7"]


def test_a_copy_that_waits_for_room_is_not_said_to_be_on_its_way() -> None:
    assert _run("coming") == [
        "This is the one on its way",
        "This is the one waiting for room",
    ]


def test_a_show_waited_for_in_several_seasons_reaches_each_and_asks_each_once() -> None:
    told = _run("seasons")
    assert told["buttons"] == ["Specials", "Season 1", "Season 2"]
    assert told["first"] == {"on": ["Season 1"], "copy": ["c1"], "head": ["Episode 3"]}
    assert told["next"] == {"on": ["Season 2"], "copy": ["c2"], "head": []}
    assert told["back"] == told["first"]
    assert told["got"] == ["season=1&episode=3", "season=2"]
    assert told["one"] == 0


def test_a_season_left_while_it_is_searched_is_not_searched_twice() -> None:
    assert _run("stillLooking") == {"sent": 2, "early": 0, "copy": ["c1"]}


def test_a_copy_says_what_it_replaces_and_what_a_short_pack_brings_before_its_press() -> None:
    told = _run("takes")
    assert told["oneAndMore"] == ["It also replaces episode 1, which is here."]
    assert told["allButNew"] == []
    assert told["some"] == [
        "It also replaces episode 1, which is here.",
        "It brings episodes 2 and 3.",
    ]
    assert told["apart"] == ["It brings episodes 2 and 4."]
    assert told["twoAndMore"] == ["It also replaces the 2 episodes that are here."]
    assert told["onlyOne"] == ["It replaces the episode that is here."]
    assert told["onlySeveral"] == ["It replaces the 7 episodes that are here."]
    assert told["coming"] == []
    assert told["cannot"] == []
    assert told["filmHere"] == ["It replaces the film that is here."]
    assert told["filmNot"] == []


def test_only_a_copy_that_can_be_chosen_has_a_press_and_names_are_text() -> None:
    told = _run("list")
    assert told["onWay"] == {"get": False, "words": "This is the one on its way"}
    assert told["dead"] == {"button": False, "why": "A download of it failed before"}
    assert told["full"].startswith("Copper.Orchard.2016.<img src=x>.xxx")
    assert told["elements"] == 0


def test_where_no_copy_can_be_chosen_the_line_says_so_and_all_of_them_stand_below_it() -> None:
    told = _run("never")
    assert told["one"] == {
        "sum": "One copy, and it can’t be chosen.", "shown": ["c1"], "more": [],
    }  # fmt: skip
    assert told["three"] == {
        "sum": "3 copies, and none can be chosen.", "shown": ["c1", "c2", "c3"], "more": [],
    }  # fmt: skip
    assert told["many"]["pills"] == ["All", "Too large 7", "Failed before 2"]
    assert (len(told["many"]["shown"]), told["many"]["filtered"]) == (9, ["c8", "c9"])
    assert told["mixed"] == {
        "sum": "2 copies, none fits your rules.", "shown": ["c1"], "more": ["1 more can’t be chosen"],
    }  # fmt: skip


def test_search_again_has_the_sources_asked_anew_and_opening_the_list_does_not() -> None:
    told = _run("again")
    assert told["opened"] == ["season=1"]
    assert told["pressed"] == {
        "got": ["season=1&again=1"], "sum": ["2 copies, 2 fit your rules."], "focus": "cp-title",
    }  # fmt: skip
    assert told["reopened"] == ["season=1"]
    # A copy listed is gone: no list found before is shown again.
    assert told["gone"] == ["season=2"]
    assert told["empty"] == ["season=2&again=1"]


def test_a_pack_that_brings_nothing_new_stands_with_what_cannot_be_chosen() -> None:
    assert _run("nothingNew") == {
        "first": 1,
        "never": True,
        "why": "It holds nothing that is missing, and is no better than what is here",
        "button": False,
    }


def test_a_copy_is_asked_for_at_the_second_press_and_only_once() -> None:
    told = _run("choose")
    assert told["opened"] == {"posted": 0, "expanded": "true"}
    assert told["posted"] == [
        ["/api/downloads/tv-9/copies", {"id": "c1", "season": 2, "episode": 5}]
    ]
    assert told["chosen"] == [{"chosen": {"ref": "tv-9"}, "items": []}]
    assert told["backs"] == 1


def test_a_refused_choice_says_why_what_to_do_and_that_nothing_changed() -> None:
    told = _run("refused")
    for code, got in told.items():
        assert got["said"].startswith(("Said of", "Not ready.")), code
        assert got["said"].count("Nothing changed.") == (code != "network_error"), code
        assert got["backs"] == 0, code
    assert told["search_again"]["presses"] == ["Search again"]
    assert told["gone"]["presses"] == ["Search again"]
    assert told["already_coming"]["presses"] == ["Back to Downloads"]
    assert told["unavailable"]["presses"] == ["Take this"]
    assert told["no_room"]["said"] == "Said of no_room. Choose another copy. Nothing changed."
    assert told["gone"]["said"] == "Said of gone. Nothing changed."


def test_a_search_with_no_copies_says_which_kind_of_nothing_it_is() -> None:
    told = _run("nothing")
    assert told["none"]["words"] == [
        "No copies anywhere yet",
        "mediaman looks again tomorrow at 19:10, by itself.",
    ]
    assert told["unheard"]["words"] == [
        "Not every source could be asked",
        "Beacon is at its limit for today.",
    ]
    assert told["spent"]["words"] == [
        "Today’s searches are used up",
        "Said of day_used.",
        "Searches start again tomorrow at 02:00.",
    ]
    assert told["spent"]["press"] == []
    assert told["silent"]["press"] == ["Try again"]
    assert told["untracked"]["press"] == []
