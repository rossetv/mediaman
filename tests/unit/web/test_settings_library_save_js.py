"""Libraries' one Save, which sends the general settings and then the quality and folders, run
under node against a small fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "settings_library_save_harness.js"


_run = partial(run_harness, HARNESS)


def test_one_save_stores_the_general_settings_first_and_then_the_views() -> None:
    got = _run("both")

    assert got["before"][1] == "Libraries"
    assert [method for method, _ in got["writes"]] == ["PUT", "POST"]
    assert got["writes"][0][1] == {"library_sync_interval": "60"}
    assert got["writes"][1][1] == {
        "profiles": [{"key": "7", "max_quality": "Bluray-1080p"}],
        "libraries": [],
    }
    assert got["up"] is False and got["after"] == "Saved"


def test_a_general_change_alone_is_one_write_and_the_views_are_read_again() -> None:
    got = _run("onlyGeneral")

    assert got["sent"][0] == "PUT /api/settings"
    assert "GET /api/engine/quality-files" in got["sent"]
    assert not any(line.startswith("POST") for line in got["sent"])
    assert got["up"] is False


def test_a_change_to_the_views_alone_is_one_write() -> None:
    assert _run("onlyViews") == ["POST"]


def test_a_refused_general_save_sends_nothing_more_and_marks_the_field() -> None:
    got = _run("firstRefused")

    assert got["sent"] == ["PUT /api/settings"]
    assert got["said"] == ["Not saved", "Not that often."]
    assert got["invalid"] == "true" and got["up"] is True
    assert "Libraries" in got["pending"]
    assert got["max"] == "Bluray-1080p" and got["dirty"] is True


def test_a_refused_second_save_says_what_was_stored_and_try_again_sends_the_rest_alone() -> None:
    got = _run("secondFails")

    assert got["writes"] == ["PUT", "POST"]
    assert got["said"] == [
        "Partly saved",
        "How often libraries are synced was saved. The rest was not: That name is taken.",
    ]
    assert got["up"] is True
    assert got["again"] == ["POST"] and got["dirty"] is False


def test_what_is_said_to_be_stored_is_what_the_first_save_sent() -> None:
    rest = " The rest was not: That name is taken."

    assert _run("librariesSent")["said"][1] == (
        "Which libraries and their folders were saved." + rest
    )
    assert _run("librariesAndIntervalSent")["said"][1] == (
        "Which libraries, their folders and how often they are synced were saved." + rest
    )


def test_a_first_save_that_sent_nothing_says_nothing_was_saved() -> None:
    got = _run("maskPutBack")

    assert got["writes"] == ["POST"]
    assert got["said"] == ["Not saved", "That name is taken."]


def test_an_unanswered_second_save_is_not_said_to_have_stored_nothing() -> None:
    got = _run("secondUnanswered")

    assert got["said"][0] == "Partly saved"
    assert "didn’t answer" in got["said"][1] and "was not" not in got["said"][1]
    assert got["dirty"] is True


def test_an_unanswered_first_save_holds_the_second_back_until_the_server_is_asked() -> None:
    got = _run("firstUnanswered")

    assert got["sent"] == ["PUT /api/settings"] and got["up"] is True
    assert got["again"][:3] == [
        "GET /api/settings",
        "PUT /api/settings",
        "POST /api/engine/quality-files",
    ]
    assert got["kept"] == "60"


def test_what_is_changed_while_the_save_is_out_stays_unsaved() -> None:
    got = _run("editedWhileSaving")

    assert got == {"value": "120", "up": True, "leaving": True, "writes": 1}


def test_a_general_change_is_saved_while_the_views_could_not_be_read() -> None:
    got = _run("unread")

    assert got["before"] is True
    assert got["writes"] == [["PUT", {"library_sync_interval": "60"}]]
    assert got["up"] is False


def test_discard_puts_back_both_after_one_question_that_says_how_far_it_goes() -> None:
    got = _run("discard")

    assert len(got["asked"]) == 1 and got["asked"][0].startswith("Every setting")
    assert (got["address"], got["interval"], got["max"]) == ("", "30", "WEBDL-1080p")
    assert got["up"] is False and got["leaving"] is False and got["writes"] == 0


@pytest.mark.parametrize(
    ("scenario", "writes", "said"),
    [
        ("leftWhileFirstOut", ["PUT"], ["How often libraries are synced was saved."]),
        ("leftWhilePasswordAsked", ["PUT", "POST"], ["How often libraries are synced was saved."]),
        ("leftWhileCountingDown", ["PUT", "POST"], ["How often libraries are synced was saved."]),
    ],
)
def test_after_a_confirmed_discard_nothing_more_is_sent(
    scenario: str, writes: list[str], said: list[str]
) -> None:
    got = _run(scenario)

    assert got["writes"] == writes
    assert got["max"] == "WEBDL-1080p" and got["dirty"] is False and got["up"] is False
    assert got["toasts"] == said


def test_a_discard_while_the_views_are_being_stored_shows_what_the_server_then_holds() -> None:
    got = _run("leftWhileSecondOut")

    assert got["writes"] == ["PUT", "POST"]
    assert got["max"] == "Bluray-1080p" and got["dirty"] is False


def test_a_discard_while_a_folder_is_chosen_again_puts_back_the_general_settings_too() -> None:
    got = _run("discardedWhileChoosingAgain")

    assert got["interval"] == "30"
    assert got["writes"] == ["POST"] and got["up"] is False


def test_a_partly_refused_first_save_keeps_the_refused_address_and_sends_no_views() -> None:
    got = _run("partlyRefused")

    assert got["writes"] == [
        ["PUT", {"base_url": "nowhere", "library_sync_interval": "60"}],
        ["PUT", {"library_sync_interval": "60"}],
    ]
    assert got["said"] == [
        "Partly saved",
        "Saved, except Base url. Quality rules and title choices were not sent.",
    ]
    assert got["address"] == "nowhere" and got["pending"] == ["Email"]
    assert got["dirty"] is True and got["up"] is True


def test_a_password_question_shut_at_the_first_save_sends_no_more_and_keeps_both() -> None:
    got = _run("firstCancelled")

    assert got["writes"] == ["PUT"]
    assert got["said"] == ["Unsaved changes", "Libraries"]
    assert got["interval"] == "60" and got["pending"] == ["Libraries"]
    assert got["dirty"] is True and got["up"] is True


def test_a_password_question_shut_at_the_second_save_says_the_first_was_stored() -> None:
    got = _run("secondCancelled")

    assert got["writes"] == ["PUT", "POST"]
    assert got["said"] == [
        "Partly saved",
        "How often libraries are synced was saved. The rest was not: you didn’t confirm it’s you.",
    ]
    assert got["pending"] == [] and got["dirty"] is True and got["up"] is True


def test_leaving_settings_asks_for_a_change_on_either_side() -> None:
    assert _run("leaving") == {"clean": False, "general": True, "views": True}


def test_a_discard_while_the_password_is_asked_for_sends_no_setting() -> None:
    got = _run("leftWhileFirstPasswordAsked")

    assert got["writes"] == ["PUT"] and got["interval"] == "30"
    assert got["dirty"] is False and got["up"] is False and got["toasts"] == []


def test_a_first_save_refused_after_a_discard_sends_no_more_and_puts_the_values_back() -> None:
    put_back = {"writes": ["PUT"], "values": ["", "30"], "up": False}

    assert _run("leftWhileFirstRefused") == {"address": put_back, "whole": put_back}


def test_a_discard_that_cannot_ask_the_server_leaves_the_button_saying_save() -> None:
    assert _run("discardNotAnswered") == {"button": "Save Settings"}


def test_a_partly_refused_save_names_a_folder_it_did_not_send() -> None:
    assert _run("partlyRefusedWithFolder").endswith(
        " Quality rules, title choices and folders for new titles were not sent."
    )


def test_a_discard_while_the_server_is_asked_what_it_holds_takes_the_bar_away() -> None:
    assert _run("leftWhileAsking") == {"button": "Save Settings", "up": False, "writes": 1}
