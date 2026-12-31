"""The Libraries page of the panel: what it sends when something is changed, what it leaves alone,
and what it says a change of rules does."""

from __future__ import annotations

import json
import re
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

PAGE = Path(__file__).parent / "js" / "panel_libraries_page_harness.js"
PURE = Path(__file__).parent / "js" / "panel_libraries_effect_harness.js"

_pure = partial(run_harness, PURE)


def _page(scenario: str, **args: Any) -> Any:
    return run_harness(PAGE, scenario, json.dumps(args))


def test_each_library_shows_its_own_titles_though_two_hold_films() -> None:
    got = _page("twoFilms")

    (films, film_posters), (documentaries, documentary_posters) = got["rows"]
    assert "26 films" in films and "1 film" in documentaries and "26" not in documentaries
    assert film_posters == ["/api/poster/11?w=300", "/api/poster/12?w=300"]
    assert documentary_posters == got["strip"] == ["/api/poster/41?w=300"]
    assert got["heading"] == "1 film"


def test_the_titles_to_choose_from_are_listed_before_anything_is_typed() -> None:
    got = _page("choose")

    assert got["first"] == ["tmdb-movie-1", "tmdb-movie-2"]
    assert got["then"] == ["tmdb-movie-1", "tmdb-movie-2", "tmdb-movie-3"]
    assert got["left"] is False
    assert got["stood"] == ["Amber", "Basalt"]
    assert got["asked"] == [
        "/api/engine/quality-files/titles?q=&offset=0",
        "/api/engine/quality-files/titles?q=&offset=2",
    ]


def test_the_size_of_a_copy_is_said_an_episode() -> None:
    got = _page("episodeSize")

    assert " an episode" in got and " a episode" not in got


def test_a_change_of_language_sends_the_language_alone_and_undo_puts_it_back() -> None:
    got = _page("language")

    assert got["sent"] == [
        {"profiles": [{"key": "7", "preferred_language": "fr"}], "libraries": []}
    ]
    assert got["after"] == [
        {"profiles": [{"key": "7", "preferred_language": "de"}], "libraries": []}
    ]
    rules = got["rules"]
    assert (rules["refused_terms"], rules["max_mb_per_min"], rules["min_quality"]) == (
        ["hardsub", "cam"],
        90,
        "DVD",
    )


def test_an_older_undo_leaves_a_later_change_alone() -> None:
    got = _page("olderUndo")

    assert len(got["sent"]) == 2
    assert "changed since" in got["said"]


def test_opening_pages_and_leaving_them_stores_nothing_and_no_set_up_travels_along() -> None:
    got = _page("opening")

    assert got["sent"] == [
        {"profiles": [{"key": "7", "preferred_language": "fr"}], "libraries": []}
    ]
    assert got["puts"] == 0


def test_rules_that_match_no_step_are_your_own_until_one_is_picked() -> None:
    got = _page("step", pick="4K")

    assert got["on"] == []
    assert got["sub"].startswith("Your own. 4K untouched at most")
    assert got["sent"] == [
        {
            "profiles": [
                {
                    "key": "7",
                    "min_quality": "WEBDL-1080p",
                    "cutoff_quality": "Bluray-2160p",
                    "max_quality": "Bluray-2160p",
                }
            ],
            "libraries": [],
        }
    ]


def test_a_refused_change_goes_back_to_what_is_saved_and_says_why() -> None:
    got = _page("refused")

    assert got["shown"] == "de"
    assert got["toasts"] == [["That rule is not possible.", True]]


def test_a_size_that_cannot_be_stored_does_not_hold_up_what_is_changed_later() -> None:
    got = _page("left")

    assert got["refused"] == 0
    assert got["sent"] == [
        {"profiles": [{"key": "7", "preferred_language": "fr"}], "libraries": []}
    ]


