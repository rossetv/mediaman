"""The Watch page's row of what a person asked for and has not watched, run under node against a
fake DOM."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "watch_asked_harness.js"


def _run(scenario: str) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "TZ": "Europe/Dublin"},
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_title_asked_for_has_a_card_saying_when_it_can_be_watched() -> None:
    out = _run("drawn")
    ready = [
        "Arrived today",
        "Arrived yesterday",
        "Arrived 3 days ago",
        "Ready to watch",
        "Arrived 2 days ago",
        "Started",
    ]
    # Before the strip has answered, nothing is claimed that the row's own answer cannot tell.
    assert out["before"] == [
        "Nearly there",
        "Downloading",
        "Looking",
        "Out 14\xa0Dec",
        "Out 1\xa0Mar 2027",
        "Coming",
        "Getting it",
    ]
    assert out["lines"] == [
        *ready,
        "Nearly there",
        "9 min left",
        "Looking",
        "Out 14\xa0Dec",
        "Out 1\xa0Mar 2027",
        "Coming",
        "Getting it",
    ]
    assert out["news"] == [True, True, True, False, True] + [False] * 8
    assert (out["skeleton"], out["after"]) == (False, "next")
    assert (out["title"], out["above"]) == ("You asked for", 0)


def test_a_poster_has_a_second_picture_only_while_something_is_to_come() -> None:
    out = _run("drawn")
    assert out["fills"] == ["100"] * 7 + ["38", "0", "0", "0", "0", "12"]
    assert out["greys"] == [False] * 7 + [True] * 6


def test_a_film_that_is_there_is_played_from_its_poster() -> None:
    out = _run("drawn")
    assert out["plays"][:6] == [f"/watch/play/{n}?resume=1" for n in (1, 2, 3, 4, 5, 12)]
    assert out["plays"][6:] == [None] * 7
    assert out["playName"] == "Play Film 1"


def test_a_show_there_plays_from_its_poster_whether_or_not_the_strip_offers_it() -> None:
    assert _run("ready_show") == {"unheard": ["/watch/play/21"], "heard": ["/watch/play/21"]}


def test_a_poster_fills_as_the_strip_says_and_the_card_keeps_its_place_and_focus() -> None:
    out = _run("filling")
    assert (out["same"], out["focused"]) == (True, True)
    assert (out["lines"], out["fills"], out["greys"]) == (["3 min left"], ["80"], [True])
    # Asked once for the change, and on no timer of its own.
    assert (out["gets"], out["polls"]) == (2, 0)


def test_what_is_not_searched_yet_says_it_is_being_looked_for_as_the_list_does() -> None:
    assert _run("just_asked") == {"lines": ["Looking", "Not available yet", "On hold"]}


def test_a_title_the_strip_does_not_list_is_never_guessed_to_be_on_its_way() -> None:
    assert _run("unlisted") == ["Looking", "Not available yet", "On hold", "Looking"]


def test_a_show_partly_there_shows_its_count_and_reads_out_the_whole_sentence() -> None:
    out = _run("part_there")
    assert out["lines"] == ["3 of 10 ready", "1 of 3 ready", "1 still missing"]
    assert out["shown"] == ["true", "true", "true"]
    assert out["read"] == [
        "3 of 10 episodes are ready; 2 episodes are still missing",
        "1 of 3 episodes is ready",
        "1 episode is still missing",
    ]


def test_a_show_with_several_seasons_coming_counts_no_one_of_them_as_the_whole() -> None:
    assert _run("several_seasons") == {"words": ["Some ready", "Some ready"]}


def test_a_show_with_episodes_there_says_how_many_and_plays_while_the_rest_come() -> None:
    out = _run("partly")
    assert out == {
        "lines": ["3 of 8 ready"],
        "fills": ["44"],
        "greys": [True],
        "plays": ["/watch/play/5511?resume=1"],
    }


def test_what_cannot_move_says_it_is_on_hold_and_a_lost_strip_changes_nothing() -> None:
    out = _run("outage")
    assert out["held"] == ["On hold"] and out["lost"] == out["unfiled"]
    # Still fetched where it is only the filing that stopped.
    assert "On hold" not in out["unfiled"][0]


def test_while_setup_is_not_done_nothing_is_said_to_be_looked_for() -> None:
    assert _run("setup")["lines"] == ["Not looking yet"]


def test_a_day_is_a_day_of_the_persons_own_calendar() -> None:
    assert _run("late_evening")["lines"] == ["Arrived yesterday"]


def test_a_title_and_a_date_are_never_markup() -> None:
    out = _run("text")
    assert (out["tags"], out["title"]) == (0, "<img src=x onerror=alert(1)>")
    assert out["lines"] == ["Arrived today", "Coming"]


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


def test_a_title_that_arrives_shows_at_once_lit_said_and_playable_where_it_stands() -> None:
    out = _run("arrives")
    assert out["keys"] == ["movie-1", "movie-2"]
    assert (out["lines"][1], out["fills"][1]) == ("Ready to watch", "100")
    assert (out["plays"][1], out["lit"]) == ("/watch/play/2?resume=1", ["movie-2"])
    assert out["said"] == "Film 2 is ready to watch."
    # The grey picture stays while the colour runs up over it, and goes then.
    assert (out["greys"], out["filled"]) == ([False, True], [False, False])
    assert out["asked"] == 1
    assert out["then"] == {
        "keys": ["movie-2", "movie-1"],
        "greys": [False, False],
        "lines": ["Arrived today", "Arrived 3 days ago"],
        "focused": True,
    }
    assert out["after"] == [1, 0, 0]


def test_under_reduced_motion_it_comes_without_the_light() -> None:
    assert _run("calm") == {"lines": ["Ready to watch"], "greys": [False], "lit": 0}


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
