"""Libraries' first view, finished downloads, folder block and rules card, run under node
against a small fake DOM, over the page's real core."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_files_lists_harness.js"


def _run(*scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), *scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_first_view_is_drawn_from_a_read_that_asks_nothing_of_a_person() -> None:
    assert _run("firstView") == {
        "line": ["What mediaman looks after, where the files are, and how good a copy must be."],
        "groups": ["Libraries"],
        "nav": "Folders, quality, sync",
        "connect": "settings/connections/plex",
        "asSection": True,
    }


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
    assert _run("checkAgain") == ["/media/films still can’t be found"]


def test_a_folder_that_takes_no_writing_or_is_away_is_said_in_the_list() -> None:
    got = _run("folderShut")
    assert got["shut"] == {
        "warn": "mediaman can’t write to the films folder. Check its permissions."
    }
    assert got["nav"].startswith("Can’t write to /media/films")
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


def test_trying_again_says_the_servers_reason_and_draws_what_a_new_read_finds() -> None:
    got = _run("folderUnwritable")

    assert got["still"]["errors"] == ["It can’t be written to."] and not got["still"]["told"]
    assert "can’t write to this folder" in got["still"]["state"]
    assert got["away"]["errors"] == ["It isn’t connected."] and not got["away"]["told"]
    assert "isn’t connected" in got["away"]["state"] and got["away"]["choose"] == 1
    assert got["tried"] == {"errors": [], "told": ["mediaman uses /media/shut now."], "state": ""}


def test_a_saved_folder_that_takes_no_writing_is_confirmed_only_by_choosing_it_again() -> None:
    got = _run("folderMended")

    assert got["tried"] == {
        "urls": ["/api/engine/roots/5/connected"],
        "errors": ["It can’t be written to."],
    }
    assert got["shut"] == [["It still can’t be written to.", "Try again"]]
    assert got["sent"] == [{"plex_library_id": "1", "root_folder_id": 5}]
    assert got["told"] == ["mediaman uses /media/shut again."] and got["state"] == ""


def test_a_note_a_save_brings_comes_into_sight() -> None:
    got = _run("folderUnwritable")["saved"]

    assert "can’t write to this folder" in got["state"]
    assert got["inSight"] == ["stxf-note is-warn"]


def test_finished_downloads_is_asked_about_only_while_the_folder_cannot_be_found() -> None:
    assert _run("finishedRow") == {"fine": 0, "entry": 1, "unseen": 1, "other": 0}


def test_the_one_field_replaces_a_saved_entry_that_points_nowhere() -> None:
    got = _run("finishedMend")

    assert got["label"] == "What mediaman calls /downloads/done" and got["filled"] == "/data/gone"
    assert got["relative"]["posts"] == 0 and "slash" in got["relative"]["said"]
    assert got["cancelled"] == {"said": 0, "shown": True}
    entry = {"client_id": 1, "remote_prefix": "/downloads/done", "local_prefix": "/data/done"}
    # Added first: the old one is gone only once the new one is in.
    assert got["calls"] == [
        ["POST", "/api/engine/path-mappings", entry],
        ["DELETE", "/api/engine/path-mappings/3"],
    ]
    # What is still wrong is never said as good news.
    assert (got["errors"], got["good"]) == (["Not made."], 0)


def test_a_folder_nzbget_finishes_in_that_mediaman_cannot_see_is_asked_for() -> None:
    assert _run("finishedUnseen") == {"fields": 1, "label": "What mediaman calls /nzb/done"}


def test_a_saved_entry_is_still_read_and_nothing_asked_while_all_is_found() -> None:
    got = _run("finishedSaved")

    assert got["fields"] == 0
    assert "/downloads/done" in got["words"] and "/data/done" in got["words"]


def test_the_titles_with_their_own_quality_show_eight_and_all_on_asking() -> None:
    got = _run("titleRows")

    assert got["none"] == {"before": 0, "more": False, "after": 0, "choose": 1, "named": False}
    assert got["many"] == {"before": 8, "more": True, "after": 10, "choose": 1, "named": False}


def test_a_set_unknown_to_an_open_page_is_read_before_the_ladder_opens() -> None:
    got = _run("newerSet", "told")
    # Its own set has Dolby Vision off, the library's on.
    assert (got["on"], got["unread"], got["unsaved"], got["sent"]) == ("false", False, False, 0)


def test_a_set_that_stays_unknown_opens_no_ladder_and_stores_nothing() -> None:
    got = _run("newerSet", "untold")
    assert (got["ladder"], got["unread"], got["unsaved"], got["sent"]) == (0, True, False, 0)


def test_a_title_goes_back_to_what_its_library_gets_and_undo_gives_it_its_own_again() -> None:
    got = _run("titleTakenBack")

    url = "/api/watch/manage/tmdb-movie-1/profile"
    assert got["words"] == "Same as Films" and len(got["told"]) == 1
    assert got["sent"] == [[url, {"profile_id": None}], [url, {"profile_id": 9}]]


def test_the_missing_titles_are_counted_again_with_each_new_read() -> None:
    assert _run("countedAgain") == [1, 2]


def test_a_title_s_line_says_what_it_takes_that_its_library_does_not() -> None:
    assert _run("ownLines") == ["“dubbed” allowed", "Dolby Vision off", "any size"]


def test_a_saved_folder_that_is_not_there_is_said_to_be_missing() -> None:
    (said,) = _run("savedGone")[-1:]
    assert "can’t find /media/gone" in said and " here" not in said


def test_the_ladder_of_a_title_picked_from_the_search_has_the_focus_on_its_heading() -> None:
    assert _run("chosenHeading") == "Comet"


def test_a_title_that_did_not_load_is_tried_again_where_it_stands() -> None:
    assert _run("byAddressRetried") == {
        "lost": "This title didn’t load.",
        "heading": "Comet",
    }


def test_a_folder_is_asked_to_be_forgotten_at_the_press_and_said_so_only_once_it_is() -> None:
    got = _run("folderForget")

    assert got["pressed"] == {
        "sent": [],
        "told": [],
        "errors": [],
        "listed": True,
        "asked": ["forget this folder"],
    }
    assert got["givenUp"] == {"sent": [], "told": [], "errors": [], "listed": True}
    assert got["confirmed"]["sent"] == [["DELETE", "/api/engine/roots/5"]]
    assert got["confirmed"]["listed"] is False
    assert got["confirmed"]["told"] == [["/media/old forgotten. Its files are still there.", True]]


def test_undo_adds_a_forgotten_folder_back_and_is_not_offered_for_one_that_is_gone() -> None:
    got = _run("folderForget")

    assert got["undone"] == [["POST", "/api/engine/roots", {"kind": "movie", "path": "/media/old"}]]
    assert got["gone"]["told"] == [["/media/gone forgotten. Its files are still there.", False]]


def test_a_title_keeps_its_own_rules_when_the_confirmation_is_turned_down() -> None:
    got = _run("titleTakeBackGivenUp")

    assert got["asked"] == ["change this title’s quality"]
    assert (got["said"], got["sent"]) == (0, 0)
    assert got["button"] == {"there": True, "held": False}
    assert got["dirty"] is False
