"""What Quality & Files saves, keeps and sends late, run under node against a small fake DOM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_files_core_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_save_sends_only_what_changed_and_no_new_rules_left_untouched() -> None:
    got = _run("onlyWhatChanged")

    assert got["before"][0] == "Ready to set up" and got["before"][2] == "Set Up"
    profiles = got["body"]["profiles"]
    assert profiles == [
        {"key": "7", "max_quality": "Bluray-1080p"},
        {"key": "new-1", "kind": "tv", "for_library": "2", "max_quality": "WEBDL-720p"},
    ]
    assert got["body"]["libraries"] == [
        {
            "plex_library_id": "2",
            "kind": "tv",
            "profile": "new-1",
            "root_folder_id": 1,
            "new_folder": None,
            "series_type_default": "standard",
            "monitor_new": "all",
        }
    ]


def test_how_a_library_counts_and_what_it_fetches_are_left_to_the_server_until_chosen() -> None:
    assert _run("unchosen") == {
        "plex_library_id": "3",
        "kind": "anime",
        "profile": "7",
        "root_folder_id": 1,
        "new_folder": None,
    }


def test_what_is_changed_while_a_save_is_out_stays_unsaved_under_the_new_rules_own_id() -> None:
    got = _run("editedWhileSaving")

    assert got["bar"][0] == "Unsaved changes"
    assert got["second"] == {
        "profiles": [
            {"key": "7", "upgrades_allowed": False},
            {"key": "9", "max_quality": "WEBDL-720p"},
        ],
        "libraries": [],
    }


def test_a_save_told_to_wait_counts_down_then_sends_what_the_draft_holds_by_then() -> None:
    got = _run("waits")

    assert got["counting"][:2] == ["A lot of changes at once", "Saving in 2 s"]
    assert got["before"] == 1
    assert got["result"] is True and got["last"] == "Bluray-2160p"


def test_a_refused_save_says_why_tells_the_view_and_keeps_the_draft() -> None:
    got = _run("refused")

    assert got["result"] is False
    assert got["bar"][:2] == ["Not saved", "There are already rules called “Small”."]
    assert got["at"] == [{"profile": "7"}]
    assert got["name"] == "Small" and got["up"] is True


def test_a_fresh_read_keeps_the_unsaved_change_and_takes_what_else_changed() -> None:
    assert _run("readAgain") == {"min": "DVD", "max": "Bluray-1080p", "unsaved": True}


def test_a_save_puts_back_nothing_that_someone_else_changed_in_a_library() -> None:
    got = _run("changedElsewhere")

    assert got["shown"] == [9, 7, "future"]
    assert got["sent"] == {
        "profiles": [],
        "libraries": [{"plex_library_id": "1", "monitor_new": "future"}],
    }


def test_a_save_of_what_someone_else_removed_reads_again_and_keeps_the_rest() -> None:
    got = _run("goneMeanwhile")

    assert got["bar"][0] == "Not saved" and "meanwhile" in got["bar"][1]
    assert got["sent"] == {
        "profiles": [],
        "libraries": [{"plex_library_id": "2", "monitor_new": "future"}],
    }


def test_the_bar_goes_when_all_that_was_changed_is_gone_and_the_page_says_why() -> None:
    got = _run("goneWithAllThatWasChanged")

    assert (got["up"], got["unsaved"]) == (False, False)
    assert len(got["said"]) == 1 and "meanwhile" in got["said"][0]


def test_what_is_sent_late_goes_when_its_toast_does_or_the_page_does_and_never_after_undo() -> None:
    got = _run("late")

    assert got["undo"] == {"undone": 1, "got": None, "sent": []}
    assert got["whileOffered"] == []
    assert got["toastGone"] == {"sent": [False], "got": {"ok": True}}
    assert got["leaving"] == {"sent": [False, True], "dismissed": True}


def test_two_that_wait_each_go_once_as_the_page_or_the_pane_goes() -> None:
    got = _run("twoAtOnce")

    assert got["left"] == [["/first", True, "first"], ["/second", True, "second"]]
    assert got["hidden"] == [["/third", True, "third"]]


def test_what_waits_goes_once_when_the_tab_is_hidden_and_its_undo_goes_with_it() -> None:
    assert _run("tabHidden") == {"shown": [], "hidden": [True], "gone": True, "after": [True]}


def test_a_save_says_every_folder_s_line_where_its_note_is_on_no_view_on_show() -> None:
    assert _run("saidOfFolders") == [
        "The library folder /media/tv isn’t connected. One sentence. Another."
    ]


def test_a_folder_that_takes_no_writing_can_be_tried_again_from_what_a_save_says() -> None:
    got = _run("saidOfShutFolder")

    assert got["said"] == 1 and got["sent"] == "/api/engine/roots/4/connected"
    assert got["then"] == ["mediaman uses /media/films now."]


def test_a_shut_password_box_says_nothing_and_keeps_the_change() -> None:
    got = _run("cancelled")

    assert got["result"] is False and got["toasts"] == 0
    assert got["bar"][0] == "Unsaved changes"


def test_a_save_that_hangs_says_saving_at_once_and_later_that_it_takes_longer() -> None:
    got = _run("hangs")

    assert got["at"][2] == "Saving…" and "longer" not in got["at"][1]
    assert got["later"][0] == "Saving…" and "longer" in got["later"][1]


def test_new_rules_a_title_did_not_get_are_said_and_the_next_try_takes_another_name() -> None:
    got = _run("titleNotGiven")

    assert (got["first"], got["second"]) == (False, True)
    assert got["bar"][:2] == ["Not saved", "Still starting."]
    assert got["names"] == ["Comet", "Comet 2"]
    assert got["given"] == [20, 21] and got["dirty"] is False
