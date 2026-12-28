"""watch/space.js and watch/keep.js run under node against a fake DOM: the storage meter and its
panel, which say what is available, what would be evicted first, and what went."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_space_harness.js"


@cache
def _run(scenario: str) -> Any:
    return run_harness(HARNESS, scenario)


def _plain(scenario: str) -> Any:
    """The answer with its no-break spaces read as spaces, to check a line's words."""
    return json.loads(json.dumps(_run(scenario)).replace("\\u00a0", " "))


def test_available_is_free_above_keep_free_plus_reclaimable_everywhere():
    out = _plain("figures")
    assert out["meter"] == "1.17 TB available"
    assert out["big"] == "1.17 TBavailable of 1.6 TB"
    assert out["line"] == "5 GB spare, plus 1.16 TB reclaimable."
    assert out["stats"] == [
        "Stays404 GBwon’t be evicted",
        "Reclaimable1.16 TBevicted if needed",
        "Free45 GBempty now",
    ]


def test_removed_files_still_on_the_disk_are_said_beside_free():
    assert _plain("leaving")["stats"][2] == "Free45 GB12 GB more on its way"


def test_with_plex_not_set_up_the_pane_sends_an_admin_to_set_it_up():
    assert _run("plexNotSetUp") == {
        "words": "Then this shows how full your disks are.",
        "link": ["Set up Plex", "/setup/plex"],
    }


def test_with_free_space_under_keep_free_the_line_adds_up_to_the_figure():
    assert _run("shortOfKeepFree")["line"] == ("40 GB reclaimable, less 15 GB to reach 20 GB free.")


def test_the_last_eviction_in_the_foot_names_the_keep_free_amount_it_was_made_under():
    out = _run("lastEvictedFoot")
    assert out["stored"] == "Last evicted today at 04:40: Windward, to keep 30 GB free"
    assert out["unknown"] == "Last evicted today at 04:40: Windward, to keep space free"


def test_an_older_date_never_splits_its_day_from_its_month():
    out = _run("olderDates")
    assert out["foot"].startswith("Last evicted on 8\u00a0December: Windward")
    assert out["head"] == "8\u00a0December"


def test_an_evicted_group_names_what_it_was_for_and_the_keep_free_amount_it_was_made_under():
    heads = _run("groupHeads")["heads"]
    assert "· for Quiet Engines" in heads[1]
    assert "· to keep 20 GB free on /media/movies" in heads[0]
    # An older row never recorded the amount: today's setting is not put in its place.
    assert "· to keep space free on /media/tv" in heads[2]


def test_the_foot_states_the_rule_and_the_last_eviction_is_named():
    out = _run("figures")
    assert out["rule"] == "Evicts only when a disk needs room"
    assert out["last"] == "Last evicted today at 04:40: Windward, to keep 20 GB free"


def test_eviction_off_counts_nothing_reclaimable_and_says_what_would_be():
    out = _plain("idle")
    assert out["label"].endswith("45 GB free and 0 GB reclaimable")
    assert out["line"] == "Only what is free now: with automatic eviction off, nothing is evicted."
    assert out["movies"] == "604 GB488 GB would be reclaimable"
    assert out["notice"][0].startswith("Automatic eviction is off.")
    assert out["rule"] == "Automatic eviction is off"
    assert out["room"].endswith("with eviction on")
    assert "trial" not in " ".join([out["line"], *out["notice"], out["rule"]]).lower()


def test_a_library_with_no_folder_is_named_as_never_evicted():
    out = _run("noFolder")
    assert out["one"].startswith("Your film library has no folder set.")
    assert "nothing in it is ever evicted" in out["one"]
    assert out["two"].startswith("2 libraries have no folder set: TV and one more.")


def test_a_plex_server_that_is_another_one_is_said_with_nothing_being_deleted():
    (note,) = _run("otherServer")
    assert note.startswith("mediaman is deleting nothing.")
    assert "Plex is another server." in note


def test_a_stopped_disk_does_not_count_and_is_named():
    out = _run("held")
    assert "/media/tv does not count while eviction is stopped there." in out["line"]
    assert out["room"] == "Reclaimable488 GB701 GB stopped"
    assert out["tv"] == "716 GBeviction stopped"
    assert out["disk"] == "20 GB free · eviction stopped"
    assert "did not rise after Dockside · Season 2 was evicted" in out["before"][0]
    assert "something else may have used it" in out["before"][0]
    assert out["before"][0].endswith("Brightwater · Season 2 is waiting.Check the disk again")


def test_a_stopped_disk_names_only_the_downloads_known_to_wait():
    out = _run("heldWaiting")
    assert "waiting" not in out["none"]
    assert "Brightwater · Season 2 is waiting." in out["one"]
    assert "A, B and 2 more are waiting." in out["many"]


