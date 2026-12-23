"""The Downloads panel's scripts run under node against a fake DOM: what the list shows, how it is
read again, and what a press does."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "downloads_list_harness.js"


@cache
def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _body(item: dict) -> dict:
    return _run("stopBody", json.dumps(item), "[]")


def test_one_list_by_when_it_can_be_watched_with_the_stuck_ones_first() -> None:
    out = _run("admin")
    assert (out["title"], out["rate"], out["expanded"]) == ("Downloads", "48\u00a0MB/s", "true")
    assert out["heads"] == [
        "Needs you",
        "Ready to watch",
        "On the way",
        "Show 3 more",
        "Still looking",
        "Coming up",
        "In the background · 1 leftover",
    ]
    assert out["keys"][:7] == [
        "head-needs",
        "movie-501",
        "movie-502",
        "tv-602",
        "tv-603",
        "movie-506",
        "head-ready",
    ]
    assert len(out["allWay"]) > 8 and "movie-505" in out["allWay"]
    assert out["back"] == ["movie-508:better", "kept:ab12", "movie-507:tried"]


def test_a_stuck_row_shows_its_reason_and_the_one_button_that_fixes_it() -> None:
    rows = _run("admin")["rows"]
    assert rows["movie-501"]["why"] == "The download is password protected"
    assert rows["movie-501"]["help"] == ["Try another copy"]
    assert rows["movie-502"]["help"] == ["Make room"]
    assert rows["tv-602"]["help"] == ["Resume"]
    assert rows["tv-601"]["help"] == []


def test_play_stands_where_the_time_would_and_only_where_it_can_be_played() -> None:
    rows = _run("admin")["rows"]
    assert (rows["tv-601"]["play"], rows["tv-601"]["when"]) == ("/watch/play/5511?resume=1", "")
    assert (rows["movie-510"]["play"], rows["movie-510"]["when"]) == (
        "/watch/play/7001?resume=1",
        "",
    )
    assert rows["movie-501"]["play"] is None


def test_a_row_opens_in_place_one_at_a_time_with_its_episodes_and_buttons() -> None:
    out = _run("admin")
    assert out["open"]["expanded"] == "true"
    assert out["open"]["ready"] == [f"/watch/play/551{n}?resume=1" for n in (1, 2, 3)]
    assert out["open"]["episodes"] == 8
    assert out["open"]["inside"][-2:] == ["Open title", "Stop"]
    assert out["oneOpen"] == ["movie-512"]


def test_a_viewer_is_shown_no_admin_s_word_or_button() -> None:
    out = _run("viewer")
    assert (out["title"], out["rate"]) == ("Your requests", "")
    assert not [h for h in out["heads"] if h.startswith(("Needs you", "In the background"))]
    buttons = {b for row in out["every"] for b in row["help"] + row["inside"]}
    assert buttons - {"1", "2", "3"} == {"Open title", "Cancel request"}
    for word in ("password", "Films", " GB", "Asked for", "for mia", "for jo", "Next look"):
        assert word not in out["all"], word


def test_a_row_that_moves_keeps_its_node_its_focus_and_stays_open() -> None:
    out = _run("reread")
    assert (out["same"], out["focus"], out["open"], out["slid"]) == (True, True, True, True)
    assert out["section"] == "head-ready"
    assert out["told"]["play"] == "/watch/play/9?resume=1"


def test_the_keyboard_on_a_row_that_goes_is_given_to_the_panel() -> None:
    out = _run("gone")
    assert out == {"row": None, "focus": "dlp__title"}


def test_a_press_answers_at_once_is_sent_once_and_says_why_it_failed() -> None:
    out = _run("press")
    assert out["busy"]["busy"] == ["Asking…"]
    assert out["posted"] == [["/api/downloads/movie-501/another", {"smaller": False}]]
    assert out["refused"]["errors"] == ["The indexers did not answer."]
    assert (out["refused"]["busy"], out["refused"]["help"]) == ([], ["Try another copy"])
    assert out["focus"] == "another"
    assert (out["after"]["when"], out["after"]["sub"]) == ("Looking", "Finding another copy")
    assert out["next"] == [2000]


def test_a_pressed_row_stays_in_view_with_the_keyboard_where_its_new_group_is_cut_short() -> None:
    out = _run("followed")
    resumed = out["resumed"]
    assert (resumed["row"], resumed["focus"], resumed["seen"]) == (True, True, ["tv-602"])
    # Six and the pressed one stand there, and the button counts the rest.
    assert f"Show {out['way'] - 6} more" in resumed["heads"]
    # Shown fewer by hand, it goes with the others.
    assert out["fewer"] is False
    copy = out["copy"]
    assert (copy["row"], copy["focus"], copy["seen"]) == (True, True, ["movie-508:better"])


def test_a_read_that_started_before_a_press_was_answered_does_not_undo_it() -> None:
    out = _run("stale")
    assert out["answered"]["sub"].endswith("next in 7 min")
    assert out["after"]["sub"].endswith("next in 6 min")


def test_stop_takes_the_row_out_at_once_and_undo_sends_nothing() -> None:
    out = _run("undo")
    assert out["hidden"] is None and out["stillHidden"] is None
    assert out["said"] == "Paper Lanterns stopped"
    assert out["what"] == {"method": "POST", "url": "/api/downloads/movie-512/stop", "body": {}}
    assert (out["posted"], out["postedAfterUndo"], out["back"]) == (0, 0, True)


def test_what_waits_is_sent_with_its_message_and_a_refused_one_comes_back_with_the_reason() -> None:
    out = _run("sendLate")
    assert out["messages"] == [
        "Paper Lanterns stopped",
        "Small Hours stopped. Any new episodes still come.",
    ]
    assert out["refused"]["errors"] == ["It is being imported."]
    assert out["gone"] is None
    assert [url for url, _ in out["posted"]] == [
        "/api/downloads/movie-512/stop",
        "/api/downloads/tv-601/stop",
    ]
    # The home page's cards and the chip are read again as what was pressed is done.
    assert out["now"] == [0, 1]
    assert out["cleared"] == "/api/downloads/movie-507%3Atried/clear"
    assert out["clearedSaid"] == "Cleared"


def test_a_remove_that_left_its_folder_says_so_once_by_name() -> None:
    [left] = _run("folderStays")["toasts"]
    assert "the download is removed, but its folder is still there" in left


def test_a_press_that_failed_with_no_reason_promises_nothing_and_reads_the_list_again() -> None:
    out = _run("folderStays")
    [error] = out["errors"]
    assert "no reason came back" in error and "Nothing was changed" not in error
    assert out["read"] == 1


def test_a_refusal_that_comes_after_the_panel_shut_is_still_told() -> None:
    assert _run("closedRefusal")["errors"] == ["Paper Lanterns: It is being imported."]


def test_a_refused_or_lost_stop_or_remove_is_told_by_name_with_the_panel_open() -> None:
    out = _run("toldRefusal")
    assert out["errors"] == [
        "Paper Lanterns: Could not reach mediaman.",
        "Nine Stairs: Could not reach mediaman.",
    ]
    assert out["back"] and out["kept"]


def test_tab_reaches_undo_and_pressing_it_leaves_the_keyboard_on_its_row() -> None:
    out = _run("undoKeys")
    assert (out["back"], out["round"]) == (True, "dlp__x")
    assert (out["row"], out["act"]) == (True, "fold")


def test_shut_it_gives_the_keyboard_to_what_opened_it_only_while_that_shows() -> None:
    assert _run("focusBack") == {"shown": True, "gone": True, "under": True}


def test_opened_over_a_sheet_on_a_phone_it_leaves_the_sheet_as_it_was() -> None:
    assert _run("overSheet") == {"sheet": True}


def test_cancel_request_says_no_more_than_that() -> None:
    out = _run("forget")
    assert out["said"] == "Request cancelled"
    assert out["what"]["url"] == "/api/downloads/movie-503/forget"
    assert out["row"] is None


def test_stopping_a_show_of_several_seasons_asks_which_and_names_them() -> None:
    out = _run("seasons")
    assert out["title"] == "Stop looking for Open Valley?"
    assert out["names"] == ["Specials", "Season 2", "Season 3"]
    assert (out["none"], out["some"]) == (True, False)
    assert out["what"]["body"] == {"seasons": [0, 2]}
    assert out["said"] == "Not looking for season 2 and the specials of Open Valley any more"
    # Season 3 is still looked for, and nothing else is stopped while the message is up.
    assert out["meanwhile"]["sub"].startswith("Season 3")
    assert "Stop looking" not in out["meanwhile"]["inside"]


def test_what_is_paused_can_be_resumed_beside_the_question_about_a_held_copy() -> None:
    out = _run("pausedAndHeld")
    assert {"use", "remove", "resume", "stop"} <= set(out["acts"])
    assert out["posted"] == ["/api/downloads/tv-602/resume"]
    # The row folds with the pressed button in it: the keyboard goes to the row's own.
    assert (out["open"], out["focus"], out["inRow"]) == (False, "fold", True)


def test_removing_the_leftovers_of_a_title_says_how_many_go() -> None:
    out = _run("leftovers")
    assert out["head"] == "In the background · 7 leftovers"
    assert out["press"] == "Remove all 7"
    assert "7 downloads" in out["asked"]["title"] and "7 videos" in out["asked"]["body"]


def test_removing_a_leftover_asks_first() -> None:
    out = _run("remove")
    assert (
        out["asked"]["body"]
        == "It deletes the 3.1 GB video that was kept for Nine Stairs. You can’t get it back."
    )
    assert out["asked"]["confirmVariant"] == "danger"
    assert (out["before"], out["no"]) == (0, 0)
    assert out["posted"] == [["/api/downloads/kept%3Aab12/remove", {}]]


def test_the_folders_of_past_downloads_are_one_row_that_names_them_and_asks_before_they_go() -> (
    None
):
    out = _run("past")
    row = out["row"]
    assert (row["name"], row["sub"]) == ("7 old downloads", "Videos the library doesn’t have")
    assert "\nOld.Show.S01\nOld.Show.S02\nand 5 more" in _unbroken(row["facts"])
    asked = _unbroken(out["asked"]["body"])
    assert asked.startswith("It deletes 7 old downloads (80 GB)")
    assert out["posted"] == [["/api/downloads/past%3Ac0ffee/remove", {}]]
    # Refused as the folders are others by now, the row they are in is read.
    assert out["reread"]


def test_the_head_counts_each_old_download_among_the_leftovers() -> None:
    # Beside the one leftover that is there already, seven old folders.
    assert _run("past")["head"] == "In the background · 8 leftovers"


def test_one_old_folder_is_spoken_of_as_one() -> None:
    one = {"title": "1 old download", "folders": 1, "holds": ["Old.Show.S01"]}
    facts = _unbroken(_run("past", json.dumps(one))["row"]["facts"])
    assert "This download is over, but its folder holds videos the library doesn’t have" in facts
    assert "Remove deletes this folder and nothing else." in facts


def test_the_row_of_old_folders_says_which_could_not_go_and_why() -> None:
    stays = [
        {"why": "another download still needs the folder", "names": ["Old.Show.S01"], "count": 3},
        {"why": "the disk refused", "names": ["Old.Show.S02"], "count": 1},
    ]
    row = _run("past", json.dumps({"stays": stays}))["row"]
    assert row["sub"] == "4 couldn’t be removed"
    facts = _unbroken(row["facts"])
    needed = "Couldn’t be removed, as another download still needs the folder:\nOld.Show.S01\n"
    assert facts.startswith(f"{needed}and 2 more\n")
    assert "Couldn’t be removed, as the disk refused:\nOld.Show.S02\n" in facts


def test_a_copy_in_doubt_is_asked_about_in_its_row_and_replaces_nothing_unsaid() -> None:
    out = _run("kept")
    asked = out["asked"]
    question = (
        "Is this A Winter Post (2021)? mediaman isn’t sure: its name says A Winter Post (1998)."
    )
    assert (asked["file"], asked["why"]) == ("Copy 1 of 2 · A.Winter.Post.mkv", question)
    assert out["about"] == [asked["file"], question]
    assert asked["help"] == ["Use it", "Remove"]
    assert asked["inside"] == ["Look now", "Open title", "Stop"]
    use, remove = "/api/downloads/movie-502/use", "/api/downloads/movie-502/remove"
    assert out["meanwhile"] == [False, True]
    assert out["used"] == [[use, {"download": "ref-1", "replaces": [], "evicts": False}]]
    assert out["said"] == "A Winter Post (2021) is being put in its place."
    assert _unbroken(out["remove"]).startswith(
        "It deletes A.Winter.Post.mkv (3 GB), kept for A Winter Post (2021)"
    )
    assert out["removed"] == [remove, {"download": "ref-1"}]
    assert out["second"].startswith("Copy 2 of 2 · ")
    assert out["stopped"] == "A Winter Post (2021) stopped, and the copy kept for it goes too"

    # A refusal is said once, in the row, and that nothing answered goes once something does.
    assert out["lost"] == [["Couldn’t reach mediaman."], []] and out["back"] == []

    # The rest of a double press is no answer to the next question, nor is a second Enter.
    assert (out["soon"], out["later"]) == (["ref-1"], ["ref-1", "ref-2"])
    assert out["onFold"] == "fold"

    assert out["replaces"].endswith(" Using it replaces the copy you have.")
    assert out["before"] == 0
    assert (
        "the copy of A Winter Post (2021) in your library, which is deleted"
        in out["confirm"]["body"]
    )
    assert out["replaced"] == [use, {"download": "ref-1", "replaces": [12], "evicts": False}]

    assert out["unplaced"]["help"] == ["Remove"]
    assert "can only be removed" in out["unplaced"]["why"]


def test_the_copies_another_show_has_already_go_with_one_yes_that_says_how_many_and_how_much() -> (
    None
):
    out = _run("others")
    assert out["help"] == ["Use it", "Remove", "Remove all 77"]
    assert (
        out["says"]
        == out["about"]
        == (
            "77 of the copies kept for you are Ember Coast (1998), which has those episodes already."
        )
    )
    asked = out["asked"]
    assert (asked["title"], asked["confirmLabel"], asked["confirmVariant"]) == (
        "Remove 77 downloads?", "Remove all 77", "danger",
    )  # fmt: skip
    for words in ("77 copies of Ember Coast (1998) (16 GB)", "kept for Ember Coast (2021)"):
        assert words in asked["body"]
    assert out["no"] == 0
    assert out["sent"] == [1, "/api/downloads/movie-502/clear-others", 77]
    assert out["said"] == "76 downloads are removed. One stays, as that has changed."
    assert out["after"] == ["Use it", "Remove"]
    assert out["two"] == ["Use it", "Remove", "Remove both"]


def test_a_copy_the_other_show_lacks_is_first_of_all_offered_to_that_show() -> None:
    out = _run("others")
    give = out["give"]
    assert give["help"] == ["Put it there", "Use it", "Remove"]
    assert give["why"].endswith("Ember Coast (1998) has no file of it, so it can go there.")
    sent = {"download": "ref-1", "evicts": False}
    assert (give["first"], give["words"]) == (1, [])
    assert give["sent"] == ["/api/downloads/movie-502/give", sent]
    assert give["said"] == "It is being put in Ember Coast (1998)."
    # Where other titles may go for it, that is said first.
    room = out["giveRoom"]
    assert room["first"] == 0 and "may be removed to make room" in room["words"][0]
    assert room["sent"][1] == {**sent, "evicts": True}


def _unbroken(words: str) -> str:
    return words.replace("\u200b", "")


def test_the_yes_for_a_copy_in_doubt_names_the_picked_copy_it_stops() -> None:
    out = _run("kept")
    assert _unbroken(out["stopsPick"]).endswith(
        " It also stops the copy someone picked: A.Winter.Post.2160p-GRP."
    )
    assert "picked" not in out["confirm"]["body"]


def test_a_copy_only_found_says_and_asks_first_that_titles_may_go_and_refusing_it_deletes_none() -> (
    None
):
    out = _run("kept")
    assert "using it may remove titles" in out["found"]
    assert "It isn’t downloaded yet" in out["facts"]
    remove = "/api/downloads/movie-502/remove"
    assert out["refused"] == {
        "posted": [[remove, {"download": "ref-1"}]],
        "asked": 0,
        "said": "Looking for another copy of A Winter Post (2021).",
    }
    assert out["room"]["title"] == "Make room and use it?"
    assert "Titles nobody has kept may be removed" in out["room"]["body"]
    assert out["picked"] == [
        "/api/downloads/movie-502/use",
        {"download": "ref-1", "replaces": [], "evicts": True},
    ]


def test_a_row_that_asks_about_a_copy_can_make_room_for_the_one_that_waits() -> None:
    out = _run("kept")["both"]
    assert out["help"] == ["Use it", "Remove"]
    assert out["inside"] == ["Make room for the new copy", "Look now", "Open title", "Stop"]
    assert out["got"] == "/api/downloads/movie-502/room"
    assert out["plan"] == ["Not now", "Delete 1 film"]
    # The question comes back where the press was: neither a second tap nor Enter answers it.
    assert out["taps"] == [
        {"focus": "room", "doubled": 0, "meant": 1},
        {"focus": "fold", "doubled": 0, "meant": 1},
    ]


def test_with_eviction_off_a_yes_promises_to_remove_nothing() -> None:
    out = _run("kept")["noEviction"]
    assert out["why"].endswith(
        " so using it makes it wait. Make room then removes only the titles it lists."
    )
    assert out["asked"] == 0
    assert out["posted"] == [
        ["/api/downloads/movie-502/use", {"download": "ref-1", "replaces": [], "evicts": False}]
    ]
    assert out["said"] == "A Winter Post (2021) waits for room."


def test_a_yes_to_a_downloaded_copy_says_whether_it_goes_in_or_waits_for_room() -> None:
    assert _run("kept")["goesIn"] == [
        "A Winter Post (2021) is being put in its place.",
        "A Winter Post (2021) waits for room.",
    ]


def test_a_yes_that_stops_a_picked_copy_says_so_and_asks_first() -> None:
    found, off, downloaded = _run("kept")["ends"]
    for one in (found, off, downloaded):
        assert "stops the copy someone picked." in one["why"]
        assert _unbroken(one["body"]).endswith(
            "stops the copy someone picked: A.Winter.Post.2160p-GRP."
        )
        assert "A.\u200bWinter.\u200bPost" in one["body"], "a long name runs out of the dialog"
        assert one["posted"] == 0
    assert found["title"] == "Make room and use it?"
    # Nothing is removed with eviction off, and nothing is there to replace.
    assert off["title"] == downloaded["title"] == "Stop the picked copy?"


def test_a_row_with_a_question_also_says_why_making_room_fell_short() -> None:
    out = _run("kept")["short"]
    assert out["why"].startswith("Is this A Winter Post (2021)?")
    assert out["why"].endswith(
        " Making room for the new copy fell short. Nothing was removed: Plex didn’t answer."
    )
    # A later refusal takes the old reason away, never the question.
    assert out["refused"].startswith("Is this A Winter Post (2021)?")
    assert "fell short" not in out["refused"]


def test_a_yes_to_a_downloaded_copy_that_may_remove_titles_says_so_and_asks_first() -> None:
    alone, over = out = _run("kept")["costs"]
    for one in out:
        assert " There’s no room for it, so using it may remove titles." in one["why"]
        assert "Titles nobody has kept may be removed to make room for" in one["body"]
        assert (one["before"], one["posted"]["evicts"]) == (0, True)
        assert one["said"] == "Room is made for A Winter Post (2021)."
    assert alone["title"] == "Make room and use it?"
    # The copy that is replaced is told of too.
    assert over["title"] == "Replace the copy you have?"
    assert "in your library, which is deleted." in over["body"]


def test_a_yes_refused_as_it_now_removes_titles_is_asked_again_in_the_new_words() -> None:
    out = _run("kept")["changed"]
    assert out["first"]["evicts"] is False
    assert out["why"].endswith(" There’s no room for it, so using it may remove titles.")
    assert out["asked"] == ["Make room and use it?"]
    # Nothing is sent again before the new question has its own yes.
    assert out["sent"] == 1


def test_make_room_beside_a_question_says_what_the_room_is_for() -> None:
    rooms = _run("kept")["rooms"]
    named = ("the picked copy", "the new copy", "Season 2")
    for one, what in zip(rooms, named, strict=True):
        assert one["button"] == f"Make room for {what}"
        assert f"8 GB more is needed for {what}, then it carries on." in one["words"]
        assert f" Making room for {what} fell short." in one["why"]
        assert one["label"] == f"Make room for {what} of A Winter Post (2021)"


def test_make_room_shows_the_titles_first_and_removes_only_what_was_shown() -> None:
    out = _run("room")
    assert out["got"] == ["/api/downloads/movie-502/room"]
    assert out["posted"] == 0
    for words in (
        "This deletes these 2 titles for good (26 GB). A Winter Post needs 24 GB more, "
        "then carries on.",
        "Not checked whether they can be downloaded again.",
        "watched in November 2025",
        "The Yellow Letters · Season 2never watched9 GB",
    ):
        assert words in out["shown"]
    # Not now stands where Make room stood, and the keyboard is on the question.
    assert out["help"] == ["Not now", "Delete 2 titles"]
    assert out["focus"] == "dlp-ask"
    assert out["stands"] == out["help"]
    assert out["afterChange"] == {
        "help": ["Not now", "Delete 1 film"],
        "errors": ["The list changed. Look again before removing."],
    }
    assert out["postedAfterChange"] == 1
    assert [body for _, body in out["sent"]] == [{"plan": "aaaa"}, {"plan": "bbbb"}]
    assert (out["after"]["when"], out["after"]["help"]) == ("Making room", [])


def test_a_question_about_a_copy_takes_the_place_of_what_would_go_to_make_room() -> None:
    assert _run("roomThenKept") == {
        "before": ["Not now", "Delete 1 film"],
        "after": ["Use it", "Remove"],
    }


def test_the_question_says_what_is_deleted_for_good_and_what_for() -> None:
    out = _run("roomWords")
    needs = "A Winter Post needs 8 GB more, then carries on."
    assert out["film"] == [f"This deletes this film for good (9 GB). {needs}", "Delete 1 film"]
    assert out["films"] == [
        f"This deletes these 3 films for good (9 GB). {needs}",
        "Delete 3 films",
    ]
    assert out["season"][1] == "Delete 1 season"
    assert out["mixed"][1] == "Delete 2 titles"
    assert out["better"][0].endswith(
        "A better copy of Glass Orchard is still downloading. "
        "It stops first and is looked for again later."
    )
    assert "better" not in out["film"][0]


def test_a_second_refusal_takes_the_place_of_the_first() -> None:
    out = _run("roomWords")
    assert out["ended"] == "Nothing was removed: Plex didn’t answer."
    assert out["again"] == {"why": "", "errors": ["Plex didn’t answer."]}


def test_it_asks_often_only_while_something_moves_and_not_at_all_while_shut() -> None:
    out = _run("poll")
    assert out["shut"] == 1
    assert (out["busy"], out["quiet"], out["hurried"]) == ([5000], [30000], [2000])
    assert out["button"] == ["Looking…"]
    assert out["toasts"] == ["Nothing new for Glass Orchard yet. It looks again by itself."]
    assert out["after"] == [30000]
    assert out["whileShut"] == 0


def test_an_outage_keeps_what_was_last_drawn_and_offers_no_play_it_cannot_keep() -> None:
    out = _run("outage")
    assert out["engine"]["said"].startswith("Nothing is moving")
    assert out["engine"]["rows"] > 10
    assert (out["engine"]["when"], out["engine"]["rate"]) == ("On hold", "")
    # One lost read is not yet "can't reach".
    assert out["once"] == out["engine"]["said"]
    assert out["unreached"]["said"].startswith("Can’t reach mediaman")
    assert out["unreached"]["play"] == 0 and out["unreached"]["rows"] > 10
    assert out["back"] == {"said": None, "play": True}


def test_a_note_stands_over_the_list_for_each_thing_that_stops_all_downloading() -> None:
    out = _run("stops")
    assert len(out["said"]) == 2 and out["marked"] == [True, True]
    # What is already on its way goes on: its row is not put on hold.
    assert out["held"] != "On hold"
    # Over an empty list the note stands alone: no "find something" under it.
    assert out["kept"] and out["bare"] == {"notes": 1, "empty": False}
    assert out["after"] == []


def test_a_viewer_keeps_their_rows_through_an_outage_that_lists_nothing() -> None:
    out = _run("viewerOutage")
    assert out["after"] == out["rows"] > 0
    assert out["said"].startswith("Downloads aren’t available right now")
    assert "Try again" not in out["said"]


def test_it_opens_at_its_top_each_time() -> None:
    assert _run("again") == {"top": 0}


def test_what_an_admin_has_to_act_on_stands_under_needs_you_with_its_button() -> None:
    out = _run("held")
    assert out["heads"] == ["Needs you", "On the way"]
    assert out["keys"][:3] == ["head-needs", "movie-503", "movie-508:better"]
    assert (out["copy"]["why"], out["copy"]["help"]) == (
        "The copy is locked.",
        ["Try another copy"],
    )
    # Held for room with no room to be made, it can still be looked for.
    assert out["room"]["help"] == ["Look now"]
    assert [url for url, _ in out["posted"]] == ["/api/downloads/movie-503/look"]
    assert out["next"] == [2000]
    assert out["unpacking"][-1] == "Stop"


def test_stop_of_a_show_names_its_season_and_of_a_film_none() -> None:
    show = {
        "key": "tv-9",
        "group": "way",
        "state": "queued",
        "kind": "show",
        "title": "T",
        "href": "",
        "poster_url": "",
        "percent": None,
        "minutes": None,
        "season": 0,
        "episode": None,
        "ready": 0,
        "of": 2,
        "play": None,
        "mine": False,
        "can": ["stop"],
    }
    assert _body(show) == {"seasons": [0]}
    assert _body(show | {"season": None, "seasons": [{"n": 1, "missing": 2}]}) == {"seasons": [1]}
    assert _body(show | {"kind": "film"} | {"season": None}) == {}


def test_an_opened_row_says_of_each_season_what_arrived_or_what_is_missing() -> None:
    show = {
        "key": "tv-9",
        "group": "ready",
        "state": "ready",
        "kind": "show",
        "title": "T",
        "href": "",
        "poster_url": "",
        "percent": 100,
        "minutes": None,
        "season": None,
        "episode": None,
        "ready": 0,
        "of": 0,
        "play": None,
        "mine": True,
        "can": [],
    }
    here = [{"n": 1, "arrived": 8}, {"n": 2, "arrived": 1}]
    coming = [{"n": 1, "missing": 8}, {"n": 2, "missing": 1}]

    assert _run("seasonLines", json.dumps(show | {"seasons": here})) == [
        "Season 18 episodes arrived",
        "Season 21 episode arrived",
    ]
    assert _run("seasonLines", json.dumps(show | {"seasons": coming})) == [
        "Season 18 episodes missing",
        "Season 21 episode missing",
    ]


@pytest.mark.parametrize(
    ("copy", "words"), [("better", "Better copy of"), ("another", "Another copy of")]
)
def test_a_season_being_replaced_says_so_in_the_row_and_in_stops_dialog(copy, words) -> None:
    show = {
        "key": "tv-9",
        "group": "way",
        "state": "queued",
        "kind": "show",
        "title": "T",
        "href": "",
        "poster_url": "",
        "percent": None,
        "minutes": None,
        "season": None,
        "episode": None,
        "ready": 0,
        "of": 0,
        "play": None,
        "mine": False,
        "can": ["stop"],
        "copy": copy,
        "seasons": [{"n": 1, "replacing": 8}, {"n": 2, "replacing": 1}],
    }
    row = json.dumps(show)

    assert _run("seasonLines", row) == [f"Season 1{words} 8 episodes", f"Season 2{words} 1 episode"]
    assert _run("stopLines", row) == [f"{words} 8 episodes", f"{words} 1 episode"]


def test_before_the_first_answer_it_is_loading_and_with_nothing_it_says_so() -> None:
    out = _run("first")
    assert out["loading"] == 3
    assert out["empty"].startswith("Nothing on the way")


def test_escape_an_outside_press_and_a_followed_link_shut_it() -> None:
    out = _run("ways")
    for size in ("desk", "phone"):
        ways = out[size]
        assert ways["focus"] == "dlp__title", size
        assert ways["afterEscape"] == {"open": False, "chip": True, "expanded": "false", "body": ""}
        # A press in the panel, or on the chip that opened it, is the panel's or the chip's.
        assert (ways["inside"], ways["onChip"]) == (True, True), size
        assert ways["outside"] == {"open": False, "focus": False}, size
        assert ways["covered"] is True, size
        assert ways["played"] is False, size
    # A sheet holds the page under it; a menu does not.
    assert (out["desk"]["body"], out["phone"]["body"]) == ("", "hidden")


def test_a_press_here_or_on_a_title_s_page_is_read_by_the_other_at_once() -> None:
    out = _run("oneMoment")
    assert (out["shut"], out["open"]) == (0, 1), "shut, it reads as it opens"
    # Told once it is sent, not while its Undo is up; the answer it came with is not read again.
    assert (out["early"], out["sent"], out["readAgain"]) == ([], ["panel"], 0)


def test_a_title_of_an_empty_folder_leads_an_admin_to_its_library_without_opening_it() -> None:
    link = "/?you=settings/files/library-1"
    assert _run("emptyFolder") == {"shown": True, "link": link, "said": 1}
