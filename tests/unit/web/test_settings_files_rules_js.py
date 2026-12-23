"""What Quality & Files says a change of rules does, and what its rules pages put in the draft."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_files_rules_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_raised_goal_is_said_as_a_range_from_the_smallest_to_the_largest_copy() -> None:
    got = _run("raisedGoal")

    assert got["fullHd"]["newly"] == 2600
    assert "between 2 TB less and 3 TB more" in got["fullHd"]["words"]
    assert "5.8 to 16 TB more" in got["uhd"]["words"]


def test_shared_rules_count_every_library_and_no_title_with_rules_of_its_own() -> None:
    got = _run("sharedRules")

    assert got["newly"] == 15
    assert sorted(got["libraries"]) == ["1", "2"]


def test_files_already_waiting_for_better_copies_count_when_the_goal_moves_further() -> None:
    got = _run("stillWaiting")

    assert got["newly"] == 0 and got["waiting"] == 100
    assert got["low"] > 0
    assert "Nothing you have is deleted" not in got["words"]


def test_with_upgrades_off_only_what_is_below_the_lowest_is_replaced() -> None:
    got = _run("upgradesOff")

    assert got["off"]["newly"] == 10
    assert got["goodEnough"]["done"] == 10
    assert "Nothing you have is deleted" in got["goodEnough"]["words"]


def test_a_refused_untouched_copy_is_neither_counted_nor_sized() -> None:
    got = _run("refusedUntouched")

    assert got["refused"]["newly"] == 0 and got["refused"]["high"] == 0
    assert got["allowed"]["newly"] == 10 and got["allowed"]["low"] > 0


def test_a_size_limit_bounds_what_a_better_copy_can_take() -> None:
    got = _run("sizeLimit")

    # 100 episodes of 45 minutes at no more than 40 MB a minute, less the 100 GiB they take now.
    assert got["high"] == 100 * 45 * 40 * 1024**2 - 100 * 1024**3


def test_copies_in_another_language_that_may_now_be_replaced_are_never_said_to_stay() -> None:
    for got in _run("languageSwap").values():
        assert got["language"] is True
        assert "another language" in got["words"]
        assert "Nothing you have is deleted" not in got["words"]


def test_a_change_that_cannot_be_worked_out_never_reads_as_harmless() -> None:
    words = _run("unknownBound")["words"]

    assert "can’t work out" in words
    assert "Nothing you have is deleted" not in words


def test_a_disk_runs_short_when_folders_on_it_need_more_together_or_cannot_be_read() -> None:
    got = _run("disks")

    assert got["apart"] is None and got["nothingMore"] is None
    assert got["oneDisk"] == {"library": "2", "free": 8 * 1024**3}
    assert got["unread"] == {"library": "1", "free": None}


def test_a_quick_choice_moves_the_range_and_leaves_refused_words_and_exact_qualities() -> None:
    got = _run("quickChoice")

    assert got["hd"] == {"min_quality": "HDTV-720p"}
    assert got["lowered"] == {"cutoff_quality": "DVDSCR"}
    assert got["untouchedEnds"] == {}
    assert got["raised"] == {"max_quality": "Bluray-1080p", "cutoff_quality": "Bluray-1080p"}


def test_an_imported_size_is_not_rounded_until_another_is_typed() -> None:
    got = _run("sizes")

    assert got["retyped"] == 341.33333
    assert got["typed"] == 41 * 1024 / 120
    assert got["episode"] == 1.5 * 1024 / 45
    assert got["cleared"] is None


def test_looking_at_an_unset_library_leaves_nothing_to_save() -> None:
    got = _run("setUpAndLeave")

    assert got["dirty"] is True
    assert got["terms"] == ["hardsub"] and got["root"] == 3
    assert got["other"] == {"folder": "/media/cartoons", "kind": "anime", "ruled": "tv"}
    assert got["after"] is False


def test_the_rules_libraries_will_take_and_have_taken_are_not_listed_for_single_titles() -> None:
    got = _run("firstUse")

    assert got["before"] == []
    assert got["after"] == []


def test_a_library_s_rules_go_by_its_name_and_none_it_left_is_listed() -> None:
    got = _run("librarysRules")

    # Made for titles, and nobody's yet: the only ones listed for single titles.
    assert got["taken"] == ["Small", "HD - 720p"] == got["other"]
    assert (got["one"], got["two"]) == ("Shows", "Cartoons")
    # A title given a library's rules lists them, by the library's name.
    assert got["titles"] == ["Shows", "Small", "HD - 720p"]


def test_the_delete_box_points_at_no_rules_it_has_not_named() -> None:
    body = _run("deleteWithNoFiles")["body"]

    assert "1 title follows its library" in body and "Nothing you have is deleted." in body
    assert "New copies follow this" not in body


def test_a_library_that_leaves_shared_rules_takes_its_change_along_and_not_to_the_others() -> None:
    got = _run("leftShared")

    assert got["copied"] == {"left": "Bluray-1080p", "has": "WEBDL-2160p"}
    assert got["switched"] == {"left": "Bluray-1080p", "has": "Bluray-1080p"}
    # What was changed from another library's page, or the rules' own, stays for those that share.
    assert got["othersEdit"] == {"left": "WEBDL-2160p", "has": "WEBDL-2160p"}
    assert got["ownPage"] == {"left": "WEBDL-2160p", "has": "WEBDL-2160p"}


def test_deleting_rules_in_use_says_what_it_may_cost_and_undo_keeps_what_was_not_saved() -> None:
    got = _run("deleteInUse")

    assert "Up to 15 more episodes" in got["body"] and "TB more" not in got["body"]
    assert "GB more" in got["body"] and "1 title follows its library" in got["body"]
    assert "<" not in got["body"]
    assert got["meanwhile"] == ["WEBDL-720p", 7]
    assert got["undone"] == ["WEBDL-2160p", 9]


def test_deleting_what_is_already_gone_is_no_error_and_reads_again() -> None:
    got = _run("alreadyGone")

    assert got["rulesGone"] == [0, 1] and got["folderGone"] == [0, 1]
    assert got["folderHeld"] == [1, 0]


def test_setting_the_guessed_libraries_up_names_what_else_the_save_carries() -> None:
    assert _run("alsoSaved") == {"quiet": [], "changed": ["Shows"]}


def test_a_typed_folder_may_not_nest_in_another_or_hold_both_films_and_shows() -> None:
    got = _run("typedFolder")

    assert got["chosen"] == {"root": 3}
    assert got["fresh"] == {"path": "/media/kids"}
    assert all("error" in got[key] for key in ("relative", "inside", "around", "films"))


def test_what_the_server_would_refuse_or_cannot_be_right_is_not_sent() -> None:
    got = _run("blockedSaves")

    assert [got[key]["at"] for key in ("unnamed", "taken", "sizes")] == [{"profile": "new-1"}] * 3
    assert got["noFolder"]["at"] == {"library": "2"}


def test_a_library_nobody_chose_for_shows_what_saving_it_will_set() -> None:
    assert _run("unchosen") == {
        "before": ["all", "all", "all"],
        "after": ["future", "none", "all"],
    }