def test_checking_again_says_how_far_free_space_rose_only_when_it_is_known():
    rose = _run("heldThenRose")["after"]
    unknown = _run("held")["after"]
    assert rose == [
        "/media/tv is fine again. Its free space rose by the 11 GB, so eviction carries on there."
    ]
    assert unknown == ["/media/tv is fine again. Eviction carries on there."]


def test_check_the_disk_again_posts_the_disk_and_says_what_came_of_it():
    out = _run("held")
    assert out["posted"] == [["/api/eviction/check-again", {"disk_key": "/media/tv"}]] * 2
    assert out["refused"] == "/media/tv is not stopped any more."
    assert out["after"] == ["/media/tv is fine again. Eviction carries on there."]


def test_a_limit_hold_says_whether_it_goes_on_by_itself_or_waits_for_the_admin():
    out = json.loads(json.dumps(_run("limitWords")).replace("\\u00a0", " "))
    assert "It goes on by itself tomorrow" in out["on"] and "waits until" not in out["on"]
    assert "more than a day" not in out["on"] and "more than the 250 GB" not in out["on"]
    assert "It waits until you allow more" in out["held"] and "by itself" not in out["held"]
    assert "Allow 250 GB more today" in out["on"] and "Allow 250 GB more today" in out["held"]
    # What is left today is told, not the whole day's allowance.
    assert "needs 60 GB there, more than the 12 GB left" in out["on"]
    assert "nothing is left of today’s limit" in out["spent"]
    assert "Only 12 GB of today’s limit is left" in out["short"] and "needs 5 GB" in out["short"]
    assert "more than the 250 GB a day" in out["held"]


def test_a_wait_on_a_disk_held_for_today_does_not_say_nothing_there_is_reclaimable():
    out = _run("waitingWhileHeld").replace("\u00a0", " ")
    assert "is waiting for space" in out and "is reclaimable" not in out


def test_a_wait_says_what_is_kept_on_a_disk_that_has_a_name():
    out = _run("waitingWhileHeld")
    assert "on TV & Anime" in out and "2 shows there are kept." in out


def test_allow_posts_the_disk_and_its_answer_stays_once_the_limit_has_gone():
    out = _run("allow")
    assert "Allow 250 GB more today" in out["before"][0]
    seen = {"day": "2026-12-12", "allowed_bytes": 0, "allow_gb": 250}
    assert out["posted"] == [["/api/eviction/allow", {"disk_key": "/media/tv", "seen": seen}]]
    assert out["after"] == [
        "Allowed 250 GB more today on /media/tv. The Hollow Archive carries on, and room is"
        " made for it as it arrives."
    ]


@pytest.mark.parametrize("scenario", ["allowConfirmed", "allowGivenUp"])
def test_allowing_more_is_confirmed_first_and_the_notice_stays_where_it_is_given_up(scenario):
    out = _run(scenario)
    assert out["asked"] == [{"what": "let deleting go on"}]
    if scenario == "allowGivenUp":
        assert out["posted"] == 0 and out["after"] == out["before"] and out["toasts"] == []
    else:
        assert out["posted"] == 1 and out["after"] != out["before"]


def test_a_limit_allowed_once_is_not_offered_again_by_figures_from_before_the_press():
    out = _plain("allowOutdated")
    assert out["posted"] == 1
    for said in out["said"]:
        assert len(said) == 1 and said[0].startswith("Allowed 250 GB more today"), out


def test_a_refused_allow_shows_how_the_limit_stands_now():
    out = _plain("allowRefused")
    held, free = out["held"], out["free"]
    # drawn from the refusal itself: the figures did not come
    assert held["notices"][0].endswith("Allow 500 GB more today")
    assert held["toasts"] == ["Nothing was allowed."] and held["sent"] == [0, 250]
    assert free["notices"] == ["/media/tv is not held any more. Nothing was allowed."]
    assert free["sent"] == [0]


_ALL = ["evicted", "heaviest", "reclaimable", "stats"]


def test_an_untouched_panel_asks_for_its_lists_only_when_the_figures_changed():
    out = _run("quietPanel")
    assert out["idle"] == out["reading"] == ["stats"]
    assert out["changed"] == _ALL


def test_a_hidden_tab_asks_nothing_and_asks_at_once_when_seen_again():
    out = _run("quietPanel")
    assert (out["hidden"], out["seen"]) == ([], _ALL)


def test_a_list_given_while_newer_ones_were_read_is_asked_for_again():
    out = _run("quietPanel")
    assert (out["behind"], out["caughtUp"]) == (_ALL, ["stats"])


