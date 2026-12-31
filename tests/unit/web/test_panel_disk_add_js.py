"""Adding a disk: what can be picked, what is sent, and what a step that fails asks for."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_disk_add_harness.js"
T = 1 << 40


def _candidate(name: str, **over: Any) -> dict[str, Any]:
    disk = {
        "path": f"/disks/{name.lower()}",
        "name": name,
        "total": 8 * T,
        "free": 7 * T,
        "why_not": None,
        "holds": [],
        "disk_id": None,
    }
    return {**disk, **over}


CANDIDATES = {
    "libraries": [{"id": "1", "name": "Films", "kind": "movie"}],
    "disks": [_candidate("Garage"), _candidate("Passport", why_not="read_only")],
}


def _setup(folders: str = "done", plex: str = "doing", code: str | None = None) -> dict[str, Any]:
    step = {"code": None, "said": None}
    return {
        "ready": folders == plex == "done",
        "steps": {
            "folders": {**step, "state": folders},
            "plex": {**step, "state": plex, "code": code},
            "nzbget": {**step, "state": "done" if plex == "done" else "todo"},
        },
    }


def _run(scenario: str, **given: Any) -> Any:
    base = {"candidates": CANDIDATES, "setup": _setup()}
    return run_harness(HARNESS, scenario, json.dumps({**base, **given}))


def test_a_disk_that_cannot_be_used_says_why_and_cannot_be_picked() -> None:
    out = _run("list")
    assert "Check the permissions of /disks/passport" in out["text"]
    rows = [b for b in out["buttons"] if b != "Copy"]
    assert len(rows) == 1 and rows[0].startswith("Garage")


def test_the_disk_is_added_under_the_name_typed_and_ends_on_its_ready_page() -> None:
    out = _run("add", name="Shed", setup=_setup("done", "done"))
    assert out["posts"] == [["/api/disks", {"path": "/disks/garage", "name": "Shed"}]]
    assert out["went"][-1] == "storage/add/ready"


def test_a_step_still_running_is_asked_after_again() -> None:
    out = _run("run")
    assert out["asked"] == 2
    assert out["went"] == []


def test_when_plex_cannot_find_the_disk_the_typed_path_is_tried() -> None:
    failed = _setup("done", "failed", "plex_cannot_find")
    out = _run("fail", setup=failed, plex="/Volumes/Garage")
    assert "Plex can’t find Garage" in out["before"]["text"]
    assert out["posts"][-1] == ["/api/disks/9/setup", {"plex_path": "/Volumes/Garage"}]


def test_without_leave_to_delete_the_folders_are_named_and_nothing_offers_to_add() -> None:
    closed = _candidate("Garage", no_leave=["/disks/garage/films"])
    out = _run("refused", candidates={**CANDIDATES, "disks": [closed]})
    assert "/disks/garage/films" in out["before"]["text"]
    assert "MEDIAMAN_DELETE_ROOTS" in out["before"]["text"]
    assert out["before"]["buttons"] == ["Look again"]
    assert (out["again"], out["posts"]) == (1, [])


ADDING = [{"id": 9, "name": "Garage", "path": "/disks/garage", "total": 8 * T, "free": 7 * T}]


def test_a_disk_the_server_is_setting_up_is_listed_in_any_browser() -> None:
    out = _run("list", adding=ADDING)
    assert "GarageBeing set up" in out["text"]


def test_a_browser_that_did_not_start_it_shows_how_far_the_disk_has_got() -> None:
    out = _run("reload", adding=ADDING, setup=_setup("done", "doing", "plex_waiting"))
    assert "Plex hasn’t taken the folder yet" in out["text"]
    assert out["went"] == [] and out["posts"] == []


def test_a_paused_nzbget_is_named_with_what_to_do_about_it() -> None:
    setup = _setup("done", "done")
    setup["ready"] = False
    setup["steps"]["nzbget"] = {"state": "doing", "code": "nzbget_paused", "said": "x"}
    out = _run("reload", adding=ADDING, setup=setup)
    assert "paused. Resume it in NZBGet" in out["text"]
    assert "NZBGet is downloading" not in out["text"]


def test_a_browser_that_did_not_start_it_names_the_folder_plex_cannot_find() -> None:
    out = _run("reload", adding=ADDING, setup=_setup("done", "failed", "plex_cannot_find"))
    assert "Plex has no folder /disks/garage." in out["text"]


def test_the_path_that_was_tried_is_the_one_named() -> None:
    failed = _setup("done", "failed", "plex_cannot_find")
    failed["steps"]["plex"]["said"] = "Plex has no folder /Volumes/Garage."
    out = _run("reload", adding=ADDING, setup=failed)
    assert "Plex has no folder /Volumes/Garage." in out["text"]
    assert "/disks/garage." not in out["text"]


def test_done_on_the_ready_page_goes_to_disk_space_as_the_way_back_has_it() -> None:
    done = {"adding": 9, "name": "Garage", "path": "/disks/garage", "total": 8 * T, "done": True}
    out = _run("done", session={"mm-disk-pick": json.dumps(done)})
    assert out["toSpace"] == 1 and out["went"] == []


def test_a_disk_in_use_is_taken_up_for_every_library_by_its_own_route() -> None:
    shared = _candidate("Archive", disk_id=3, holds=["movie"])
    out = _run("share", candidates={**CANDIDATES, "disks": [shared]})
    assert [p[0] for p in out["posts"]] == ["/api/disks/3/share"]


def test_a_refused_adding_says_what_the_server_said() -> None:
    silent = {"fail": 503, "error": "disks_silent", "message": "The disks aren’t answering."}
    out = _run("add", name="Garage", refusal=silent)
    assert "The disks aren’t answering." in out["text"]


def test_the_line_that_gives_leave_to_delete_is_there_to_copy() -> None:
    line = "MEDIAMAN_DELETE_ROOTS: /media:/disks/garage/films"
    closed = _candidate("Garage", no_leave=["/disks/garage/films"], delete_line=line)
    out = _run("refused", candidates={**CANDIDATES, "disks": [closed]})
    assert (
        "add this line, in place of the one of that name if there is one," in out["before"]["text"]
    )
    assert line in out["before"]["text"] and "Copy" in out["before"]["buttons"]
    assert "docker" not in out["before"]["text"]


@pytest.mark.parametrize("plex", ["doing", "failed"])
def test_a_disk_being_added_can_be_given_up_while_it_works_and_where_it_failed(plex: str) -> None:
    setup = {**_setup("done", plex), "can_cancel": True}
    out = _run("drop", adding=ADDING, setup=setup)
    assert out["before"]["buttons"][-1] == "Don’t add it"
    assert out["deleted"] == ["/api/disks/9"]
    assert out["said"] == ["Garage was not added"]
    assert out["toSpace"] == 1 and out["went"] == []


def test_a_disk_in_use_that_is_being_set_up_is_not_offered_to_be_given_up() -> None:
    out = _run("drop", adding=ADDING, setup={**_setup(), "can_cancel": False})
    assert "Don’t add it" not in out["before"]["buttons"]
