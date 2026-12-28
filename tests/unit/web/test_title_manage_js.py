"""An admin's list on a title's page and the sheet it opens, run under node with the real confirm and
password prompt: what each press asks first, what it sends, and what is never deleted."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "title_manage_harness.js"
DELETE = "POST /api/media/4401/delete"
GB = 1073741824
BOTH = {
    "seasons": ["4403"],
    "shown": {"4401": {"season": 1, "bytes": 10 * GB}, "4403": {"season": 3, "bytes": 30 * GB}},
}


_run = partial(run_harness, HARNESS)


def test_seasons_are_named_in_one_question_and_deleted_by_one_request() -> None:
    out = _run("deleteSome")
    assert out["question"][0] == "Delete Seasons 1 and 3 to 4 of Harbour Lights?"
    assert "and 80 GB comes free" in out["question"][1]
    assert "can’t be undone" in out["question"][1]
    assert out["before"] == 0
    [[url, body]] = out["sent"]
    assert (url, list(body.pop("even_if_kept"))) == (DELETE, ["4404"])
    assert body == {
        "seasons": ["4403", "4404"],
        "shown": BOTH["shown"] | {"4404": {"season": 4, "bytes": 40 * GB}},
    }
    assert out["toasts"] == ["2 seasons of Harbour Lights deleted"], "the server's own words"
    assert (out["open"], out["refreshed"]) == (False, 1)


def test_a_kept_season_says_so_and_can_be_ticked_and_is_named_kept_in_the_question() -> None:
    out = _run("deleteSome")
    off, row = out["kept"]
    assert (off, "Kept forever" in row) == (False, True)
    assert out["all"] == ["all", "season-4401", "season-4402", "season-4403", "season-4404"]


def test_the_question_names_each_keep_it_ends_and_only_those_are_sent_as_kept() -> None:
    out = _run("keepsNamed")
    assert out["one"]["body"].startswith(
        "Season 2 is kept for 20 more days. Deleting it ends its keep. "
    )
    assert out["one"]["kept"] == ["4402"]
    assert out["mixed"]["body"].startswith(
        "Season 1 and Season 3 are kept forever. Season 2 is kept for 20 more days. "
        "Deleting them ends their keeps. "
    )
    assert out["mixed"]["kept"] == ["4401", "4402", "4403"]
    assert "kept" not in out["none"]["body"]
    assert out["none"]["kept"] is None


def test_a_season_of_a_kept_show_leaves_its_keep_and_the_whole_show_ends_it() -> None:
    out = _run("keepsNamed")
    assert out["ofShow"]["body"].startswith(
        "Harbour Lights is kept forever. The show’s keep stays for the rest of it. "
    )
    assert out["ofShow"]["kept"] == ["4404"]
    assert out["wholeShow"]["body"].startswith(
        "Harbour Lights is kept forever. Season 2 is kept for 20 more days. "
        "Deleting Season 2 ends its own keep. The show’s keep ends too, "
        "unless a season is still to come. "
    )
    assert out["wholeShow"]["kept"] == ["4401", "4402", "4403", "4404"]
    assert out["lastHere"]["body"].startswith(
        "Harbour Lights is kept forever. Its keep ends with it, unless a season is still to come. "
    )


def test_a_season_s_own_keep_is_named_beside_its_show_s() -> None:
    out = _run("keepsNamed")["ownInKept"]
    assert out["body"].startswith(
        "Harbour Lights is kept for 20 more days. Season 1 is kept forever. "
        "The show’s keep stays for the rest of it. Deleting Season 1 ends its own keep. "
    )
    assert out["reads"]["4401"]["own"]["action"] == "protected_forever"
    assert out["reads"]["4401"]["show"]["action"] == "snoozed"


def test_a_season_still_to_come_keeps_the_show_s_keep() -> None:
    body = _run("keepsNamed")["toCome"]["body"]
    assert "The show’s keep stays for the rest of it. " in body
    assert "ends its keep" not in body


def test_a_keep_another_copy_holds_is_not_said_to_end() -> None:
    body = _run("keepsNamed")["heldElsewhere"]["body"]
    assert body.startswith("Season 1 is kept forever. Another copy holds that keep, which stays. ")
    assert "ends its keep" not in body


def test_what_was_marked_keep_since_is_said_to_be_kept_and_asked_about_again() -> None:
    out = _run("keptSinceAsked")
    since = "It was marked Keep since you were asked, so nothing was deleted. "
    seasons = out["seasons"]
    assert seasons["again"][1].startswith(
        since + "Season 3 is kept forever. Deleting it ends its keep. "
    )
    assert (seasons["sent"], seasons["flags"]) == (1, [None, ["4403"]])
    film = out["film"]
    assert film["again"][1].startswith(
        since + "Quarry is kept forever. Deleting it ends its keep. "
    )
    assert (film["sent"], film["flags"], film["toasts"]) == (1, [None, ["501"]], ["Gone"])


def test_a_keep_met_with_a_season_gone_already_is_never_said_to_have_deleted_nothing() -> None:
    out = _run("keptSinceAsked")["halfway"]
    assert out["again"] is None
    assert "Only part of Harbour Lights was deleted" in out["toasts"][0]


def test_every_season_to_go_is_named_however_many() -> None:
    out = _run("everyOneNamed")
    assert out["out"] == [
        "Delete Specials of Harbour Lights?",
        "Delete Specials, Season 1 and Season 2 of Harbour Lights?",
        "Delete Specials and Seasons 1 to 4 of Harbour Lights?",
        "Delete Seasons 1 to 3, 5 and 9 of Harbour Lights?",
    ]
    assert out["sent"] == []


def test_a_show_with_one_season_here_is_asked_about_at_once_with_nothing_to_choose() -> None:
    out = _run("oneSeason")
    assert out["open"] is False, "no chooser behind the question"
    assert out["question"][0] == "Delete Harbour Lights?"
    assert "Season 1 goes for everyone, and 10 GB comes free" in out["question"][1]
    one = {"shown": {"4401": {"season": 1, "bytes": 10 * GB}}, "whole_show": True}
    assert out["sent"] == [[DELETE, one]]


def test_a_kept_season_that_is_all_there_is_of_a_show_is_deleted_once_told_it_is_kept() -> None:
    out = _run("oneKeptSeason")
    assert out["row"] == "Delete"
    assert out["question"][1].startswith("Season 1 is kept forever. Deleting it ends its keep. ")
    assert out["before"] == 0
    [[url, body]] = out["sent"]
    assert (url, list(body["even_if_kept"])) == (DELETE, ["4401"])


def test_a_size_is_written_as_the_server_writes_it() -> None:
    assert _run("sizes") == ["350 MB", "1 GB", "2.6 GB", "26 GB", "124 GB", "1.3 TB"]


def test_the_question_opens_on_cancel_and_cancel_sends_nothing() -> None:
    assert _run("deleteSome")["focus"] == "Cancel"
    out = _run("cancel")
    assert out == {"sent": [], "open": True, "focus": "go", "go": "Delete 2 seasons · 40 GB"}


def test_the_second_tap_on_a_row_chooses_nothing_in_the_view_it_opened() -> None:
    assert _run("twiceOnARow") == {"early": 0, "sent": 1}


def test_a_double_press_asks_once_and_sends_once_and_an_early_yes_does_nothing() -> None:
    assert _run("doublePress") == {"asked": 1, "early": 0, "sent": 1}


def test_the_password_is_asked_when_the_server_wants_it_and_the_same_seasons_are_sent_again() -> (
    None
):
    out = _run("password")
    assert out["typed"]["deletes"] == [BOTH, BOTH]
    assert out["typed"]["toasts"] == ["Gone"]
    assert out["cancelled"] == {"deletes": [BOTH], "toasts": [], "focus": "go"}


def test_what_plays_now_goes_only_after_a_second_yes() -> None:
    out = _run("playing")
    assert out["yes"]["question"][1] == "Harbour Lights is playing now. Delete it anyway?"
    assert out["yes"]["focus"] == "Cancel"
    assert out["yes"]["sent"] == [BOTH, {**BOTH, "even_if_playing": True}]
    assert (out["no"]["sent"], out["no"]["toasts"]) == ([BOTH], [])


def test_a_refusal_half_way_says_what_went_and_what_did_not_and_reads_the_title_again() -> None:
    out = _run("halfway")
    assert out["toasts"] == [
        "Only part of Harbour Lights was deleted: 1 of 2 seasons. "
        "Season 3: Nothing was deleted; 1 file is still on disk: b.mkv (Permission denied). "
        "Press Delete again."
    ]
    assert (out["refreshed"], out["sent"]) == (1, 1)


def test_a_refused_delete_is_told_in_the_server_s_words_and_the_title_is_read_again() -> None:
    out = _run("refused")
    why = "1 of 2 files were deleted; 1 file is still on disk: b.mkv. Press Delete again."
    assert out["season"] == {
        "answer": {"ok": False},
        "toasts": [f"Season 1 of Harbour Lights: {why}"],
        "refreshed": 1,
    }
    assert out["seasonOfTwo"] == {"toasts": [f"Harbour Lights: {why}"], "refreshed": 1}
    assert out["seasonFilm"] == {"toasts": [f"Quarry: {why}"], "refreshed": 1}


def test_what_was_deleted_already_is_said_to_be_and_goes_from_the_page() -> None:
    out = _run("refused")
    assert out["gone"] == {
        "answer": {"ok": True},
        "toasts": ["Season 1 of Harbour Lights was already deleted."],
        "refreshed": 1,
    }
    assert out["goneOfTwo"]["toasts"] == [
        "Part or all of Harbour Lights was already deleted. Nothing was deleted now."
    ]
    assert out["goneFilm"] == {"toasts": ["Quarry was already deleted."], "refreshed": 1}


def test_what_the_server_says_would_stay_is_said_to_and_the_button_does_not_say_all() -> None:
    out = _run("stillComing")
    assert out["all"].startswith("All that is here")
    assert out["go"].startswith("Delete all that is here")
    assert "Season 3 and Season 4 are still on their way and stay." in out["question"]
    assert "no longer fetched" not in out["question"]
    # all that is here goes: what of the show stays is the server's to work out
    assert out["sent"] == [True]


def test_only_all_of_a_show_is_deleted_as_the_whole_show() -> None:
    assert _run("wholeShow") == [[[["4402"], True]], [[["4402"], None]]]


def test_what_is_fetched_no_more_is_said_of_what_the_server_says_ends() -> None:
    out = _run("stopsFetching")
    said = "New episodes are no longer fetched."
    for name in ("followed", "airingAll", "announced"):
        assert said in out[name]["question"], name
        assert out[name]["label"].startswith("Delete all of it"), name
    assert "no longer fetched" not in out["notFollowed"]["question"]
    of_it = "New episodes of Season 2 are no longer fetched."
    assert of_it in out["airingOne"]["question"]
    assert of_it in out["list"]
    assert "no longer fetched" not in out["finishedOne"]["question"]


def test_a_whole_show_is_asked_about_by_name_with_its_seasons_and_the_size_on_the_button() -> None:
    whole = _run("stopsFetching")["followed"]
    assert whole["title"] == "Delete Harbour Lights?"
    assert "Season 1 and Season 2 go for everyone" in whole["question"]
    size = whole["label"].rpartition(" · ")[2]
    assert size and f", and {size} comes free" in whole["question"]


def test_a_show_that_stays_followed_by_the_time_it_is_asked_about_is_said_to() -> None:
    stays = _run("stopsFetching")["staysSinceDrawn"]
    assert "Season 3 is still on its way and stays." in stays["question"]
    assert "no longer fetched" not in stays["question"]
    assert stays["sent"] == [True]


def test_the_server_is_told_when_the_question_said_new_episodes_end() -> None:
    out = _run("stopsFetching")
    assert out["followed"]["told"] == [True]
    assert out["airingOne"]["told"] == [False], "of one season only"
    assert out["staysSinceDrawn"]["told"] == [False]


def test_a_yes_refused_for_a_season_asked_since_is_asked_again_in_the_true_words() -> None:
    out = _run("stopsFetching")["askedSince"]
    assert "New episodes are no longer fetched." in out["first"]
    assert "Season 3 is still on its way and stays." in out["again"]
    assert "no longer fetched" not in out["again"]
    assert out["told"] == [True, False]


def test_a_season_in_the_library_that_was_not_named_leaves_no_word_of_the_show_ending() -> None:
    out = _run("stopsFetching")["arrivedSinceDrawn"]
    assert "no longer fetched" not in out["question"]
    assert out["told"] == [False]


@pytest.mark.parametrize("name", ["cannotSay", "unanswered"])
def test_where_the_server_cannot_say_what_stays_the_question_makes_no_claim(name: str) -> None:
    out = _run("stopsFetching")[name]
    assert "no longer fetched" not in out["question"] and "on its way" not in out["question"]
    assert "can’t be undone" in out["question"]


def test_a_delete_that_is_not_answered_is_not_sent_again_and_is_not_said_to_have_failed() -> None:
    out = _run("noAnswer")
    assert "may or may not be gone" in out["toasts"][0]
    assert (out["refreshed"], out["sent"]) == (1, 1)


def test_a_title_that_changed_under_the_question_has_nothing_but_what_was_named_deleted() -> None:
    out = _run("changedUnderTheQuestion")
    for name in ("added", "kept", "showKept"):
        # Only what was named, and not as kept: the server refuses what became so since.
        assert out.pop(name) == [[DELETE, BOTH]], name
    assert out == {"renumbered": [], "gone": [], "another": []}


def test_what_changed_in_the_library_is_asked_about_anew_and_never_deleted_by_itself() -> None:
    out = _run("libraryChanged")
    asked = out["bigger"]
    assert asked["asked"][0] == "Delete Season 1 and Season 3 of Harbour Lights?"
    assert "changed since you were asked" in asked["asked"][1]
    assert "and 60 GB comes free" in asked["asked"][1], "what it holds now"
    assert (asked["focus"], asked["sent"], asked["refreshed"]) == ("Cancel", 1, 1)
    assert asked["shown"] == [{"season": 3, "bytes": 30 * GB}, {"season": 3, "bytes": 50 * GB}]
    assert asked["after"] == ["Gone"]
    assert "Season 3 is kept forever. Deleting it ends its keep." in out["kept"]["asked"][1]
    for name in ("another", "unread"):
        assert (out[name]["asked"], out[name]["sent"]) == (None, 1), name
        assert "nothing was deleted" in out[name]["toasts"][0], name


def test_the_server_is_told_what_the_question_said_not_what_was_read_since() -> None:
    assert _run("shownIsWhatWasAsked") == [BOTH["shown"], BOTH["shown"]]


def test_a_film_that_changed_is_asked_about_anew() -> None:
    out = _run("filmChanged")
    assert "and 40 GB comes free" in out["again"][1]
    assert out["before"] == 1
    assert [s["bytes"] for s in out["shown"]] == [9 * GB, 40 * GB]
    assert out["toasts"] == ["Gone"]


def test_a_season_deleted_from_all_titles_is_held_to_what_its_row_said() -> None:
    assert _run("oneSeasonFromTheOldList") == [
        [DELETE, {"shown": {"4401": {"season": 1, "bytes": 10 * GB}}}]
    ]


def test_a_season_whose_size_is_not_read_yet_is_not_asked_about() -> None:
    assert _run("beforeItIsRead") == {"out": {"ok": False}, "asked": None, "sent": []}


def test_a_title_with_nothing_to_manage_has_no_list() -> None:
    # While the facts are read no place is held for a title that is only a wish: it would be empty.
    assert _run("nothingToManage") == {"starting": True, "reading": True, "known": False}


def test_a_phone_s_row_holds_its_place_while_the_facts_are_read_and_offers_to_try_again() -> None:
    out = _run("phoneRow")
    assert (out["waiting"], out["tried"]) == ("DIV", 1)
    assert "Try again" in out["unread"]


def test_a_title_the_engine_does_not_track_has_its_size_and_no_files_to_open() -> None:
    out = _run("notTracked")
    assert "DIV On disk9.0 GB" in out["texts"]
    assert "Not set" not in out["sum"]


def test_a_tick_is_of_the_season_not_of_its_place_in_the_list() -> None:
    assert _run("ticksFollowTheSeason") == {"go": "Delete 1 season · 10 GB", "dead": None}


def test_a_film_is_asked_about_by_name_with_what_comes_free() -> None:
    out = _run("film")
    assert out["question"][0] == "Delete Quarry?"
    assert "and 9 GB comes free" in out["question"][1]
    assert out["focus"] == "Cancel"
    assert out["sent"] == [
        ["POST /api/media/501/delete", {"shown": {"501": {"season": None, "bytes": 9 * GB}}}]
    ]
    assert out["toasts"] == ["Deleted ‘Quarry’; its files were removed"]


def test_a_kept_film_is_deleted_once_told_it_is_kept_and_there_is_none_without_the_engine() -> None:
    out = _run("keptFilm")
    assert out["asked"][1].startswith("Quarry is kept forever. Deleting it ends its keep. ")
    assert out["before"] == 0
    [[_url, body]] = out["sent"]
    assert list(body["even_if_kept"]) == ["501"]
    assert body["even_if_kept"]["501"]["own"]["action"] == "protected_forever"
    assert out["off"] == [None, False, "DeleteNot while downloading is off"]


def test_a_show_s_keep_goes_with_its_seasons_keeps_after_a_question_that_says_so() -> None:
    out = _run("stopKeepingAShow")
    assert "Season 1 and Season 2 lose their own keeps too" in out["no"]["question"][1]
    assert out["no"]["focus"] == "Cancel"
    assert (out["no"]["sent"], out["no"]["open"]) == ([], True)
    [[url, body]] = out["yes"]["sent"]
    assert url == "POST /api/show/1234/remove"
    assert body["drops"] == ["4401", "4402", "4403"]
    assert body["read"]["seasons"].keys() == {"4401", "4402", "4403"}
    assert out["yes"]["refreshed"] == 1
    assert "nothing was saved" in out["changed"]["toasts"][0]


def test_keeping_a_show_shortens_no_season_s_longer_keep() -> None:
    out = _run("keepAShow")
    [[_url, body]] = out["sent"]
    assert (body["duration"], body["season_ids"]) == ("30 days", ["4401", "4402"])
    assert out["asked"] is None


def test_a_season_s_keep_goes_as_it_was_read_and_undo_puts_it_back() -> None:
    out = _run("keepASeason")
    assert out["title"] == "Keep Season 4"
    assert out["sent"][0][1]["read"]["kept_at"] == "2026-12-01T10:00:00+00:00"
    assert "may be evicted" in out["undone"][0]
    assert out["sent"][1] == [
        "POST /api/media/4404/keep",
        "duration=forever&read_action=none",
    ]
    assert (out["out"], out["whole"], out["focus"]) == ({"ok": True}, {"cancelled": True}, "files")


def test_a_season_of_a_kept_show_is_let_go_with_the_show() -> None:
    assert _run("wholeShowKeptAskedForASeason") == "Keep"


def test_undo_of_a_keep_taken_away_never_keeps_it_for_less_long() -> None:
    out = _run("undoIsNoShorter")
    assert out["sent"][1][1] == "duration=30+days&read_action=none", "it had 20 days left"


def test_the_quality_row_says_what_the_title_gets_and_leads_to_its_own_place_in_settings() -> None:
    out = _run("quality")
    led = [["settings/libraries/title-tv-1234", "Harbour Lights"]]
    assert out["set"] == ["QualityFull HD", "BUTTON", led, False]
    assert out["own"][0] == "Quality4K, its own"
    assert out["odd"][0] == "QualitySD to 1080p"
    # With no rules anywhere it is where they are set, never a dead end.
    assert out["noRules"] == ["QualityNot set", "BUTTON", led, False]
    # Nobody has asked for it, so there is nothing to press.
    assert out["notAsked"] == ["QualityFull HD", "DIV", [], False]
    assert out["either"][0] == "Quality4K or SD to 1080p"


def test_the_sheet_reads_deleting_only_while_something_is_deleted() -> None:
    out = _run("deletingBehind")
    assert out == {"first": "Delete 2 seasons", "again": "Delete 2 seasons", "asked": True}


def test_a_film_that_has_not_arrived_has_nothing_to_look_for_by_hand_nor_to_delete() -> None:
    assert _run("toCome") == ["quality"]


def test_files_go_by_season_and_episode_and_each_says_the_same_three_things() -> None:
    out = _run("files")
    assert out["list"].startswith("Episode 7")
    assert out["facts"] == [
        "HD 1080p, from the web",
        "2.6 GB",
        "Media 2, in Shows",
    ]
    assert (out["none"], out["sub"]) == ([None, ""], "HD 1080p · 2.6 GB")


def test_the_sheet_goes_a_step_back_and_escape_gives_the_focus_back_to_its_opener() -> None:
    out = _run("sheet")
    assert out["opened"] == ["title-sheet-name", 0]
    assert out["deeper"] == ["title-sheet-name", "Back to Files"]
    assert out["back"] == "files-2"
    assert (out["open"], out["focus"]) == (False, "files")
    assert out["there"], "the row as drawn since, not the one that is gone"
    assert out["same"] is False


@pytest.mark.parametrize(("what", "is_"), [("kept", ["files", "On disk9.5 GB"]), ("gone", "keep")])
def test_a_list_drawn_again_leaves_the_focus_on_its_row(what: str, is_: object) -> None:
    assert _run("redraw")[what] == is_


def test_delete_says_it_is_asking_and_a_second_press_asks_nothing_more() -> None:
    for name, out in _run("slowAsk").items():
        assert out["busy"] == ["Asking…", "true", "true"], name
        # The greyed button takes no press; the other way in is told what holds it.
        assert (out["asked"], out["toasts"]) == (
            1,
            ["Still asking about deleting this. Try again in a moment."],
        ), name


def test_the_delete_question_never_opens_once_its_title_or_sheet_is_gone() -> None:
    out = _run("slowAsk")
    assert out["stays"]["question"] is True
    for name in ("closed", "another", "sheetShut"):
        assert (out[name]["question"], out[name]["sent"]) == (False, []), name
    # What was pressed is live again where it still stands.
    assert out["closed"]["after"].startswith("Delete 2 seasons")


def test_a_press_on_a_delete_still_being_asked_about_elsewhere_is_answered() -> None:
    out = _run("heldElsewhere")
    asking = "Still asking about deleting this. Try again in a moment."
    assert out["sheet"]["toasts"] == [asking]
    assert (out["sheet"]["asked"], out["sheet"]["go"][:6]) == (1, "Delete")
    assert out["grid"] == {"toasts": [asking], "question": False}


def test_a_delete_left_behind_with_its_title_holds_nothing_up() -> None:
    out = _run("heldElsewhere")
    # Asked anew, and only that question is put once the server answers.
    assert (out["again"], out["questions"]) == (2, 1)


def test_a_delete_given_up_by_shutting_its_sheet_can_be_pressed_again_at_once() -> None:
    assert _run("askedAnew") == {"busy": "Asking…", "asked": 2, "questions": 1}


@pytest.mark.parametrize("scenario", ["filmChangedOnceClosed", "seasonsChangedOnceClosed"])
def test_a_changed_delete_is_not_asked_again_once_its_title_is_closed(scenario: str) -> None:
    out = _run(scenario)
    assert (out["question"], out["sent"]) == (False, 1)
    assert "nothing was deleted" in out["toasts"][0]


def test_a_season_that_is_in_already_is_not_said_to_be_on_its_way() -> None:
    out = _run("hereAlready")
    both = out["both"]
    assert "Season 4 is still on its way and stays." in both["question"]
    assert "Season 3 is here already and stays." in both["question"]
    assert "Season 3 and Season 4 are here already and stay." in out["two"]["question"]
    # What stays is here, so what goes is not "all that is here".
    assert (both["all"], both["go"]) == ("All 2 seasons30 GB", "Delete 2 seasons · 30 GB")


def test_a_keep_turned_down_at_the_confirmation_gives_the_focus_back_to_the_keep_row() -> None:
    assert _run("keepGivenUp") == {
        "asked": ["POST /api/media/501/keep"],
        "open": False,
        "focus": "keep",
    }
