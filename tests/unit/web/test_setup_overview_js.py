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
    assert said["untaken"] == ["warn", "None of your library could be taken in"]


def test_the_rows_that_came_with_the_page_are_drawn_before_any_read_answers():
    seen = _out()["sentWithThePage"]

    assert seen["shown"] == ["more"]
    assert seen["more"] == ["email", "address"]


def test_nothing_is_called_ready_until_nzbget_has_answered():
    assert _out()["sentWithThePage"]["answer"] == "Checking NZBGet…"
    assert _out()["healthy"]["answer"] == "Ready. Ask for anything."


def test_what_is_connected_has_no_row():
    seen = _out()["healthy"]

    assert (seen["left"], seen["line"]) == ([], None)


def test_the_address_of_plex_shows_its_row_open_though_connected_until_closed_and_left():
    seen = _out()["plexAgain"]

    assert "plex" in seen["more"]
    assert (seen["open"], seen["stays"]) == (["plex"], ["plex"])
    assert "plex" not in seen["after"]


def test_the_library_keeps_its_row_while_it_may_be_read_again():
    assert _out()["readAgain"] == {
        "filesLeftOut": True,
        "afterAnImport": True,
        "nothingCameIn": True,
        "allCame": False,
    }


def test_an_old_fault_is_not_claimed_while_nzbget_is_asked_or_cannot_be_read():
    assert _out()["knownFault"]["answer"] == "Checking NZBGet…"
    assert "NZBGet isn’t answering" not in _out()["knownFaultBesideFolders"]["answer"]
    assert _out()["knownFaultUnread"]["answer"] == "Couldn’t check just now."


def test_a_fault_still_there_is_said_and_one_that_passed_is_not():
    assert _out()["stillDown"]["answer"] == "Downloads wait: NZBGet isn’t answering"
    assert _out()["recovered"]["answer"] == "Ready. Ask for anything."


def test_a_state_that_cannot_be_read_claims_nothing_and_offers_to_try_again():
    seen = _out()["stateUnread"]

    assert seen["failed"]["answer"] == "Couldn’t check just now."
    assert (seen["failed"]["retry"], seen["failed"]["ticks"]) == ("Try again", 0)
    assert seen["again"]["answer"] == "Ready. Ask for anything."
    assert seen["again"]["retry"] is None


def test_downloading_that_cannot_be_read_claims_nothing_either():
    seen = _out()["downloadingUnread"]

    assert seen["answer"] == "Couldn’t check just now."
    assert (seen["retry"], seen["lost"]) == ("Try again", True)


def test_each_row_stands_in_the_card_of_how_it_stands_and_an_empty_card_is_left_out():
    seen = _out()["cards"]
    assert seen["full"] == {"shown": ["more"], "left": [], "more": ["email", "address"]}
    assert seen["bare"]["left"] == ["plex", "tmdb", "nzbget", "indexer"]
    assert seen["bare"]["shown"][0] == "left"
    # With downloading switched off there is nothing to connect for it, and a line says why.
    assert seen["off"]["left"] == [] and "MEDIAMAN_ENGINE" in seen["off"]["says"]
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


def test_the_address_of_a_row_no_longer_shown_steps_to_where_its_settings_are():
    assert _out()["homes"] == [
        ["settings/connections/tmdb", True],
        ["settings/libraries", True],
        ["settings/email", True],
        ["settings/connections", True],
        ["settings/cleanup", True],
    ]


def test_a_library_that_can_no_longer_be_read_has_no_row_and_one_still_to_read_waits():
    seen = _out()["cards"]
    assert all("library" not in seen["closed"][card] for card in ("left", "more"))
    assert "library" in seen["unread"]["more"]
    assert seen["unread"]["line"] == "A library is still to be read"


def test_the_keyboard_goes_to_undo_and_from_there_to_the_row_that_came_back():
    seen = _out()["putOff"]
    assert (seen["onUndo"], seen["onRow"]) == (True, True)


def test_before_setup_is_finished_the_card_is_told_of_that_and_nothing_else():
    assert _out()["unfinished"] == {"answer": [], "setup": ["Nothing is searched for yet"]}


def test_a_disk_that_is_away_is_named_in_downloadings_own_words():
    assert _out()["words"]["diskAway"] == [
        "warn",
        "Downloads wait: A library folder isn’t connected",
    ]


