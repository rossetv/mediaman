"""The first-time setup list (static/js/setup/): how far each part is, the code, the rows and leaving."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_list_harness.js"


@cache
def _out(scenario):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_state_the_server_answers_names_what_is_still_missing_and_the_part_to_open_next():
    seen = _out("state")["fixtures"]
    assert seen["nothing_connected"]["missing"] == ["plex", "tmdb", "nzbget", "indexer"]
    assert seen["nothing_connected"]["next"] == "plex"
    assert seen["tmdb_connected"]["next"] == "library"
    assert seen["library_partly"]["next"] == "nzbget"
    assert seen["downloads_off"]["missing"] == []
    assert seen["trial"]["missing"] == ["indexer"]
    assert seen["library_partly"]["library"] == ["", "412 titles came over"]
    assert seen["library_one_app"]["library"] == ["ok", "Brought over from Radarr"]


def test_a_problem_unconnects_the_part_it_is_about_and_one_that_passes_does_not():
    nzbget_down = {(code, level) for code, level, nzbget, _ in _out("state")["problems"] if not nzbget}
    indexer_down = {(code, level) for code, level, _, indexer in _out("state")["problems"] if not indexer}
    assert nzbget_down == {
        ("nzbget_down", "stop"),
        ("category_missing", "stop"),
        ("folder_unseen", "stop"),
        ("no_folders", "setup"),
    }
    assert indexer_down == {("indexer_key", "stop")}
    assert _out("state")["nothingSaved"] == ["nzbget", "indexer"]


def test_a_job_under_way_shows_on_the_library_row_and_a_scan_does_not():
    assert _out("state")["jobs"] == [
        ["now", "Having a look, 640 of 1,326"],
        ["bad", "Ready to bring over"],
        ["now", "Reading it from Plex, 1 of 3 libraries"],
        ["", "Bring your library over"],
    ]


def test_a_move_the_person_stopped_reads_as_what_is_saved_and_only_a_failed_one_as_a_fault():
    assert _out("state")["ended"] == [
        ["", "412 titles came over", "nzbget"],
        ["", "412 titles came over", "nzbget"],
        ["bad", "It stopped. Open it to carry on", "library"],
    ]


def test_a_refused_tmdb_token_is_not_connected_and_a_silent_tmdb_is():
    assert _out("state")["tmdb"] == [["bad", False], ["bad", True]]


def test_the_plex_row_takes_the_server_s_name_and_says_which_library_has_no_folder():
    assert _out("state")["plex"] == ["Attic Box", "Telly has no folder yet"]


def test_finishing_names_only_what_would_be_lost():
    losses = _out("state")["losses"]
    assert losses["nothing"] == 3
    assert not [line for line in losses["saved"] if "Sonarr" in line]
    assert losses["moved"] == []


def test_the_code_is_sent_at_its_eighth_letter_once_read_as_the_server_reads_it():
    door = _out("door")
    assert door["early"] == 0
    assert door["sent"] == ["K7QM4XW0"]
    assert door["said"] == "That isn’t the code. 4 tries left this minute."
    assert door["repeats"] == 1


def test_too_many_codes_hold_the_field_for_the_time_the_server_says_then_empty_it():
    door = _out("door")
    assert door["held"] == [True, "Too many tries. You can try again in 2 s."]
    assert door["freed"] == [False, ""]


def test_a_refusal_answered_to_a_code_takes_the_card():
    assert _out("door")["refused"] == ["Setup has closed", True]


def test_the_first_part_still_missing_is_open_and_the_address_is_left_alone():
    assert _out("page")["first"] == {"open": ["plex"], "hash": "", "entries": 1, "at": 0}
    assert _out("page")["heading"] == "Four things to connect"


def test_opening_a_row_adds_one_step_another_takes_its_place_and_shutting_goes_back():
    page = _out("page")
    assert page["opened"] == {"open": ["tmdb"], "hash": "#tmdb", "entries": 2, "at": 1}
    assert page["another"] == {"open": ["indexer"], "hash": "#indexer", "entries": 2, "at": 1}
    assert page["shut"] == {"open": [], "hash": "", "entries": 2, "at": 0}


def test_a_connected_part_shuts_and_the_next_opens_with_the_keyboard_in_it():
    page = _out("page")
    assert page["next"]["open"] == ["tmdb"]
    assert page["next"]["hash"] == "#tmdb"
    assert page["focus"] == "x"
    assert page["after"] == "Three things to connect"


def test_leaving_says_what_is_lost_and_asks_the_server_only_on_a_yes():
    page = _out("page")
    assert "Nothing new can be asked for" in page["kept"]["asked"]
    assert "only possible before you finish" in page["kept"]["asked"]
    assert (page["kept"]["posted"], page["kept"]["went"]) == (0, [])
    assert page["left"] == {"posted": 1, "went": ["/"]}


def test_a_link_to_a_row_opens_it_and_shutting_it_stays_on_the_page():
    page = _out("page")
    assert page["linked"] == {"open": ["indexer"], "hash": "#indexer", "entries": 2, "at": 1}
    assert page["back"] == {"open": [], "hash": "", "entries": 2, "at": 0}