def test_keep_takes_a_title_off_the_line_by_the_admin_route_and_undo_puts_it_back():
    out = _run("keep")
    assert out["kept"]["line"] == ["Fourteen Summers", "Midnight at the Orchard"]
    assert out["kept"]["head"].startswith("1.16 TB in 42 titles")
    assert out["kept"]["toast"] == "Kept Brass Sparrow for 30 days. It will not be evicted."
    assert out["undone"] == out["before"]
    assert out["posts"] == [
        ["FORM", "/api/media/1/keep", {"duration": "30 days", "read_action": "none"}],
        [
            "POST",
            "/api/media/1/unprotect",
            {
                "read": {
                    "action": "protected",
                    "execute_at": "2027-01-11T12:30:00+00:00",
                    "kept_at": "2026-12-12T12:30:00+00:00",
                    "days": 30,
                    "label": "30 days",
                }
            },
        ],
    ]
    assert out["toast"] == "Keep undone for Brass Sparrow."


def test_the_front_of_the_line_is_next_or_evicting_now_where_room_is_made():
    out = _run("line")
    assert out["front"] == "Evicting now"
    assert out["next"] == "NextWatched 3 years ago"
    assert out["more"] == "and 20 more"


def test_nothing_is_next_to_go_on_a_disk_that_is_not_trusted_or_where_eviction_stopped():
    out = _run("nextOnStuckDisks")
    assert out["none"] == {"movies": 1, "tv": 1}
    assert out["untrusted"] == {"movies": 1, "tv": 0}
    assert out["stopped"] == {"movies": 1, "tv": 0}
    # A day's limit only waits for tomorrow: the front is still the next to go then.
    assert out["limit"] == {"movies": 1, "tv": 1}


def test_the_notice_never_breaks_a_line_on_its_dots_or_between_a_size_and_its_unit():
    raw = _run("line")["mid"]["rawNotice"][0]
    assert "11\u00a0GB freed\u00a0\u00b7\u00a0" in raw
    assert " \u00b7 " not in raw
    assert not re.search(r"\d GB", raw)


def test_every_line_joined_by_dots_keeps_each_dot_and_each_size_on_one_line():
    out = _run("dotLines")
    for part, lines in out.items():
        assert lines, part
        for line in lines:
            assert " \u00b7" not in line and "\u00b7 " not in line, (part, line)
            assert not re.search(r"\d (GB|TB|PB)\b", line), (part, line)
    # Each kind of line is there with a dot in it, so none passes for having none.
    for part in (
        "kinds",
        "disks",
        "kindLine",
        "diskLines",
        "rows",
        "evictedHead",
        "evictedRows",
        "groupHeads",
    ):
        assert any("\u00a0\u00b7\u00a0" in line for line in out[part]), (part, out[part])


def test_making_room_moves_its_progress_rows_leave_and_the_evicted_count_rises():
    out = _run("line")
    assert out["mid"]["line"] == ["Dockside · Season 1"]
    assert "Evicted 1 title · 11 GB freed · 41 GB still short" in out["mid"]["notice"][0]
    assert out["mid"]["count"] == "1"
    assert out["rows"][0] == "Dockside · Season 2"
    assert out["countAfter"] == ""


def test_making_room_that_ended_says_what_it_did_in_its_place():
    assert _run("line")["done"] == [
        "Evicted 1 title, 11 GB, for Brightwater · Season 2.Nothing else was touched."
    ]


def test_download_again_goes_queued_downloading_ready_play_and_the_row_leaves():
    out = _run("again")
    assert out["steps"] == [
        "Queued",
        "Downloading 40%",
        "Queued",
        "Ready",
        "Windward is ready to watch.",
        "Play",
        "Play Windward",
    ]
    assert out["asked"] == [["/api/media/redownload", {"title": "Windward", "tmdb_id": 6014}]]
    assert out["toast"] == "Windward is queued."
    assert out["during"] == ["Windward", "Sundial"]
    assert out["after"] == ["Sundial"]
    assert out["followed"] == ["/api/watch/again?movie=6014"]


def test_a_title_that_does_not_come_back_is_asked_after_at_the_usual_pace_in_time():
    out = _run("againLong")
    assert 2000 in out["soon"]
    assert 2000 not in out["late"] and 15000 in out["late"]
    assert out["askedLate"]
    assert out["button"] == "Queued"


def test_a_title_an_admin_deleted_since_the_press_leaves_the_list_unannounced():
    out = _run("againGone")
    assert out["rows"] == ["Sundial"]
    assert out["toast"].startswith("Windward is queued.")
    assert out["askedAfter"] is False


def test_a_refused_download_again_puts_the_button_back_and_says_so():
    assert _run("againRefused") == {"button": "Re-download", "toast": "error"}


def test_however_fast_kinds_are_chosen_the_panel_ends_showing_the_last_one_with_its_link():
    out = _run("fastKindChanges")
    # Through a kind with no link (Other) and back to one with: the link is not lost to the fade.
    assert out["abc"] == {
        "layers": 1,
        "shown": ["tv"],
        "swaps": 0,
        "heavy": 1,
        "link": "See all 15 by size",
        "title": "Heaviest first",
        "fig": "716 GBTV Shows",
    }
    assert out["aba"]["link"] == "See all 35 by size"
    assert out["aba"]["shown"] == ["movie"]
    # Open, back and open again before anything has ended: one layer, the last kind's.
    assert out["inBackIn"]["layers"] == 1
    assert out["inBackIn"]["shown"] == ["tv"]
    assert out["inBackIn"]["link"] == "See all 15 by size"


