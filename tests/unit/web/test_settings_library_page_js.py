"""A library's page and the list of libraries, run under node: what opening a page stores, and
what the switch and the field for its folder put in the draft. The folders decide what may be
deleted."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "settings_library_page_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def opened():
    return _run("opened")


@pytest.mark.parametrize("library", ["1", "2", "3", "5"])
def test_opening_a_library_s_page_changes_nothing(opened, library) -> None:
    page = opened[library]
    assert (page["edits"], page["dirty"], page["writes"], page["stored"]) == (0, False, 0, "null")


def test_a_library_not_set_up_offers_to_be_and_leaves_its_folders_alone(opened) -> None:
    assert opened["4"]["stored"] == "null"
    assert opened["4"]["dirty"] is True


def test_the_switch_is_on_only_where_both_folders_are_the_same_path(opened) -> None:
    # A trailing slash is the same path; another folder, or none, is not.
    assert [opened[library]["on"] for library in "1235"] == [True, False, False, True]


def test_each_page_shows_its_stored_folder_and_whether_it_is_looked_after(opened) -> None:
    assert [opened[library]["shown"] for library in "125"] == [
        "/media/films/",
        "/media/films2",
        "/media/old",
    ]
    assert [opened[library]["looked"] for library in "15"] == ["true", "false"]


def test_the_switch_sets_the_folder_for_new_titles_only_when_turned_on() -> None:
    got = _run("switched")

    assert got["off"] == {"on": False, "titles": got["before"], "dirty": False}
    assert got["on"] == {"on": True, "titles": {"root": None, "add": "/media/films2"}}


def test_the_switch_stays_off_where_the_path_cannot_hold_new_titles() -> None:
    got = _run("switched")

    assert got["refused"]["on"] is False and "inside" in got["refused"]["why"]
    assert got["refused"]["titles"] == {"root": 2, "add": None}
    assert got["empty"]["on"] is False and got["empty"]["why"]
    assert got["empty"]["titles"] == {"root": None, "add": None}


def test_new_titles_follow_the_path_while_the_switch_is_on() -> None:
    got = _run("followed")

    assert got["other"] == {"on": True, "titles": {"root": None, "add": "/media/films-b"}}
    # The folder it followed just before is not in the way of the next.
    assert got["deeper"] == {"on": True, "titles": {"root": None, "add": "/media/films-b/sub"}}
    assert got["root"] == {"on": True, "titles": {"root": 1, "add": None}}


def test_a_path_emptied_or_refused_leaves_the_folder_for_new_titles_as_saved() -> None:
    got = _run("followed")

    saved = {"root": 1, "add": None}
    assert got["refused"]["on"] is False and "inside" in got["refused"]["why"]
    assert got["refused"]["titles"] == saved
    assert got["emptied"] == {"on": False, "titles": saved, "why": "", "stored": ""}


def test_a_folder_typed_on_one_page_is_still_there_from_another() -> None:
    assert _run("kept") == {"first": "/media/films/", "again": "/media/elsewhere", "edits": True}


def test_turning_a_library_off_takes_it_from_those_looked_after() -> None:
    assert _run("lookedAfter") == {"looked": ["2", "3", "4"], "edits": True}


def test_room_is_coloured_only_where_mediaman_cannot_make_it() -> None:
    got = _run("listed")

    assert got["roomy"]["warned"] == 0 and got["unread"]["warned"] == 0
    assert got["stuck"]["warned"] == 1
    assert "Left alone" in got["roomy"]["rows"][4]
    assert "Left alone" not in got["roomy"]["rows"][0]
    assert got["roomy"]["rows"][5].startswith("Music") and "Left alone" in got["roomy"]["rows"][5]


def test_a_library_of_another_type_can_be_looked_after_from_its_page() -> None:
    assert _run("music") == {
        "row": 1,
        "shown": "/media/music",
        "looked": "false",
        "quality": 0,
        "same": 0,
        "edits": 0,
        "dirty": False,
        "on": True,
        "after": {"edits": True, "rules": False},
    }


def test_a_set_up_nobody_touched_is_not_saved_with_another_change() -> None:
    got = _run("savedUntouched")

    for kept in (got["toggled"], got["unguessed"]):
        assert (kept["general"], kept["views"], kept["errors"]) == (1, None, [])
    # Alone, the set-up is what Save is offered for.
    assert [entry["plex_library_id"] for entry in got["offered"]["views"]] == ["4"]


def test_save_follows_a_path_still_being_typed() -> None:
    got = _run("savedWhileTyping")

    assert [entry["new_folder"] for entry in got["views"]] == ["/media/typed"]


def test_a_full_disk_the_figures_leave_out_is_coloured() -> None:
    got = _run("full")

    assert (got["unknown"], got["roomy"], got["unread"]) == (
        got["unread"] + 1,
        got["unread"],
        got["unread"],
    )


def test_a_path_corrected_on_a_library_looked_after_sends_its_set_up() -> None:
    got = _run("correctedPath")

    assert (got["general"], got["errors"]) == (1, [])
    assert [(e["plex_library_id"], e["new_folder"]) for e in got["views"]] == [
        ("4", "/media/newer")
    ]


def test_a_save_that_left_a_set_up_out_says_saved_and_keeps_leaving_it() -> None:
    assert _run("savedTwice") == {"bar": "Saved", "general": 0, "views": None}


def test_leaving_warns_of_a_real_change_only_after_a_set_up_was_left_out() -> None:
    assert _run("leftOut") == {"quiet": False, "own": True, "another": True}


@pytest.mark.parametrize("scenario", ["turnedOn", "turnedOnAndLeft"])
def test_turning_a_library_on_saves_its_set_up_with_the_switch(scenario) -> None:
    got = _run(scenario)

    assert (got["general"], [e["plex_library_id"] for e in got["views"]]) == (1, ["4"])


def test_a_save_of_another_library_sends_no_set_up() -> None:
    assert [e["plex_library_id"] for e in _run("otherLibrarySaved")["views"]] == ["1"]


def test_a_library_turned_on_and_off_again_is_not_set_up() -> None:
    assert _run("onThenOff")["views"] is None


def test_discard_leaves_the_set_up_untouched_once_more() -> None:
    got = _run("discarded")

    assert got["quiet"] is False
    assert [e["plex_library_id"] for e in got["views"]] == ["1"]


def test_a_refused_general_save_sends_no_set_up_and_keeps_it_unsaved() -> None:
    assert _run("generalRefused") == {"views": None, "dirty": True}


def test_a_refused_set_up_stays_unsaved_after_its_switch_is_stored() -> None:
    got = _run("viewsRefused")

    assert got["dirty"] is True
    assert got["said"].startswith("Which libraries and their folders were saved.")
    assert sorted(e["plex_library_id"] for e in got["again"]) == ["1", "4"]


def test_why_a_path_cannot_hold_new_titles_is_still_said_after_a_save() -> None:
    got = _run("refusedPathSaved")

    assert got["on"] is False and "inside" in got["why"]


def test_a_path_written_untidily_is_the_same_folder() -> None:
    assert _run("untidyPath") is True


def test_a_save_of_a_corrected_path_alone_shows_the_switch_as_it_was_stored() -> None:
    assert _run("correctedLeftAlone") == {
        "views": None,
        "on": True,
        "titles": {"root": None, "add": "/media/newer"},
        "bar": "Saved",
        "dirty": False,
    }


def test_a_discarded_set_up_is_not_sent_by_a_later_save() -> None:
    assert [e["plex_library_id"] for e in _run("refusedThenDiscarded")] == ["1"]


def test_a_library_s_row_holds_its_free_space_on_its_second_line() -> None:
    got = _run("listed")

    assert got["roomy"]["second"][0].endswith(" free")


def test_a_discard_after_a_set_up_from_the_list_leaves_libraries_saving() -> None:
    got = _run("discardedAfterSetUp")

    assert got["errors"] == []
    assert [e["plex_library_id"] for e in got["views"]] == ["1"]
    assert [(e["plex_library_id"], e.get("new_folder")) for e in got["corrected"]] == [
        ("4", "/media/newer")
    ]


def test_new_titles_go_to_the_stored_path_of_a_library_turned_on_where_they_can() -> None:
    assert _run("correctedThenTurnedOn") == {"fits": ["/media/newer"], "nested": ["/media/new"]}


def test_only_a_library_plex_lists_is_set_up_from_its_stored_path() -> None:
    # Library 4 is the only one not set up that Plex lists.
    offered = {"label": "Use Library 4", "sent": ["4"]}

    assert _run("useWithStrays") == [offered, offered]
