"""The Plex, TMDB and library parts of setup (static/js/setup/), driven as a person would."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import pytest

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


def test_what_there_is_to_know_of_a_chosen_folder_is_said_and_setup_goes_on():
    seen = _out()["saidOfFolders"]["empty"]
    assert seen == {"told": ["Your library folders are empty now."], "done": 1}


def test_a_folder_to_be_seen_to_stays_in_its_row_until_gone_on_from():
    seen = _out()["saidOfFolders"]["faulty"]
    assert (seen["told"], seen["done"], seen["after"]) == ([], 0, 1)
    assert "/media/films isn’t connected" in seen["shown"]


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


def test_every_paste_of_a_token_is_checked_however_long_the_one_before_it():
    assert _out()["pastedOver"] == {"first": 1, "over": 2, "untold": 3, "again": 4, "typed": 4}


def test_a_token_pasted_while_another_is_checked_is_checked_too_and_it_counts():
    took = {"invalid": False, "said": "TMDB accepts it.", "left": "", "done": 1, "reread": False}
    seen = _out()["pastedWhileChecking"]
    assert seen["refused"] == {"checked": ["old", "new"], "saved": ["new"], **took}
    assert seen["taken"] == {"checked": ["old", "new"], "saved": ["new"], **took}
    # The first was saved before its answer was found stale: what is saved is read again.
    assert seen["saving"] == {"checked": ["old", "new"], "saved": ["old", "new"], **took} | {
        "reread": True
    }


def test_the_same_tmdb_token_pasted_twice_or_a_stray_key_keeps_the_good_answer():
    seen = _out()["pastedWhileChecking"]
    for case in ("twice", "key"):
        assert seen[case]["checked"] == ["old"], case
        assert seen[case]["saved"] == ["old"], case
        assert (seen[case]["left"], seen[case]["done"]) == ("", 1), case


def test_a_click_into_the_field_during_a_check_does_not_join_two_tokens():
    assert _out()["touchedWhileChecking"]["clicked"] == {"checked": ["old", "new"], "left": ""}


def test_a_token_typed_right_during_a_check_is_not_put_back_to_the_refused_one():
    seen = _out()["touchedWhileChecking"]["corrected"]
    assert seen == {"checked": ["old"], "left": "new"}


def test_a_stray_key_during_a_check_that_fails_does_not_take_the_token_s_place():
    assert _out()["touchedWhileChecking"]["key"] == {"checked": ["old"], "left": "old"}


def test_a_token_typed_by_hand_is_checked_only_once_entered():
    assert _out()["typedToken"] == {"typing": 0, "entered": 1}


def test_the_library_part_opens_at_what_the_job_or_else_the_saved_state_says():
    assert _out()["whereItOpens"] == {
        "connecting": "moving",
        "folderNotFound": "folders",
        "moving": "moving",
        "moved": "moved",
        "adopting": "adopting",
        "cancelledHalfway": "ask",
        "aDayLaterMoved": "moved",
        "readStillOwed": "unread",
        "empty": "empty",
        "onlyAScan": "ask",
        "elsewhere": "elsewhere",
        "moveClosed": "unread",
    }


def test_an_import_starts_with_the_address_and_key_typed_and_is_followed():
    started = _out()["refusedKey"]["started"]
    films = {"url": "http://192.168.1.20:8000/settings/general", "key": "key-one"}
    series = {"url": "http://192.168.1.20:8001", "key": "key-two"}
    assert started == {"sent": [{"apps": [films, series]}], "stage": "moving"}


def test_a_refused_key_brings_back_all_that_was_typed_with_the_reason_under_that_key():
    refused = _out()["refusedKey"]["refused"]
    typed = ["192.168.1.20:8000/settings/general", "key-one", "192.168.1.20:8001", "key-two"]
    assert (refused["stage"], refused["typed"]) == ("form", typed)
    assert refused["invalid"] == [False, True]
    assert "key was refused" in refused["why"]


def test_the_keys_are_never_stored_and_leave_the_page_once_the_library_has_come():
    seen = _out()["refusedKey"]
    assert (seen["came"], seen["after"], seen["stored"]) == (True, [""] * 4, [])


def test_what_stayed_can_be_brought_over_again_with_the_address_and_key_still_there():
    assert _out()["refusedKey"]["some"] == {"stage": "moved", "keyLeft": "key-three"}


def test_a_folder_that_is_not_found_can_be_looked_for_again_or_named():
    seen = _out()["lostRoot"]
    assert (seen["lost"]["stage"], seen["lost"]["asked"]) == ("folders", 1)
    assert "/srv/tv" in seen["lost"]["words"] and "disk" in seen["lost"]["words"]
    assert seen["lookedAgain"] == [{"folders": []}]
    assert seen["relative"] == {"invalid": True, "sent": 1}
    place = {"path": "/srv/tv", "app": "sonarr", "here": "/media/telly"}
    assert seen["sent"] == {"folders": [place]}


def test_two_folders_of_one_name_are_told_apart_by_what_is_in_them():
    seen = _out()["sameName"]
    assert seen["lines"] == [
        ["/media", "Your series"],
        ["/media", "Your films"],
        ["D:\\Films", "Your films"],
    ]
    assert seen["examples"] == ["/media/tv", "/media/films", "/media/films"]
    assert [tuple(place.values()) for place in seen["sent"]["folders"]] == [
        ("/media", "sonarr", "/lib/shows"),
        ("/media", "radarr", "/lib/films"),
        ("D:\\Films", "radarr", "/lib/more"),
    ]


def test_a_place_that_does_not_hold_the_files_comes_back_as_typed_and_says_so():
    assert _out()["refusedFolder"] == {
        "during": "moving",
        "stage": "folders",
        "typed": "/media/telly",
        "invalid": True,
        "fields": 1,
    }


def test_a_stopped_move_waits_for_the_job_to_end_and_offers_the_import_again():
    seen = _out()["stopped"]
    assert seen["at"] == "412 of 1,326"
    assert (seen["cancels"], seen["waiting"], seen["stage"]) == (1, "moving", "ask")
    for words in (seen["words"], seen["later"]):
        assert "The import was stopped" in words and "What came is kept" in words


def test_a_move_whose_app_hangs_is_left_at_once_for_the_form():
    assert _out()["stopped"]["whileItHangs"] == "form"


def test_a_restart_during_a_move_is_told_with_what_is_kept_and_how_to_get_the_rest():
    seen = _out()["restarted"]
    assert seen["watched"][0] == "ask"
    for words in (seen["watched"][1], seen["later"]):
        assert "restarted during the import" in words and "What came is kept" in words
    assert "restarted" not in seen["plain"]


def test_after_a_restart_titles_that_stayed_behind_are_still_said():
    seen = _out()["restarted"]
    assert "3 films or series couldn’t be brought in: TMDB isn’t connected" in seen["left"]
    assert "2 films or series didn’t come over completely." in seen["left"]
    assert "Bring it over again" in seen["again"]


def test_a_move_an_app_broke_off_says_what_came_over_and_how_to_get_the_rest():
    assert _out()["brokeOff"] == {
        "head": "Your series app stopped answering",
        "said": "The series app could not be reached (ConnectionError) after 3 tries."
        " What came in stays. Try again to add the rest.",
    }


def test_a_move_that_still_holds_its_keys_is_tried_again_without_asking_for_them():
    assert _out()["heldKeys"] == {
        "sent": [{"folders": []}],
        "started": 0,
        "stage": "moving",
        "keyFields": 0,
    }


def test_what_may_still_come_is_offered_where_the_library_is_shown():
    seen = _out()["moreToCome"]
    assert "Read it again" in seen["unfound"]
    assert "Read it again" in seen["unfoundAfterAMove"]


def test_another_plex_server_is_said_before_its_libraries_are_saved():
    words = _out()["otherServer"]
    assert "This is another Plex server" in words
    assert "Saving forgets the old one’s ticks, folders and cleanup limits." in words


def test_what_did_not_come_over_is_counted():
    seen = _out()["leftBehind"]
    assert seen["title"] == "Brought in"
    assert "3 films or series couldn’t be brought in" in seen["words"]
    assert "switch" not in seen["words"]
    assert seen["other"] == ["Bring it over again", "Bring in your series too"]


def test_a_move_that_brought_nothing_says_so_and_why_and_offers_another_address():
    seen = _out()["whatStayed"]["nothing"]
    assert seen["title"] == "Nothing came over"
    assert (
        "5 films or series couldn’t be brought in: mediaman couldn’t match them in TMDB."
        in (seen["after"])
    )
    assert "switch off" not in seen["after"]
    assert "Try another address" in seen["after"]
    assert _out()["whatStayed"]["otherAddress"] == "form"


def test_a_move_that_left_some_behind_does_not_advise_switching_the_app_off():
    seen = _out()["whatStayed"]["some"]
    assert seen["title"] == "Brought in"
    assert "2 films or series couldn’t be brought in" in seen["after"]
    assert "switch off" not in seen["after"]


def test_a_move_that_brought_everything_says_the_app_it_came_from_can_go():
    seen = _out()["whatStayed"]["all"]
    assert "brought in:" not in seen["after"] and "another address" not in seen["after"]
    assert (
        "Your series are in mediaman. You can switch off the app they came from." in seen["after"]
    )


def test_the_password_box_for_a_press_that_saves_nothing_does_not_offer_to_save():
    asked = _out()["askedFor"]
    assert set(asked) == {"bring", "signIn"}
    for words in asked.values():
        assert words["descText"]
        assert "save" not in words["confirmLabel"].lower()
        assert "credential" not in words["descText"]


def test_without_another_app_the_reading_of_plex_starts_and_the_row_shuts():
    seen = _out()["noOldApps"]
    assert seen == {"sent": [{}], "done": [["library", None]]}


def test_plex_is_not_read_before_its_libraries_have_folders():
    seen = _out()["plexNotReady"]
    assert seen["disabled"] is True
    assert "folders first" in seen["words"]


def test_a_reading_with_titles_left_over_offers_to_read_again():
    assert _out()["stillOwed"]["button"] == "Read it again"


def test_reading_again_says_a_refusal_in_the_servers_words_and_is_held_while_it_works():
    seen = _out()["stillOwed"]
    assert seen["refused"] == "Plex is not connected."
    assert seen["sent"] == 2
    assert seen["working"] == ["Starting…", True]


def test_with_nothing_read_no_reading_and_no_new_episodes_are_claimed():
    words = _out()["oneOfEach"]["words"]
    assert "has read your Plex library" not in words
    assert "New episodes" not in words


def test_a_reading_that_took_everything_in_says_it_is_not_fetched_again():
    assert (
        "mediaman knows your 28 films and 2 shows. Nothing you have is fetched again."
        " New episodes come by themselves."
    ) in _out()["plexRead"]["all"]


def test_a_reading_that_left_titles_out_says_how_many_and_why_and_claims_only_the_rest():
    words = _out()["plexRead"]["some"]
    assert "10 films or series couldn’t be taken in: mediaman couldn’t match them in TMDB." in words
    assert "Nothing it took in is fetched again." in words
    assert "Nothing you have" not in words and "New episodes" not in words


def test_a_reading_that_could_take_nothing_in_does_not_say_plex_holds_nothing():
    words = _out()["plexRead"]["everything"]
    assert "10 films or series couldn’t be taken in" in words
    assert "found no films" not in words and "What to check" not in words
    assert "fetched" not in words


def test_a_library_left_out_is_not_counted_as_a_film_or_series():
    words = _out()["plexRead"]["library"]
    assert (
        "1 film or series couldn’t be taken in: mediaman couldn’t find or use its files." in words
    )
    assert "1 Plex library couldn’t be taken in" in words


@pytest.mark.parametrize("name", ["owed", "noneRead"])
def test_a_reading_that_could_not_read_everything_yet_says_so(name):
    words = _out()["plexRead"][name]
    assert "Not everything could be read yet." in words
    assert "Nothing you have" not in words and "New episodes" not in words
    assert "has read your Plex library" not in words and "found no films" not in words


def test_a_library_still_owed_is_not_said_to_be_wholly_unread():
    assert "hasn’t read all of your Plex library" in _out()["oneOfEach"]["later"]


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


def test_an_empty_plex_is_nothing_to_put_right_and_files_that_are_not_here_are():
    empty, amiss = _out()["readNothing"]["empty"], _out()["readNothing"]["filesNotHere"]
    assert "empty for now" in empty["words"]
    assert (empty["warns"], empty["main"]) == (0, "Continue")
    assert "found none of the films or shows" in amiss["words"]
    assert "disk" in amiss["words"] and "folders" in amiss["words"]
    assert (amiss["warns"], amiss["main"]) == (1, "Read it again")
    none_taken = _out()["readNothing"]["noneTaken"]
    assert "38 films or series couldn’t be taken in" in none_taken and "empty" not in none_taken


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
    note = seen["done"][0][1]
    assert note.startswith("Your films and series are in mediaman")
    assert "You can switch off the apps they came from." in note
    assert "2 titles are still wanted" in note


def test_a_move_speaks_only_of_what_it_brought_not_of_what_an_earlier_one_did():
    seen = _out()["moveEnded"]["filmsAfterSeries"]
    assert seen["done"][0][1] == (
        "Your films are in mediaman. You can switch off the app they came from."
    )


def test_a_move_that_found_nothing_to_bring_stays_and_advises_nothing():
    seen = _out()["moveEnded"]["nothingThere"]
    assert (seen["done"], seen["stage"]) == ([], "moved")
    assert "nothing to bring in" in seen["words"] and "switch off" not in seen["words"]


@pytest.mark.parametrize("name", ["leftBehind", "partly"])
def test_a_move_that_left_something_behind_stays_to_say_so(name):
    seen = _out()["moveEnded"][name]
    assert (seen["done"], seen["stage"]) == ([], "moved")


def test_a_move_of_one_app_stays_to_offer_the_other():
    seen = _out()["moveEnded"]["oneApp"]
    assert (seen["done"], seen["stage"]) == ([], "moved")


def test_a_second_try_takes_the_first_ones_refusal_off_its_field():
    seen = _out()["secondTry"]
    assert (seen["first"], seen["then"]) == ([True, False], [False, True])
    assert seen["address"] == ""
