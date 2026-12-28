"""history.js run under node against a fake DOM: the list, its search and filters, its rows."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "history_harness.js"


_run = partial(run_harness, HARNESS)


def test_an_open_row_plays_its_exit_before_it_folds_and_drops_its_link() -> None:
    out = _run("close")
    assert out["afterClick"] == {"open": True, "closing": True}
    assert "event=5" in out["url"]
    assert out["settled"] == {"open": False, "closing": False}
    assert out["urlAfter"] == "http://mm.test/history?action=kept"


def test_reduced_motion_folds_the_row_at_once_and_slides_nothing() -> None:
    out = _run("reduced")
    assert out["afterClick"] == {"open": False, "closing": False}
    assert out["urlAfter"] == "http://mm.test/history"
    assert out["moves"] == []


def test_opening_a_row_is_left_to_the_browser_and_adds_no_step_to_go_back_over() -> None:
    out = _run("open")
    assert out["prevented"] is False
    assert out["steps"] == ["replace /history?event=5"]


def test_what_is_below_slides_up_with_a_closing_row_and_is_let_go_once_it_has_folded() -> None:
    out = _run("close")
    assert [
        (m["name"], m["prop"], m["to"], m["ms"]) for m in out["moving"] if m["name"] != "card"
    ] == [(n, "transform", "translateY(-300px)", 200) for n in ("second", "more", "said")]
    [card] = [m for m in out["moving"] if m["name"] == "card"]
    assert "300px" in card["to"] and card["prop"] == "clipPath"
    assert not any(m["cancelled"] for m in out["moving"])
    assert all(m["cancelled"] for m in out["moves"])


def test_what_is_below_an_opening_row_slides_down_from_where_it_was() -> None:
    moves = [m for m in _run("open")["moves"] if m["prop"] == "transform"]
    assert {(m["from"], m["to"]) for m in moves} == {("translateY(-300px)", "none")}
    assert "more" in {m["name"] for m in moves}


def test_copy_puts_the_labels_and_values_on_the_clipboard_and_keeps_the_row_open() -> None:
    out = _run("copy")
    assert out["copied"] == [
        "When: 25\u00a0Nov 2026, 01:45:03 (2026-11-24 20:15:03 UTC)\nWho: ana\nStored record: <i>"
    ]
    assert out["toasts"] == ["Details copied."]
    assert out["open"] is True


def test_the_slash_key_and_the_clear_button_focus_the_search_without_scrolling() -> None:
    assert _run("search_focus")["asked"] == [True, True]


def test_the_arrow_and_edge_keys_let_a_long_menu_follow_the_focused_option() -> None:
    assert _run("menuKeysScroll")["asked"] == [False] * 4


def test_events_are_grouped_by_the_readers_own_days() -> None:
    out = _run("days")
    assert out["days"] == ["Today", "Yesterday", "Thursday 2\u00a0January 2025", "Day not known"]
    assert out["sizes"] == [2, 1, 1, 1]


def test_the_next_page_is_asked_for_once_and_lists_no_event_twice() -> None:
    out = _run("more")
    assert out["asked"] == ["/api/history?cursor=c1"]
    assert out["ids"] == ["5", "6", "7", "8"]
    assert "everything" in out["end"]
    assert out["said"] == "2 more events, the last"


def test_a_list_whose_oldest_event_is_today_ends_without_naming_today() -> None:
    assert _run("endOfToday") == [
        "That is everything.",
        "That is everything, back to 24\u00a0Nov.",
    ]


def test_a_next_page_that_fails_waits_for_the_button_and_then_goes_on_from_there() -> None:
    out = _run("moreFails")
    assert "did not load" in out["failed"]["text"]
    assert out["failed"]["asked"] == 1
    assert out["again"] == "/api/history?cursor=c1"
    assert out["ids"] == ["5", "6", "7"]
    assert out["focus"] == "7"


def test_a_filter_set_while_more_is_on_its_way_drops_it_and_follows_no_old_cursor() -> None:
    out = _run("filterDuringMore")
    assert out["asked"][:2] == ["/api/history?cursor=c1", "/api/history?action=plays"]
    assert not any("cursor" in url for url in out["asked"][1:])
    assert out["ids"] == ["9"]


def test_typing_asks_once_it_rests_and_a_late_answer_to_older_text_is_dropped() -> None:
    out = _run("typing")
    assert out["before"] == 0
    assert out["once"] == ["/api/history?q=har"]
    assert out["ids"] == ["8"]
    assert out["steps"] == ["push /history?q=har", "replace /history?q=harbour"]


def test_a_filter_is_in_the_address_and_back_brings_the_list_before_it() -> None:
    out = _run("back")
    assert out["url"] == "http://mm.test/history?user=bob"
    assert out["askedFor"] == "/api/history?user=bob"
    assert out["filtered"] == ["8"]
    assert out["askedBack"] == "/api/history"
    assert out["ids"] == ["5", "6"]
    assert out["chips"] == 0


def test_a_person_who_is_no_admin_has_no_filter_by_user() -> None:
    out = _run("viewer")
    assert out["chips"] == ["action", "title", "date"]
    assert "user=" not in out["asked"]


def test_days_are_asked_for_as_the_moments_they_begin_and_end_where_the_reader_is() -> None:
    assert _run("dates") == [
        {"since": "2026-11-24T18:30:00.000Z"},
        {"since": "2026-11-23T18:30:00.000Z", "until": "2026-11-24T18:30:00.000Z"},
        {"since": "2026-11-18T18:30:00.000Z"},
        {"since": "2026-10-31T18:30:00.000Z", "until": "2026-11-03T18:30:00.000Z"},
        None,
        {"until": "2026-11-03T18:30:00.000Z"},
    ]


def test_a_line_says_who_did_what_and_names_no_typed_name_or_address() -> None:
    assert _run("lines") == [
        "ana asked for Film 1",
        "mediaman deleted Film 1",
        "old (former user) asked for Film 1",
        "A former user asked for Film 1",
        "Sign-in failed for an unknown name",
        "Sign-in failed for bob",
        "a subscriber · Label",
        "a subscriber · Label",
        "ana · Label",
        "ana added eve as a viewer",
        "ana added root as an admin",
        "ana confirmed it was them",
        "ana cleared the leaving list",
        "ana reset the password of eve",
        "ana asked for Film 1 again",
        "ana finished Show",
        "ana started Film",
        "ana watched 2 episodes of Show",
        "ana never heard of Film 1",
    ]


def test_signing_in_and_connecting_claude_are_said_as_things_a_person_did() -> None:
    lines = _run("signInEvents")
    assert lines == [
        ["ana failed to confirm it was them", "bad"],
        ["ana confirmed with a passkey", "sign"],
        ["ana entered a wrong sign-in code", "bad"],
        ["ana added a passkey", "sign"],
        ["ana removed a passkey", "sign"],
        ["ana turned on two-step sign-in", "sign"],
        ["ana turned off two-step sign-in", "sign"],
        ["ana made new recovery codes", "sign"],
        ["ana opened ten minutes to connect a Claude", "sign"],
        ["ana connected a Claude", "sign"],
        ["ana had a Claude refused", "sign"],
        ["the command line reset the sign-in of bob", "people"],
    ]


def test_what_came_of_a_download_is_said_in_the_server_s_words_with_its_mark() -> None:
    assert _run("outcomes") == [
        ["Film 1 came in", "Season 1, episodes 1 to 3", "download"],
        ["A new copy of Film 1 replaced the old one", "", "download"],
        ["No working copy of Film 1 was found", "", "miss"],
        ["bob cancelled your request for Film 1", "", "miss"],
        ["ana asked for another copy of Film 1", "", "ask"],
        ["ana cancelled a new copy of Film 1", "", "ask"],
    ]


def test_shown_again_the_list_is_brought_up_to_date_unless_a_reader_is_in_it() -> None:
    out = _run("freshen")
    assert out["asked"] == ["/api/history"]
    assert out["same"] == [["5", "6"], True]
    assert out["newer"] == ["7", "5"]
    assert out["filtered"][-1:] == ["/api/history?action=kept"]
    assert out["deep"] == out["rowOpen"] == out["failed"]["asks"] == 0
    assert out["failed"]["ids"] == ["5", "6"]


def test_an_open_event_holds_the_refresh_only_while_its_shared_row_is_unfolded() -> None:
    assert _run("freshenShared") == {
        "open": {"asks": 0, "linked": True},
        "folded": {"asks": 1, "linked": False},
    }


def test_a_pane_put_away_asks_for_no_more_pages_until_it_is_shown_again() -> None:
    assert _run("putAway") == {"away": ["/api/history"], "back": ["/api/history?cursor=b"]}


def test_what_was_typed_as_the_pane_was_put_away_is_not_searched_for() -> None:
    assert _run("typedAway") == [[], 0, ""]


def test_a_list_that_failed_comes_back_and_one_being_read_stays() -> None:
    assert _run("freshenAfter") == {"failed": 0, "back": ["5", "6"], "read": ["5", "6"]}


def test_a_play_says_how_far_it_went_or_how_long_it_is() -> None:
    out = _run("plays")
    assert out["subs"] == [
        "Movie\u00a0·\u00a02023\u00a0·\u00a0stopped at 1 h of 2 h",
        "Movie\u00a0·\u00a02023\u00a0·\u00a02 h",
        "S1E2\u00a0·\u00a046 min",
        "S1E2 to E3",
    ]
    assert out["bars"] == ["50%"]


def test_a_persons_own_lines_do_not_name_them() -> None:
    assert _run("ownLine") == ["Asked for Film 1", "Signed in"]


def test_what_is_searched_for_is_marked_and_the_text_stays_text() -> None:
    out = _run("marks")
    assert out["marks"] == ["Film", "film"]
    assert out["text"].endswith("<b>a Film</b> & film")


def test_with_no_history_there_is_nothing_to_search() -> None:
    out = _run("empty")
    assert "No activity yet" in out["text"]
    assert out["tools"] is True


def test_no_match_says_what_was_asked_and_clears_it() -> None:
    out = _run("noMatch")
    assert "“zan”, kept" in out["text"]
    assert out["tools"] is False
    assert out["url"] == "http://mm.test/history"
    assert out["asked"] == "/api/history"


def test_a_failed_list_shows_rows_to_come_then_the_error_and_can_be_tried_again() -> None:
    out = _run("wrong")
    assert out["waiting"] == {"busy": "true", "skel": 8, "rows": 0}
    assert "Activity did not load" in out["text"]
    assert out["ids"] == ["3"]


def test_a_slow_answer_to_a_filter_keeps_the_list_a_moment_then_shows_rows_to_come() -> None:
    assert _run("slow") == {"soon": 2, "later": 8}


def test_the_count_of_a_filtered_list_says_of_how_many() -> None:
    assert _run("count") == "2 of 1,340 events"


def test_a_single_match_among_many_events_says_events() -> None:
    assert _run("countOne") == "1 of 265 events"


def test_the_count_of_the_whole_list_is_not_taken_for_the_first_day_s() -> None:
    assert _run("countAll") == ["1 event in all", "42 events in all"]


def test_days_the_wrong_way_round_are_told_and_not_asked_for() -> None:
    assert _run("wrongDates") == {"asked": 0, "told": True}


def test_the_newest_are_a_press_away_whenever_the_list_begins_further_down() -> None:
    assert _run("newest") == {"deep": True, "filtered": False, "answered": False, "back": True}


def test_the_newest_under_a_date_are_a_step_of_the_pane_that_keeps_the_date() -> None:
    assert _run("newestOfDates") == {
        "hidden": False,
        "steps": ["push /history?date=week"],
        "asked": "/api/history",
        "own": [],
    }


def test_the_moments_an_address_names_stay_a_filter_until_cleared() -> None:
    assert _run("since") == {
        "asked": ["/api/history?per_page=1"],
        "ids": ["5", "6"],
        "chip": "1\u00a0Nov – 3\u00a0Nov",
        "next": "/api/history?q=x&user=bob&since=2026-11-01&until=2026-11-03",
        "url": "http://mm.test/history?q=x&user=bob&since=2026-11-01&until=2026-11-03",
        "cleared": "/api/history?q=x&user=bob",
        "bad": "Day",
    }


def test_focus_stays_in_the_page_when_what_held_it_goes() -> None:
    assert _run("focus") == {
        "title": "title",
        "user": "user",
        "waiting": True,
        "again": True,
        "loaded": "3",
        "moreWaiting": True,
        "moreAgain": True,
        "moreNone": "3",
    }


def test_a_change_of_the_addresss_hash_alone_leaves_the_list_as_it_is() -> None:
    assert _run("hash") == {"same": 0, "back": 0, "left": 2}


def test_a_name_every_object_has_is_no_account_and_has_no_picture() -> None:
    assert _run("oddName") == {"imgs": 0, "line": "Sign-in failed for an unknown name"}


def test_the_details_are_what_was_recorded_in_the_readers_time_with_the_record_last() -> None:
    assert _run("details") == {
        "fields": ["When: 25\u00a0Nov 2026, 01:45:03", "Who: ana", "Stored record: <i>"],
        "utc": "2026-11-24 20:15:03 UTC",
    }


def test_a_time_that_cannot_be_read_stays_as_the_page_sent_it() -> None:
    assert _run("unreadableTime") == {"text": "stored as sent", "title": None}


def test_a_former_user_and_mediaman_are_filtered_by_as_themselves() -> None:
    out = _run("who")
    assert out["only"] == ["~former:bob", None]
    assert out["url"] == "http://mm.test/history?user=%7Eformer%3Abob"
    assert (out["chip"], out["gone"]) == ("bob (former)", True)
    assert (out["mediaman"], out["gear"]) == ("mediaman", True)


def test_counts_fill_the_menu_in_place_and_an_older_answer_is_dropped() -> None:
    assert _run("counts") == {
        "asked": "/api/history/menu?q=x&action=kept&menu=user",
        "names": ["ana (you)", "bob", "bob (former)", "mediaman"],
        "same": True,
        "counts": ["1,200", "1,199", "1,198", "1,197"],
        "focus": True,
        "late": ["", "7", "", ""],
    }


def test_titles_come_in_the_servers_order_and_are_found_by_what_is_typed() -> None:
    assert _run("titles") == {
        "waiting": 8,
        "all": ["Low Tide", "Aces", "Tide Two"],
        "narrowed": ["Low Tide", "Tide Two"],
        "early": True,
        "asked": [
            "/api/history/menu?user=bob&menu=title",
            "/api/history/menu?user=bob&menu=title&find=tide",
            "/api/history/menu?user=bob&menu=title&find=zz",
        ],
        "last": [],
        "none": True,
    }


def test_titles_that_do_not_load_say_so() -> None:
    assert _run("titlesFail") == "The titles did not load.Try again"


def test_a_hand_typed_day_is_a_filter_only_where_the_page_shows_it() -> None:
    out = _run("handTyped")
    assert out[:5] == [["Day", ["/api/history"], ""]] * 5
    assert out[5] == ["From 1\u00a0Nov", ["/api/history?per_page=1"], "?since=2026-11-01"]


def test_typing_filters_every_title_seen_at_once_and_the_menu_is_used_by_keyboard() -> None:
    assert _run("titlesMore") == {
        "other": ["Low Tide", "Tide Two"],
        "cleared": ["Low Tide", "Aces", "Tide Two"],
        "again": ["Aces", "Two Aces"],
        "crossed": "",
        "kept": True,
        "inField": True,
        "end": "Tide Two",
        "home": "Low Tide",
    }


def test_titles_that_did_not_load_can_be_tried_again_without_losing_the_focus() -> None:
    assert _run("titlesRetry") == {
        "waiting": True,
        "again": True,
        "asked": 3,
        "focus": "Aces",
        "left": False,
    }


def test_on_a_low_screen_a_menu_is_not_held_to_the_room_under_its_filter() -> None:
    assert _run("lowScreen") == {"low": "", "high": "440px"}


def test_tab_stays_in_a_title_menu_that_has_no_titles() -> None:
    assert _run("tabInEmpty") == {"loading": True, "empty": True, "says": "No titles yet."}


def test_a_former_user_whose_name_is_hidden_is_said_to_be_one_and_told_apart_by_count() -> None:
    assert _run("hiddenName") == {
        "line": "A former user asked for Film 1",
        "acts": ["Copy details", "Only this title"],
        "rows": ["A former user 3", "A former user 8"],
        "chip": "A former user",
        "typed": "A former user",
    }


def test_only_the_spaces_round_a_title_are_left_out() -> None:
    assert _run("outerSpace") == "/api/history?title=%09Film"


def test_a_menu_whose_screen_turns_low_is_let_go_of_its_height_and_stays_open() -> None:
    assert _run("resized") == {"before": "440px", "low": ["", True], "on": False}


def test_a_title_typed_that_none_listed_holds_shows_a_row_to_come_until_the_answer() -> None:
    assert _run("titlesUnseen") == {"matched": 0, "waiting": 1, "answered": 0, "failed": 0}


def test_every_tab_in_a_menu_goes_to_its_next_stop_and_round() -> None:
    out = _run("tabEach")
    assert out["from"] == "INPUTFind a title"
    assert out["on"] == ["Aces", "Low Tide", "BUTTONClose", "INPUTFind a title"]
    assert out["back"] == ["BUTTONClose", "Low Tide", "Aces", "INPUTFind a title"]


def test_filters_are_written_to_the_panes_address_and_read_back_from_it() -> None:
    out = _run("roundTrip")
    assert out["steps"] == ["push /history?user=bob", "push /history?user=bob&action=plays"]
    assert out["pressed"] == "Plays"
    assert out["askedBack"] == "/api/history?title=Low+Tide"
    assert out["chips"] == ["title", "date"]
    assert out["pressedBack"] == "Type"
    assert out["own"] == []


def test_an_event_in_the_address_opens_its_row_and_loads_its_page_when_not_listed() -> None:
    out = _run("eventRow")
    assert out["shown"] == {"asked": 0, "open": ["6"]}
    assert out["asked"] == ["/api/history?event=7"]
    assert out["open"] == ["7"]
    assert out["url"] == "http://mm.test/history?event=7"
    assert out["own"] == []


def test_a_page_past_the_end_leaves_the_address_naming_the_page_shown() -> None:
    out = _run("pagePastTheEnd")
    assert out["asked"] == ["/api/history?page=9"]
    assert out["url"] == "http://mm.test/history?page=6"
    assert out["own"] == []


def test_more_is_asked_for_as_the_panes_scroller_nears_the_end_and_not_the_window() -> None:
    assert _run("scroller") == {
        "windowScroll": 0,
        "asked": ["/api/history?cursor=c1"],
        "stuck": True,
    }


def test_the_slash_key_finds_the_search_only_while_history_is_shown() -> None:
    assert _run("slashShown") == [True]


def test_the_script_loaded_twice_starts_the_pane_once() -> None:
    assert _run("twice") == {"asked": 1, "rows": 2}


def test_an_empty_history_hides_search_and_filters_until_a_filter_finds_nothing() -> None:
    assert _run("emptyTools") == {"tools": True, "filtered": False}


def test_the_keyboard_clears_the_tools_by_their_own_height_as_it_changes() -> None:
    assert _run("toolsHeight") == "196px"


def test_on_a_phone_the_filters_tuck_away_going_down_and_come_back_going_up() -> None:
    # 50: not yet past the filters; 150: down; 140: a jiggle up keeps them away; 100: up for real;
    # 300: down again; 40: back near the top, where all the tools always show.
    assert _run("tuck") == [False, True, True, False, True, False, "100px"]


def test_in_the_wide_panel_the_tools_never_tuck() -> None:
    assert _run("tuckWide")[:6] == [False] * 6


def test_the_keyboard_reaching_a_tucked_filter_brings_the_tools_back() -> None:
    assert _run("tuckFocus") == [True, False]


def test_the_day_whose_head_is_stuck_under_the_tools_is_marked_and_takes_the_tools_hairline() -> (
    None
):
    stuck, none, _ = _run("dayStuck")
    assert stuck == {"stuck": [False, True, False], "pushed": [False] * 3, "tools": True}
    assert none == {"stuck": [False, False, False], "pushed": [False] * 3, "tools": False}


def test_a_stuck_head_pushed_up_by_the_next_day_s_is_marked_as_pushed() -> None:
    pushed = _run("dayStuck")[2]
    assert pushed == {"stuck": [False, True, False], "pushed": [False, True, False], "tools": True}


def test_the_count_sits_on_the_first_days_line_and_survives_a_reload_of_the_list() -> None:
    # Listed: on the first day's line. Loading: back among the filters, hidden there.
    # Answered: on the new first day once. Nothing listed: among the filters.
    assert _run("sumPlace") == ["day", "hx-filters", True, "day", 1, "hx-filters"]


def test_the_stored_record_is_set_as_code_and_the_other_details_as_text() -> None:
    assert _run("record") == [None, None, "CODE.hx-rec"]


def test_the_date_menus_button_is_primary_and_waits_for_a_date_and_its_fields_are_fields() -> None:
    out = _run("dateButton")
    assert "btn--primary" in out[0] and "inp" in out[1].split()
    assert out[2:] == [True, False, True]


def test_each_photo_is_asked_for_at_the_size_it_is_drawn_at_three_times_over() -> None:
    mine = "/api/avatars/1?v=ab"
    assert _run("avatarSizes") == {
        "row": [mine + "&s=224"],
        "chip": [mine + "&s=96"],
        "menu": [mine + "&s=96", "/a/2"],
    }


def test_a_deletions_size_never_wraps_between_number_and_unit() -> None:
    assert _run("freedLine") == ["20.5\u00a0GB freed"]


def test_each_eviction_line_reads_as_the_approved_words_with_its_mark() -> None:
    rows = _run("evictionLines")
    assert [(r["line"], r["sub"], r["mark"], r["narrow"]) for r in rows] == [
        (
            "mediaman evicted Dockside\u00a0·\u00a0Season 2",
            "To make room for Brightwater\u00a0·\u00a011\u00a0GB freed",
            "evict",
            True,
        ),
        (
            "mediaman would have evicted Windward",
            "To keep 20\u00a0GB free on /media/movies\u00a0·\u00a020\u00a0GB would be freed",
            "evict",
            True,
        ),
        (
            "mediaman stopped evicting from /media/tv",
            "Free space did not rise after a title was evicted",
            "del",
            False,
        ),
        (
            "Paper Lanterns is waiting for space",
            "Not enough can be evicted on /media/tv to make room for it",
            "wait",
            True,
        ),
        (
            "mediaman is waiting for space on /media/tv",
            "Not enough can be evicted there to keep 20 GB free",
            "wait",
            False,
        ),
        (
            "mediaman reached today’s limit on /media/tv",
            "Making room for Paper Lanterns waits until tomorrow, or until an admin allows more",
            "wait",
            False,
        ),
        ("ana allowed 250 GB more to be evicted today on /media/tv", "", "keep", False),
        (
            "ana asked mediaman to check /media/tv again",
            "Eviction goes on there from the next pass",
            "keep",
            False,
        ),
        ("ana asked to make room for Brightwater", "", "keep", False),
        ("ana removed Marble Parade", "To make room for Brightwater", "evict", True),
        (
            "mediaman can evict from /media/tv again",
            "Eviction goes on there from the next pass",
            "keep",
            False,
        ),
        (
            "mediaman called off 15 scheduled deletions",
            "Titles are now evicted only when a disk needs the room",
            "keep",
            False,
        ),
        ("ana asked for Copper Lane again", "It was evicted on 9\u00a0December", "ask", True),
    ]


def _rows(scenario: str) -> dict[tuple[str, ...], dict]:
    return {tuple(row["ids"]): row for row in _run(scenario)}


def test_events_share_a_row_only_as_the_rules_say() -> None:
    rows = _rows("lots")
    assert [r for r in rows if len(r) > 1] == [
        ("1", "2"),
        ("4", "5", "6", "7"),
        ("9", "10"),
        ("12", "13"),
        ("14", "15"),
        ("18", "19"),
        ("25", "26"),
        ("29", "30", "31"),
        ("32", "33"),
    ]


@pytest.mark.parametrize("scenario", ["lots", "lotsPaged"])
def test_every_event_is_in_exactly_one_row_however_the_pages_bring_them(scenario: str) -> None:
    ids = [i for row in _run(scenario) for i in row["ids"]]
    assert sorted(ids, key=int) == [str(n) for n in range(1, 37)]


def test_pages_of_three_tell_the_same_rows_as_one_page() -> None:
    assert _run("lotsPaged") == _run("lots")


def test_an_episode_s_name_keeps_plays_apart_only_where_its_number_is_not_known() -> None:
    ids = [tuple(row["ids"]) for row in _run("episodeNames")]
    assert ids == [("1", "2"), *((str(n),) for n in range(3, 13))]


def test_a_shared_row_names_the_episode_though_only_an_older_record_does() -> None:
    [row] = _run("episodeNamed")
    assert row["sub"].startswith("S1E3\u00a0·\u00a0The Crossing")


def test_a_shared_row_says_who_did_what_and_counts_its_events() -> None:
    rows = _rows("lots")
    watched = rows[("1", "2")]
    assert watched["line"] == "ana and bob finished The Salt Road"
    assert watched["sub"] == "Movie\u00a0· 2023\u00a0· 1 h 52 min"
    assert watched["count"] == "2 events"
    assert rows[("4", "5", "6", "7")]["line"] == "bob signed in twice"
    assert rows[("4", "5", "6", "7")]["sub"] == (
        "First at 16:00\u00a0· from 2 addresses\u00a0· signed out once"
    )
    assert rows[("9", "10")]["line"] == "Sign-in failed twice for bob"
    assert rows[("9", "10")]["bad"] is True
    assert rows[("12", "13")]["line"] == "Sign-in failed twice for unknown names"
    assert rows[("14", "15")]["line"] == "bob confirmed it was them"
    assert rows[("18", "19")]["line"] == "Foxglove Summer came in"
    assert rows[("18", "19")]["sub"] == "ana asked at 14:40"
    assert rows[("29", "30", "31")]["line"] == "ana kept 3 titles"


def test_the_space_a_row_of_deletions_freed_is_added_from_exact_bytes() -> None:
    row = _rows("lots")[("25", "26")]
    assert row["line"] == "mediaman deleted 2 titles"
    assert row["sub"].endswith("\u00a0· 57.9\u00a0GB freed")


def test_an_open_shared_row_stays_as_it_is_when_a_later_page_adds_to_it() -> None:
    assert _run("lotsOpen") == {
        "same": True,
        "open": [True, True],
        "ids": ["1", "2", "3"],
        "count": "3 events",
    }


def test_an_event_in_the_address_opens_its_shared_row_and_then_itself() -> None:
    out = _run("lotsAddress")
    assert out["lot"] is True
    assert out["open"] == ["2"]
    assert "event=2" in out["url"]


def test_filtered_to_one_person_what_they_shared_is_their_own_row() -> None:
    [row] = _run("lotsFiltered")
    assert row["ids"] == ["2"]
    assert row["line"] == "bob finished The Salt Road"


def test_an_event_inside_a_shared_row_copies_and_filters_as_outside_one() -> None:
    assert _run("lotsButtons") == {"copied": 1, "url": "?title=The+Salt+Road"}


def test_a_viewers_own_failed_sign_ins_are_said_by_name() -> None:
    rows = _rows("lotsViewer")
    assert rows[("1", "2")]["line"] == "Sign-in failed twice for ana"
    assert rows[("3", "4")]["line"] == "Signed in twice"


def test_a_removed_person_with_no_name_to_say_is_still_somebody_who_asked() -> None:
    [row] = _run("lotsGone")
    assert row["sub"] == "A former user asked at 14:40"


def test_an_event_with_no_readable_time_stands_alone() -> None:
    assert [row["ids"] for row in _run("lotsNoTime")] == [["1"], ["2"], ["3"], ["4"]]
