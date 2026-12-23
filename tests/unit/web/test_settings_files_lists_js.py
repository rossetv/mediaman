"""Quality & Files' first view, finished downloads, folder block and rules card, run under node
against a small fake DOM, over the page's real core."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_files_lists_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_first_view_is_drawn_from_a_read_that_asks_nothing_of_a_person() -> None:
    assert _run("firstView") == {"groups": ["Libraries"], "nav": "How good, and where it goes"}


def test_removing_a_folder_needs_the_password_first_and_undo_keeps_it() -> None:
    got = _run("pathsRemove")
    assert got["cancelled"] == {"rows": 1, "toasts": 0}
    assert got["gone"] == {"rows": 0, "deletes": 0}
    assert got["back"] == 1
    assert got["asked"] == 2  # backed out, then given: the third removal asks no more
    assert got["deletes"] == [["DELETE", "/api/engine/path-mappings/3", "keepalive"]]
    assert got["mappings"] == 0


def test_a_password_given_a_moment_ago_is_not_asked_for_again() -> None:
    assert _run("pathsRemoveUnlocked") == {"asked": 0, "rows": 0}


def test_a_password_the_server_no_longer_takes_is_asked_for_before_the_row_goes() -> None:
    assert _run("pathsRemoveRefused") == {"asked": 2, "rows": 1, "toasts": 1}


def test_a_folder_is_added_only_as_whole_paths_the_server_can_find() -> None:
    got = _run("pathsAdd")
    assert got["relative"]["posts"] == 0 and "slash" in got["relative"]["said"]
    assert got["missing"]["rows"] == 0 and "can’t find that folder" in got["missing"]["said"]
    assert got["found"] == {"said": "", "posts": 2, "rows": 1}
    assert got["sent"] == {
        "client_id": 1,
        "remote_prefix": "/downloads/done",
        "local_prefix": "/data/done",
    }
    assert got["left"] == ""


def test_a_typed_folder_is_taken_only_once_the_server_finds_it() -> None:
    got = _run("folderAdd")

    assert got["nowhere"]["chosen"] is None and "can’t find that folder" in got["nowhere"]["said"]
    assert got["asleep"]["chosen"] is None and "didn’t answer" in got["asleep"]["said"]
    assert got["dots"]["chosen"] is None and "“..”" in got["dots"]["said"]
    assert got["there"] == {"said": "", "chosen": "/media/films"}


def test_a_size_that_is_no_size_keeps_the_limit_there_was_and_says_so() -> None:
    got = _run("sizeTyped")

    for kept in (got["letters"], got["slipped"], got["nothing"]):
        assert (kept["limit"], kept["shown"]) == (100, "11.7")
        # One line serves both sizes, so it names the one that was wrong.
        assert kept["said"].startswith("Largest file: that isn’t a size")
    assert (got["half"]["limit"], got["half"]["said"]) == (0.5 * 1024 / 120, "")
    assert (got["cleared"]["limit"], got["cleared"]["said"]) == (None, "")


def test_checking_again_says_when_a_folder_is_still_missing() -> None:
    assert _run("checkAgain") == {
        "folder": ["/media/films still can’t be found"],
        "mapping": ["/data/done still can’t be found"],
    }


def test_with_no_download_client_there_is_a_way_to_add_one_and_no_form() -> None:
    assert _run("pathsNoClient") == {"forms": 0, "to": "settings/downloading"}


def test_an_empty_folder_that_waits_for_a_yes_is_said_in_the_list_and_not_as_undeletable() -> None:
    got = _run("emptyFolder")
    assert got["row"] == {"warn": "The films folder is empty. Say whether its disk is connected."}
    assert got["anime"] == {"warn": "The anime folder is empty. Say whether its disk is connected."}
    assert got["nav"] == "/media/films is empty"
    assert got["unmarked"] == {
        "warn": "mediaman can’t write to the films folder. Check its permissions."
    }
