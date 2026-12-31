"""The first-time setup list (static/js/setup/): how far each part is, the code, the rows and leaving."""

from __future__ import annotations

import json
import re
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
    assert seen["downloads_off"]["missing"] == []
    assert seen["library_one_app"]["library"] == ["ok", "In mediaman"]


def test_a_problem_unconnects_the_part_it_is_about_and_one_that_passes_does_not():
    nzbget_down = {
        (code, level) for code, level, nzbget, _ in _out("state")["problems"] if not nzbget
    }
    indexer_down = {
        (code, level) for code, level, _, indexer in _out("state")["problems"] if not indexer
    }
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
        ["now", "Bringing it over, 640 of 1,326"],
        ["now", "Reading it from Plex, 1 of 3 libraries"],
        ["", "Bring your library over"],
    ]


def test_a_move_the_person_stopped_reads_as_what_is_saved_and_only_a_failed_one_as_a_fault():
    assert _out("state")["ended"] == [
        ["", "Bring your library over", "library"],
        ["bad", "A folder wasn’t found. Open it to carry on", "library"],
        ["bad", "It stopped. Open it to carry on", "library"],
    ]


def test_an_import_a_restart_cut_short_is_told_on_its_row():
    assert "restart" in _out("state")["cutShort"]


def test_an_indexer_that_refuses_its_key_is_said_to_on_its_row():
    assert _out("state")["refusedKey"] == "Example Indexer refuses your key"


def test_plex_and_tmdb_have_no_tick_until_they_have_answered():
    assert _out("state")["unasked"] == [["now", "Checking Plex"], ["now", "Checking TMDB"]]


def test_what_a_move_came_to_is_told_and_a_part_that_only_connected_is_not():
    assert _out("page")["told"] == ["3 titles came over."]


def test_a_refused_tmdb_token_is_not_connected_and_a_silent_tmdb_is():
    assert _out("state")["tmdb"] == [["bad", False], ["bad", True]]


def test_the_plex_row_takes_the_server_s_name_and_says_which_library_has_no_folder():
    assert _out("state")["plex"] == ["Attic Box", "Telly has no folder yet"]


def test_finishing_names_only_what_would_be_lost():
    losses = _out("state")["losses"]
    assert losses["nothing"] == 3
    assert losses["moved"] == []


def test_the_downloads_row_has_no_tick_while_nzbget_is_being_set_up():
    assert _out("state")["losses"]["settingRow"] == ["now", "It is being set up.", True]


def test_the_closing_question_calls_nzbget_unconnected_only_where_it_is():
    losses = _out("state")["losses"]
    assert losses["right"] == losses["setting"] == []
    for lacks, words in (("refused", "can’t set NZBGet up"), ("news", "no news server")):
        [line] = losses[lacks]
        assert words in line and "connected" not in line
    for name in ("silent", "none"):
        [line] = losses[name]
        assert "until NZBGet is connected" in line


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


def test_the_line_for_a_cookie_is_said_to_take_the_place_of_one_of_its_name():
    # The compose file has the key already, and two of it do not load.
    assert (
        "add this line, in place of the one of that name if there is one," in _out("door")["cookie"]
    )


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


def test_a_reading_that_found_no_files_says_so_on_its_row_and_over_the_page():
    lost = _out("state")["lostFiles"]
    assert lost["row"][0] == "bad"
    assert "12 files weren’t found" in lost["row"][1]
    assert lost["heading"][0] == "One thing to fix"
    assert "12 files" in lost["heading"][1]
    assert lost["next"] == "library"
    assert _out("state")["stoppedHeading"] == "One thing to fix"


def test_the_move_is_named_as_lost_only_while_there_is_one_to_lose():
    assert _out("state")["moveLost"] == {
        "unanswered": 1,
        "readFromPlex": 0,
        "readStillOwed": 0,
        "nothingBroughtIn": 0,
        "beingRead": 0,
        "beingBroughtOver": 0,
    }


def test_keeping_going_gives_the_keyboard_back_to_the_button_that_asked():
    assert _out("page")["kept"]["focusBack"] is True


def test_a_row_asked_for_from_outside_the_list_opens_with_the_keyboard_on_it():
    shown = _out("page")["shown"]
    assert (shown["open"], shown["hash"], shown["focus"]) == (
        ["indexer"],
        "#indexer",
        "fs-row-indexer",
    )


def test_the_setup_page_sizes_its_words_by_the_browsers_text_size():
    css = Path(__file__).parents[3] / "src/mediaman/web/static/css"
    for name in ("_setup_list.css", "_setup_parts.css"):
        # A field under 16px makes a phone zoom in, so those alone have a floor in pixels.
        text = (css / name).read_text().replace("max(16px, calc(16rem / 17))", "")
        fixed = re.findall(r"(?<![-\w])(?:font(?:-size)?|line-height):[^;{}]*?\dpx", text)
        assert fixed == [], name
    # Without this the product's own 17px stands at the root, and every rem with it.
    roots = (css / "_setup_list.css").read_text() + (css / "_base.css").read_text()
    assert re.search(r"(?m)^html \{ font-size: [\d.]+%; \}", roots)


def test_files_plex_lists_that_are_not_here_are_a_fault_and_an_empty_plex_is_not():
    missed, empty = _out("state")["readNothing"]
    assert missed == ["bad", "No films or shows found", "One thing to fix"]
    assert empty == ["ok", "Nothing in Plex yet", "Everything is connected"]


def test_a_plex_of_which_nothing_could_be_taken_in_is_not_called_empty():
    # As the reading ends, and once its job is forgotten.
    assert _out("state")["noneTaken"] == ["None of it could be taken in"] * 2


def test_coming_back_to_the_list_shows_what_nzbget_says_now_not_a_moment_ago():
    out = _out("back")
    assert "isn’t answering" in out["before"]
    assert "isn’t answering" not in out["after"]
    # NZBGet's settings are asked anew on the return alone
    assert out["reread"] == [0, 1]


def test_an_import_that_was_stopped_is_told_on_its_row_now_and_after_a_restart():
    assert _out("state")["stoppedPartWay"] == ["It was stopped. Bring it over again"] * 2


def test_an_import_that_broke_off_is_nothing_to_mend_once_setup_has_finished():
    assert _out("state")["brokeOffAfterSetup"] == "ok"
