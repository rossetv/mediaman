"""The seasons of a title's page (static/js/title/seasons.js, episodes.js), under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_season_list_harness.js"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    # A day and its month are held together on screen.
    return json.loads(result.stdout.replace("\xa0", " "))


def test_one_season_shows_the_one_play_starts_in_else_the_first_here():
    assert _run("which") == {
        "firstHere": "Season 2 of 17",
        "plays": "Season 3 of 17",
        "none": "Season 1 of 3",
        "one": "Season 2",
        "oneList": 0,
        "withSpecials": "Season 2",
        "specials": "Specials",
        "stays": "Season 2 of 17",
    }


def test_a_one_season_show_says_the_season_s_own_name_once_in_the_bar():
    out = _run("ownName")
    plain = out["plain"]
    assert out["own"] == f"The Long Winter · {plain}"
    assert out["numbered"] == f"The Long Winter · {plain}"
    assert out["asTitle"] == plain
    # A show of more seasons names it in its list.
    assert "Long Winter" not in out["listed"]


def test_episodes_that_came_with_the_title_are_drawn_at_once_with_an_admin_s_menu():
    out = _run("seeded")
    assert (out["admin"]["asked"], out["admin"]["more"]) == (0, 1)
    assert (out["viewer"]["asked"], out["viewer"]["more"]) == (0, 0)
    assert "1 watched" in out["viewer"]["facts"]


def test_a_season_partly_here_counts_all_of_its_episodes_in_the_bar():
    assert "8 episodes" in _run("partlyCount")


def test_the_list_holds_every_season_with_how_it_stands_and_specials_last():
    out = _run("list")
    rows = out["rows"]
    assert {n: r["stands"] for n, r in rows.items()} == {
        "1": "Not here",
        "2": "",
        "7": "On hold",
        "10": "Out 14 Mar",
        "11": "Not here",
        "12": "Not here",
        "13": "5 of 8 here",
    }
    assert rows["11"]["rest"] == "Deleted by an admin"
    assert rows["12"]["rest"] == "Can’t be asked for yet"
    assert rows["7"]["rest"].endswith("It carries on by itself")
    # A season partly here has its Get over its episodes, not in the list.
    assert rows["13"]["press"] is None
    assert out["order"][0] == "s1"
    assert out["order"][-1] == "s0"
    assert out["foot"] == "1 of 17 seasons here"
    assert out["current"] == "true"


def test_a_tick_means_watched_and_nothing_else():
    assert _run("ticks") == {"before": 0, "here": "Watched", "partly": True, "ticks": [1, 0, 0]}


def test_the_season_play_starts_in_is_next_up_and_says_what_is_here_under_it():
    row = _run("nextUp")
    assert (row["stands"], row["rest"]) == ("Next up", "5 of 8 here")


def test_a_viewer_has_no_season_menu_and_an_admin_may_delete_a_kept_season():
    out = _run("keptSeen")
    for season in ("two", "three"):
        assert out["viewer"][season]["kept"] is None
        assert out["viewer"][season]["menu"] is None
    assert out["viewer"]["two"]["inList"] is True
    admin = out["admin"]
    assert admin["two"]["kept"] == "Kept for 30 days"
    assert admin["two"]["inList"] is False
    assert admin["two"]["menu"] == [
        "Change how long it’s kept",
        "Languages and subtitles",
        "Delete Season 2",
    ]
    assert admin["three"]["kept"] is None
    assert admin["three"]["menu"] == ["Keep Season 3", "Languages and subtitles", "Delete Season 3"]
    # A show kept whole keeps every season of it.
    assert out["whole"]["three"]["kept"] == "Kept"
    assert "Delete Season 3" in out["whole"]["three"]["menu"]
    assert out["viewerWhole"]["three"]["menu"] is None


def test_the_menu_keeps_deletes_and_opens_the_languages_of_the_season_on_show():
    out = _run("menuPresses")
    assert out["keep"] == [["4403", "Harbour Lights", None, 3]]
    assert out["remove"] == [["1234", "Harbour Lights", [{"id": "4403", "number": 3}]]]
    assert len(out["langs"]) == 1


def test_a_season_s_languages_stand_for_all_its_episodes_here():
    out = _run("languages")
    assert out["season"] == {"name": "Season 3", "keys": ["7001", "7002"]}
    assert (out["key"], out["episode"]) == ("7001", 1)


def test_a_season_s_delete_says_it_is_asking_and_takes_one_press_meanwhile():
    assert _run("deleteWaits") == {
        "asking": ["Asking…", "true"],
        "sending": ["Deleting…", "true"],
        "over": ["Delete Season 3", None],
        "asked": 1,
    }


def test_a_season_s_delete_left_behind_with_its_title_is_pressed_anew():
    assert _run("deleteLeft") == {
        "back": "Delete Season 3",
        "asked": 2,
        "label": "Asking…",
        "dropped": 0,
        # Another title's page gives up what was still being asked about.
        "another": 1,
    }


def test_the_watched_run_before_next_up_folds_and_stays_until_one_is_unmarked():
    out = _run("fold")
    assert out["shut"] == {"row": "Episodes 1 to 4", "open": "false", "list": [5, 6, 7, 8]}
    assert out["opened"] == {"row": "Episodes 1 to 4", "open": "true", "list": list(range(1, 9))}
    # The next one marked does not pull the row away, nor change what it holds.
    assert out["marked"] == out["opened"]
    assert out["unmarked"]["row"] == "Episodes 1 to 3"
    assert out["gone"]["row"] is None


def test_only_three_or_more_watched_from_the_start_of_next_up_s_season_fold():
    out = _run("folds")
    assert out["three"]["row"] == "Episodes 1 to 3"
    assert out["two"]["row"] is None
    # A run that ends before Next up folds alone.
    assert out["gap"] == {"row": "Episodes 1 to 4", "first": 5, "pills": []}
    assert out["elsewhere"]["row"] is None
    assert out["long"] == {"row": "Episodes 1 to 34", "first": 35, "pills": []}
    # The fold comes first, and the parts cut what is left after it.
    assert out["longer"]["first"] == 5
    assert out["longer"]["pills"][0] == "5 to 29"


def test_next_up_is_the_episode_play_names_wherever_the_way_back_leads():
    assert _run("nextByPlace") == {
        "first": {"fold": "Episodes 1 to 4", "next": "5"},
        "marked": "6",
    }


def test_a_season_shown_again_is_folded_shut_and_one_come_back_to_is_as_it_was():
    assert _run("foldKept") == {
        "back": {"season": "Season 3 of 17", "open": "true"},
        "again": "false",
    }


def test_before_and_after_lead_to_the_nearest_seasons_that_are_here():
    out = _run("steps")
    assert out["two"] == ["Season 3"]
    assert out["thirteen"] == ["Season 3", "Season 17"]
    assert (out["then"], out["focused"]) == ("Season 17 of 17", "sa-pick")


def test_a_refused_press_says_why_over_its_season_and_two_answer_for_themselves():
    out = _run("ask")
    assert out["offered"] == "Get back"
    assert out["busy"] == "true"
    assert out["sent"] == [[1], [15]]
    assert out["fifteen"] == ["None of this season is here yet.", None]
    assert out["refused"] == ["That is a lot of asking for one day.", "Try again"]
    assert out["again"]["sent"] == [1]
    assert out["again"]["said"] != out["refused"][0]
    assert out["final"] == ["It was removed by an admin.", None]


def test_a_press_that_takes_its_button_away_leaves_the_focus_in_reach():
    out = _run("keepFocus")
    assert out["accepted"][0] == "sa-pick"
    assert out["refused"] == ["btn", "Try again"]
    assert out["rest"][0] == "sr__go"


def test_only_a_whole_show_nobody_follows_yet_is_asked_for_without_season_numbers():
    out = _run("all")
    assert out["some"] == {"words": "Get the other 2 seasons", "sent": [1, 15]}
    assert out["none"] == {"words": "Get all 60 seasons", "sent": None}
    # A season half here is one of those the press brings.
    assert out["half"] == "Get the rest"
    # What an admin deleted comes back only by its own press.
    assert out["deleted"] == {"words": "Get the other 59 seasons", "first": 1, "last": 59}


def test_a_switch_off_is_said_by_its_episodes_at_once_and_undo_gives_the_switch_the_focus():
    out = _run("undo")
    assert out["season"] == {"said": ["Not fetched", "Not fetched"], "focused": ["btn", "Cancel"]}
    partly, none, landing = out["rows"]
    assert partly == "The next one airs on 2 January 2027."
    assert (none, landing) == ("None of this season is here yet.", None)
    assert out["episode"]["focused"] == ["tog", "Fetch episode 2"]


def test_a_season_of_a_show_that_is_not_here_counts_its_episodes():
    assert _run("away") == ["2024 · 8 episodes", "8 episodes"]


def test_an_episode_found_in_a_season_that_is_not_here_shows_it_and_has_the_focus():
    out = _run("findAway")
    assert out["season"] == "Season 13 of 60"
    assert (out["scrolled"], out["focused"]) == (True, True)
    assert out["asked"][-1] == "/api/watch/title/show-1234/season/13"


def test_an_opened_season_lists_missing_episodes_in_their_place_and_no_switch_for_a_viewer():
    out = _run("episodes")
    assert [(e["n"], e["here"], e.get("said"), e.get("on")) for e in out["list"]] == [
        (1, True, None, None),
        (2, True, None, None),
        (3, False, "Not fetched", None),
        (4, True, None, None),
        (5, False, "Out 17 Oct", None),
    ]
    assert out["asked"] == ["/api/watch/title/show-1234/season/3"]
    assert out["more"] == [["7001", 1, None], ["7001", 1, "file of 3/1"]]


def test_a_season_with_lost_files_offers_each_and_all_of_them_again():
    out = _run("lost")
    one, two, every = (
        "Get episode 2 again",
        "Get episode 3 again",
        "Get the lost episodes of Season 3 again",
    )
    assert out["line"].startswith("The files of 2 episodes can’t be found")
    assert out["offered"] == [
        ["Get them again", every, None],
        ["Get it again", one, None],
        ["Get it again", two, None],
    ]
    # One press at a time, of the one pressed.
    assert [b[0] for b in out["busy"]] == ["Get them again", "Checking…", "Get it again"]
    assert [b[2] for b in out["busy"]] == ["true"] * 3
    assert out["sent"] == [["/api/watch/title/show-1234/again", {"season": 3, "episodes": [2]}]]
    assert (out["refused"], out["cleared"]) == ("The disk is away.", True)
    assert out["all"] == [2, 3]
    assert out["toasts"] == ["It is there again."]
    # Refused or not, the page is read again after each of the two.
    assert out["read"] == [2, 2]
    assert out["out"] == []


def test_a_press_for_a_lost_file_never_leaves_the_focus_on_another_press():
    out = _run("lostFocus")
    assert out["one"] == {"button": False, "at": "2", "takes": True}
    assert out["all"] == {"button": False, "at": "sa-pick", "takes": True}


def test_a_refused_press_for_a_lost_file_has_the_page_read_again_and_keeps_its_words():
    assert _run("lostRefused") == {
        "refreshed": 1,
        "said": "It isn’t looked for any more.",
        "button": False,
        "focused": True,
    }


def test_a_long_season_comes_25_at_a_time_from_the_part_that_plays_next():
    out = _run("parts")
    assert out["first"] == [51, 75, 25]
    assert out["pills"] == ["1 to 25", "26 to 50", "51 to 75", "76 to 100"]
    assert out["then"] == 76


def test_a_switch_off_is_sent_at_the_press_and_undo_or_a_refusal_turns_it_on_again():
    out = _run("switchOff")
    body = {"season": 3, "episodes": [2]}
    assert out["pressed"] == {
        "on": ["false", "true"],
        "said": "Not fetched",
        "sent": [["/api/watch/manage/show-1234/wanted", {"wanted": False, **body}]],
    }
    assert out["stale"] == ["false", "true"]
    assert out["refused"] == {"on": ["true", "true"], "said": "The download program is busy."}
    assert out["undone"] == {"on": ["true", "true"], "sent": {"wanted": True, **body}}


def test_only_switching_off_is_confirmed_and_a_turned_down_dialog_says_nothing():
    assert _run("switchOffTurnedDown") == {
        "turnedDown": {"on": "true", "said": False},
        "confirm": ["stop getting this title", "stop getting this title"],
        "sent": [False, False, True],
    }


def test_on_again_is_sent_only_after_the_off_was_answered():
    out = _run("switchBack")
    assert out["before"] == 1
    assert [b["wanted"] for b in out["after"]] == [False, True]
    assert out["on"] == "true"


def test_undo_of_a_season_brings_back_only_the_episodes_that_were_wanted():
    assert _run("undoOfOne") == [
        {"wanted": False, "season": 3},
        {"wanted": True, "season": 3, "episodes": [2]},
    ]


def test_a_season_only_some_of_which_is_fetched_offers_the_rest_by_one_press():
    out = _run("oneWanted")
    assert out["over"] == "One more is looked for."
    assert out["press"] == "Get the rest"
    assert [(e["n"], e["said"], e["on"]) for e in out["episodes"]] == [
        (2, "Almost ready", None),
        (3, "Looking for it", "true"),
        (4, "Not fetched", "false"),
    ]
    assert out["sent"] == {"wanted": True, "season": 3}


def test_a_season_nobody_asked_for_shows_its_episodes_and_keeps_its_get():
    out = _run("unasked")
    assert (out["before"], out["again"]) == (1, 1)
    assert (out["over"], out["get"]) == ("None of this season is here yet.", "Get Season 1")
    assert out["urls"] == ["/api/watch/title/tmdb-tv-601/season/1"]
    assert out["episodes"] == [{"n": 1, "here": False, "said": "14 Mar", "on": None}]


def test_find_takes_a_number_or_a_name_and_drops_an_answer_to_what_is_no_longer_typed():
    out = _run("find")
    assert out["number"] == {
        "hits": ["Season 20", "Season 1, episode 20"],
        "under": ["20 episodes", "Episode 20"],
        "list": True,
    }
    assert out["waiting"] == ""
    assert out["urls"] == [
        "/api/watch/title/show-1234/find?q=tide",
        "/api/watch/title/show-1234/find?q=lamp",
    ]
    assert out["late"] == []
    assert "lamp" in out["nothing"]
    assert out["after"] == {"hits": [], "list": False}


def test_a_found_episode_shows_its_season_and_takes_the_focus():
    assert _run("jump") == {
        "closed": True,
        "url": "/api/watch/title/show-1234/season/5",
        "focused": "/watch/play/7020",
        "scrolled": "h20",
    }


def test_a_found_episode_among_the_folded_ones_opens_them():
    out = _run("jumpFolded")
    assert out["season"] == "Season 3 of 17"
    assert out["list"] == list(range(1, 9))
    assert out["focused"] == "/watch/play/7002"


def test_another_title_starts_afresh_and_hears_nothing_of_the_last_ones_presses():
    out = _run("another")
    assert out["closed"] is True
    assert out["shown"] == "Season 2 of 17"
    assert out["said"] == [
        "None of this season is here yet.",
        "Evicted yesterday to make room for Saltmarsh.",
    ]


def test_a_switch_sent_and_read_lets_go_though_another_season_was_shown():
    out = _run("letGo")
    assert out["off"] == ["None of this season is here yet.", True]
    assert out["again"].startswith("40%")


def test_what_is_read_after_a_switch_was_sent_holds_whatever_it_says():
    assert _run("readAgainst") == [None, "Cancel"]


def test_a_season_plex_lists_shows_though_the_downloader_has_no_file_of_it():
    assert _run("heldByPlexAlone") == {"season": "Season 2 of 17", "episodes": 1}


def test_a_viewer_can_ask_for_seasons_while_nothing_moves_and_not_while_downloads_are_out():
    assert _run("viewerWaits") == {"waiting": [True] * 3, "out": [False] * 3}


def test_a_missing_season_gone_to_has_the_focus_on_its_button_and_not_on_get():
    assert _run("jumpMissing") == {"focused": "sa-pick", "asked": 0}


def test_a_held_episode_switched_off_still_says_why_it_does_not_play():
    assert _run("heldOff") == ["Plex isn’t set up", "Not fetched"]


def test_what_was_shown_of_one_title_is_not_shown_on_another():
    assert _run("openOfAnotherTitle") == "Season 2 of 17"


def test_a_season_that_cannot_be_played_just_now_leads_nowhere_and_is_got_again_from_its_bar():
    out = _run("awaySeason")
    assert "Can’t be played right now" in out["facts"]
    assert (out["label"], out["first"], out["strip"]) == ("Get Season 1 again", True, None)
    assert out["links"] == [None, None]
    # Under the name: beside it, it would cut the name short.
    assert (out["listed"]["stands"], out["listed"]["rest"]) == ("", "Can’t be played right now")
    assert out["listed"]["press"] == "Get it again"
    assert (out["busy"], out["refused"]) == ("true", "No room.")
    assert [s["url"] for s in out["sent"]] == ["/api/watch/title/tmdb-tv-601/again"] * 2
