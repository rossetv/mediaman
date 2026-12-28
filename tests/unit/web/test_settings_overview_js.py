"""Settings' Overview card says whether anything needs the admin, and what runs
(static/js/settings/overview.js)."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "settings_overview_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_what_needs_someone_stands_in_the_order_of_its_sources_the_first_as_the_card() -> None:
    card = _out()["order"]

    assert (card["lead"], card["title"]) == ("Needs attention", "setup")
    assert card["rows"] == [
        "answer",
        "downloading",
        "The Films disk is full",
        "AI is near its monthly limit",
        "The mail service isn’t answering",
    ]


def test_what_is_wrong_stands_ahead_of_what_is_only_off_or_still_asked() -> None:
    card = _out()["waitingLast"]

    assert card["title"] == "The Films disk is full"
    assert card["rows"] == ["engine off", "checking"]


def test_with_nothing_to_say_all_is_well_here_and_in_the_list() -> None:
    card = _out()["allWell"]

    assert (card["lead"], card["title"], card["tick"]) == (
        "All well",
        "Ready. Ask for anything.",
        True,
    )
    assert card["text"] == "Every disk has room, and everything you connected answers."
    assert card["line"] == ["All well", "stx-link__sub"]


def test_nothing_is_called_well_while_the_disks_are_still_being_read() -> None:
    card = _out()["disksUnread"]

    assert (card["title"], card["lead"], card["tick"]) == ("Reading the disks…", None, False)


def test_a_nearly_full_disk_that_can_be_made_room_on_is_said_plainly() -> None:
    card = _out()["nearlyFull"]

    assert card["lead"] == "All well"
    assert card["text"].startswith("The Films disk is almost full.")
    assert card["acts"] == [["See what goes next", "storage"]]
    assert card["at"] == ["films"]
    assert card["line"] == ["All well", "stx-link__sub"]


def test_a_disk_no_room_can_be_made_on_is_a_warning_here_and_in_the_list() -> None:
    card = _out()["cannotMakeRoom"]

    assert (card["lead"], card["title"]) == ("Needs attention", "The Films disk is full")
    assert card["acts"] == [
        ["See what goes next", "storage"],
        ["Cleanup settings", "#setg-cleanup"],
    ]
    assert card["at"] == ["films"]
    assert card["line"] == ["The Films disk is full", "stx-link__sub is-warn"]


def test_a_disk_that_cannot_be_read_offers_another_try_not_what_goes_next() -> None:
    assert _out()["unreadDisk"]["acts"] == [
        ["Try again", None],
        ["Cleanup settings", "#setg-cleanup"],
    ]


def test_a_refused_ai_key_and_plex_trouble_each_lead_to_their_section() -> None:
    assert _out()["aiAlone"]["title"] == "Claude refused the key"
    assert _out()["aiAlone"]["acts"] == [["Open AI", "#intg-ai"]]
    assert _out()["plexTrouble"]["text"] == "Plex may not delete."
    assert _out()["plexTrouble"]["acts"] == [["Open Connections", "#intg-plex"]]


def test_an_unfinished_setup_is_never_called_well() -> None:
    card = _out()["unfinished"]

    assert card["title"] == "Nothing is searched for yet"
    assert card["acts"] == [["Finish setup", "/setup"]]


def test_the_card_is_redrawn_only_when_its_words_change_and_keeps_the_keyboard() -> None:
    assert _out()["keyboard"] == {"same": True, "kept": True}


def test_each_row_of_what_runs_says_how_it_stands_or_offers_to_set_it_up() -> None:
    assert _out()["running"] == {
        "email": ["Email is not set up", True],
        "omdb": ["OMDb is not set up", True],
        "sent": ["Mon 4 Jan, 09:00 · 1 person", False],
        "ai": ["Claude · $3 of $10 this month", False],
    }


def test_disks_that_could_not_be_read_are_said_so_and_all_is_not_well() -> None:
    card = _out()["disksFailed"]

    assert (card["title"], card["tick"]) == ("Couldn’t read the disks", False)


def test_a_refused_key_is_not_claimed_once_the_key_is_gone() -> None:
    assert _out()["keyGone"]["title"] == "Ready. Ask for anything."


def test_a_reached_limit_is_not_claimed_once_the_limit_is_changed() -> None:
    assert _out()["limitRaised"] == ["AI has reached its monthly limit", "Ready. Ask for anything."]


def test_the_disks_are_told_which_disk_the_card_itself_opens_storage_for() -> None:
    assert _out()["leading"] == ["films", None]


def test_an_ai_key_still_being_tested_is_said_to_be_checked() -> None:
    card = _out()["aiAsked"]

    assert (card["title"], card["tick"]) == ("Checking AI…", False)


def test_the_list_claims_no_room_kept_free_while_nothing_can_be_evicted() -> None:
    plain = "Evict only when a disk needs room"

    assert _out()["cleanupLine"] == [plain, "Keeps 20 GB free on each disk", plain]


def test_the_ai_row_and_its_warning_follow_the_monthly_limit_saved() -> None:
    at_the_spend, above = _out()["limitSaved"]

    assert at_the_spend == [
        "AI has reached its monthly limit",
        "Claude · $8.00 of $8.00 this month",
        True,
    ]
    assert above == ["Ready. Ask for anything.", "Claude · $8.00 of $20 this month", False]