def test_a_library_not_set_up_is_set_up_only_on_asking_and_has_no_undo() -> None:
    got = _page("setUp")

    assert got["before"] == 0 and got["undo"] is False
    (sent,) = got["sent"]
    assert sent["libraries"] == [
        {
            "plex_library_id": "2",
            "kind": "tv",
            "profile": "new-1",
            "root_folder_id": None,
            "new_folder": "/media/tv",
        }
    ]
    assert sent["profiles"][0]["for_library"] == "2"


def test_everything_that_changes_something_on_a_library_s_page_is_marked() -> None:
    assert _page("offline") == []


def test_a_title_s_quality_is_picked_from_its_menu_and_looking_at_its_rules_stores_nothing() -> (
    None
):
    got = _page("title")

    assert got["unasked"] == 0
    assert got["items"] == ["Small", "Full HD", "4K", "Best", "Use the library’s", "Finer rules"]
    assert [p["key"] for p in got["sent"][0]["profiles"]] == ["8"]
    assert got["row"].endswith("4K")


def test_with_downloads_off_only_the_libraries_their_folders_and_the_sync_are_there() -> None:
    got = _page("off")

    assert got["asked"] == 0
    assert got["titles"] == ["Films", "Folder", "TV", "Folder", "Library sync"]
    assert got["switches"] == 2


def test_the_sync_interval_is_saved_when_it_is_chosen() -> None:
    assert _page("interval") == [{"library_sync_interval": "60"}]


def test_a_sync_that_could_not_read_a_library_names_it() -> None:
    got = _page("syncNow", sync={"synced": 2, "errors": 2, "unread": ["Films"], "gone": 1})

    (message,) = got["toasts"]
    assert message.startswith("Synced 2 items. Couldn’t sync Films, so it stays as it was.")
    assert "Plex no longer lists 1 of the libraries you ticked." in message


def test_a_folder_that_takes_no_writing_can_be_tried_again_on_any_of_the_librarys_disks() -> None:
    got = _page(
        "folderNotes",
        roots=[
            {},
            {
                "id": 2,
                "path": "/disks/b/films",
                "libraries": [],
                "plex_library_id": "1",
                "unmarked": True,
            },
        ],
        press="Try again",
        refused="It can’t be written to.",
    )

    assert got["said"] == [
        "mediaman can’t write to its films folder Check the permissions of /disks/b/films, then try again.Try again"
    ]
    assert got["connected"] == ["/api/engine/roots/2/connected"]
    assert got["saved"] == [] and got["errors"] == ["It can’t be written to."]


def test_an_emptied_folder_is_used_as_it_is_by_naming_it_once_more() -> None:
    got = _page("folderNotes", roots=[{"away": True}], press="Use it as it is")

    assert got["said"][0].startswith("Its films folder is empty If its disk isn’t connected, wait")
    assert got["saved"] == [
        {"profiles": [], "libraries": [{"plex_library_id": "1", "root_folder_id": 1}]}
    ]


@pytest.mark.parametrize(
    "roots",
    [
        # Another disk's folder is one the save can't name.
        [
            {},
            {
                "id": 2,
                "path": "/disks/b/films",
                "libraries": [],
                "plex_library_id": "1",
                "away": True,
            },
        ],
        [{"free_bytes": 0, "deletable": "no"}],
    ],
)
def test_nothing_else_about_a_folder_is_noted_on_a_librarys_page(roots) -> None:
    assert _page("folderNotes", roots=roots)["said"] == []


def test_a_librarys_only_folder_that_is_missing_is_named_and_looked_for_again() -> None:
    got = _page(
        "folderNotes",
        roots=[{"away": True, "exists": False}],
        press="Look again",
        moved="/media/movies",
    )

    (note,) = got["said"]
    assert note.startswith("Its films folder can’t be found /media/films.") and "in Plex" in note
    assert got["connected"] == ["/api/engine/roots/1/connected"]
    assert got["toasts"] == ["mediaman uses /media/movies now."] and got["after"] == []