def test_a_figure_that_a_count_wrote_is_rolled_over_even_to_what_it_said_before():
    out = _run("countedFigure")
    assert out["counted"] == "120 GB"
    assert out["stays"] == "116 GB"


def test_a_kind_chosen_while_figures_roll_takes_the_going_one_away_so_two_never_go_at_once():
    out = _plain("closeFigures")
    whole = "1.17 TBavailable of 1.6 TB"
    for (coming, going), shown in zip(
        [
            ("128 GBAnime", "604 GBMovies"),
            ("716 GBTV Shows", "128 GBAnime"),
            ("145 GBOther", "716 GBTV Shows"),
        ],
        out["seen"],
        strict=True,
    ):
        assert len(shown) == 3, shown
        assert shown[0].startswith(whole)
        assert shown[1].startswith(coming) and shown[2].startswith(going), shown
    assert len(out["end"]) == 2 and out["end"][1].startswith("145 GBOther")


_SUNDIAL = {"1": {"season": None, "bytes": 40 * 1024**3}}
_ASKS = [
    "Delete Sundial?",
    "This deletes the film and its 40 GB of files. It can’t be undone.",
    "Delete",
    "danger",
]
_PLAYING_CONFIRM = [
    "Playing now",
    "Sundial is playing now. Delete it anyway?",
    "Delete anyway",
    "danger",
]
_PASSWORD_WORDS = {"what": "delete Sundial"}


def test_the_question_before_a_delete_names_what_the_library_holds_and_only_that_is_deleted():
    out = _plain("deleteAsksWhatIsThereNow")
    assert out["waiting"] == [1, 0, ["/api/dashboard/delete-question?show=40"]]
    assert out["asked"] == [
        "This deletes all 3 seasons of the show and their 30 GB of files. It can’t be undone."
    ]
    ((_, url, body),) = out["posts"]
    assert url == "/api/media/11/delete"
    assert (body["seasons"], body["whole_show"]) == (["12", "13"], True)
    assert body["shown"]["13"] == {"season": 3, "bytes": 10 * 1024**3}


def test_a_yes_deletes_what_was_named_though_the_row_was_drawn_again_meanwhile():
    out = _run("deleteConfirmedAfterTheRowWasDrawnAgain")
    assert out["redrawn"] is True
    assert out["posts"] == [["/api/media/11/delete", ["12"], ["11", "12"]]]
    assert out["toasts"] == ["Deleted Dockside."]


@pytest.mark.parametrize(
    ("scenario", "said"),
    [
        ("deleteQuestionFails", "Couldn’t check it. Try again."),
        ("deleteQuestionLate", "Couldn’t check it. Try again."),
        ("deleteQuestionGone", "No longer in the library"),
    ],
)
def test_with_nothing_to_ask_about_the_row_says_why_and_nothing_is_deleted(scenario, said):
    out = _plain(scenario)
    assert out["row"] == f"Not deleted{said}"
    assert (out["dimmed"], out["asked"], out["posts"]) == (0, 0, 0)


def test_lists_whose_first_reading_is_under_way_load_on_and_fill_when_it_ends():
    out = _run("listsStillBeingRead")
    assert out["during"] == [False, False, 0, 0]
    assert out["after"] == [False, False, 3, 1]


def test_lists_whose_reading_failed_say_they_could_not_be_loaded():
    assert _run("listsNotRead")["during"][:2] == [True, True]


def test_the_meter_waits_on_a_first_reading_under_way_and_asks_again_soon():
    out = _plain("firstReadingUnderWay")
    assert out["during"] == ["true", False]
    assert "available" in out["after"]


def test_a_refresh_cut_off_by_leaving_the_tab_is_asked_again_when_it_is_seen():
    assert _run("refreshCutOff") == ["Fourteen Summers", "Midnight at the Orchard"]


def test_a_delete_the_server_wants_the_password_for_asks_for_it_and_goes_on_when_it_is_given():
    out = _run("deleteAsksForThePassword")
    assert out["prompts"] == [_PASSWORD_WORDS]
    assert [c[1] for c in out["posts"]] == ["/api/media/1/delete"] * 2
    assert out["toasts"] == ["Deleted Sundial."]


def test_a_delete_with_no_password_prompt_on_the_page_is_posted_plainly():
    out = _run("deleteWithNoPasswordPrompt")
    assert out["posts"] == [["POST", "/api/media/1/delete", {"shown": _SUNDIAL}]]
    assert out["toasts"] == ["Deleted Sundial."]


