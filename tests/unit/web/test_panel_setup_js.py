"""The page of what is left to set up: which rows it holds, where, and what they save."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mediaman.domain.setup.state import read_state
from mediaman.web.routes.panes.setup import steps_left
from mediaman.web.routes.panes.tiles import summary
from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_setup_harness.js"


def _run(scenario: str, *args: str) -> Any:
    return run_harness(HARNESS, scenario, *args)


def _rows(state: dict[str, Any]) -> int:
    gaps = state["progress"]["missing"]
    downloading = {
        "nzbget": None if "client" in gaps else {"id": 1},
        "indexers": [] if "indexer" in gaps else [{"id": 1, "name": "Example Indexer"}],
        "problems": [],
    }
    return int(_run("count", json.dumps({"state": state, "downloading": downloading})))


def test_each_row_stands_in_the_group_of_how_it_stands() -> None:
    out = _run("groups")

    assert out["bare"]["left"] == ["plex", "tmdb", "nzbget", "indexer"]
    assert out["bare"]["more"] == ["email", "address"]
    assert out["done"]["left"] == [] and out["done"]["more"] == []
    assert out["done"]["head"] == "Everything is set up"


def test_the_folders_and_eviction_are_asked_about_only_until_they_are_on() -> None:
    out = _run("groups")

    assert out["bare"]["extras"] == ["/?you=storage"]
    assert out["done"]["extras"] == []


def test_an_unfinished_setup_is_said_and_a_finished_one_is_not() -> None:
    out = _run("groups")

    assert set(out["unfinished"]) == {"Nothing is searched for yet"}
    assert out["done"]["notes"] == []


def test_with_downloads_switched_off_their_rows_are_left_out_and_it_is_said() -> None:
    off = _run("groups")["off"]

    assert off["left"] == []
    assert "Downloading is switched off" in off["says"]


def test_a_row_the_admin_does_not_need_goes_and_undo_brings_it_back() -> None:
    out = _run("putOff")

    assert out["line"] == "MEDIAMAN_DELETE_ROOTS: /media/films"
    assert "add this line, in place of the one of that name if there is one," in out["lead"]
    assert "delete" not in out["gone"] and "delete" in out["back"]
    assert out["said"][0] == "Taken off the list"
    assert out["puts"] == [{"overview_hidden": ["delete"]}, {"overview_hidden": []}]


def test_a_web_address_is_saved_only_as_one_and_then_leaves_the_things_to_do() -> None:
    out = _run("address")

    assert out["refused"] == {"invalid": "true", "sent": 0}
    assert out["puts"] == [{"base_url": "https://mediaman.example.com"}]
    assert "address" not in out["more"]


def test_the_address_of_a_row_opens_it_and_of_one_no_longer_shown_leads_to_its_settings() -> None:
    out = _run("addressed")

    assert out["first"] == ["email"]
    assert out["link"] == "/?you=settings/email"
    assert out["went"] == ["downloads"]


@pytest.mark.parametrize(
    "library",
    [
        {},
        {"state": "plex", "open": False, "apps": [], "held": True, "unread": 1},
        {"state": "plex", "open": False, "apps": [], "held": False},
        {"state": "arr", "open": False, "apps": ["radarr"]},
    ],
)
def test_the_tile_s_number_is_the_number_of_rows_still_to_do(conn, library) -> None:
    state = read_state(conn, "amy", None)
    fresh = summary(conn, "0123456789abcdef" * 4, "amy", admin=True)["setup_left"]
    assert fresh == _rows(state)

    state["library"] = {**state["library"], **library}
    assert len(steps_left(state)) == _rows(state)


def test_a_saved_service_that_fails_is_listed_apart_from_what_is_left_to_set_up() -> None:
    """The number on Settings' front is made of what is saved, and asks no service."""
    out = _run("failing")

    assert out["mend"] == ["tmdb", "nzbget", "indexer"]
    assert out["left"] == []
    assert len(steps_left(out["state"])) == len(out["left"]) + len(out["more"])


def test_every_control_of_this_page_s_own_rows_is_marked_as_one_that_changes() -> None:
    """A new button or field fails this until it is named here."""
    out = _run("controls")

    assert out["email"] == {"changes": ["I don’t need this"], "leads": []}
    assert out["address"] == {"changes": ["I don’t need this", "Save", "url"], "leads": []}
    assert out["delete"]["changes"] == ["I don’t need this"]


UNSURE = ["Couldn’t check just now.", "Try again"]


def test_a_fault_goes_by_itself_while_the_page_stays_open_and_nothing_is_read_unseen() -> None:
    out = _run("stayedOpen")

    assert out["bad"] == {"mend": ["nzbget"], "said": True, "armed": 1}
    assert out["unseen"] == 0
    assert (out["more"], out["then"]) == (1, False)
    # With all well there is nothing to read again for.
    assert out["armed"] == 0


def test_a_check_that_got_no_answer_is_made_again_in_a_minute() -> None:
    assert _run("notAsked") == {"first": 1, "again": 1}


def test_a_redraw_keeps_the_keyboard_on_its_row_or_on_one_still_there() -> None:
    out = _run("keyboard")

    assert out["moved"] == {"left": ["plex"], "at": "email"}
    assert out["gone"] == {"shown": False, "at": "email"}


def test_a_read_that_gets_no_answer_claims_nothing_and_offers_to_try_again() -> None:
    out = _run("unread")

    assert out["well"] == ["", ""] == out["again"]
    assert out["state"] == out["downloading"] == out["never"] == UNSURE
