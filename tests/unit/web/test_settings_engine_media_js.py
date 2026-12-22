"""The Quality profiles and Media management sections send what the engine's routes take,
and say a refusal in plain words where it happened.

The real scripts run under node against a small fake DOM.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "settings_engine_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def bodies():
    return _run("bodies")


def test_a_new_profile_leaves_out_what_has_no_value_and_keeps_each_term_once(bodies) -> None:
    assert bodies["added"] == {
        "body": {
            "name": "HD",
            "kind": "tv",
            "min_quality": "HDTV-720p",
            "cutoff_quality": "WEBDL-1080p",
            "max_quality": "Bluray-1080p",
            "upgrades_allowed": True,
            "dolby_vision_allowed": False,
            "refused_terms": ["cam", "hdcam"],
        }
    }


def test_an_edit_clears_an_emptied_language_or_size_and_never_sends_the_kind(bodies) -> None:
    body = bodies["edited"]["body"]
    assert "kind" not in body
    assert body["preferred_language"] is None
    assert body["min_mb_per_min"] is None
    assert body["max_mb_per_min"] is None


def test_a_profile_without_a_name_or_with_sizes_the_wrong_way_round_is_refused_in_words(
    bodies,
) -> None:
    assert bodies["nameless"] == {"error": "Give the profile a name.", "field": "name"}
    assert bodies["sizes"]["field"] == "min_mb_per_min"
    assert bodies["badSize"]["field"] == "max_mb_per_min"


def test_qualities_out_of_order_are_refused_in_words_before_anything_is_sent(bodies) -> None:
    assert bodies["minAboveMax"] == {
        "error": "The minimum quality is above the maximum.",
        "field": "min_quality",
    }
    assert bodies["cutoffAbove"]["field"] == "cutoff_quality"


def test_two_qualities_of_one_tier_are_level_not_out_of_order(bodies) -> None:
    assert "body" in bodies["sameTier"]
    assert "body" in bodies["oneTier"]


def test_with_upgrades_off_upgrade_until_follows_the_maximum_and_is_never_in_the_way(
    bodies,
) -> None:
    assert bodies["upgradesOff"]["body"]["cutoff_quality"] == "Bluray-2160p"


def test_a_library_save_sends_the_whole_record(bodies) -> None:
    assert bodies["animeLib"] == {
        "kind": "anime",
        "profile_id": 1,
        "root_folder_id": 5,
        "series_type_default": "anime",
        "monitor_new": "future",
    }


def test_a_library_turned_to_movies_drops_the_tv_profile_and_folder_it_had(bodies) -> None:
    assert bodies["misfit"] == {
        "kind": "movie",
        "profile_id": None,
        "root_folder_id": None,
        "series_type_default": "standard",
        "monitor_new": "all",
    }


def test_accepting_takes_the_sources_numbers_where_known_and_else_keeps_the_episode(
    bodies,
) -> None:
    assert bodies["acceptSource"] == {"body": {"season_number": 1, "episode_number": 3}}
    assert bodies["acceptHere"] == {"body": None}


def test_a_move_gives_both_numbers_or_is_refused(bodies) -> None:
    assert bodies["moveTo"] == {"body": {"season_number": 0, "episode_number": 4}}
    assert "error" in bodies["moveHalf"]
    assert "error" in bodies["moveZero"]


def test_a_profile_in_use_stays_and_says_why_under_its_row() -> None:
    got = _run("refusedDelete")
    assert got["asked"][-1] == "DELETE /api/engine/profiles/1"
    assert got["rows"] == 1
    assert got["said"].startswith("A library or a title still uses this profile.")


def test_using_the_sources_number_posts_it_and_takes_the_episode_off_the_list() -> None:
    got = _run("acceptSource")
    assert got["posted"] == [
        ["POST", "/api/engine/numbering-review/7/accept", {"season_number": 1, "episode_number": 3}]
    ]
    assert got["left"] == 0


def test_keeping_an_episode_where_it_is_posts_no_numbers() -> None:
    assert _run("keep")["posted"] == [["POST", "/api/engine/numbering-review/7/accept"]]


def test_a_number_another_episode_holds_is_refused_without_naming_episode_ids() -> None:
    got = _run("takenNumber")
    assert got["rows"] == 1
    assert "Another episode" in got["said"]
    assert "9" not in got["said"]


def test_removing_a_path_mapping_goes_through_the_password_check() -> None:
    got = _run("removeMapping")
    assert got["reauthed"] == 1
    assert got["asked"][-1] == "DELETE /api/engine/path-mappings/3"


def test_backing_out_of_the_password_check_keeps_the_mapping_and_says_nothing() -> None:
    got = _run("removeMappingCancelled")
    assert got == {"deleted": False, "rows": 1, "said": ""}


def test_asking_to_delete_a_second_row_closes_the_first_ask() -> None:
    got = _run("twoAsks")
    assert got["profiles"] == {"all": 1, "inSecond": 1}
    assert got["roots"] == {"all": 1, "inSecond": 1}


def test_libraries_that_could_not_load_offer_try_again() -> None:
    assert "Try again" in _run("librariesDown")


def test_a_library_named_for_its_kind_does_not_say_the_kind_again() -> None:
    named, other = _run("library")
    assert named == "HD for TV · /data/tv · new episodes only"
    assert other == "TV · HD for TV · /data/tv · new episodes only"


def test_a_review_reason_that_names_the_sources_number_is_the_only_place_it_is_said() -> None:
    named, silent = _run("reviewReasons")
    assert named == "The source numbers this filed episode S01E03."
    assert silent.endswith("The source numbers it S01E03.")


def test_a_shows_conflicts_stay_folded_until_opened_and_then_load_in_parts() -> None:
    assert _run("reviewParts") == {"shows": 1, "folded": 0, "first": 20, "all": 25}


def test_keeping_a_whole_show_leaves_those_whose_number_is_taken_and_says_so() -> None:
    got = _run("keepAll")
    assert got["folded"] is False
    assert got["posted"] == [
        ["POST", "/api/engine/numbering-review/series/3/keep", {"episode_ids": [7, 8]}]
    ]
    assert got["rows"] == 1
    assert "another episode" in got["said"].lower()


def test_held_downloads_are_said_by_title_with_a_way_to_downloads() -> None:
    assert _run("heldDownloads") == {
        "lines": [
            "S06E01, S06E04 and 3 more of Example Show: no room",
            "S01E01 and S01E02 of Another Show: no room",
            "Example Film: no folder",
        ],
        "link": "/downloads",
    }


def test_a_refused_start_clears_the_steps_of_the_run_before() -> None:
    got = _run("refusedStart")
    assert got["before"] == 1
    assert got["after"] == 0 and got["hidden"] is True
    assert got["said"] == "No download client is on."


def test_changing_a_path_mapping_asks_for_the_password_in_its_own_words() -> None:
    got = _run("mappingWords")
    assert got["seen"] == [
        {"descText": "Confirm your password to change where downloads are found."}
    ]
    assert "hard-drive" in got["icon"]


def test_a_library_not_set_up_yet_shows_its_kinds_default_profile(bodies) -> None:
    # Not set up; set up with none; a change of kind from a default; a change of kind from none.
    assert bodies["chosen"] == ["2", "", "3", ""]


def test_a_file_of_another_show_can_be_kept_and_one_in_doubt_replaced() -> None:
    got = _run("otherShows")
    assert got["before"] == [["Keep"], ["Keep", "Replace"]]
    assert got["after"] == [["Keep"], ["Keep"]]
    assert got["left"] == 1
    assert got["posted"] == [
        ["POST", "/api/engine/other-shows/2", {"replace": True}],
        ["POST", "/api/engine/other-shows/1", {"replace": False}],
    ]
