"""Settings' Overview of what is connected and what is left (static/js/setup/overview.js)."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_overview_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_line_over_overview_says_the_first_thing_that_is_wrong_or_that_all_is_ready():
    said = _out()["words"]
    assert said["ready"] == ["ok", "Ready. Ask for anything."]
    assert said["nothing"] == ["off", "Not ready yet"]
    assert said["noDownloads"] == ["off", "You can watch what you have, but not download yet"]
    assert said["plexAway"] == ["warn", "Plex isn’t answering, so nothing plays"]
    assert said["plexRefuses"] == ["warn", "Plex refused the token, so nothing plays"]
    assert said["plexAsked"] == ["checking", "Checking Plex…"]
    assert said["nzbgetAway"] == ["warn", "Downloads wait: NZBGet isn’t answering"]
    assert said["indexerDown"] == [
        "warn",
        "Nothing can be found: Example Indexer isn’t answering. Next try at 17:52",
    ]
    assert said["nzbgetOff"] == ["warn", "Downloads wait: NZBGet is switched off here"]
    assert said["nzbgetPaused"] == ["warn", "Downloads wait: NZBGet is paused"]
    assert said["lost"][0] == "warn" and "2 files" in said["lost"][1]


def test_the_cards_that_came_with_the_page_are_drawn_before_any_read_answers():
    seen = _out()["sentWithThePage"]

    assert seen["shown"] == ["on", "more"]
    assert seen["on"] == ["plex", "tmdb", "nzbget", "indexer"]
    assert seen["more"] == ["email", "address"]


def test_nothing_is_called_ready_and_nzbget_has_no_tick_until_it_has_answered():
    seen = _out()["sentWithThePage"]

    assert seen["answer"] == "Checking NZBGet…"
    assert (seen["line"], seen["mark"], seen["ticks"]) == ("Checking NZBGet", "now", 3)


def test_once_nzbget_answers_the_row_is_ticked_where_it_stands():
    seen = _out()["healthy"]

    assert seen["answer"] == "Ready. Ask for anything."
    assert (seen["mark"], seen["left"]) == ("ok", [])
    assert "nzbget" in seen["on"]


def test_while_nzbget_is_asked_its_row_stands_under_connected_and_claims_no_old_fault():
    seen = _out()["knownFault"]

    assert seen["left"] == [] and "nzbget" in seen["on"]
    assert (seen["answer"], seen["line"], seen["mark"]) == (
        "Checking NZBGet…",
        "Checking NZBGet",
        "now",
    )


def test_an_old_fault_is_not_claimed_beside_one_the_database_knows():
    seen = _out()["knownFaultBesideFolders"]

    assert seen["line"] == "Waiting for Plex’s folders"
    assert "NZBGet isn’t answering" not in seen["answer"]


def test_a_fault_still_there_is_said_where_its_row_stands():
    seen = _out()["stillDown"]

    assert seen["left"] == [] and "nzbget" in seen["on"] and seen["mark"] == "bad"
    assert seen["answer"] == "Downloads wait: NZBGet isn’t answering"


def test_a_fault_that_has_passed_leaves_the_row_ticked_under_connected():
    seen = _out()["recovered"]

    assert seen["left"] == [] and "nzbget" in seen["on"] and seen["mark"] == "ok"
    assert seen["answer"] == "Ready. Ask for anything."


def test_an_old_fault_is_not_claimed_where_downloading_cannot_be_read():
    seen = _out()["knownFaultUnread"]

    assert seen["answer"] == "Couldn’t check just now."
    assert (seen["line"], seen["mark"], seen["left"]) == ("Through NZBGet", "wait", [])


def test_a_fault_learned_while_open_is_said_in_place_and_has_its_card_at_the_next_opening():
    seen = _out()["learned"]

    assert seen["then"]["left"] == [] and "nzbget" in seen["then"]["on"]
    assert seen["then"]["answer"] == "Downloads wait: NZBGet isn’t answering"
    assert seen["then"]["mark"] == "bad"
    assert seen["again"]["left"] == ["nzbget"]


def test_what_downloading_warns_of_has_no_tick():
    seen = _out()["cards"]["warned"]

    assert (seen["warn"]["mark"], seen["warn"]["ticks"]) == ("bad", 3)
    # What is wrong is said beside the mark, in Downloading's own words.
    assert seen["warn"]["line"] not in ("", "Through NZBGet")
    assert (seen["passes"]["line"], seen["passes"]["ticks"]) == ("NZBGet is busy", 3)
    # Deleting has a row of its own that says so.
    assert (seen["ownRow"]["mark"], seen["ownRow"]["ticks"]) == ("ok", 4)


def test_nzbgets_row_pressed_before_it_answered_opens_once_it_has():
    assert _out()["pressedUnanswered"] == {"before": [], "after": ["nzbget"]}


def test_a_state_that_cannot_be_read_claims_nothing_and_offers_to_try_again():
    seen = _out()["stateUnread"]

    assert seen["failed"]["answer"] == "Couldn’t check just now."
    assert (seen["failed"]["retry"], seen["failed"]["ticks"]) == ("Try again", 0)
    assert seen["failed"]["line"] == "Through NZBGet"
    # A blank ring stands where each tick was.
    assert (seen["failed"]["blank"], seen["failed"]["arrows"]) == (4, 0)
    assert seen["again"]["answer"] == "Ready. Ask for anything."
    assert seen["again"]["retry"] is None and seen["again"]["ticks"] == 4


def test_downloading_that_cannot_be_read_claims_nothing_either():
    seen = _out()["downloadingUnread"]

    assert seen["answer"] == "Couldn’t check just now."
    assert (seen["retry"], seen["ticks"], seen["mark"]) == ("Try again", 0, "wait")
    assert seen["marked"] is True


def test_each_row_stands_in_the_card_of_how_it_stands_and_an_empty_card_is_left_out():
    seen = _out()["cards"]
    assert seen["full"] == {
        "shown": ["on", "more"],
        "left": [],
        "on": ["plex", "tmdb", "nzbget", "indexer"],
        "more": ["email", "address"],
    }
    assert seen["bare"]["left"] == ["plex", "tmdb", "nzbget", "indexer"]
    assert seen["bare"]["shown"][0] == "left"
    # With downloading switched off there is nothing to connect for it, and a line says why.
    assert seen["off"]["left"] == [] and "MEDIAMAN_ENGINE" in seen["off"]["says"]
    assert seen["off"]["on"] == ["plex", "tmdb", "email"]
    assert seen["off"]["more"] == []


def test_a_row_the_admin_does_not_need_goes_and_undo_brings_it_back():
    seen = _out()["putOff"]
    assert seen["line"] == "MEDIAMAN_DELETE_ROOTS: /media/films"
    assert "delete" not in seen["gone"] and "delete" in seen["back"]
    assert seen["sent"] == [{"overview_hidden": ["delete"]}, {"overview_hidden": []}]


def test_a_web_address_is_saved_only_as_one_and_then_leaves_the_things_to_do():
    seen = _out()["webAddress"]
    assert seen["refused"] == {"invalid": "true", "sent": 0}
    assert seen["sent"] == [{"base_url": "http://mediaman.example"}]
    assert "address" not in seen["more"] and seen["open"] == []


def test_the_address_of_a_row_opens_it_and_email_leads_to_its_card():
    seen = _out()["addressed"]
    assert seen["first"] == ["email"]
    assert seen["link"] == "#intg-email"
    assert seen["then"] == ["nzbget"]


def test_a_library_that_can_no_longer_be_read_has_no_row_and_one_still_to_read_waits():
    seen = _out()["cards"]
    assert all("library" not in seen["closed"][card] for card in ("left", "on", "more"))
    assert "library" in seen["unread"]["more"]
    assert seen["unread"]["line"] == "A library is still to be read"


def test_the_keyboard_goes_to_undo_and_from_there_to_the_row_that_came_back():
    seen = _out()["putOff"]
    assert (seen["onUndo"], seen["onRow"]) == (True, True)


def test_before_setup_is_finished_no_line_over_the_rows_says_it_is_ready():
    assert _out()["unfinished"] == {"answer": True, "dot": "conn-dot off"}


def test_a_disk_that_is_away_is_named_in_downloadings_own_words():
    assert _out()["words"]["diskAway"] == [
        "warn",
        "Downloads wait: A library folder isn’t connected",
    ]


def test_the_keyboard_is_on_a_row_once_what_was_opened_has_done_its_work():
    assert _out()["done"] == {"onRow": True, "gone": True, "kept": True}


def test_coming_back_to_the_setup_list_has_nzbget_read_anew():
    back = _out()["back"]
    assert "nzbget" in back["left"]
    assert "nzbget" not in back["then"]


def test_plex_and_tmdb_show_how_they_last_answered_and_how_long_ago_once_that_is_a_day():
    plex, tmdb = _out()["keptAnswers"]["old"]

    assert plex == ["Films · checked 3 days ago", "ok"]
    assert tmdb == ["From TMDB · checked 1 day ago", "ok"]


def test_a_part_never_checked_says_it_is_being_checked_and_has_no_tick():
    seen = _out()["keptAnswers"]

    assert seen["none"] == [["Checking Plex", "now"], ["Checking TMDB", "now"]]
    assert seen["reads"] == 1


def test_a_refused_token_is_said_and_told_to_the_integrations_too():
    row, heard = _out()["keptAnswers"]["refused"]

    assert row == ["Plex refused the token", "bad"]
    assert [service for service, _ in heard] == ["plex"]
    assert (heard[0][1]["ok"], heard[0][1]["error"]) == (False, "auth_failed")


def test_a_fault_goes_from_its_row_as_soon_as_a_test_passes():
    failing, healed = _out()["keptAnswers"]["heals"]

    assert failing == ["Slow.", "bad"]
    assert healed == ["From TMDB", "ok"]


def test_a_fault_goes_by_itself_while_the_page_stays_open_and_nothing_is_read_unseen():
    seen = _out()["stayedOpen"]

    assert (seen["bad"], seen["armed"]) == ("Downloads wait: NZBGet isn’t answering", 1)
    assert seen["unseen"] == 1
    assert (seen["more"], seen["then"]) == (1, "Ready. Ask for anything.")
    # With all well there is nothing to read again for.
    assert seen["left"] == 0


def test_nzbget_that_was_well_is_ticked_at_once_and_a_new_fault_is_said_where_it_stands():
    seen = _out()["lastWell"]
    first, then = seen["first"], seen["then"]

    assert (first["answer"], first["line"], first["mark"]) == (
        "Ready. Ask for anything.",
        "Through NZBGet",
        "ok",
    )
    assert (then["line"], then["mark"]) == ("NZBGet isn’t answering", "bad")
    assert (then["on"], then["left"]) == (first["on"], [])


def test_a_part_mediaman_could_not_be_asked_about_says_so_and_is_asked_again():
    seen = _out()["notAsked"]

    assert seen["rows"] == [
        ["Couldn’t check Plex just now", "wait"],
        ["Couldn’t check TMDB just now", "wait"],
    ]
    assert seen["answer"] == "Couldn’t check Plex just now"
    assert seen["heard"] == 0
    assert seen["again"] > seen["asks"]


def test_a_request_that_gets_no_answer_keeps_what_was_last_known():
    seen = _out()["notAsked"]

    assert [mark for _, mark in seen["kept"]] == ["ok", "ok"]
    assert seen["pressed"] == seen["kept"]
