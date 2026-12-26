"""The season list of a title's page (static/js/title/seasons.js, episodes.js), under node."""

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


def test_sixty_seasons_fold_and_a_run_opens_to_a_tile_for_each():
    out = _run("fold")
    assert out["before"] == [
        "Seasons 1 to 12",
        "Seasons 13 to 22",
        "Season 23",
        "Seasons 24 to 28",
        "Seasons 29 to 59",
        "Season 60",
    ]
    assert out["tilesShut"] == 0
    assert out["tiles"] == list(range(1, 13))
    assert out["under"] == "Season 2"
    assert out["asked"] == ["/api/watch/title/show-1234/season/2"]
    assert out["focused"] == "3"
    assert out["split"][3:7] == ["Season 24", "Season 25", "Season 26", "Season 27"]


def test_a_deleted_season_is_not_folded_in_with_those_never_here():
    assert _run("foldRemoved") == ["Seasons 29 to 39", "Season 40", "Seasons 41 to 59"]


def test_a_new_state_changes_its_own_row_and_leaves_the_focus():
    out = _run("redraw")
    assert out == {
        "sameRows": True,
        "sameMarks": True,
        "focusKept": True,
        "said": "80% · 3 min left",
    }


def test_a_refused_press_says_why_in_its_row_and_two_seasons_answer_for_themselves():
    out = _run("ask")
    assert out["busy"] == ["true", "true"]
    assert out["sent"] == [[1], [15]]
    assert out["refused"] == ["That is a lot of asking for one day.", out["wasSaid"]]
    assert out["back"] == [None, None]
    assert out["offered"] == "Try again"
    assert out["again"]["sent"] == [1]
    assert out["again"]["said"] != out["refused"][0]
    assert out["final"] == ["It was removed by an admin.", None]


def test_only_a_whole_show_nobody_follows_yet_is_asked_for_without_season_numbers():
    out = _run("all")
    assert out["some"] == {"words": "Get the other 2 seasons", "sent": [1, 15]}
    assert out["none"] == {"words": "Get all 60 seasons", "sent": None}
    assert out["times"] == 1
    # A season half here is one of those the press brings.
    assert out["half"] == "Get the rest"


def test_a_press_for_many_seasons_leaves_out_what_an_admin_deleted():
    assert _run("allButDeleted") == {
        "some": {"words": "Get the other 2 seasons", "sent": [1, 15]},
        "none": {"words": "Get the other 59 seasons", "first": 1, "last": 59},
    }


def test_a_press_that_takes_its_button_away_leaves_the_focus_in_the_list():
    out = _run("keepFocus")
    assert out["accepted"][0] == "sl-1"
    assert out["refused"] == ["sl-15", "Try again"]
    assert out["rest"][0] == "sl-1"
    assert out["run"][0] == "run 13"


def test_a_switch_off_is_said_by_its_episodes_at_once_and_undo_gives_the_switch_the_focus():
    out = _run("undo")
    assert out["season"] == {
        "said": ["Not fetched", "Not fetched"],
        "focused": ["sl-3", "Cancel"],
    }
    partly, none, landing = out["rows"]
    assert partly == "6 of 10 here · The next one airs on 2 January 2027"
    assert (none, landing) == ("10 episodes", None)
    assert out["episode"]["focused"] == ["sl-3", "Fetch episode 2"]


def test_a_season_of_a_show_that_is_not_here_counts_its_episodes():
    assert _run("away") == ["8 episodes · 2024", "8 episodes"]


def test_an_episode_found_in_a_season_that_is_not_here_opens_it_and_has_the_focus():
    out = _run("findAway")
    assert out["row"]
    assert (out["open"], out["scrolled"], out["focused"]) == (True, True, True)
    assert out["asked"] == ["/api/watch/title/show-1234/season/13"]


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
    assert out["shut"] is None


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
    assert out["read"] == [2, 3]
    assert out["out"] == []


def test_a_press_for_a_lost_file_never_leaves_the_focus_on_another_press():
    out = _run("lostFocus")
    assert out["one"] == {"button": False, "at": "2", "takes": True}
    assert out["all"] == {"button": False, "at": "sl__open", "takes": True}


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