def test_a_folder_missing_from_one_of_several_disks_that_is_there_is_looked_for_again() -> None:
    several = {"shared": True, "disks": 2, "on": None}
    second = {"id": 2, "path": "/disks/b/films", "libraries": [], "plex_library_id": "1"}
    got = _page(
        "folderNotes",
        roots=[{}, {**second, "away": True, "exists": False, "lost": True}],
        served=several,
        press="Look again",
    )

    (note,) = got["said"]
    assert "/disks/b/films. Its disk is connected." in note
    assert got["connected"] == ["/api/engine/roots/2/connected"]


@pytest.mark.parametrize("exists", [True, False])
def test_a_library_on_several_disks_leaves_a_disk_that_may_be_away_to_disk_space(exists) -> None:
    several = {"shared": True, "disks": 2, "on": None}
    got = _page("folderNotes", roots=[{"away": True, "exists": exists}], served=several)

    assert got["said"] == []


@pytest.mark.parametrize(
    ("served", "disks", "lead", "link", "picks"),
    [
        (
            {"shared": True, "disks": 4, "on": None, "bytes": 8 * 2**40},
            4,
            "8 TB across 4 disks. mediaman picks the disk for each film. See them",
            "See them",
            True,
        ),
        (
            {"shared": False, "disks": 1, "on": "Media", "bytes": 8 * 2**40},
            2,
            "8 TB on Media. See it",
            "See it",
            False,
        ),
        (
            {"shared": False, "disks": 1, "on": "Media", "bytes": 8 * 2**40},
            1,
            "1 TB on a 4 TB disk. See what is on it",
            "See what is on it",
            False,
        ),
    ],
)
def test_a_library_says_where_its_files_are_by_how_many_disks_there_are(
    served, disks, lead, link, picks
) -> None:
    got = _page("where", served=served, disks=disks)

    assert got["lead"] == lead and got["link"] == "storage/films"
    assert got["under"].startswith("mediaman picks the disk for each title.") is picks


def test_ticking_a_library_with_no_known_folder_leaves_its_set_up_to_the_server() -> None:
    got = _page("ticked", made=True)

    assert got["before"] == {"quality": False, "notes": []}
    assert got["after"] == {"quality": True, "notes": []}
    assert got["puts"] == [["1"]] and got["saved"] == []


def test_a_ticked_library_the_server_found_no_folder_for_says_what_to_check() -> None:
    got = _page("ticked", made=False)

    (note,) = got["after"]["notes"]
    assert "Plex keeps it in /media/films" in note and got["asked"] and got["saved"] == []
    # The folder may well be there, and refused.
    assert "mediaman finds no folder it can use for it" in note


def test_a_library_whose_folder_is_not_found_is_set_up_once_it_is_said_where_it_is() -> None:
    got = _page("ticked", made=False, typed="/srv/films")

    (sent,) = got["saved"]
    assert [lib["new_folder"] for lib in sent["libraries"]] == ["/srv/films"]
    assert got["after"] == {"quality": True, "notes": []}


def test_a_folder_that_is_refused_can_be_typed_again_and_is_answered_with_the_reason() -> None:
    got = _page("typedWrong", refused="/media holds /media/tv.")

    assert got["offered"] == "/media/tv"
    assert got["errors"] == ["/media holds /media/tv."]
    assert got["left"] == {"field": "/media", "notes": 1}
    assert got["sent"] == ["/media", "/srv/tv"] and got["after"]


def test_a_set_up_the_server_made_on_the_tick_is_not_written_over_by_the_one_offered() -> None:
    got = _page("tickedOverOffer")

    assert got["notes"] == []
    (sent,) = got["saved"]
    assert sent["libraries"] == []
    assert sent["profiles"] == [{"key": "7", "preferred_language": "fr"}]


def test_every_pair_of_folder_names_can_be_changed_removed_and_one_added() -> None:
    got = _page("pairs")

    assert got["shown"] == ["/dl/films", "/data/films", "/dl/tv", "/data/tv"]
    assert got["removed"] == ["/api/engine/path-mappings/2"]
    assert got["focus"] == "In NZBGet, for the new pair"
    assert [(p["remote_prefix"], p["local_prefix"]) for p in got["sent"]] == [
        ("/dl/films", "/data/movies"),
        ("/dl/tv", "/data/tv"),
        ("/dl/anime", "/data/anime"),
    ]


