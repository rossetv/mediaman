"""The Watch page's row of what a person asked for and has not watched, run under node against a
fake DOM."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_asked_harness.js"


_run = partial(run_harness, HARNESS, env={"TZ": "Europe/Dublin"})


def test_each_card_says_what_the_panel_says_of_the_title() -> None:
    out = _run("drawn")
    ready = [
        "Arrived today",
        "Arrived yesterday",
        "Arrived 3 days ago",
        "Ready",
        "Arrived 2 days ago",
        "Started",
    ]
    days = ["Out 14\xa0Dec", "At home from 1\xa0Mar"]
    # Before the strip has answered, nothing is claimed that the row's own answer cannot tell.
    assert out["before"] == [*ready, "Almost ready", "", "", *days, "", ""]
    assert out["lines"] == [
        *ready,
        "Almost ready",
        "9 min",
        "Still looking",
        "Out 14\xa0Dec",
        "Finding…",
        "",
        "Getting it",
    ]
    assert out["news"] == [True, True, True, False, True] + [False] * 8
    assert out["read"] == ["9 minutes"]
    assert (out["skeleton"], out["after"], out["title"]) == (False, "next", "You asked for")


def test_a_poster_fills_with_colour_and_has_no_bar() -> None:
    out = _run("drawn")
    assert out["fills"] == ["100"] * 7 + ["38", "0", "0", "0", "0", "12"]
    assert out["greys"] == [False] * 7 + [True] * 6
    assert out["bars"] == 0


def test_only_a_title_that_is_there_counts_as_one_to_watch() -> None:
    assert _run("drawn")["playable"] == [True] * 6 + [False] * 7


def test_what_was_just_asked_for_stands_first_at_once() -> None:
    # Not after the pause between two askings that anything else waits for.
    assert _run("asked_now") == {"keys": ["movie-2", "movie-1"], "gets": 2}


def test_a_poster_fills_as_the_strip_says_and_the_card_keeps_its_place_and_focus() -> None:
    out = _run("filling")
    assert (out["same"], out["focused"]) == (True, True)
    assert (out["lines"], out["fills"], out["greys"]) == (["3 min"], ["80"], [True])
    # Asked once for the change, and on no timer of its own.
    assert (out["gets"], out["polls"]) == (2, 0)


def test_a_card_leaves_its_press_to_the_page_and_leads_only_to_its_title() -> None:
    out = _run("press")
    # The page opens the title of a press that nothing has taken.
    assert (out["taken"], out["went"]) == ([False] * 3, [])
    assert out["links"] == [["/title/movie-1"], ["/title/tmdb-movie-2"], ["/title/movie-3"]]


def test_a_show_only_partly_here_never_says_it_is_plainly_ready() -> None:
    out = _run("part_here")
    assert out["row"] == out["grid"] == ["3 of 6 ready", "3 of 10 ready", "Started"]
    assert out["read"] == "3 of 10 episodes are ready"


def test_see_all_says_the_same_as_the_row_however_long_it_stands_open() -> None:
    out = _run("grid_follows")
    assert out["heard"]["grid"] == out["heard"]["row"] == ["3 ready · Still looking", "9 min"]
    after = out["after"]
    # The grid keeps the order it was drawn in; the row puts what is there first.
    assert (
        sorted(after["grid"])
        == sorted(after["row"])
        == ["3 ready · Still looking", "Arrived today"]
    )


def test_a_season_says_how_many_play_and_is_ready_with_what_is_there_once_stopped() -> None:
    out = _run("partly")
    some = out["some"]
    assert some["lines"] == ["3 ready · 25 min"]
    assert (some["fills"], some["greys"]) == (["50"], [True])
    assert some["playable"] == [True]
    assert out["stopped"] == {"lines": ["Ready"], "greys": [False], "playable": [True]}


def test_a_title_the_strip_does_not_list_is_never_guessed_to_be_on_its_way() -> None:
    # The day one comes out is the server's own word, in the panel's words for it.
    assert _run("unlisted") == [
        "Looking for a copy",
        "Not available yet",
        "",
        "At home from 1\xa0Mar",
    ]


def test_what_cannot_move_says_it_is_on_hold_and_a_lost_strip_changes_nothing() -> None:
    out = _run("outage")
    assert out["held"] == {"lines": ["On hold"], "fills": ["38"], "going": False}
    # Still fetched where it is only the filing that stopped.
    assert out["unfiled"] == out["lost"] == ["38%"]


def test_a_title_and_what_the_server_says_are_never_markup() -> None:
    out = _run("text")
    assert (out["tags"], out["title"]) == (0, "<img src=x onerror=alert(1)>")
    assert out["lines"] == ["Arrived today", "<b>x</b>"]


def test_with_nothing_to_show_there_is_no_row_and_no_hole() -> None:
    assert _run("nothing") == {"row": False, "skeleton": False}


def test_a_row_that_did_not_load_leaves_no_hole_and_comes_when_asked_again() -> None:
    out = _run("failed")
    assert out["at"] == {"row": False, "skeleton": False}
    assert out["keys"] == ["movie-1"]


def test_a_title_leaves_once_watched_after_a_moment_and_comes_back_with_an_undo() -> None:
    out = _run("watched")
    assert out["shown"] == ["movie-1", "movie-2"]
    assert (out["left"], out["keys"]) == (["movie-1"], ["movie-2"])
    assert out["none"] is False
    assert out["back"] == ["movie-2"]


def test_a_card_just_marked_shows_its_mark_before_it_goes() -> None:
    out = _run("marked")
    assert out["gets"] == [1, 2]
    # By whichever of its refs the row holds it.
    assert out["by"] == [0, 1]


def test_a_mark_or_an_undo_of_the_persons_own_waits_for_no_earlier_asking() -> None:
    out = _run("own_marks")
    assert out["keys"] == [["movie-2", "movie-3"], ["movie-3"], ["movie-2", "movie-3"]]
    # What else calls for a look still waits.
    assert out["others"] == [0, 1]


def test_an_answer_from_before_an_undo_does_not_take_the_card_away() -> None:
    stays = [["movie-1", "movie-2"]] * 2
    assert _run("undone_in_flight") == {"early": stays, "late": stays, "shown": stays}


def test_a_title_that_arrives_is_lit_said_and_playable() -> None:
    out = _run("arrives")
    assert (out["asked"], out["keys"], out["focused"]) == (1, ["movie-2", "movie-1"], True)
    assert out["lines"] == ["Arrived today", "Arrived 3 days ago"]
    assert (out["greys"], out["news"]) == ([False, False], [True, True])
    assert (out["playable"][0], out["lit"]) == (True, ["movie-2"])
    assert (out["said"], out["after"]) == ("Film 2 is ready to watch.", [0, 0])


def test_under_reduced_motion_it_comes_without_the_light() -> None:
    assert _run("calm") == {"lines": ["Arrived today"], "lit": 0}


def test_the_row_asks_on_no_timer_of_its_own() -> None:
    assert _run("hidden")["gets"] == 1


def test_what_is_on_its_way_stays_while_a_service_does_not_answer() -> None:
    # The one ready is gone from the answer; the one downloading stays in the row.
    assert _run("unanswered") == {"keys": ["movie-1", "movie-2"]}


def test_a_card_that_did_not_change_is_left_alone_with_the_focus_in_it() -> None:
    out = _run("unchanged")
    assert (out["same"], out["focused"]) == (True, True)
    assert out["keys"] == ["movie-1", "movie-2", "movie-3"]
    # Told of a change again and again, it asks once, and not at once.
    assert (out["gets"], out["lit"]) == ([1, 2], 0)


def test_the_row_has_a_limit_and_its_grid_has_them_all() -> None:
    assert _run("many") == {
        "row": [20, 20],
        "more": True,
        "said": "27",
        "grid": 27,
        "total": 27,
        "next": None,
    }


def test_a_title_in_continue_watching_is_not_repeated_and_not_counted() -> None:
    out = _run("continued")
    assert (out["keys"], out["total"], out["grid"]) == (["movie-1"], "1", 1)
    # Dismissed there, it comes here; with its Undo it goes again at once.
    assert out["dismissed"] == [["movie-1", "movie-2"], ["Arrived today", "Started"]]
    assert out["undone"] == [["movie-1"], "1", 2]


def test_one_marked_as_watched_in_continue_watching_never_shows_here() -> None:
    assert _run("continued_mark") == {"early": ["movie-1"], "keys": ["movie-1"]}


def test_with_all_of_it_in_continue_watching_there_is_no_row() -> None:
    out = _run("all_continued")
    assert (out["row"], out["skeleton"], out["grid"]) == (False, False, 0)
    assert (out["alone"], out["left"]) == (["movie-1"], ["movie-1"])


def test_a_grid_opened_before_the_row_is_there_waits_for_it() -> None:
    out = _run("grid_first")
    assert (out["first"], out["then"], out["next"], out["gets"]) == (0, 2, None, 1)


def test_a_grid_that_did_not_load_says_so_and_can_be_tried_again() -> None:
    assert _run("grid_failed") == {"failed": True, "then": 1}


def test_a_row_whose_titles_are_all_replaced_stays() -> None:
    assert _run("replaced") == {"keys": ["movie-2"], "same": True, "left": ["movie-1"]}


def test_a_mark_made_while_an_answer_is_on_its_way_is_not_lost() -> None:
    out = _run("in_flight")
    late = {"stale": ["movie-1", "movie-2"], "keys": ["movie-2"], "gets": 3}
    assert out == {"soon": late, "late": late}


def test_the_row_s_clip_leaves_room_for_an_arrival_s_glow_and_moves_nothing() -> None:
    css = (
        Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch_asked.css"
    ).read_text(encoding="utf-8")
    room = re.search(
        r"\.asked-row \.watch-row__scroll \{ padding-top: (\d+)px; margin-top: -(\d+)px; \}", css
    )
    glow = re.search(r"box-shadow: 0 0 (\d+)px", css)
    assert room
    assert glow
    assert room[1] == room[2]
    assert int(glow[1]) < int(room[1])


def test_behind_what_the_address_names_the_row_waits_until_the_home_is_shown() -> None:
    assert _run("behind") == {"before": 0, "after": 1, "keys": ["movie-1"]}


def test_no_title_stands_both_in_this_row_and_in_up_next_or_new_in_the_library() -> None:
    out = _run("notTwice")
    assert out["asked"] == ["movie-2", "movie-3"]
    assert out["recent"] == ["movie-9"]
    # With nothing left there, the row's heading is the library's, and it is no row to scroll.
    assert out["emptied"] == ["Your library", False]


def test_a_focused_card_that_leaves_new_in_the_library_hands_on_the_focus() -> None:
    # The next card there, else the one before; with none left, the neighbouring row.
    assert _run("recentFocus") == {
        "next": "movie-3",
        "before": "movie-1",
        "none": "watch-row__scroll",
    }


def test_what_is_still_to_come_of_a_title_that_just_arrived_is_listed() -> None:
    assert _run("still_to_come") == ["movie-2"]


def test_the_server_is_told_what_stands_at_the_lead_s_foot() -> None:
    assert _run("asks_by_arrived") == [
        "/api/watch/asked?arrived=movie-1&arrived=show-2",
        "/api/watch/asked?up_next=movie-1&up_next=show-2",
    ]
