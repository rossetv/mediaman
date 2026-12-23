"""Settings, Downloading's views of one indexer, NZBGet and one library: what each sends for what
was changed, what it keeps and says when that is refused, and where it goes afterwards.

The real scripts run under node against a small fake DOM.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from mediaman.web.routes.settings.engine_indexers import _Indexer, _IndexerNew

HARNESS = Path(__file__).parent / "js" / "settings_downloading_views_harness.js"
HOME = "settings/downloading"


@pytest.fixture(scope="module")
def seen():
    result = subprocess.run(
        ["node", str(HARNESS)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "TZ": "UTC"},
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_saved_key_reads_as_saved_and_only_the_changed_field_is_sent(seen) -> None:
    limit = seen["limit"]
    assert limit["shownKey"] == {"value": "", "saved": True}
    assert "Unsaved changes" in limit["unsaved"]
    assert limit["writes"] == [["PUT", "/api/engine/indexers/1", {"daily_query_limit": 500}]]


def test_what_an_indexer_s_page_sends_is_what_the_route_takes(seen) -> None:
    method, url, every = seen["everyField"]
    assert (method, url) == ("PUT", "/api/engine/indexers/1")
    assert len(every) == len(_Indexer.model_fields)
    _Indexer.model_validate(every)
    _IndexerNew.model_validate(seen["add"]["post"][2])


def test_leaving_is_asked_about_and_a_fresh_read_keeps_what_was_typed(seen) -> None:
    assert seen["dirty"] == {"clean": False, "loses": True, "kept": "Renamed"}


def test_a_refused_save_keeps_the_typed_value_marks_the_field_and_says_why(seen) -> None:
    refused = seen["refusedSave"]
    why = "The address must not hold a user name or password."
    assert refused["value"] == "https://u:pw@example.test"
    assert refused["invalid"] == "true"
    assert refused["focused"] == "url"
    assert why in refused["bar"]
    assert why in refused["text"]


def test_a_field_the_server_refuses_gets_the_focus_and_its_words(seen) -> None:
    assert seen["refusedName"]["focused"] == "name"
    assert "The name must be a name without line breaks." in seen["refusedName"]["text"]


def test_a_field_that_cannot_be_right_is_not_sent_and_gets_the_focus(seen) -> None:
    wrong = seen["wrongFields"]
    assert wrong["writes"] == []
    assert wrong["focused"] == "lg"
    assert "A whole number" in wrong["text"]


def test_a_cleared_date_is_sent_as_cleared(seen) -> None:
    assert seen["clearDate"]["value"] == ""
    assert seen["clearDate"]["sent"] == [
        "PUT",
        "/api/engine/indexers/1",
        {"expires_on": None},
    ]


def test_renewing_keeps_unsaved_edits_and_undo_puts_the_date_back(seen) -> None:
    renew = seen["renew"]
    assert renew["title"] == "Runs out in 12 days"
    assert renew["after"] == {"date": "2028-01-03", "name": "Renamed"}
    assert renew["undone"] == "2027-01-03"
    assert [write[2] for write in renew["writes"]] == [
        {"expires_on": "2028-01-03"},
        {"expires_on": "2027-01-03"},
        {"name": "Renamed"},
    ]


def test_a_pasted_address_adds_an_indexer_and_returns_to_its_new_row(seen) -> None:
    add = seen["add"]
    assert add["parts"] == ["https://example.test", "abc123", "/nab/api"]
    assert add["post"][2] == {
        "base_url": "https://example.test",
        "api_path": "/nab/api",
        "api_key": "abc123",
        "name": "Example 2",
    }
    assert add["steps"] == ["up"]
    assert add["focused"] == f"{HOME}/indexer-4"


def test_an_added_indexer_that_does_not_work_opens_with_its_fix(seen) -> None:
    refused = seen["addRefused"]
    assert refused["empty"] == {"writes": 0, "focused": "url"}
    assert refused["steps"] == [f"replace {HOME}/indexer-4"]
    assert refused["title"] == "Refuses your key"
    assert refused["fix"] is True


def test_the_name_offered_follows_the_address_until_one_is_typed(seen) -> None:
    assert seen["named"] == ["Lantern", "Example 2", "Mine", "Mine", "", "Harbour"]


def test_a_name_emptied_is_saved_as_the_one_from_the_address(seen) -> None:
    assert seen["unnamed"] == [["PUT", "/api/engine/indexers/1", {"name": "Example"}]]


def test_the_card_says_what_a_daily_limit_leaves_mediaman_to_do_by_itself(seen) -> None:
    half = " Half of each limit is kept for what people ask for."
    assert seen["share"] == [
        half,
        half,
        "",
        " With so few searches, mediaman picks up new releases here once a day and searches only when you ask.",
        " With so few searches, mediaman picks up new releases here once a day and searches only when you ask.",
        " With so few searches, mediaman searches here once a day by itself, and otherwise only when you ask.",
        half,
    ]


def test_removing_an_indexer_asks_first_and_goes_back(seen) -> None:
    remove = seen["remove"]
    assert remove["confirm"].startswith("Remove Example?")
    assert remove["writes"] == [["DELETE", "/api/engine/indexers/1"]]
    assert remove["steps"] == ["up"]


def test_connecting_nzbget_goes_back_when_it_works_and_stays_with_the_fix_when_not(seen) -> None:
    connect = seen["connect"]
    assert connect["post"] == [
        "POST",
        "/api/engine/clients",
        {
            "name": "NZBGet",
            "url": "http://nzbget.test:6789",
            "username": "mediaman",
            "password": "pw",
        },
    ]
    assert connect["good"] == ["up"]
    assert connect["bad"] == []
    assert connect["title"] == "NZBGet refuses the login"
    assert connect["fix"] is True


def test_nzbget_sends_only_what_changed_and_checks_after_a_new_password(seen) -> None:
    settings = seen["settings"]
    assert settings["other"] == "7"
    assert settings["order"] == [["PUT", "/api/engine/clients/2", {"priority_user": 100}]]
    assert settings["password"] == [
        ["PUT", "/api/engine/clients/2", {"password": "new-pw"}],
        ["POST", "/api/engine/downloading/check", {"what": "nzbget"}],
    ]
    assert settings["left"] == ""
    assert "Save the new password?" in settings["asked"]


def test_downloads_under_way_are_told_before_nzbget_is_removed(seen) -> None:
    removing = seen["removing"]
    assert "2 downloads there are no longer followed" in removing["confirm"]
    assert removing["writes"] == [["DELETE", "/api/engine/clients/2"]]
    assert removing["steps"] == ["up"]


def test_adding_a_category_says_what_it_does_first_and_shows_a_refusal_in_place(seen) -> None:
    missing = seen["missing"]
    assert missing["title"] == "NZBGet has no place for TV"
    assert "writes NZBGet’s settings and restarts NZBGet" in missing["before"]
    assert missing["sent"] == [["POST", "/api/engine/downloading/categories", {"kinds": ["tv"]}]]
    assert "Try again when nothing is downloading" in missing["after"]
    assert "/media/tv/.mediaman-incoming/mm-tv" in missing["rows"]


def test_a_category_is_sent_only_when_changed_and_empty_means_the_default(seen) -> None:
    category = seen["category"]
    assert category["same"] == 0
    assert category["writes"][0] == ["PUT", "/api/engine/clients/2", {"category_tv": ""}]


def test_a_library_with_no_folder_says_where_its_titles_go(seen) -> None:
    unfiled = seen["unfiled"]
    assert "none of it is downloaded" in unfiled["movie"]["own"]
    assert "Anime goes with TV" in unfiled["anime"]["own"]
    assert "none of it is downloaded" not in unfiled["anime"]["own"]
    assert unfiled["movie"]["category"] is False


def test_the_page_of_an_indexer_that_is_gone_goes_back(seen) -> None:
    assert seen["gone"] == [f"replace {HOME}"]


def test_a_refusal_no_retry_can_mend_points_to_adding_by_hand(seen) -> None:
    for code in ("nzbget_old", "nzbget_refused", "nzbget_start_options"):
        refused = seen["refusals"][code]
        assert "by hand, as below" in refused["own"]
        assert refused["acts"] == ["Check again", "Open NZBGet"]
    own = seen["refusals"]["nzbget_refused"]["own"]
    assert "Server words for it." in own and "Do it by hand" not in own


def test_each_other_refusal_offers_its_own_next_step(seen) -> None:
    refusals = seen["refusals"]
    assert refusals["nzbget_busy"]["acts"] == ["Try again"]
    assert refusals["nzbget_left_paused"]["acts"] == ["Resume", "Open NZBGet"]
    assert refusals["nzbget_unsure"]["acts"] == ["Try again", "Open NZBGet"]
    # Only the server knows whether another try can put the settings back.
    assert "Server words for it." in refusals["nzbget_unsure"]["own"]
    assert "puts them back" not in refusals["nzbget_unsure"]["own"]
    # A reload may not help, so the steps by hand are there beside another try.
    assert refusals["nzbget_unloaded"]["acts"] == ["Try again", "Open NZBGet"]
    assert "by hand, as below" in refusals["nzbget_unloaded"]["own"]
    assert "Server words for it." in refusals["nzbget_new_code"]["own"]


def test_nzbgets_page_shows_a_missing_category_and_where_to_copy_it_from(seen) -> None:
    there = seen["refusals"]["onNzbget"]
    assert "NZBGet has no place for TV" in there["before"]
    assert "writes NZBGet’s settings and restarts NZBGet" in there["before"]
    assert there["acts"] == ["Check again", "Open NZBGet", "Show TV"]
    assert there["after"] == "NZBGet has no place for TV"


def test_nzbgets_page_tells_its_renaming_after_a_library_with_nowhere_to_file(seen) -> None:
    renaming = seen["renaming"]
    assert renaming["title"] == "NZBGet can lose episodes from a season pack"
    assert renaming["first"] == "NZBGet has no place for TV"
    assert "A setting is written twice. Remove one of the two." in renaming["refused"]
    assert "set RenameAfterUnpack to no" in renaming["refused"]


def test_a_second_press_of_adding_waits_for_the_first_ones_result(seen) -> None:
    adding = seen["refusals"]["adding"]
    assert "already being changed" in adding["own"]
    assert adding["acts"] == []
    assert adding["after"] == "Working"


def test_a_pause_that_resume_does_not_end_offers_no_resume(seen) -> None:
    assert seen["refusals"]["post"]["acts"] == ["Open NZBGet", "Check again"]


def test_a_view_never_says_checked_of_what_the_check_did_not_get_to(seen) -> None:
    skipped = seen["skipped"]
    for name in ("client", "site", "fix"):
        assert "Checked just now" not in skipped[name]["card"]
        assert "ot checked" in skipped[name]["toasts"][0], name
    assert "Still no answer" not in skipped["site"]["card"]


def test_a_library_s_page_names_only_its_own_folder(seen) -> None:
    own = seen["ownFolder"]
    assert "/media/tv" in own["undeletable"] and "/media/films" not in own["undeletable"]
    assert "What mediaman calls /share/tv" in own["unseen"]


def test_try_again_leaves_the_keyboard_on_what_took_the_button_s_place(seen) -> None:
    assert seen["retry"] == {"again": "Try again", "loaded": "Downloading"}


def test_a_wrong_nzbget_password_leaves_the_keyboard_on_what_says_so(seen) -> None:
    wrong = seen["wrongPassword"]
    assert wrong["focused"] == wrong["title"] == "NZBGet refuses the login"


def test_saving_what_another_tab_removed_says_so_and_goes_back_asking_nothing(seen) -> None:
    for name, said in seen["removedElsewhere"].items():
        assert len(said["toasts"]) == 1 and "removed" in said["toasts"][0], name
        assert (said["asked"], said["dirty"]) == ([], False), name
        assert "Try Again" not in said["bar"] and "Not saved" not in said["bar"], name
        assert said["steps"][-1] in (
            "up",
            "go settings/downloading",
            "replace settings/downloading",
        ), name


def test_an_indexers_own_page_names_it_where_the_sentence_needs_the_name(seen) -> None:
    assert seen["headings"] == "Example is used up for today"


def test_a_limit_set_below_what_was_used_today_is_said_as_used_up(seen) -> None:
    said = seen["lowered"]
    assert "Today’s 1 search is used up" in said
    assert "Today’s searches are used up" in said
    assert "23 of 1" not in said and "All 1" not in said


def test_a_folder_given_up_on_says_so_and_offers_to_check_again(seen) -> None:
    gave = seen["gaveUp"]
    assert "stopped asking" not in gave["before"]
    assert "stopped asking" in gave["stopped"]["own"]
    assert "Check again" in gave["stopped"]["acts"]
    assert gave["again"] > 0


def test_a_time_that_is_not_todays_is_told_with_its_day(seen) -> None:
    today, earlier = seen["since"]["today"], seen["since"]["earlier"]
    assert "09:30" in today["indexer"] and "December" not in today["indexer"]
    assert "20 December" in earlier["indexer"] and "09:30" in earlier["indexer"]
    assert "20 December" not in today["nzbget"] and "20 December" in earlier["nzbget"]


def test_a_retried_save_drops_what_the_failed_one_said(seen) -> None:
    retried = seen["retried"]
    assert retried["failed"]
    assert retried["again"] == "" and "Saving" in retried["bar"]


def test_a_given_up_check_names_every_folder_it_speaks_of(seen) -> None:
    gave = seen["gaveUp"]
    assert "/media/films" in gave["whole"] and "/media/tv" in gave["whole"]
    # A library's own page speaks of its own folder alone.
    assert "/media/tv" in gave["stopped"]["own"] and "/media/films" not in gave["stopped"]["own"]


def test_a_page_left_open_learns_that_the_disk_is_back_and_asks_nothing_while_hidden(seen) -> None:
    left = seen["leftOpen"]
    assert left["hidden"] == 0 and left["shown"] >= 1
    assert "Not there." not in left["own"]
    # With nothing away any more, it stops asking.
    assert left["after"] == left["shown"]


def test_each_place_is_a_card_and_what_was_never_done_has_an_empty_place(seen) -> None:
    got = seen["orderPlaces"]
    assert got["level"]["places"] == [["Beacon", "Copper", "Harbor"]]
    assert got["level"]["caps"] == ["All take turns"]
    assert got["level"]["hints"] == ["Drag one here to go first", "Drag one here to go last"]
    assert got["level"]["all"] is False
    assert got["alone"]["caps"] == ["1st", "2nd", "3rd"]
    assert got["alone"]["hints"] == ["Drag one here to take turns with it"]
    assert got["mixed"]["caps"] == ["1st", "2nd, taking turns"]
    assert got["mixed"]["hints"] == []
    assert got["menu"] == [
        "Up: take turns with Harbor",
        "Down: take turns with Copper",
        "Go first",
        "Go last",
    ]


def test_steps_join_and_split_and_quick_ones_are_saved_once(seen) -> None:
    got = seen["orderSteps"]
    assert got["joined"] == {
        "places": [["Beacon", "Harbor"], ["Copper"]],
        "said": "Beacon, 1st, taking turns with Harbor.",
    }
    assert got["atOnce"] == 0
    assert got["quick"] == [[[1], [3], [2]]]
    assert got["all"] == {"places": [["Beacon", "Copper", "Harbor"]], "sent": [[1, 3, 2]]}


def test_undo_steps_back_through_the_whole_visit(seen) -> None:
    got = seen["orderSteps"]
    assert got["undone"] == [
        [["Harbor"], ["Copper"], ["Beacon"]],
        [["Harbor"], ["Beacon"], ["Copper"]],
        [["Beacon", "Harbor"], ["Copper"]],
        [["Harbor"], ["Beacon"], ["Copper"]],
    ]
    assert got["last"] == [[1], [2], [3]]


def test_a_save_that_fails_puts_the_order_back_and_a_changed_list_is_read_again(seen) -> None:
    failed, changed = seen["orderFailed"]["500"], seen["orderFailed"]["409"]
    assert failed["before"] == [["Copper"], ["Harbor"], ["Beacon"]]
    assert failed["after"] == [["Harbor"], ["Beacon"], ["Copper"]]
    assert failed["toasts"] == ["Could not save. The order is as it was."]
    assert failed["undo"] is False
    assert changed["after"] == [["Harbor"], ["Beacon"]]
    assert "read again" in changed["toasts"][0]
    assert failed["reads"] > 1 and changed["reads"] > 1


def test_a_save_whose_answer_was_lost_shows_what_is_stored_and_says_nothing(seen) -> None:
    lost = seen["orderUnsure"]["lost"]
    assert lost == {"places": [["Copper"], ["Harbor"], ["Beacon"]], "toasts": [], "undo": True}


def test_an_undo_that_fails_keeps_every_step_to_try_again(seen) -> None:
    failed, undone = seen["orderUnsure"]["undoFailed"], seen["orderUnsure"]["undone"]
    assert failed["places"] == [["Beacon"], ["Copper"], ["Harbor"]]
    assert failed["undo"] is True
    assert undone["places"] == [["Harbor"], ["Beacon"], ["Copper"]]
    assert undone["undo"] is False


def test_a_save_refused_for_too_many_changes_says_to_wait(seen) -> None:
    assert "Wait a minute" in seen["orderUnsure"]["busy"]["toasts"][0]


def test_the_keyboard_stays_in_the_page_when_the_button_pressed_goes(seen) -> None:
    assert seen["orderFocus"] == {"all": "undo", "undone": "row:1"}


def test_where_all_take_turns_the_line_says_who_hands_it_over(seen) -> None:
    assert "most of its day left" in seen["orderPlaces"]["level"]["line"]


def test_leaving_sends_what_waits_and_a_read_under_a_held_row_waits(seen) -> None:
    got = seen["orderLeftAndHeld"]
    assert got["sent"] == [[[3], [1], [2]]]
    assert got["held"] == {"same": True, "places": [["Harbor"], ["Beacon"], ["Copper"]]}
    assert got["after"] == [["Harbor Two"], ["Beacon"], ["Copper"]]
    assert got["writes"] == 0


def test_a_step_still_waiting_is_sent_to_outlive_the_page(seen) -> None:
    got = seen["orderPageGoes"]
    for how in ("leavePage", "hidePage"):
        assert got[how] == {"sent": [[[3], [1], [2]]], "writes": 1}, how
    assert got["behind"] == [[[2], [3], [1]]]
    assert got["idle"] == 0


def test_an_indexer_switched_off_is_not_named_first(seen) -> None:
    got = seen["orderSaid"]
    assert got["topOff"] == "Beacon and Copper first, taking turns"
    assert got["topOffOfThree"] == "Beacon first"
    assert got["oneOn"] == "Only Copper is on"
    assert got["noneOn"] == "All switched off"


def test_the_page_says_that_changes_save_and_what_was_undone(seen) -> None:
    got = seen["orderSaid"]
    assert got["line"].endswith("Changes save at once.")
    assert got["undone"] == "Undone “Let all take turns”."


def test_a_row_held_stays_under_its_finger_when_the_page_scrolls(seen) -> None:
    got = seen["orderScrolledUnder"]
    assert got["under"] == "translate3d(0,30px,0) scale(1.02)"
    assert "30px" not in got["after"]


def test_the_list_names_what_is_stored_when_the_save_and_its_read_both_fail(seen) -> None:
    got = seen["orderLostAltogether"]
    assert got["sent"] == 1
    assert "Beacon and Harbor first" in got["after"]


def test_discard_leaves_the_keyboard_on_something_shown_on_a_phone(seen) -> None:
    got = seen["discardOnAPhone"]
    assert got == {
        "inView": True,
        "shown": True,
        "tag": "BUTTON",
        "name": "Example",
        "nearest": True,
        "stays": True,
    }