def test_the_undo_of_a_removed_pair_leaves_a_later_one_for_that_folder() -> None:
    got = _page("removedPair")

    assert got["sent"] == []
    assert got["said"] == "Nothing to undo: it has been changed since."
    assert "/data/shows" in got["shown"]


def test_a_finished_folder_that_cannot_be_found_is_asked_for() -> None:
    got = _page("unfound")

    assert got["row"] is True
    assert got["sent"] == [
        {"client_id": 1, "remote_prefix": "/dl/complete", "local_prefix": "/data/complete"}
    ]


def test_a_copy_not_taken_can_be_allowed_and_taken_back() -> None:
    got = _page("notTaken")

    assert "1 title is missing" in got["row"]
    assert [p["ref"] for p in got["allowed"]] == ["tmdb-movie-9"]
    assert got["undone"] == [{"ref": "tmdb-movie-9"}]


def test_eight_titles_show_until_all_are_asked_for_and_the_keyboard_keeps_its_place() -> None:
    got = _page("titles")

    assert (got["first"], got["all"], got["after"]) == (8, 10, "tmdb-movie-9")
    # What leads to a page says so, for the way back to it.
    assert got["ways"] == ["settings/libraries/title-movie-1", "settings/libraries/library-1"]
    assert got["kept"] == "tmdb-movie-1"
    assert got["typing"] is True


def test_a_raised_goal_is_said_as_a_range_from_the_smallest_to_the_largest_copy() -> None:
    got = _pure("raisedGoal")

    assert got["fullHd"]["newly"] == 2600
    assert "between 2 TB less and 3 TB more" in got["fullHd"]["words"]
    assert "5.8 to 16 TB more" in got["uhd"]["words"]


def test_shared_rules_count_every_library_and_no_title_with_rules_of_its_own() -> None:
    got = _pure("sharedRules")

    assert got["newly"] == 15
    assert sorted(got["libraries"]) == ["1", "2"]


def test_files_already_waiting_for_better_copies_count_when_the_goal_moves_further() -> None:
    got = _pure("stillWaiting")

    assert got["newly"] == 0 and got["waiting"] == 100
    assert got["low"] > 0
    assert "Nothing you have is deleted" not in got["words"]


def test_with_upgrades_off_only_what_is_below_the_lowest_is_replaced() -> None:
    got = _pure("upgradesOff")

    assert got["off"]["newly"] == 10
    assert got["goodEnough"]["done"] == 10
    assert "Nothing you have is deleted" in got["goodEnough"]["words"]


def test_a_refused_untouched_copy_is_neither_counted_nor_sized() -> None:
    got = _pure("refusedUntouched")

    assert got["refused"]["newly"] == 0 and got["refused"]["high"] == 0
    assert got["allowed"]["newly"] == 10 and got["allowed"]["low"] > 0


def test_a_size_limit_bounds_what_a_better_copy_can_take() -> None:
    got = _pure("sizeLimit")

    # 100 episodes of 45 minutes at no more than 40 MB a minute, less the 100 GiB they take now.
    assert got["high"] == 100 * 45 * 40 * 1024**2 - 100 * 1024**3


def test_copies_in_another_language_that_may_now_be_replaced_are_never_said_to_stay() -> None:
    for got in _pure("languageSwap").values():
        assert got["language"] is True
        assert "another language" in got["words"]
        assert "Nothing you have is deleted" not in got["words"]


def test_a_change_that_cannot_be_worked_out_never_reads_as_harmless() -> None:
    words = _pure("unknownBound")["words"]

    assert "can’t work out" in words
    assert "Nothing you have is deleted" not in words


def test_a_disk_runs_short_when_folders_on_it_need_more_together_or_cannot_be_read() -> None:
    got = _pure("disks")

    assert got["apart"] is None and got["nothingMore"] is None
    assert got["oneDisk"] == {"library": "2", "free": 8 * 1024**3}
    assert got["unread"] == {"library": "1", "free": None}


