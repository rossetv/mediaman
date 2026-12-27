"""Libraries' one Save, which sends the general settings and then the quality and folders, run
under node against a small fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "settings_library_save_harness.js"


_run = partial(run_harness, HARNESS)


def test_one_save_stores_the_general_settings_first_and_then_the_views() -> None:
    got = _run("both")

    assert got["before"][1] == "Libraries"
    assert [method for method, _ in got["writes"]] == ["PUT", "POST"]
    assert got["writes"][0][1] == {"library_sync_interval": "60"}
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


def test_leaving_settings_asks_for_a_change_on_either_side() -> None:
    assert _run("leaving") == {"clean": False, "general": True, "views": True}
