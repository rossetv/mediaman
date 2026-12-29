"""Whether a library is looked after and which folder it is in, as the panel shows and saves them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_places_harness.js"

ONE = {
    "known": True,
    "count": 1,
    "ids": ["7"],
    "bytes": 1 << 30,
    "titles": [{"title": "Monsoon Hotel"}],
    "today": {"count": 1},
}


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


def test_the_libraries_and_what_is_saved_of_each_are_read() -> None:
    out = _run("load")
    assert out["got"]["error"] == out["got"]["message"] == ""
    assert [lib["title"] for lib in out["got"]["libraries"]] == ["Films", "TV"]
    assert out["selected"] == [True, False] and out["folder"] == "/media/films"
    assert out["title"] == ["Films", "library 9"]


def test_a_ticked_library_plex_no_longer_lists_is_still_there_to_untick() -> None:
    out = _run("load", stored={"plex_libraries": ["1", "9"], "disk_thresholds": {}})
    assert out["got"]["libraries"][-1] == {"id": "9", "title": "No longer in Plex", "gone": True}


@pytest.mark.parametrize(
    ("plex", "error", "message"),
    [
        ({"libraries": []}, "", "No libraries found. Check the Plex URL and token."),
        (
            {"fail": 200, "error": "plex_not_configured"},
            "plex_not_configured",
            "Save the Plex URL and token to see the libraries.",
        ),
        (
            {"fail": 200, "error": "fetch_failed"},
            "fetch_failed",
            "Couldn’t load the Plex libraries. Check the Plex URL and token.",
        ),
    ],
)
def test_where_there_is_no_library_to_show_it_says_why(plex, error, message) -> None:
    got = _run("load", plex=plex)["got"]
    assert (got["error"], got["message"], got["libraries"]) == (error, message, [])


def test_the_libraries_are_read_again_once_plex_is_saved_elsewhere() -> None:
    assert _run("again") == {"asked": 2}


def test_a_library_s_block_shows_its_switch_folder_and_disk() -> None:
    out = _run("show")
    assert (out["on"], out["path"], out["slot"], out["bar"]) == (True, "/media/films", True, True)
    assert out["disk"] == "2 TB free of 8 TB" and out["warn"] == out["note"] == ""
    assert out["asked"] == ["/api/settings/disk-usage?path=%2Fmedia%2Ffilms&files=%2Fmedia%2Ffilms"]


def test_a_library_that_shares_its_disk_says_with_which() -> None:
    stored = {
        "plex_libraries": ["1", "2"],
        "disk_thresholds": {"1": {"path": "/media/films"}, "2": {"path": "/media/tv"}},
    }
    assert _run("show", stored=stored)["disk"] == "2 TB free of 8 TB, shared with TV"


def test_an_empty_folder_says_nothing_is_evicted_there() -> None:
    out = _run("show", id="2")
    assert out["note"] == "Empty: nothing in this library is evicted."
    assert out["asked"] == [] and out["disk"] == ""


@pytest.mark.parametrize(
    ("path", "warning"),
    [
        ("/media/films/old", "This library is in /media/films; only titles inside this folder"),
        ("/media/other", "This library is in /media/films here. Use that folder"),
    ],
)
def test_a_folder_plex_does_not_keep_the_library_in_is_warned_of(path, warning) -> None:
    stored = {"plex_libraries": ["1"], "disk_thresholds": {"1": {"path": path}}}
    assert _run("show", stored=stored)["warn"].startswith(warning)


@pytest.mark.parametrize(
    ("state", "words"),
    [
        ("no", "Add it to MEDIAMAN_DELETE_ROOTS."),
        ("unusable", "not a link or a system folder."),
        ("other_disk", "it is on a different disk from the allowed folder."),
    ],
)
def test_a_folder_mediaman_may_not_delete_in_is_warned_of(state, words) -> None:
    usage = {"total_bytes": 10, "free_bytes": 5, "deletable": {"/media/films": state}}
    assert words in _run("show", usage=usage)["deletes"]


@pytest.mark.parametrize(
    ("code", "note"),
    [
        ("not_found", "Folder not found. While its disk can’t be read, nothing"),
        ("not_allowed", "This page can’t check this folder."),
    ],
)
def test_a_folder_that_cannot_be_checked_says_so(code, note) -> None:
    usage = {"fail": 404, "error": code, "message": "Folder not found."}
    assert _run("show", usage=usage, disks=[])["note"].startswith(note)


def test_looking_after_a_library_asks_what_would_go_and_saves_the_list() -> None:
    out = _run("change")
    assert out["would"] == [{"plex_libraries": ["1", "2"]}]
    assert out["puts"] == [{"plex_libraries": ["1", "2"], "plex_libraries_base": ["1"]}]
    assert out["asked"] == [] and out["selected"] is True and out["after"]["on"] is True
    assert out["said"] == ["TV is looked after"]


def test_a_no_to_looking_after_a_library_leaves_it_alone() -> None:
    out = _run("change", wouldGo=ONE, yes=False)
    assert out["asked"] == ["Save and evict 1 title?"] and out["puts"] == []
    assert out["selected"] is False and out["after"]["on"] is False


def test_leaving_a_library_alone_is_asked_about_only_where_titles_would_go() -> None:
    out = _run("change", id="1")
    assert out["would"] == [{"plex_libraries": []}] and out["asked"] == []
    assert out["puts"][0]["plex_libraries"] == []
    assert out["selected"] is False

    out = _run("change", id="1", wouldGo=ONE, yes=False)
    assert out["asked"] == ["Save and evict 1 title?"] and out["puts"] == []
    assert out["selected"] is True


def test_a_folder_waits_for_save_and_passes_the_gate() -> None:
    out = _run("change", id="1", path="/media/tv", wouldGo=ONE)
    # asked again once the person has said yes
    assert out["would"] == [{"disk_thresholds": {"1": {"path": "/media/tv"}}}] * 2
    assert out["asked"] == ["Save and evict 1 title?"]
    assert out["puts"] == [{"disk_thresholds": {"1": {"path": "/media/tv"}}}]
    assert out["folder"] == out["after"]["path"] == "/media/tv"


def test_a_no_to_a_new_folder_puts_the_saved_one_back() -> None:
    out = _run("change", id="1", path="/media/tv", wouldGo=ONE, yes=False)
    assert out["puts"] == [] and out["folder"] == out["after"]["path"] == "/media/films"


def test_a_cleared_folder_is_sent_blank() -> None:
    out = _run("change", id="1", path="")
    assert out["puts"] == [{"disk_thresholds": {"1": {"path": ""}}}]


def test_changes_made_close_together_lose_none() -> None:
    out = _run("together")
    assert out["before"] == [["1", "2"], "/media/tv"]
    assert out["server"]["plex_libraries"] == out["after"] == ["1", "2"]
    assert out["server"]["disk_thresholds"] == {
        "1": {"path": "/media/films"},
        "2": {"path": "/media/tv"},
    }


def test_a_no_to_one_change_keeps_it_out_of_the_next() -> None:
    ticks = _run("noToTheFirst", one=ONE)
    assert ticks["asked"] == 1 and ticks["first"] is False
    assert [put["plex_libraries"] for put in ticks["puts"]] == [["2"]]

    folders = _run("noToTheFirst", one=ONE, folders=True)
    assert folders["asked"] == 1 and folders["first"] == ""
    assert folders["puts"] == [{"disk_thresholds": {"2": {"path": "/media/2"}}}]


def test_a_library_another_admin_left_alone_is_not_switched_on_again() -> None:
    assert _run("anothers") == {"seen": False, "stored": ["2"]}


def test_what_is_typed_and_not_saved_outlives_a_redraw() -> None:
    assert _run("typing")["path"] == "/media/elsewhere"


_LOST = {"id": "1", "title": "Films", "folders": ["/lib/films"], "lost": True}


@pytest.mark.parametrize(
    ("library", "path", "warned", "advice"),
    [
        (_LOST, "/lib", "can’t work for this library", "as mediaman sees it."),
        (
            {**_LOST, "found_in": "/media/films"},
            "/lib/films",
            "can’t work for this library",
            "Enter /media/films here",
        ),
        (
            {
                "id": "1",
                "title": "Films",
                "folders": ["/one/films", "/two/more"],
                "folders_here": ["/media/films", "/two/more"],
            },
            "/media/films",
            "Plex also keeps this library in /two/more.",
            "Delete refuses the titles there",
        ),
    ],
)
def test_titles_mediaman_cannot_place_are_warned_of(library, path, warned, advice) -> None:
    stored = {"plex_libraries": ["1"], "disk_thresholds": {"1": {"path": path}}}

    warning = _run("show", stored=stored, plex={"libraries": [library]})["warn"]

    assert warned in warning and advice in warning