def test_an_admin_keeps_and_deletes_a_season_and_a_kept_one_offers_no_delete():
    out = _run("tools")
    assert out["offered"] == ["Keep", "Delete", ""]
    assert out["keep"] == [["4403", "Harbour Lights", None, 3]]
    assert out["remove"] == [["1234", "Harbour Lights", [{"id": "4403", "number": 3}]]]
    assert out["kept"] == ["Kept", ""]


def test_a_season_s_delete_says_it_is_asking_and_takes_one_press_meanwhile():
    assert _run("deleteWaits") == {
        "asking": ["Asking…", "true"],
        "sending": ["Deleting…", "true"],
        "over": ["Delete", None],
        "asked": 1,
    }


def test_a_season_s_delete_left_behind_with_its_title_is_pressed_anew():
    assert _run("deleteLeft") == {
        "back": "Delete",
        "asked": 2,
        "label": "Asking…",
        "dropped": 0,
        # Another title's page gives up what was still being asked about.
        "another": 1,
    }


def test_a_season_s_more_stands_for_all_its_episodes_here():
    [item] = _run("tools")["more"]
    assert item["season"] == {"name": "Season 3", "keys": ["7001"]}
    assert (item["key"], item["episode"]["number"]) == ("7001", 1)


def test_a_season_only_some_of_which_is_fetched_offers_the_rest_by_one_press():
    out = _run("oneWanted")
    assert out["row"] == "6 of 10 here · One more is looked for"
    assert out["press"] == "Get"
    assert [(e["n"], e["said"], e["on"]) for e in out["episodes"]] == [
        (2, "Almost ready", None),
        (3, "Looking for it", "true"),
        (4, "Not fetched", "false"),
    ]
    assert out["sent"] == {"wanted": True, "season": 3}


def test_a_season_nobody_asked_for_opens_on_its_episodes_and_keeps_its_get():
    out = _run("unasked")
    assert (out["before"], out["band"], out["get"], out["again"]) == (0, 0, True, 1)
    assert out["urls"] == ["/api/watch/title/tmdb-tv-601/season/1"]
    assert out["episodes"] == [{"n": 1, "here": False, "said": "14 Mar", "on": None}]


def test_find_takes_a_number_or_a_name_and_drops_an_answer_to_what_is_no_longer_typed():
    out = _run("find")
    # "Get the other N" is of the whole list, and stands in nobody's way to what was found.
    assert out["number"] == {
        "rest": True,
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


def test_a_found_episode_opens_its_run_and_season_and_takes_the_focus():
    out = _run("jump")
    assert out == {
        "value": "",
        "url": "/api/watch/title/show-1234/season/5",
        "focused": "/watch/play/7020",
        "scrolled": "h20",
    }


def test_another_title_starts_shut_and_hears_nothing_of_the_last_ones_presses():
    out = _run("another")
    assert out["open"] == "false"
    assert out["said"] == ["Evicted yesterday to make room for Saltmarsh", "8 episodes"]


def test_a_switch_sent_and_read_lets_go_of_its_row_though_the_season_is_shut():
    out = _run("letGo")
    assert out["off"] == ["8 episodes", True], "it can be asked for again"
    assert out["again"][0].startswith("40%")


def test_what_is_read_after_a_switch_was_sent_holds_whatever_it_says():
    assert _run("readAgainst") == [None, "Cancel"]


def test_a_season_plex_lists_opens_though_the_downloader_has_no_file_of_it():
    assert _run("heldByPlexAlone") == {"tag": "BUTTON", "episodes": 1}


def test_a_viewer_can_ask_for_seasons_while_nothing_moves_and_not_while_downloads_are_out():
    assert _run("viewerWaits") == {"waiting": [True] * 3, "out": [False] * 3}


def test_a_missing_season_found_has_the_focus_on_its_head_and_not_on_get():
    out = _run("jumpMissing")
    assert out["season"][1] == "sl__open"


def test_a_held_episode_switched_off_still_says_why_it_does_not_play():
    assert _run("heldOff") == ["Plex isn’t set up", "Not fetched"]


def test_what_was_open_of_one_title_is_not_opened_on_another():
    assert _run("openOfAnotherTitle") == []