def test_a_title_that_is_playing_is_deleted_only_after_a_second_yes_and_then_says_so():
    out = _plain("deleteAsksAgainWhenPlaying")
    assert out["asked"] == [_ASKS, _PLAYING_CONFIRM]
    assert [c[2] for c in out["posts"]] == [
        {"shown": _SUNDIAL},
        {"shown": _SUNDIAL, "even_if_playing": True},
    ]
    assert out["toasts"] == ["Deleted Sundial."]


def test_a_second_no_for_a_playing_title_puts_the_row_back_without_a_word():
    out = _run("deletePlayingDeclined")
    assert len(out["posts"]) == 1
    assert out["toasts"] == []
    assert out["rows"] == ["Sundial", "Windward"]
    assert out["dimmed"] == 0


def test_backing_out_of_the_password_puts_the_row_back_without_a_word():
    out = _run("deleteBackedOutOfThePassword")
    assert len(out["posts"]) == 1
    assert out["toasts"] == []
    assert out["rows"] == ["Sundial", "Windward"]
    assert out["dimmed"] == 0


def test_a_refused_delete_still_says_so_and_puts_the_row_back():
    out = _run("deleteRefused")
    assert out["toasts"] == ["Couldn’t delete Sundial. Try again."]
    assert out["rows"] == ["Sundial", "Windward"]
    assert out["dimmed"] == 0


def test_a_kept_title_is_deleted_from_the_list_only_once_told_it_is_kept():
    out = _plain("deleteKept")
    ((_title, body, *_),) = out["asked"]
    assert body.startswith("Sundial is kept forever. Deleting it ends its keep. ")
    read = {"action": "protected_forever", "execute_at": None, "kept_at": None}
    assert [c[2]["even_if_kept"] for c in out["posts"]] == [{"1": {"own": read, "show": None}}]


def test_a_title_marked_keep_since_it_was_asked_about_is_asked_about_again_as_kept():
    out = _plain("deleteKeptSince")
    first, again = (asked[1] for asked in out["asked"])
    assert "kept" not in first
    assert again.startswith("Sundial is kept forever. Deleting it ends its keep. ")
    assert [list(c[2].get("even_if_kept") or []) for c in out["posts"]] == [[], ["1"]]


def test_a_title_already_deleted_leaves_the_list_and_is_no_error():
    out = _run("deleteAlreadyDeleted")
    assert out["toasts"] == ["Sundial was already deleted."]
    assert out["rows"] == ["Windward"]


def test_a_title_no_longer_in_the_library_leaves_the_list_and_is_no_error():
    out = _run("deleteNoLongerThere")
    assert out["toasts"] == ["Sundial is no longer in the library."]
    assert out["rows"] == ["Windward"]
    # of several seasons only one may be gone: the server's list says whether the show stays
    out = _run("deleteShowNoLongerThere")
    assert out["toasts"] == [
        "Part or all of Dockside is no longer in the library. Nothing was deleted."
    ]
    assert out["rows"] == ["Dockside"]


def test_a_title_being_deleted_is_said_to_be_and_its_row_is_left():
    out = _run("deleteBeingDeleted")
    assert out["toasts"] == ["Sundial is being deleted."]
    assert (out["rows"], out["dimmed"]) == (["Sundial", "Windward"], 0)


def test_a_delete_that_left_a_late_file_says_the_server_s_words_alone():
    (said,) = _run("deleteLeftAFileThatCame")["toasts"]
    assert said.endswith("1 file that came meanwhile stays: late.mkv")


def test_a_delete_cut_short_says_what_went_and_stays_and_keeps_the_row():
    out = _run("deleteCutShort")
    (said,) = out["toasts"]
    assert said.startswith("Sundial: 1 of 2 files were deleted")
    assert (out["rows"], out["dimmed"]) == (["Sundial", "Windward"], 0)


def test_a_title_cut_short_stays_listed_though_it_is_no_longer_among_the_heaviest():
    # the message says to press Delete again, so there has to be a row to press it on
    assert _run("deleteCutShortAndOutgrown")["rows"] == ["Sundial", "Windward"]


def test_a_refused_delete_says_the_server_s_reason():
    assert _run("deleteOfASharedFolder")["toasts"] == [
        "Sundial: Its folder is shared with another title; nothing was deleted"
    ]


def test_a_show_with_a_season_already_deleted_is_not_taken_off_while_the_server_lists_it():
    out = _run("deleteShowSomeAlreadyDeleted")
    (said,) = out["toasts"]
    assert "already deleted" in said and not said.startswith("Couldn’t delete")
    assert (out["rows"], out["dimmed"]) == (["Dockside"], 0)


def test_a_show_already_deleted_leaves_once_the_server_no_longer_lists_it():
    out = _run("deleteShowAllAlreadyDeleted")
    assert (out["rows"], out["focus"]) == ([], "space-back")