def test_a_step_moves_the_range_and_leaves_refused_words_and_exact_qualities() -> None:
    got = _pure("quickChoice")

    assert got["hd"] == {"min_quality": "HDTV-720p"}
    assert got["lowered"] == {"cutoff_quality": "DVDSCR"}
    assert got["untouchedEnds"] == {}
    assert got["raised"] == {"cutoff_quality": "Bluray-1080p", "max_quality": "Bluray-1080p"}


def test_an_imported_size_is_not_rounded_until_another_is_typed() -> None:
    got = _pure("sizes")

    assert got["retyped"] == 341.33333
    assert got["typed"] == pytest.approx(349.8667)
    assert got["cleared"] is None


def test_a_size_that_is_no_size_keeps_the_limit_there_was_and_says_so() -> None:
    got = _page("typedSize")

    assert got["lots"]["limit"] == 100
    assert got["lots"]["note"][0].startswith("Largest file: that isn’t a size")
    assert got["0,5"] == {"limit": 0.5 * 1024 / 120, "note": []}
    assert got["cleared"] == {"limit": None, "note": []}


def test_each_library_s_row_says_only_what_a_person_has_to_do_about_its_folder() -> None:
    assert _page("troubles") == [
        "Your own",
        "Its films folder can’t be found",
        "mediaman can’t write to its films folder",
        "Its films folder is empty",
        "Your own",
        "Your own",
    ]


def test_a_title_s_own_changes_go_into_its_new_rules_and_are_no_longer_laid_over_them() -> None:
    got = _page("overridden")

    assert got["rules"]["dolby_vision_allowed"] is True
    assert got["rules"]["max_quality"] == "Bluray-2160p"
    assert [(sent["overrides"], sent["profile_id"] > 100) for sent in got["given"]] == [({}, True)]


def test_a_title_goes_back_to_what_its_library_gets_and_undo_gives_it_its_own_again() -> None:
    got = _page("takenBack")

    assert got["taken"] == [{"profile_id": None, "overrides": {}}]
    assert got["undone"] == [{"profile_id": 8, "overrides": {"dolby_vision_allowed": True}}]


def test_a_title_given_back_is_not_taken_again_over_a_later_quality() -> None:
    got = _page("takenBack", since=True)

    assert got["undone"] == []
    assert got["said"] == "Nothing to undo: it has been changed since."


def test_new_rules_a_title_did_not_get_are_deleted_and_the_reason_said() -> None:
    got = _page("notGiven")

    assert got["deleted"] == ["/api/engine/quality-files/rules/101"]
    assert got["errors"] == ["That title is gone."]


@pytest.mark.parametrize("told", [True, False])
def test_a_title_given_rules_elsewhere_is_read_before_its_rules_open(told) -> None:
    got = _page("newerRules", told=told)

    assert got["quality"] is told and got["sent"] == 0
    assert ("couldn’t be read" in got["words"]) is not told


def test_a_library_that_leaves_shared_rules_gets_a_copy_and_the_others_keep_theirs() -> None:
    (sent,) = _page("useItsOwn")

    (copy,) = sent["profiles"]
    assert (copy["for_library"], copy["max_quality"]) == ("1", "Remux-2160p")
    assert sent["libraries"] == [{"plex_library_id": "1", "profile": copy["key"]}]


def test_using_the_guessed_folders_sets_up_only_libraries_plex_lists_from_the_stored_ones() -> None:
    assert _page("useGuessed") == [["1", 1], ["2", "/media/shows"]]


def test_a_library_of_another_type_can_be_looked_after_and_has_no_quality() -> None:
    got = _page("otherType")

    assert got == {
        "quality": False,
        "puts": [{"plex_libraries": ["1", "5"], "plex_libraries_base": ["1"]}],
        "saved": [],
    }


