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


def test_a_folder_that_takes_no_writing_or_is_away_is_said_in_the_list() -> None:
    got = _run("folderShut")
    assert got["shut"] == {
        "warn": "mediaman can’t write to the films folder. Check its permissions."
    }
    assert got["nav"].startswith("Can’t write to /media/films")
    assert got["readOnly"] == got["shut"]
    assert got["readOnlyNav"] == got["nav"]
    assert got["away"] == {"bad": "/media/films isn’t connected"}
    assert got["awayNav"] == "/media/films isn’t connected"


def test_a_folder_that_is_away_is_said_and_checking_again_does_not_call_it_back() -> None:
    got = _run("folderAway")

    assert "isn’t connected" in got["said"] and "Choose it again" in got["said"]
    assert got["room"] == ""  # the figures would be of whatever disk the empty folder is on
    assert got["checked"] == ["/media/films still isn’t connected"]


def test_pressing_the_ticked_folder_only_shuts_the_list() -> None:
    got = _run("folderAway")["ticked"]

    assert got == {"opened": "true", "shut": "false", "posts": 0, "bar": False}


def test_choosing_an_away_folder_again_saves_it_once_on_its_own() -> None:
    got = _run("folderAway")

    assert got["sent"] == [
        "POST",
        "/api/engine/quality-files",
        {"profiles": [], "libraries": [{"plex_library_id": "1", "root_folder_id": 4}]},
    ]
    assert got["posts"] == 3  # one for each press of the button, refused or not
    assert got["kept"] == {"monitor": "future", "dirty": True, "bar": True}
    assert got["focused"]


def test_a_folder_chosen_again_is_called_back_only_once_the_answer_has_it_back() -> None:
    got = _run("folderAway")

    assert got["refused"] == {"errors": ["Refused."], "told": []}
    # The server's line would send the person to the page they are on; the note says it.
    assert got["still"]["errors"] == ["/media/films still isn’t connected"]
    assert got["still"]["told"] == []
    assert got["back"]["state"] == ""
    assert got["back"]["told"] == ["mediaman uses /media/films again. New titles go there."]


def test_a_folder_that_is_gone_or_not_saved_yet_is_not_offered_to_be_chosen_again() -> None:
    got = _run("folderNoChoice")

    assert "can’t be found" in got["gone"]["state"] and got["gone"]["choose"] == 0
    assert "isn’t connected" in got["picked"]["state"] and got["picked"]["choose"] == 0


def test_a_folder_that_takes_no_writing_is_said_under_its_row_and_brought_into_sight() -> None:
    got = _run("folderUnwritable")

    assert "can’t write to this folder. Check its permissions" in got["asked"]
    assert got["underTheRow"]
    assert got["inSight"] == ["stxf-note is-warn"]


def test_a_folder_that_takes_no_writing_is_called_used_only_once_the_read_has_it_so() -> None:
    got = _run("folderUnwritable")

    assert got["refused"] == ["mediaman still can’t write to /media/shut."]
    assert got["still"] == {
        "errors": [
            "mediaman still doesn’t use /media/shut. If it can be written now, choose it again."
        ],
        "told": 0,
    }
    assert got["tried"]["state"] == "" and len(got["tried"]["told"]) == 1


def test_a_saved_folder_that_takes_no_writing_is_confirmed_only_by_choosing_it_again() -> None:
    got = _run("folderMended")

    # Trying again confirms nothing, and does not claim to know it still can't be written to.
    assert got["tried"] == {
        "urls": ["/api/engine/roots/5/connected"],
        "errors": [
            "mediaman still doesn’t use /media/shut. If it can be written now, choose it again."
        ],
        "choose": 1,
    }
    assert got["sent"] == [{"plex_library_id": "1", "root_folder_id": 5}]
    assert got["told"] == ["mediaman uses /media/shut again."] and got["state"] == ""


def test_a_note_a_save_brings_has_no_button_to_press_in_vain_and_comes_into_sight() -> None:
    got = _run("folderUnwritable")["readOnly"]

    assert "can’t write to this folder" in got["state"] and "still plays" in got["state"]
    assert got["buttons"] == 0 and got["inSight"] == ["stxf-note is-warn"]


def test_a_folder_pair_saved_with_a_note_says_it_and_is_not_marked_as_found() -> None:
    assert _run("pathsNote") == {"told": ["Not made."], "found": False}