def test_the_focus_of_a_row_the_refresh_takes_away_goes_to_the_next_one():
    out = _run("deleteShowGoneWithAnotherLeft")
    assert (out["rows"], out["focus"]) == (["Windward"], "Windward")


def test_a_whole_show_is_deleted_in_one_request_naming_its_other_seasons():
    out = _run("deleteShowInOneRequest")
    ((_, url, body),) = out["posts"]
    assert url == "/api/media/11/delete"
    assert (body["seasons"], body["whole_show"]) == (["12", "13"], True)
    assert out["toasts"] == ["Deleted Dockside."]


def test_a_show_that_is_playing_is_sent_again_whole_once_it_is_confirmed():
    out = _run("deleteShowPlaying")
    first, second = (c[2] for c in out["posts"])
    assert (first["seasons"], first["whole_show"]) == (["12", "13"], True)
    assert second == {**first, "even_if_playing": True}
    assert out["toasts"] == ["Deleted Dockside."]


def test_a_title_plex_could_not_be_asked_about_is_asked_about_as_plex_unchecked():
    out = _run("deletePlayingUnknown")
    assert out["asked"][1][0] == "Couldn’t check Plex"
    assert out["toasts"] == ["Deleted Sundial."]


def test_a_show_only_partly_deleted_says_it_was_only_partly_deleted():
    out = _run("deleteShowPartly")
    assert len(out["toasts"]) == 1
    toast = out["toasts"][0]
    assert (
        "Dockside" in toast and "1 of 3 seasons" in toast and "Sonarr refused the delete." in toast
    )
    assert not toast.startswith("Couldn’t delete")


def test_deletes_ending_together_ask_for_the_figures_once():
    out = _run("deleteDoneAskedOnce")
    assert out["toasts"] == ["Deleted Dockside."]
    assert out["show"] == 1
    assert out["burst"] == 1


def test_nothing_reclaimable_anywhere_is_said_in_words_not_as_0_gb():
    out = _run("nothingToReclaim")
    assert "0 GB" not in out["room"] and "evicted if needed" not in out["room"]
    assert "nothing to reclaim" in out["room"]
    assert out["none"] is True


def test_a_kind_only_on_an_unreadable_disk_is_not_in_the_total():
    out = _plain("unreadDisk")
    assert out["flags"] == {"unread": True, "empty": False, "tvUnread": False}
    assert out["words"].endswith("not in the total")
    assert out["stays"] == "Stays—not in the total"
    assert out["dim"] is True
    # Only the readable disk's held bytes are counted: 1189 GB evictable, 488 GB of it unreadable.
    assert out["overall"].endswith("701 GB held")


def test_a_delete_the_server_stopped_after_every_season_went_says_it_was_deleted():
    toast = _run("deleteShowAllGone")["toasts"][0]
    assert "Dockside" in toast and "deleted" in toast
    assert not toast.startswith("Couldn’t delete")


def test_reclaimable_is_not_checked_when_no_disk_can_be_read_or_none_is_listed():
    for scenario in ("noDiskReadable", "noDiskListed"):
        out = _run(scenario)
        assert out["room"] == "Reclaimable—not checked"
        assert "nothing is reclaimable" not in out["text"]
        assert "nothing to reclaim" not in out["text"]


def test_a_size_counting_up_ends_on_its_final_text_in_the_unit_it_is_in():
    out = _run("countUp")
    assert [out[k]["end"] for k in ("gb", "tb", "pb", "edge")] == [
        "445 GB",
        "2.34 TB",
        "1.35 PB",
        "1.17 TB",
    ]
    # A petabyte figure keeps its two decimals while it runs, as a terabyte one does.
    assert out["pb"]["running"] == "1.30 PB"
    # Counting up from nothing to a sliver never flashes the sliver's own form before the end.
    assert out["tiny"] == {"running": "0 GB", "end": "<0.1 GB"}


def test_the_figure_lines_chipless_part_makes_up_the_total_in_its_unit():
    out = _run("partsRound")
    # The Reclaimable part reads as its chip does; the spare part is what the total leaves.
    assert out["chip2"] == "101 GB spare, plus 100 GB reclaimable."
    assert out["b"] == "61 GB spare, plus 90.4 GB reclaimable."
    # 10 + 10 would read 20, not the 20.1 the total says.
    assert out["gb"] == "10.1 GB spare, plus 10 GB reclaimable."


def test_a_part_under_one_of_the_totals_unit_is_written_in_its_own():
    out = _run("partsRound")
    assert out["chip"] == "5 GB spare, plus 1.16 TB reclaimable."
    assert out["spareTB"] == "15 GB spare, plus 1.2 TB reclaimable."
    assert out["shortTB"] == "1.2 TB reclaimable, less 15 GB to reach 20 GB free."
    assert out["pb"] == "600 TB spare, plus 500 TB reclaimable."


