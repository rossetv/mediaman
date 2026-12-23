"""Quality & Files' lists — episodes to check, turned down, finished downloads — and its folder
block, run under node
against a small fake DOM, over the page's real core."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_files_lists_harness.js"
SETTLE = "/api/engine/numbering-review/settle"
GUIDES = [
    {"episode_id": 1, "season_number": 2, "episode_number": 6},
    {"episode_id": 2, "season_number": 2, "episode_number": 7},
]


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_show_s_numbers_are_only_checked_until_its_toast_goes_and_then_sent_once() -> None:
    got = _run("doubtsSend")
    show = {"series_id": 1, "answers": GUIDES}
    assert got["before"] == {
        "calls": [["POST", SETTLE, {"check": True, "shows": [show]}]],
        "shows": ["Tidewater"],
        "nav": "1 episode to check",
    }
    assert got["sent"] == [["POST", SETTLE, {"check": False, "shows": [show]}]]
    assert got["toast"] == "Harbour Lights: 2 numbers changed"
    assert "S2 E5 to E6, the guide’s S2 E6 to E7" in got["facts"]


def test_undo_brings_the_show_back_and_nothing_is_ever_sent() -> None:
    assert _run("doubtsUndo") == {
        "shows": ["Harbour Lights", "Tidewater"],
        "nav": "3 episodes to check",
        "calls": [True],
    }


def test_leaving_the_page_while_the_toast_waits_sends_the_answer_once() -> None:
    assert _run("doubtsLeave") == {"sent": [[1, "keepalive"]]}


def test_the_switch_for_all_shows_a_choice_still_held_after_going_back() -> None:
    assert _run("doubtsCameBack") == {"shown": ["Use the guide’s"], "sent": GUIDES}


def test_the_switch_for_all_shows_the_choice_an_undone_answer_had() -> None:
    assert _run("doubtsUndoneChoice") == {"shown": ["Use the guide’s"], "sent": GUIDES}


def test_an_answered_show_is_not_asked_again_while_it_waits_to_be_sent() -> None:
    assert _run("doubtsReopened") == {"shows": ["Tidewater"]}


def test_a_number_another_episode_has_is_said_on_its_row_and_nothing_is_taken() -> None:
    got = _run("doubtsTaken")
    assert got["shows"] == ["Harbour Lights", "Tidewater"]
    assert got["said"] == ["S2 E6 is also “Low Water”. Each needs its own number."]
    assert (got["toasts"], got["posts"]) == (0, 1)


def test_an_answer_refused_when_sent_brings_the_episode_back_with_why() -> None:
    got = _run("doubtsRefusedLate")
    assert got["shows"] == ["Harbour Lights", "Tidewater"]
    assert got["rows"] == 3  # a clashing move leaves the whole show, so both of it are asked again
    assert got["reads"] == 2  # what is settled is the server's to say
    assert got["said"] == ["S2 E7 is another episode’s number too. Each needs its own number."]
    assert got["toldToo"] == 1


def test_an_answer_the_server_never_heard_comes_back() -> None:
    assert _run("doubtsNotHeard") == {"shows": ["Harbour Lights", "Tidewater"], "errors": 1}


def test_a_typed_number_must_be_whole_and_is_the_one_sent() -> None:
    got = _run("doubtsOwnNumber")
    assert got["empty"] == {"said": ["Type a season and an episode."], "posts": 0}
    assert got["answers"] == [[1, 9]]
    assert got["toast"] == "Tidewater: 1 number changed"


def test_a_reason_is_said_in_words_and_an_unknown_one_is_never_shown_raw() -> None:
    got = _run("doubtsReasons")
    assert got["raw"] == []
    assert got["words"][2] == "mediaman isn’t sure of the number."
    assert got["words"][3] == "“Slack <Tide>” has the same number."
    assert len(set(got["words"])) == len(got["words"]) == 6


def test_a_long_list_builds_a_show_s_rows_a_page_at_a_time_and_only_once_opened() -> None:
    assert _run("doubtsMany") == {"shut": 0, "opened": 12, "more": 24}


def test_keeping_every_number_leaves_out_the_one_that_cannot_keep_its_own() -> None:
    got = _run("doubtsKeepAll")
    assert got["left"]["shows"] == ["Show 1"]
    assert got["left"]["nav"] == "1 episode to check"
    assert got["left"]["said"] == ["S1 E4 is also “Low Water”. Each needs its own number."]
    assert (got["toast"], got["sent"], got["held"]) == ("29 numbers kept", 29, False)


def test_nothing_in_doubt_says_all_is_settled() -> None:
    assert "All settled" in _run("doubtsNone")["said"][0]


def test_a_turned_down_copy_names_the_rule_and_opens_the_rules_that_judged_it() -> None:
    got = _run("turned")
    assert "Better than the highest for Films" in got["rows"][0]
    assert "refused word: “hardsub”" in got["rows"][1]
    assert "The rules for Films don’t take it" in got["rows"][2]
    # A title given a library's rules is told of them by the library's name.
    assert got["rows"][3].endswith("Below the lowest for Films")
    # A title with rules of its own opens those, not its library.
    assert got["opened"] == [["settings/files/turned/rules-9", {"rule": "terms"}]]
    assert got["raw"] is False


def test_removing_a_folder_needs_the_password_first_and_undo_keeps_it() -> None:
    got = _run("pathsRemove")
    assert got["cancelled"] == {"rows": 1, "toasts": 0}
    assert got["gone"] == {"rows": 0, "deletes": 0}
    assert got["back"] == 1
    assert got["asked"] == 2  # backed out, then given: the third removal asks no more
    assert got["deletes"] == [["DELETE", "/api/engine/path-mappings/3", "keepalive"]]
    assert got["mappings"] == 0


def test_a_password_given_a_moment_ago_is_not_asked_for_again() -> None:
    assert _run("pathsRemoveUnlocked") == {"asked": 0, "rows": 0}


def test_a_password_the_server_no_longer_takes_is_asked_for_before_the_row_goes() -> None:
    assert _run("pathsRemoveRefused") == {"asked": 2, "rows": 1, "toasts": 1}


def test_a_file_of_another_show_can_be_kept_and_one_in_doubt_replaced() -> None:
    got = _run("otherShows")

    assert got["before"] == {
        "buttons": [["Keep"], ["Keep", "Replace"]],
        "nav": "1 title to check",
        "settled": 0,
    }
    assert got["after"]["buttons"] == [["Keep"], ["Keep"]]
    assert got["after"]["nav"] != "1 title to check"
    # one dealt with meanwhile is what was asked for
    assert got["left"] == 1 and got["errors"] == []
    assert got["posted"] == [
        ["POST", "/api/engine/other-shows/2", {"replace": True, "shown": "digest-2"}],
        ["POST", "/api/engine/other-shows/1", {"replace": False, "shown": "digest-1"}],
    ]


def test_a_film_that_may_be_another_is_kept_apart_from_a_show_of_the_same_file_number() -> None:
    got = _run("otherFilms")
    assert got["names"] == ["Example Show", "Lantern (2019)"]
    assert got["nav"] == "2 titles to check"
    # How many episodes go is on the button, before it is pressed.
    assert got["buttons"] == ["Keep", "Replace all 12"]
    assert got["kept"] == 1
    assert got["posted"] == [
        ["POST", "/api/engine/other-films/1", {"replace": False, "shown": "one"}],
        ["POST", "/api/engine/other-shows/1", {"replace": True, "shown": "twelve"}],
    ]
    # Refused as the list had changed, it is read again and the person told.
    assert got["errors"] == ["The list had changed."] and len(got["left"]) == 2


def test_after_an_answer_the_focus_is_on_the_next_file_and_on_no_button_that_would_answer_it() -> (
    None
):
    got = _run("otherFocus")
    assert got["heading"] == ["Files to check"]
    assert got["kept"] == ["li", "other-films/2"]
    # What failed keeps it, to be pressed again.
    assert got["failed"] == ["button", "other-films/2"]
    assert got["failedSays"] == "mediaman didn’t answer. Press Replace again."
    assert got["replaced"] == ["li", "other-films/3"]
    # The page says what the server does about it, not what it might have.
    assert got["said"] == ["This film isn’t wanted, so the right one isn’t looked for."] * 2
    assert got["more"][0] == "li"
    # The last one's answer goes back one, not to the top of the page.
    assert got["last"] == ["li", "other-films/24"]


def test_files_that_are_only_being_replaced_are_not_headed_as_something_to_check() -> None:
    got = _run("onlyReplaced")
    assert got["headings"] == ["Files being replaced"]
    assert "to check" not in got["nav"]
    assert got["withEpisodes"] == ["Episodes to check"]


def test_the_first_views_row_of_titles_opens_at_the_titles_and_marks_only_what_asks() -> None:
    got = _run("homeRows")
    assert got["asks"] == [["1 episode to check", True], ["1 title to check", True]]
    # A move finished and not yet closed is among what does not ask: nothing is said to go on.
    assert got["replaced"] == [
        ["1 episode to check", True],
        ["Files of another film or show", False],
    ]
    assert got["opensAt"] == "Files that may be another title’s"
    # Back from there, the focus is for the row that opened it.
    assert got["backTo"] == ["1 title to check"]


def test_episodes_and_files_that_both_wait_are_both_named_and_the_heading_stays() -> None:
    got = _run("bothKinds")
    assert got["before"] == {
        "heading": ["To check"],
        "nav": "1 episode and 1 title to check",
        "files": ["Files that may be another title’s"],
    }
    assert got["after"] == {"heading": ["To check"], "nav": "1 episode to check"}


def test_a_folder_is_added_only_as_whole_paths_the_server_can_find() -> None:
    got = _run("pathsAdd")
    assert got["relative"]["posts"] == 0 and "slash" in got["relative"]["said"]
    assert got["missing"]["rows"] == 0 and "can’t find that folder" in got["missing"]["said"]
    assert got["found"] == {"said": "", "posts": 2, "rows": 1}
    assert got["sent"] == {
        "client_id": 1,
        "remote_prefix": "/downloads/done",
        "local_prefix": "/data/done",
    }
    assert got["left"] == ""


def test_a_typed_folder_is_taken_only_once_the_server_finds_it() -> None:
    got = _run("folderAdd")

    assert got["nowhere"]["chosen"] is None and "can’t find that folder" in got["nowhere"]["said"]
    assert got["asleep"]["chosen"] is None and "didn’t answer" in got["asleep"]["said"]
    assert got["dots"]["chosen"] is None and "“..”" in got["dots"]["said"]
    assert got["there"] == {"said": "", "chosen": "/media/films"}


def test_a_size_that_is_no_size_keeps_the_limit_there_was_and_says_so() -> None:
    got = _run("sizeTyped")

    for kept in (got["letters"], got["slipped"], got["nothing"]):
        assert (kept["limit"], kept["shown"]) == (100, "11.7")
        # One line serves both sizes, so it names the one that was wrong.
        assert kept["said"].startswith("Largest file: that isn’t a size")
    assert (got["half"]["limit"], got["half"]["said"]) == (0.5 * 1024 / 120, "")
    assert (got["cleared"]["limit"], got["cleared"]["said"]) == (None, "")


def test_checking_again_says_when_a_folder_is_still_missing() -> None:
    assert _run("checkAgain") == {
        "folder": ["/media/films still can’t be found"],
        "mapping": ["/data/done still can’t be found"],
    }


def test_with_no_download_client_there_is_a_way_to_add_one_and_no_form() -> None:
    assert _run("pathsNoClient") == {"forms": 0, "to": "settings/downloading"}


def test_a_show_of_two_is_answered_once_and_its_move_is_then_shown() -> None:
    got = _run("mixedMove")

    assert got["offered"] == [
        "Move 22 files",
        "Replace 24 files",
        "Keep 25 files",
        "Keep it",
        "Replace it",
    ]
    assert got["nav"] == "1 title to check"
    assert got["posted"] == [
        ["POST", "/api/engine/mixed-shows/812", {"answer": "move", "of": "all", "shown": "digest"}]
    ]
    # Only what the move's state takes, and it is read again soon.
    assert got["buttons"] == ["Stop"]
    assert got["status"] == ["Moving files to Harbour Lights (2024)."]
    assert got["waits"] == [5000]
    assert got["focus"] == "m|4"
    assert "to check" not in got["after"]


def test_replacing_a_show_s_files_says_the_figures_first_and_may_be_backed_out() -> None:
    got = _run("mixedReplace")

    assert got["backedOut"] == 0
    for said in (
        "24 new copies",
        "18 GB",
        "deleted once its new copy is in",
    ):
        assert said in got["said"]
    # A file is there still, so no title goes for its new copy.
    assert "make room" not in got["said"]
    assert got["sent"] == {"answer": "replace", "of": "theirs", "shown": "digest"}
    assert (got["left"], got["done"]) == (0, 1)


def test_an_answer_that_has_nothing_to_act_on_is_left_out() -> None:
    got = _run("mixedLeftOut")

    nameless, doubtful, reading = got["offered"]
    assert nameless == []
    assert doubtful == ["keep all", "keep untold", "replace untold"]
    assert reading == []
    # Nothing is wanted, so nothing is downloaded, deleted or given a size.
    assert "deleted" not in got["words"][0]
    assert "0 B" not in "".join(got["words"])
    assert "4 of 9" in got["words"][2]
    assert got["waits"] == [30000]


def test_where_no_file_can_be_moved_the_card_says_why_and_offers_no_move() -> None:
    got = _run("mixedSwapped")

    assert not any(label.startswith("Move") for label in got["offered"])
    assert "None of them can be moved to Harbour Lights (2024)." in got["words"]
    assert (
        "24 files stay here: Harbour Lights (2024) has a file of this episode already."
        in got["words"]
    )


def test_a_refused_answer_is_said_on_the_card_which_answers_by_what_is_read_anew() -> None:
    got = _run("mixedChanged")

    assert got["said"] == ["Other files than were shown; nothing was done."]
    assert got["toasts"] == []
    assert got["sent"] == ["first", "second"]


def test_a_refusal_for_a_question_that_has_gone_is_still_said() -> None:
    got = _run("mixedGone")

    assert got == {"toasts": ["Dealt with already."], "left": 0, "done": 1}


def test_a_read_while_files_move_shuts_no_season_and_keeps_the_focus() -> None:
    got = _run("mixedReadAgain")

    assert got["read"] == {"progress": "12", "open": "true", "focus": "stop", "waits": [5000]}
    assert got["sent"] == ["POST", "/api/engine/show-moves/4", {"press": "stop"}]
    assert got["presses"] == ["close", "move_back", "go_on"]
    assert got["waits"] == []


def test_a_finished_move_says_what_stayed_and_what_is_now_missing() -> None:
    got = _run("mixedMoved")

    assert got["presses"] == ["close", "move_back", "get_missing"]
    # Why is said once for the files it kept.
    assert got["words"].count("The other show has no such episode.") == 1
    for said in ("Season 2: 4; Season 2: 9", "22 episodes", "Season 2: 1–19", "about 16.5 GB"):
        assert said in got["words"]
    assert got["waits"] == []
    assert "to check" not in got["nav"]


def test_stuck_files_say_why_once_and_what_was_left_behind_is_said() -> None:
    got = _run("mixedStuck")

    assert got["words"].count(got["text"]) == 1
    for said in (
        "Season 2: 7; Season 2: 8",
        "subtitles and pictures could not be moved",
        "Season 1: 11",
    ):
        assert said in got["words"]


def test_replace_is_not_offered_where_it_would_fetch_nothing() -> None:
    assert _run("mixedUnwanted") == ["move ", "keep all", "keep untold", "replace untold"]


def test_replacing_names_whose_files_go_and_whose_copies_come_instead() -> None:
    got = _run("mixedReplace")

    assert "Harbour Lights (2024)" in got["title"] and "(2005)" not in got["title"]
    assert "copies of Harbour Lights (2005) are downloaded instead" in got["said"]
    assert "Each file here is deleted once its new copy is in" in got["said"]


def test_each_answer_says_whether_it_can_be_taken_back() -> None:
    got = _run("mixedUndo")

    move, replace, keep = got["answers"]
    assert "move them back until you close" in move
    assert "Keep takes this back until a new copy is in" in replace
    assert "can’t be undone" in keep and "can’t be undone" in got["untold"]
    # What Close takes with it is said beside it, and only where it takes something.
    assert (
        "After Close you can’t move the files back or get the missing episodes here."
        in got["moved"]
    )
    assert "After Close you can’t go on or move the files back here." in got["stopped"]
    assert "After Close" not in got["moving"]


def test_the_missing_episodes_are_fetched_only_after_their_size_is_said_and_agreed() -> None:
    got = _run("mixedGetMissing")

    assert got["backedOut"] == 0
    assert got["title"] == "Get 179 missing episodes of Harbour Lights (2005)?"
    assert "154 GB" in got["said"] and "Films and shows may be deleted to make room" in got["said"]
    assert got["sent"] == [["POST", "/api/engine/show-moves/4", {"press": "get_missing"}]]


def test_the_files_nobody_can_tell_are_counted_once_and_specials_are_no_season() -> None:
    got = _run("mixedNumbers")

    assert "mediaman can’t tell which show these are from15 files" in got["counts"]
    assert "7" not in got["untold"]
    assert "15 mediaman can’t tell stay here" in got["move"]
    assert got["fold"] == "Season by season (22 seasons and specials)"
    assert "Titles" not in got["words"]


def test_a_question_someone_else_answered_leaves_the_view_and_the_focus_in_place() -> None:
    got = _run("mixedAnsweredElsewhere")

    assert got == {
        "drawnAnew": False,
        "focusThere": True,
        "left": 0,
        "toasts": ["Dealt with already."],
    }


def test_keep_on_the_row_of_a_replacement_brings_the_question_back_and_says_so() -> None:
    got = _run("mixedTakenBack")

    # With no row left the focus is on the question, whether or not it was drawn before.
    for seen in (got["there"], got["gone"]):
        assert "Being replaced" not in seen["card"]
        assert seen["said"] == ["Not replaced. The question is back above."]
        assert seen["focus"].startswith("q|31|")


def test_after_the_last_question_is_kept_the_focus_stays_by_where_it_was() -> None:
    # The card above the one that went, brought into sight, not the heading at the page's top.
    assert _run("mixedKeptLast") == {"on": "2", "inView": True}


def test_after_the_last_film_the_focus_is_on_the_card_next_to_it() -> None:
    # A film's number says nothing about a show's: the show of the same number is not picked.
    assert _run("filmLanding").startswith("q|44|")


def test_a_move_s_card_takes_the_place_on_screen_of_the_question_it_answers() -> None:
    got = _run("mixedMoveSpot")

    assert got["inSight"]["card"] == 120
    # No blank is added under it where too little lies there to scroll that far.
    assert got["inSight"]["room"] == ""
    # A question that began above the view leaves its move at the view's top.
    assert got["beganAbove"]["card"] == 24
    # A person who has gone on elsewhere is left there.
    assert got["scrolledPast"]["scroll"] == 900


def test_the_row_a_person_is_on_stays_put_when_the_card_above_it_grows() -> None:
    # 1300 down the content in a view scrolled to 900: where the row answered was.
    assert _run("rowStays") == {"on": "other-shows/902", "top": 400}


def test_replacing_where_only_some_are_wanted_counts_what_is_really_replaced() -> None:
    got = _run("mixedPartial")

    assert got["button"] == got["confirm"] == "Replace 14 files"
    assert got["title"] == "Replace 14 files of Harbour Lights (2024)?"
    for words in (got["words"], got["said"]):
        assert "14 new copies" in words
        assert (
            "The other 10 aren’t wanted, so they stay as they are and are still asked about."
            in words
        )
    assert got["toast"] == [
        "14 files of Harbour Lights (2024) will be replaced, each once its new copy is in."
    ]


def test_a_moved_video_whose_subtitles_wait_is_not_said_to_be_unmoved() -> None:
    assert _run("mixedTrailing") == [
        ["Moved, not yet complete", "Season 7: 1"],
        ["Can’t be moved yet", "Season 2: 7"],
    ]


def test_an_episode_that_goes_in_under_another_number_is_said_before_the_move() -> None:
    got = _run("mixedGoesIn")

    new, same = got["renumbered"], got["plain"]
    assert "another episode number" in new["move"] and "new numbers" in new["line"]
    assert "Episode 10 goes in as episode 4" in new["season"]
    assert "Episodes 11 and 12 go in as episodes 1 and 2 of Season 2" in new["season"]
    for said in same.values():
        assert "number" not in said and "goes in" not in said


def test_an_empty_folder_that_waits_for_a_yes_is_said_in_the_list_and_not_as_undeletable() -> None:
    got = _run("emptyFolder")
    assert got["row"] == {"warn": "The films folder is empty. Say whether its disk is connected."}
    assert got["anime"] == {"warn": "The anime folder is empty. Say whether its disk is connected."}
    assert got["nav"] == "/media/films is empty"
    assert got["unmarked"] == {
        "warn": "mediaman can’t write to the films folder. Check its permissions."
    }


def test_one_replace_never_covers_files_nobody_can_tell() -> None:
    got = _run("mixedDoubtfulOnly")

    assert got["offered"] == ["keep all", "keep untold", "replace untold"]
    assert got["title"] == "Replace 3 files that may be Harbour Lights (2024)?"
    assert got["sent"] == {"answer": "replace", "of": "untold", "shown": "digest"}


def test_a_second_tap_answers_nothing_that_the_first_brought_under_the_finger() -> None:
    got = _run("secondTaps")

    # One post for the first tap, none for the second, and a later tap is heard again.
    # The focus is on no button that Enter, held or pressed again, would press.
    assert got["row"] == {"on": "li", "atOnce": 1, "later": 2}
    assert got["card"] == {"atOnce": 1, "later": 2}
    assert got["question"] == {"atOnce": 1, "later": 2}
    assert got["more"] == {"atOnce": 0, "later": 1}
    assert got["changed"] == {"atOnce": 1, "later": 2}


def test_a_run_of_taps_on_keep_settles_one_show_and_a_later_tap_is_heard() -> None:
    one = {"atOnce": 1, "later": 2}
    assert _run("quickTaps") == {"three": one, "four": one, "slower": one}


def test_a_card_has_one_line_for_the_files_of_another_question() -> None:
    got = _run("mixedElsewhere")
    assert "About another show of this name4 files" in got["counts"]
    assert "Season 1 · 5 files: 1 unknown, 4 about another show" in got["card"]


def test_the_card_landed_on_after_the_only_row_is_held_in_sight_while_cards_settle() -> None:
    got = _run("rowLandsHeld")
    assert got["on"] and got["held"]


def test_replacing_files_for_their_language_says_the_figures_first_and_may_be_backed_out() -> None:
    got = _run("dubs")
    assert "Files in another language" in got["headings"]
    # Where nothing of them is wanted there is nothing to replace them with.
    assert got["buttons"] == [["Keep", "Replace 24 files"], ["Keep"]]
    assert got["backedOut"] == 0
    assert got["asked"]["title"] == "Replace 24 files of Harbour Lights (2005)?"
    for said in (
        "24 new copies",
        "30 GB",
        "The other one isn’t wanted",
        "deleted once its new copy is in",
    ):
        assert said in got["asked"]["body"]
    assert "make room" not in got["asked"]["body"]
    assert got["asked"]["confirmVariant"] == "danger"
    assert got["sent"] == [
        "POST",
        "/api/engine/other-shows/5",
        {"replace": True, "shown": "digest"},
    ]
    assert got["replacing"] == ["Keep"]


def test_keep_of_files_in_another_language_deletes_nothing_and_asks_nothing_more() -> None:
    got = _run("dubs")
    assert got["confirms"] == 2  # those of the two presses on Replace
    assert got["said"] == [
        "24 files of Harbour Lights (2005) will be replaced, each once its new copy is in.",
        "Not replaced. The question is back.",
        "Harbour Lights (2005) S1 E2 is kept.",
    ]
