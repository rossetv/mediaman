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
    assert said["nzbgetAway"] == ["warn", "Downloads wait: NZBGet isn’t answering"]
    assert said["trial"] == ["ok", "On trial: mediaman searches but downloads nothing."]
    assert said["lost"][0] == "warn" and "2 files" in said["lost"][1]


def test_the_cards_that_came_with_the_page_are_drawn_before_any_read_answers():
    seen = _out()["sentWithThePage"]

    assert seen["shown"] == ["on", "more"]
    assert seen["on"] == ["plex", "tmdb", "library", "nzbget", "indexer"]
    assert seen["more"] == ["email", "address"]
    assert seen["answer"] == "Ready. Ask for anything."


def test_each_row_stands_in_the_card_of_how_it_stands_and_an_empty_card_is_left_out():
    seen = _out()["cards"]
    assert seen["full"] == {
        "shown": ["on", "more"],
        "left": [],
        "on": ["plex", "tmdb", "library", "nzbget", "indexer"],
        "more": ["email", "address"],
    }
    assert seen["bare"]["left"] == ["plex", "tmdb", "nzbget", "indexer"]
    assert seen["bare"]["shown"][0] == "left"
    # With downloading switched off there is nothing to connect for it, and a line says why.
    assert seen["off"]["left"] == [] and "MEDIAMAN_ENGINE" in seen["off"]["says"]
    assert seen["off"]["on"] == ["plex", "tmdb", "library", "email"]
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