def test_the_short_of_keep_free_line_uses_the_same_word_and_adds_up():
    out = _run("partsRound")
    assert out["mixed"] == "5 GB spare, plus 40 GB reclaimable, less 15 GB to reach 20 GB free."
    assert (
        out["mixedRound"] == "10 GB spare, plus 20 GB reclaimable, less 5 GB to reach 20 GB free."
    )
    assert out["noAbove"] == "40 GB reclaimable, less 15 GB to reach 20 GB free."
    # Tiny sums under a gigabyte never print a negative part.
    assert out["tinyShort"] == (
        "0.6 GB spare, plus <0.1 GB reclaimable, less <0.1 GB to reach 20 GB free."
    )
    assert out["tinySpare"] == "<0.1 GB spare, plus 40 GB reclaimable."


def test_the_figure_line_agrees_with_the_reclaimable_chip_and_never_prints_a_bad_part():
    cases = _run("lineSweep")
    assert len(cases) > 300
    for c in cases:
        line = c["line"].replace("\u00a0", " ")
        assert "-" not in line and "NaN" not in line, c
        assert not re.search(r"(?<![\d.])0 (GB|TB|PB)", line), c
        if c["room"]:
            assert c["chip"].replace("\u00a0", " ") in line, c


def test_the_meter_says_the_figures_did_not_come_and_asks_again_until_they_do() -> None:
    out = _run("meterMissed")
    loading = ["space-meter space-meter--off", None]
    # each pause longer than the last, up to a minute, with the panel closed all along
    assert out["missed"] == [
        [*loading, 1, [2000]],
        [*loading, 2, [5000]],
        [*loading, 3, [15000]],
        [*loading, 4, [60000]],
        [*loading, 5, [60000]],
    ]
    # nobody sees it: it asks once the page is looked at again, and no more once figures come
    assert out["hidden"] == [*loading, 5, []]
    assert out["came"] == ["space-meter", None, 6, []]
    assert out["words"] == "1.17 TB available"


def test_the_meter_asks_again_for_newer_figures_and_dims_those_from_before_a_press() -> None:
    out = _run("meterFollows")
    assert out["kept"] == ["1.17 TB available", False, 1, [2000]]
    assert out["newest"] == ["500 GB available", False, 2, []]
    assert out["pressed"] == ["500 GB available", True, 3, [2000]]
    assert out["shown"] == ["600 GB available", False, 4, []]
    assert out["silent"] == ["Can’t load storage", False, 5, [2000]]


def test_a_notice_is_read_again_when_its_words_change_and_never_for_figures_alone() -> None:
    out = _plain("wordsMove")
    for case, new_words in (("title", "Fixture 3 is waiting"), ("more", "2 arrived today")):
        figures, words = out[case]
        assert figures["same"] and figures["off"] and "790 GB" in figures["words"], figures
        # the old node was hushed for its figures, so the new words stand in one that is not
        assert new_words in words["words"] and not words["same"] and not words["off"], words
    progress, words = out["making"]
    assert progress["same"] and progress["sayOff"] == "off" and not progress["said"], progress
    # a status that takes another's place is not read by itself: the standing region says it
    assert "Making room for Fixture 3." in words["said"], words


_MAKING = (
    "Making room for Brightwater · Season 2. The longest untouched titles on TV are evicted "
    "until it fits, with 100 GB still kept free."
)


@pytest.mark.parametrize(
    ("case", "words"),
    [
        ("aboveKeepFree", _MAKING + "30 GB short · nothing evicted yet"),
        ("underKeepFree", _MAKING + "93 GB short · nothing evicted yet"),
        ("underWay", _MAKING + "Evicted 2 titles · 20 GB freed · 10 GB still short"),
        (
            "noDownload",
            "Making room on TV. TV has less free than the 100 GB it keeps, so the longest "
            "untouched titles are evicted.10 GB short · nothing evicted yet",
        ),
        ("keepsNothing", _MAKING.partition(", with")[0] + ".30 GB short · nothing evicted yet"),
    ],
)
def test_making_room_says_only_what_is_still_short(case: str, words: str) -> None:
    assert _plain("makingRoomWords")[case] == words


def test_what_making_room_waits_for_is_one_sentence() -> None:
    assert _plain("waitsForWords") == "Making room waits for NZBGet to answer."


