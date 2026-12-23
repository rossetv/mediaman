"""The Plex, TMDB and library parts of setup (static/js/setup/), driven as a person would."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_parts_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_nzbgets_part_claims_nothing_of_it_before_it_was_asked():
    assert _out()["nzbgetUnasked"] == "unread"


def test_signing_in_opens_plex_from_the_press_itself_and_sends_the_new_tab_there():
    seen = _out()["twoServers"]
    assert seen["openedBeforeAsking"] is True
    assert seen["sentTo"] == ["https://app.plex.tv/auth#x"]


def test_a_chosen_server_that_does_not_answer_is_named_and_another_can_be_chosen():
    seen = _out()["twoServers"]
    assert seen["choose"] == {
        "stage": "servers",
        "picks": ["Attic BoxVersion 1.41.0", "Shed Server"],
    }
    assert seen["refused"] == {"stage": "servers", "said": "Shed Server didn’t answer", "picks": 2}
    assert seen["chosen"] == [{"server": 1}, {"server": 0}]
    assert seen["after"] == "libs"


def test_a_blocked_pop_up_is_said_where_the_sign_in_was_pressed():
    seen = _out()["blocked"]
    assert seen["stage"] == "ask"
    assert "stopped the Plex page from opening" in seen["words"]


def test_a_refused_token_saves_nothing_and_keeps_the_address():
    refused = _out()["byAddress"]["refused"]
    assert refused == {"invalid": True, "address": "192.168.1.20:32400", "saves": 0}


def test_a_checked_address_and_token_are_saved_and_the_token_leaves_the_page():
    seen = _out()["byAddress"]
    assert seen["saved"] == [{"plex_url": "http://192.168.1.20:32400", "plex_token": "the-token"}]
    assert (seen["tokenLeft"], seen["stage"]) == ("", "libs")


def test_a_folder_mediaman_cannot_see_is_asked_for_before_anything_is_saved():
    seen = _out()["lostFolder"]
    assert seen["refused"] == {"invalid": True, "sent": 0}
    assert seen["sent"] == [
        {
            "libraries": [
                {"id": "1", "kind": "movie", "folder": "/media/films"},
                {"id": "2", "kind": "anime", "folder": "/media/telly"},
            ]
        }
    ]
    assert seen["off"] == "false"
    assert seen["done"] == [["plex", "Attic Box is connected"]]


def test_a_folder_still_waiting_is_asked_about_again_in_the_plex_row():
    seen = _out()["waitingFolder"]
    assert "Is its disk connected?" in seen["before"] and "/media/films" in seen["before"]
    assert "Plex still lists 3 titles in this folder." in seen["before"]
    assert (seen["yes"], seen["still"]) == (1, False)


def test_setup_asks_about_each_empty_folder_and_sends_only_the_yes():
    seen = _out()["emptyFolders"]
    question = "This folder is empty. Is its disk connected?"
    # What Plex still lists there is said before the yes, of the folder it is said of.
    assert seen["asked"] == [[question, "/media/films", True], [question, "/media/telly", False]]
    assert seen["yes"] == ["/api/engine/roots/5/connected"]
    assert seen["done"] == 1


def test_the_line_over_the_libraries_says_where_new_titles_will_go():
    seen = _out()["lostFolder"]
    assert seen["lead"] == "New films go to Films, new shows to Telly."
    assert seen["changed"] == "New films go to Films, new anime to Telly."


def test_a_folder_the_server_refuses_is_said_under_its_library_with_nothing_else_lost():
    seen = _out()["overlap"]
    assert (seen["field"], seen["invalid"]) == ("/media/films", True)
    assert "inside another library" in seen["why"]
    assert (seen["typed"], seen["done"]) == ("/media/telly", [])


def test_a_name_from_plex_is_shown_as_words_and_never_as_markup():
    assert _out()["namesAreWords"] == {"images": 0, "name": "<img src=x>"}


def test_the_short_tmdb_key_is_refused_without_asking_tmdb():
    short = _out()["pastedToken"]["short"]
    assert "API Read Access Token" in short["why"]
    assert short["checks"] == 0


def test_a_pasted_tmdb_token_is_checked_then_saved_and_leaves_the_page():
    seen = _out()["pastedToken"]
    body = {"tmdb_read_token": seen["token"]}
    assert seen["checked"] == [body]
    assert seen["saved"] == [body]
    assert seen["left"] == ""
    assert seen["done"] == [["tmdb", "Titles and posters are ready"]]


def test_a_token_tmdb_refuses_is_not_saved_and_stays_to_be_put_right():
    assert _out()["refusedToken"] == {"kept": True, "invalid": True, "saves": 0, "done": []}


def test_a_token_typed_by_hand_is_checked_only_once_entered():
    assert _out()["typedToken"] == {"typing": 0, "entered": 1}


def test_the_library_part_opens_at_what_the_job_or_else_the_saved_state_says():
    assert _out()["whereItOpens"] == {
        "checking": "checking",
        "ready": "ready",
        "moving": "moving",
        "moved": "moved",
        "adopting": "adopting",
        "cancelledHalfway": "stopped",
        "aDayLaterPartly": "stopped",
        "aDayLaterMoved": "moved",
        "readStillOwed": "unread",
        "empty": "empty",
        "onlyAScan": "ask",
        "elsewhere": "elsewhere",
        "moveClosed": "unread",
    }


def test_the_keys_of_sonarr_and_radarr_leave_the_page_as_soon_as_they_are_taken():
    taken = _out()["refusedKey"]["taken"]
    assert taken["sent"] == [{"sonarr": {"url": "http://192.168.1.20:8989", "key": "key-one"}}]
    assert (taken["keyLeft"], taken["stage"]) == ("", "checking")


def test_a_refused_key_brings_the_addresses_back_and_never_the_key():
    seen = _out()["refusedKey"]
    assert (seen["stage"], seen["address"], seen["key"]) == ("form", "192.168.1.20:8989", "")
    assert seen["invalid"] is True
    assert "refused this key" in seen["why"]


def test_a_folder_of_theirs_that_is_not_found_holds_the_move_until_it_is_named():
    seen = _out()["lostRoot"]
    assert seen["lost"]["blocked"] is True
    # A folder no title is in is neither asked about nor listed.
    assert seen["lost"]["asked"] == 1
    assert "/old" not in seen["lost"]["words"]
    assert "/media/anime" not in seen["lost"]["words"]
    assert seen["relative"] == {"invalid": True, "sent": 0}
    assert seen["sent"] == [{"root_map": "/movies=/media/films\n/tv=/media/telly"}]


def test_folders_the_check_refuses_come_back_as_typed_with_the_reason_under_the_one_it_names():
    assert _out()["refusedFolder"] == {
        "example": "/media/movies",
        "stage": "ready",
        "typed": ["/media/films", "/media/telly"],
        "under": [False, True],
        "why": "/media/telly is not a folder.",
    }


def test_a_stopped_move_waits_for_the_job_to_end_and_says_what_came_over():
    seen = _out()["stopped"]
    assert seen["at"] == "412 of 1,326"
    assert (seen["cancels"], seen["waiting"], seen["stage"]) == (1, "moving", "stopped")
    assert "412 titles came over and stay" in seen["words"]


def test_a_move_an_app_broke_off_says_what_came_over_and_how_to_get_the_rest():
    assert _out()["brokeOff"] == {
        "head": "Sonarr stopped answering",
        "said": "Sonarr could not be reached (ConnectionError) after 3 tries."
        " 412 titles came over and stay. Try again to add the rest.",
    }


def test_a_move_that_still_holds_its_keys_is_tried_again_without_asking_for_them():
    assert _out()["heldKeys"] == {
        "sent": [{"root_map": ""}],
        "checked": 0,
        "stage": "checking",
        "keyFields": 0,
    }


def test_what_may_still_come_is_offered_where_the_library_is_shown():
    seen = _out()["moreToCome"]
    assert "Bring in the rest" in seen["moved"]
    assert "Read it again" in seen["unfound"]
    assert "Read it again" in seen["unfoundAfterAMove"]


def test_another_plex_server_is_said_before_its_libraries_are_saved():
    words = _out()["otherServer"]
    assert "This is another Plex server" in words
    assert "Saving forgets the old one’s ticks, folders and cleanup limits." in words


def test_titles_left_behind_are_counted_and_named_with_the_servers_reason():
    seen = _out()["leftBehind"]
    assert seen["title"] == "Brought over. 3 titles stay behind"
    assert "The Lantern KeepersTMDB has no such film" in seen["words"]
    assert "and 2 more" in seen["words"]
    assert seen["other"] == "Bring over from Sonarr too"


def test_saved_addresses_and_keys_are_used_without_showing_a_key_field():
    seen = _out()["savedKeys"]
    assert seen == {"sent": [{"saved": True}], "stage": "checking", "keyFields": 0}


def test_the_password_box_for_a_press_that_saves_nothing_does_not_offer_to_save():
    asked = _out()["askedFor"]
    assert set(asked) == {"check", "signIn"}
    for words in asked.values():
        assert words["descText"]
        assert "save" not in words["confirmLabel"].lower()
        assert "credential" not in words["descText"]


def test_without_sonarr_or_radarr_the_reading_of_plex_starts_and_the_row_shuts():
    seen = _out()["noOldApps"]
    assert seen == {"sent": [{}], "done": [["library", None]]}


def test_plex_is_not_read_before_its_libraries_have_folders():
    seen = _out()["plexNotReady"]
    assert seen["disabled"] is True
    assert "folders first" in seen["words"]


def test_what_could_not_be_read_is_named_in_plain_words_beside_a_way_to_read_it_again():
    seen = _out()["stillOwed"]
    assert "Not everything could be read yet.2 still to read:" in seen["words"]
    assert "Attic filmsPlex could not list it" in seen["words"]
    assert "Shed Storiesmediaman could not save it" in seen["words"]
    assert "12 specials were left out: TMDB numbers them otherwise." in seen["words"]
    assert seen["images"] == 0
    assert seen["button"] == "Read it again"


def test_reading_again_says_a_refusal_in_the_servers_words_and_is_held_while_it_works():
    seen = _out()["stillOwed"]
    assert seen["refused"] == "Plex is not connected."
    assert seen["sent"] == 2
    assert seen["working"] == ["Starting…", True]


def test_one_title_still_owed_and_one_special_left_out_read_as_one():
    words = _out()["oneOfEach"]["words"]
    assert "1 still to read:" in words
    assert "1 special was left out: TMDB numbers it otherwise." in words
    # With nothing read, it claims no reading and promises no new episodes.
    assert "has read your Plex library" not in words
    assert "New episodes" not in words


def test_a_library_still_owed_is_not_said_to_be_wholly_unread():
    assert "hasn’t read all of your Plex library" in _out()["oneOfEach"]["later"]


def test_a_long_list_shows_its_first_few_until_all_are_asked_for():
    seen = _out()["longList"]
    assert seen["cut"] == {"hidden": True, "behind": 46, "all": 51}
    assert (seen["shown"], seen["buttons"], seen["last"]) == (True, 0, "and 5 more")


def test_a_move_names_the_titles_that_came_without_some_files():
    seen = _out()["movedPartly"]
    assert seen["ready"]["folds"] == ["3 titles come over, with something to know"]
    assert seen["moved"]["folds"] == ["3 titles came in, with something to know"]
    assert seen["moved"]["heads"] == ["Brought over"]
    assert "The Lantern Keepers1 file was left out" in seen["moved"]["words"]


def test_the_focus_of_a_result_goes_to_its_way_on_not_into_a_folded_list():
    assert _out()["focusOfALongResult"] == {"on": "Continue"}


def test_what_was_typed_for_plex_tmdb_or_the_apps_is_still_there_after_another_row():
    assert _out()["typedAndLeft"] == {
        "plex": ["192.168.1.20:32400", "made-up"],
        "tmdb": "eyJshort",
        "library": ["192.168.1.20:8989", "made-up"],
    }


def test_files_a_reading_did_not_find_are_said_with_where_to_put_it_right():
    seen = _out()["filesNotFound"]
    for words in (seen["later"], seen["now"]):
        assert "3 files weren’t found" in words
        assert "disk" in words and "folders" in words


def test_the_example_under_a_lost_folder_is_named_like_that_folder():
    assert _out()["lostRoot"]["lost"]["example"] == "/media/tv"


def test_a_library_read_to_nothing_says_so_and_what_to_check():
    seen = _out()["readNothing"]
    assert "found no films or shows" in seen["words"]
    assert "disk" in seen["words"] and "folders" in seen["words"]
    assert seen["button"] == "Read it again"


def test_a_folder_typed_for_a_library_is_still_there_after_another_row():
    assert _out()["typedFolders"] == {
        "plex": ["/media/movies", "/media/telly"],
        "arr": "/media/telly",
    }


def test_a_library_switched_on_since_the_last_reading_is_offered_to_be_read():
    for seen in _out()["switchedOn"].values():
        assert "hasn’t been read" in seen["words"]
        assert "only new episodes" in seen["words"]
        assert (seen["button"], seen["sent"]) == ("Read it from Plex", 1)


def test_a_move_that_brought_everything_goes_on_to_the_next_part_by_itself():
    seen = _out()["moveEnded"]["clean"]
    assert seen["done"] and seen["done"][0][0] == "library"
    assert "Sonarr" in seen["done"][0][1]
    assert "1,326 titles came over and 2 are still wanted" in seen["done"][0][1]


def test_a_move_that_left_titles_behind_is_read_first_and_has_the_way_on_in_hand():
    seen = _out()["moveEnded"]["leftBehind"]
    assert (seen["done"], seen["stage"], seen["focused"]) == ([], "moved", "Continue")
    assert seen["then"] == [["library", None]]


def test_a_move_of_one_app_stays_to_offer_the_other():
    seen = _out()["moveEnded"]["oneApp"]
    assert (seen["done"], seen["stage"]) == ([], "moved")


def test_a_second_try_takes_the_first_ones_refusal_off_its_field():
    seen = _out()["secondTry"]
    assert (seen["first"], seen["then"]) == ([True, False], [False, True])
    assert seen["address"] == ""
