"""What Settings' list and Overview say of downloading, run under node with the page's own read and
words against a small fake DOM."""

from __future__ import annotations

import json
import subprocess
from functools import cache
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_downloading_summary_harness.js"


@cache
def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_entry_in_the_list_says_the_verdict_and_counts_what_needs_someone() -> None:
    entries = {name: said["entry"] for name, said in _run("verdicts").items()}

    # [the words, drawn as stopped, the badge]; what passes by itself is not counted.
    assert entries == {
        "ready": ["Indexers and NZBGet", False, None],
        "stopped": ["NZBGet isn’t answering", True, "2 to look at"],
        "running_out": ["An indexer runs out soon", False, "1 to look at"],
        "refused": ["No indexer works", True, "1 to look at"],
        "used_up": ["Used up for today", True, "1 to look at"],
        "setting_up": ["Not ready yet", False, None],
        "all_off": ["No indexer works", True, "1 to look at"],
    }


def test_overview_has_a_line_for_the_first_thing_that_needs_someone_and_how_bad_it_is() -> None:
    lines = {name: said["line"] for name, said in _run("verdicts").items()}

    assert lines == {
        "ready": None,
        "stopped": [
            "NZBGet isn’t answering",
            "Nothing can download · 1 more to look at",
            "is-stop",
        ],
        "running_out": ["Indexer 1 runs out in 12 days", "Downloading works", "is-warn"],
        "refused": ["Indexer 1 refuses your key", "Nothing new can be found", "is-stop"],
        "used_up": ["Indexer 1 is used up for today", "Nothing new for now", "is-stop"],
        "setting_up": ["Start with NZBGet", "Downloading isn’t ready yet", "is-setup"],
        "all_off": ["No indexer is switched on", "Nothing new can be found", "is-stop"],
    }


def test_the_line_is_left_out_where_overview_already_says_what_is_wrong() -> None:
    assert _run("besideTheAnswer") == {
        "saysAFault": False,
        "warns": False,
        "ready": True,
        "looking": False,
    }


def test_it_reads_as_the_list_or_overview_is_shown_and_once_from_elsewhere() -> None:
    # Downloading itself, another section, a second one, the list, Overview.
    assert _run("reads") == [0, 1, 1, 2, 3]


def test_what_came_with_the_page_is_said_before_any_read_answers() -> None:
    got = _run("sent")

    assert got["gets"] == []
    assert got["entry"][1:] == [True, "2 to look at"]
    assert got["line"] is not None and got["line"][2] == "is-stop"


def test_the_line_is_there_from_the_first_or_not_until_the_next_opening() -> None:
    got = _run("decided")

    assert got["first"][1:] == ["Still checking NZBGet", "is-warn"]
    # It stays, telling the fault learned since, so that nothing under it moves.
    assert got["faulted"][0] == "NZBGet isn’t answering"
    assert got["late"] is None
    assert got["again"] is not None


def test_the_line_says_it_could_not_check_where_downloading_cannot_be_read() -> None:
    got = _run("lost")

    assert got["asking"][1] == "Still checking NZBGet"
    assert got["lost"][1] == "Couldn’t check NZBGet"


def test_an_old_failure_of_nzbget_is_not_said_and_a_warning_that_passed_keeps_its_room() -> None:
    got = _run("remembered")

    assert got["stale"] == {"entry": ["Indexers and NZBGet", False, None], "line": None}
    assert got["warned"] is not None
    assert got["kept"] == [False, "hidden"]


def test_with_no_answer_the_entry_stays_as_it_was_and_overview_has_no_line() -> None:
    got = _run("unread")

    assert (got["entry"], got["line"]) == (["Indexers and NZBGet", False, None], None)


def test_where_nothing_can_be_downloaded_every_place_is_red() -> None:
    said = _run("nothingDownloads")

    # [card, entry drawn as stopped, Overview's line]
    assert said["mixed"] == ["bad", True, "is-stop"]
    assert said["slow"] == ["bad", True, "is-stop"]
    assert said["used_up"] == ["bad", True, "is-stop"]


def test_the_permission_to_delete_is_not_said_again_on_overview_s_line() -> None:
    seen = _run("permission")
    assert seen["alone"] is None
    assert seen["beside"] is not None and "more" not in seen["beside"]


def test_a_home_with_no_tmdb_key_is_not_told_it_has_wanted_something() -> None:
    said = _run("noTmdb")
    assert "TMDB" in said
    assert "you already wanted" not in said
    assert "Anything already asked for" in said


def test_a_full_disk_is_called_full_in_the_list() -> None:
    assert _run("fullDisk") == {
        "alone": ["The disk is full", True, None],
        "warned": ["The disk is full", True, "1 to look at"],
        "stopped": ["NZBGet isn’t answering", True, "1 to look at"],
    }


def test_the_list_does_not_call_the_disk_of_a_library_that_is_away_full() -> None:
    assert _run("awayOnAFullDisk")[0] != "The disk is full"


def test_overviews_line_says_of_a_full_disk_what_the_list_says() -> None:
    got = _run("fullDiskLine")
    assert got["warned"] == "The disk is full"
    assert "The disk is full" not in got["stopped"]