@pytest.mark.parametrize(
    ("follow_new", "episodes", "films"), [(False, "all", True), (True, "future", False)]
)
def test_a_library_nobody_chose_for_shows_what_setting_it_up_will_get(
    follow_new, episodes, films
) -> None:
    assert _page("unchosen", followNew=follow_new) == {"episodes": episodes, "films": films}


def test_a_change_made_while_a_save_is_out_is_sent_next_under_the_new_rules_own_id() -> None:
    got = _page("whileSaving")

    assert got["out"] == 1
    assert got["second"] == {
        "profiles": [{"key": "101", "preferred_language": "fr"}],
        "libraries": [],
    }


@pytest.mark.parametrize(
    ("sync", "button", "line", "toasts"),
    [
        ({"synced": 3, "errors": 0}, "Synced", "Synced 3 items from Plex just now.", []),
        (
            {"synced": 0, "errors": 0},
            "0 synced",
            "Last sync: nothing synced.",
            [["Nothing synced. Choose libraries to look after above.", False]],
        ),
        (
            {"fail": 500, "error": "bad", "message": "Plex is away."},
            "Failed",
            "Never deletes anything.",
            [["Plex is away.", True]],
        ),
    ],
)
def test_a_sync_says_how_it_went(sync, button, line, toasts) -> None:
    assert _page("synced", sync=sync) == {"button": button, "line": line, "toasts": toasts}


def test_a_stored_sync_interval_nobody_offers_is_still_the_one_shown() -> None:
    assert _page("storedInterval") == ["Every 45 minutes"]


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, {"line": "No title is missing because of a setting.", "rows": 0, "grouped": False}),
        (8, {"rows": 8, "grouped": False, "search": False}),
        (9, {"rows": 9, "grouped": True, "search": False}),
        (25, {"rows": 6, "grouped": True, "search": True, "all": 25, "found": ["Film 25"]}),
    ],
)
def test_the_copies_not_taken_are_grouped_and_searched_once_there_are_many(count, expected) -> None:
    got = _page("counted", count=count)

    assert expected.items() <= got.items()


def test_titles_kept_out_by_their_own_quality_are_grouped_apart_from_the_library() -> None:
    got = _page("ownQuality")

    assert got["groups"] == [
        ["Films · Only in 4K", "settings/libraries/not-taken/library-1", "9 titles"],
        ["Titles with their own quality · Only “hindi” and “dubbed” copies", None, "2 titles"],
        [
            "Film 10’s own quality · Only in Dolby Vision",
            "settings/libraries/not-taken/title-movie-10",
            "1 title",
        ],
    ]
    assert got["words"] == ["hindi", "dubbed"]
    assert got["said"][-1] == "Film 11 is as before. The copy already found still arrives."


def test_a_saved_pair_of_folders_is_put_right_only_with_a_folder_mediaman_can_find() -> None:
    got = _page("mendPair")

    assert got["relative"]["writes"] == [] and "starting with a slash" in got["relative"]["note"][0]
    assert "can’t find that folder" in got["unfound"][0]
    # Saved in its place; under another name in NZBGet the old one goes once the new one is in.
    assert got["writes"] == ["POST", "POST", "DELETE"]


def test_the_copies_not_taken_are_counted_again_each_time_the_libraries_are_come_to() -> None:
    first, again = _page("countedAgain")

    assert "1 title is missing" in first
    assert "2 titles are missing" in again


def test_with_no_libraries_the_way_to_connect_plex_is_offered() -> None:
    assert _page("noLibraries") == "settings/connections/plex"


def test_try_again_reads_a_title_that_did_not_load() -> None:
    got = _page("retried")

    assert "didn’t load" in got["failed"]
    assert got["asked"] == 2 and got["quality"] is True


def test_a_better_quality_that_does_not_fit_says_how_much_is_left() -> None:
    short = _page("roomFor", free=130 * 2**30)
    fits = _page("roomFor", free=900 * 2**40)

    assert "can be replaced" in fits and "can take" not in fits
    assert short.startswith(fits)
    assert re.fullmatch(r" That can take .+ more, and Films has 130 GB left\.", short[len(fits) :])