def test_the_keyboard_is_on_a_row_once_what_was_opened_has_done_its_work():
    last = {"rows": 0, "onCard": True, "can": "-1"}
    assert _out()["done"] == {"onRow": True, "gone": True, "kept": True, "last": last}


def test_coming_back_to_the_setup_list_has_nzbget_read_anew():
    back = _out()["back"]
    assert "nzbget" in back["left"]
    assert "nzbget" not in back["then"]


def test_plex_and_tmdb_show_how_they_last_answered_and_how_long_ago_once_that_is_a_day():
    assert _out()["keptAnswers"]["old"] == [
        ["Films · checked 3 days ago", "ok"],
        ["From TMDB · checked 1 day ago", "ok"],
    ]


def test_a_part_never_checked_says_it_is_being_checked_and_is_not_called_working():
    seen = _out()["keptAnswers"]

    assert seen["none"] == [["Checking Plex", "off"], ["Checking TMDB", "off"]]
    assert seen["reads"] == 1


def test_a_refused_token_is_said_and_told_to_the_integrations_too():
    row, heard = _out()["keptAnswers"]["refused"]

    assert row == ["Plex refused the token", "warn"]
    assert [service for service, _ in heard] == ["plex"]
    assert (heard[0][1]["ok"], heard[0][1]["error"]) == (False, "auth_failed")


def test_a_fault_goes_from_its_row_as_soon_as_a_test_passes():
    failing, healed = _out()["keptAnswers"]["heals"]

    assert failing == ["Slow.", "warn"]
    assert healed == ["From TMDB", "ok"]


def test_a_fault_goes_by_itself_while_the_page_stays_open_and_nothing_is_read_unseen():
    seen = _out()["stayedOpen"]

    assert (seen["bad"], seen["armed"]) == ("Downloads wait: NZBGet isn’t answering", 1)
    assert seen["unseen"] == 1
    assert (seen["more"], seen["then"]) == (1, "Ready. Ask for anything.")
    # With all well there is nothing to read again for.
    assert seen["left"] == 0


def test_a_part_mediaman_could_not_be_asked_about_says_so_and_is_asked_again():
    seen = _out()["notAsked"]

    assert seen["rows"] == [
        ["Couldn’t check Plex just now", "off"],
        ["Couldn’t check TMDB just now", "off"],
    ]
    assert seen["answer"] == "Couldn’t check Plex just now"
    assert seen["heard"] == 0
    assert seen["again"] > seen["asks"]


def test_a_request_that_gets_no_answer_keeps_what_was_last_known():
    seen = _out()["notAsked"]

    assert [tone for _, tone in seen["kept"]] == ["ok", "ok"]
    assert seen["pressed"] == seen["kept"]


def test_what_is_read_of_downloading_while_overview_is_left_reaches_the_card() -> None:
    assert _out()["readWhileAway"] == "Downloads wait: NZBGet isn’t answering"


def test_a_second_trouble_is_said_beside_the_first() -> None:
    said = _out()["twoTroubles"]

    assert "Plex isn’t answering, so nothing plays" in said
    assert any("TMDB refused" in title for title in said)


def test_a_row_asked_for_is_forgotten_once_overview_is_left() -> None:
    assert _out()["leftBeforeAnswer"] == []


def test_the_rows_of_what_runs_say_so_when_the_first_read_fails() -> None:
    assert _out()["firstReadFails"] == [["Couldn’t check just now", "off"]] * 2


def test_what_is_left_to_do_goes_under_what_runs_once_setup_finishes_on_an_open_page() -> None:
    assert _out()["finishes"] == {
        "before": ["setup", "ov-extras", "ov-disks", "ov-status"],
        "after": ["ov-disks", "ov-status", "setup", "ov-extras"],
        "held": True,
    }


def test_cleanups_permission_card_follows_the_state_and_stays_open() -> None:
    seen = _out()["permission"]
    line = "ROOTS: /media/films"

    assert seen["first"] == [
        "mediaman may not delete in your libraries’ folders yet.",
        True,
        line,
        True,
    ]
    assert seen["kept"] == [
        "mediaman may not delete in every library’s folder yet.",
        True,
        line,
        False,
    ]
    assert seen["allowed"] == [
        "mediaman may delete in /media/films and /media/tv.",
        False,
        None,
        None,
    ]