@pytest.mark.parametrize(
    ("case", "words"),
    [
        (
            "farAbove",
            "Brightwater · Season 2 is waiting for space. It needs 30 GB more on TV. 300 GB is "
            "free there, the disk keeps 100 GB free, and evicting what can go there would not be "
            "enough.",
        ),
        (
            "plentyThere",
            "Brightwater · Season 2 is waiting for space. It needs 30 GB more on TV. 20 GB is "
            "free there, the disk keeps 20 GB free, and nothing there could be evicted for it now.",
        ),
        (
            "nothingThere",
            "Brightwater · Season 2 is waiting for space. It needs 30 GB more on TV. 20 GB is "
            "free there, the disk keeps 20 GB free, and nothing there is reclaimable.",
        ),
        (
            "held",
            "Brightwater · Season 2 is waiting for space. It needs 30 GB more on TV. 20 GB is "
            "free there, the disk keeps 20 GB free, and nothing there can be evicted for it now.",
        ),
        (
            "noDownload",
            "TV is short of space. It needs 5 GB more free to keep 20 GB free. 15 GB is free "
            "there, and nothing there is reclaimable.",
        ),
        ("noDownloadList", "TV is waiting for 5 GB more free space."),
    ],
)
def test_a_wait_s_figures_hold_however_much_is_free(case: str, words: str) -> None:
    assert _plain("waitingWords")[case].startswith(words)


def test_room_that_was_made_is_told_from_what_went_and_only_when_it_ended_well() -> None:
    out = _plain("roomMadeWords")
    end = "Nothing else was touched."
    assert out["counted"] == ["Evicted 2 titles, 23 GB, for Brightwater · Season 2." + end]
    assert out["unseen"] == []
    assert out["noDownload"] == ["Evicted 1 title, 11 GB, on TV." + end]
    assert len(out["endedWaiting"]) == 1 and "is waiting for space" in out["endedWaiting"][0]
    assert len(out["again"]) == 1 and out["again"][0].startswith("Making room for")


def test_a_disk_that_cannot_be_read_or_holds_nothing_says_which() -> None:
    out = _plain("disksWithNothingToShow")
    unread = out["unread"]
    assert unread["line"] == unread["dline"] == "can’t be read"
    assert unread["stays"] == "0"
    assert unread["note"] == "This disk can’t be read, so nothing on it is evicted."
    assert out["empty"]["note"] == "Nothing of your library is on this disk yet."
    assert out["allKept"]["note"].startswith("Nothing here is reclaimable: what is left is kept")


def test_the_link_to_all_titles_counts_one_fewer_after_a_delete() -> None:
    assert _run("seeAllAfterADelete") == {
        "many": ["See all 230 by size", "See all 229 by size"],
        "eight": ["See all 9 by size", None],
    }


def test_with_no_library_folder_nothing_is_said_of_titles_or_of_what_is_reclaimable() -> None:
    assert _plain("noFolders") == {"movies": "No folder set", "room": "Reclaimable—not checked"}


def test_with_eviction_off_nothing_in_the_list_is_next_to_go() -> None:
    out = _plain("listWithEvictionOff")
    assert out["head"].endswith("the longest untouched would be evicted first")
    assert out["next"] == 0


def test_an_age_keeps_its_number_with_its_unit() -> None:
    assert _run("neverWatched").endswith("added 19\u00a0months ago")


def test_disks_held_in_different_ways_are_not_all_called_stopped() -> None:
    out = _plain("heldTwoWays")
    assert out["line"].endswith("do not count while eviction is stopped or held there.")
    assert out["room"].endswith(" stopped or held")


def test_a_notice_s_button_leaves_the_focus_on_what_it_turned_into() -> None:
    out = _run("noticeFocus")
    for case, key in (("allow", "limit:/media/tv"), ("check", "stopped:/media/tv")):
        assert out[case]["where"] == key and out[case]["connected"], (case, out[case])


def test_an_undo_after_the_figures_came_again_gives_the_focus_back_to_the_title() -> None:
    out = _run("undoLater")
    assert out["atOnce"] == out["after"] == ["1", True], out
    assert out["line"][0] == "Brass Sparrow"


def test_a_disk_held_or_stopped_again_after_the_answer_asks_again() -> None:
    out = _plain("askedAgain")
    for case, said, head in (
        ("limit", "Allowed 250 GB more today", "is held by today’s limit"),
        ("stopped", "is fine again", "Eviction has stopped"),
    ):
        got = out[case]
        assert len(got["answered"]) == 1 and said in got["answered"][0], got
        assert len(got["later"]) == 1 and head in got["later"][0] and got["button"], got


def test_a_figure_that_moves_leaves_the_notice_and_its_focused_control_where_they_are() -> None:
    out = _plain("figuresMove")
    for case, figure in (("button", "needs 55 GB"), ("link", "needs 790 GB")):
        got = out[case]
        assert got["samePlace"] and got["sameControl"] and figure in got["words"], (case, got)


def test_a_turned_down_confirmation_of_an_undo_leaves_the_title_kept_and_says_nothing():
    out = _run("keepUndoGivenUp")
    assert out["asked"] == ["stop keeping this"]
    assert out["after"] == out["kept"]
    assert (out["told"], out["posts"]) == (0, 1)


def test_a_way_here_for_one_disk_marks_its_row_once_and_other_ways_mark_none():
    assert _run("pointed") == {"opened": ["/media/tv"], "later": [], "meter": []}
