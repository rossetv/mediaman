"""The Watch page's address and Back (watch/address.js), run under node against a fake history."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_address_harness.js"


_run = partial(run_harness, HARNESS)


def test_a_malformed_title_hash_opens_nothing_and_does_not_throw() -> None:
    assert _run("malformedHash") == {"at": "/#title=%E0%A4%A", "took": []}


def test_back_closes_what_is_open_from_the_top_and_forward_opens_it_again() -> None:
    out = _run("nestedBackAndForward")
    assert (out["pushed"], out["top"]) == ([], "trailer")
    assert out["back"] == [
        ["/watch?all=movies#title=movie-1", "close trailer pop"],
        ["/watch?all=movies", "close title pop"],
        ["/watch", "close grid pop"],
    ]
    assert [step[1] for step in out["forward"]] == [
        "open grid movies pop",
        "open title movie-1 pop",
        "open trailer on pop",
    ]
    assert out["all"] == ["close trailer pop", "close title pop", "close grid pop"]


def test_closing_a_layer_steps_past_what_stands_on_it_at_once_and_leaves_what_is_under() -> None:
    out = _run("closeStepsPastWhatStandsOnIt")
    assert out["calls"] == ["go -2"]
    assert out["at"] == "/watch?q=x&all=movies"
    assert out["log"] == ["close trailer pop", "close title pop"]


def test_a_shared_link_opens_bottom_up_and_closes_by_losing_only_its_own_part() -> None:
    out = _run("sharedLink")
    assert out["opened"] == ["open grid movies az start", "open title movie-1 start"]
    assert out["title"] == ["/watch?all=movies&sort=az", "close title replace"]
    assert out["grid"] == ["/watch", "close grid replace"]
    assert (out["entries"], out["calls"]) == (1, [])


def test_a_shared_title_with_a_trailer_over_it_closes_both_and_stays_on_its_entry() -> None:
    out = _run("sharedTitleWithATrailerOverIt")
    assert (out["at"], out["index"]) == ("/watch", 0)
    assert out["log"] == ["close trailer pop", "close title pop"]


def test_closing_a_search_over_the_grid_keeps_the_grids_entry() -> None:
    out = _run("closingWhatWasNotPushedLeavesTheEntryUnder")
    assert (out["at"], out["calls"], out["top"]) == ("/watch?all=movies", [], "grid")
    assert out["log"] == ["close search replace"]


def test_filters_change_the_entry_and_back_takes_one_view_where_close_takes_all() -> None:
    out = _run("filtersReplaceAndViewsPush")
    assert (out["entries"], out["own"]) == (2, [])
    assert out["one"] == [
        "/watch?genre=action&type=movie&decade=1990",
        "open explore action movie 1990 pop",
    ]
    assert out["all"] == ["/watch", "close explore pop"]


def test_going_to_another_view_closes_the_one_that_was_open() -> None:
    assert _run("anotherViewClosesTheGrid") == {
        "list": ["close grid push"],
        "rows": ["close list push"],
    }


def test_after_a_reload_the_way_back_and_each_scroll_are_still_there() -> None:
    out = _run("reloadKeepsTheWayBack")
    assert out["opened"] == ["open grid movies start", "open title movie-1 start"]
    assert (out["scroll"], out["after"]) == (1500, 700)
    assert (out["calls"], out["at"]) == (["go -2"], "/watch")


def test_back_and_forward_put_scroll_and_focus_back() -> None:
    out = _run("scrollAndFocusComeBack")
    assert out == {"back": [900, "card"], "forward": 300, "restoration": "manual"}


def test_a_layer_that_moves_on_as_forward_opens_it_does_not_throw() -> None:
    assert _run("aLayerMovesOnAsForwardOpensIt") == {"at": "/watch?genre=action#title=movie-1"}


def test_focus_comes_back_to_a_card_s_button_far_out_of_sight() -> None:
    assert _run("focusComesBackToAFarCard")["focus"] == "eye"


def test_focus_that_is_already_somewhere_is_left_there() -> None:
    assert _run("focusALayerPutSomewhereStays")["focus"] == "other"


def test_a_layer_that_places_the_scroll_has_the_last_word() -> None:
    assert _run("aLayerThatPlacesTheScroll")["scroll"] == 640


def test_scroll_waits_for_a_page_that_is_still_filling_unless_the_person_scrolls() -> None:
    assert _run("aPageThatGrows") == {"left": [200, 900], "taken": [200, 50]}


def test_a_step_the_browser_never_makes_still_closes() -> None:
    out = _run("aStepThatNeverComes")
    assert out["before"] == "/watch#title=movie-1"
    assert (out["at"], out["log"]) == ("/watch", ["close title replace"])


def test_a_second_close_during_the_first_is_made_after_it() -> None:
    out = _run("twoClosesInARow")
    assert (out["at"], out["index"]) == ("/watch", 0)
    assert out["log"] == ["close trailer pop", "close title pop"]


def test_a_title_opened_while_another_closes_opens_once_the_other_is_gone() -> None:
    out = _run("aTitleOpenedWhileAnotherCloses")
    assert out["entries"] == ["/watch", "/watch#title=movie-2"]
    assert out["log"] == ["close title pop"]


def test_closing_a_panel_opened_while_a_title_closes_leads_to_the_page() -> None:
    out = _run("aPanelOpenedOverAClosingTitle")
    assert out == {"opened": ["/watch", "/watch?q=x"], "closed": ["/watch"]}


def test_what_is_opened_during_a_step_that_never_comes_still_opens() -> None:
    assert _run("anOpeningWhileAStepThatNeverComes") == {
        "before": "/watch#title=movie-1",
        "at": "/watch#title=movie-2",
        "title": "movie-2",
    }


def test_an_opening_waits_for_both_of_two_closes() -> None:
    out = _run("twoClosesThenAnOpening")
    assert out["entries"] == ["/watch", "/watch#title=movie-2"]
    assert out["log"] == ["close trailer pop", "close title pop"]


def test_a_link_followed_in_the_page_opens_its_layer_and_closes_alone() -> None:
    out = _run("aFollowedLink")
    assert out["opened"] == ["open shelf evicted pop"]
    assert out["closed"] == ["/watch?all=movies", "close shelf replace"]


def test_one_layer_that_fails_does_not_keep_the_others_from_the_address() -> None:
    out = _run("aLayerThatFails")
    assert out["log"][-1] == "open title movie-1 start"
    assert out["thrown"] == 1


def test_a_title_under_its_new_ref_keeps_the_trailer_over_it() -> None:
    out = _run("aTitleUnderANewRef")
    assert out["under"] == "trailer"
    assert (out["at"], out["value"]) == ("/watch#title=movie-9", "movie-9")


def test_the_same_press_twice_is_one_entry() -> None:
    assert _run("samePushTwice")["entries"] == 2


def test_addresses_that_work_today_are_read_and_kept_as_they_are() -> None:
    out = _run("todaysLinks")
    assert out["links"] == [
        ["/watch"],
        ["/watch?q=amber", "open search amber start"],
        [
            "/watch?view=list&sort=size_desc&q=amber",
            "open list view=list&sort=size_desc&q=amber start",
        ],
        ["/watch#title=movie-1", "open title movie-1 start"],
        ["/watch?all=nothing"],
        ["/watch#shelf-reclaimable", "open shelf reclaimable start"],
    ]
    assert out["url"] == [
        "/watch?q=a+b#title=movie-1",
        "/watch?row=recommended",
        "/watch?row=recommended&q=a+b#shelf",
    ]


def test_an_old_link_moved_before_the_start_opens_once() -> None:
    assert _run("beforeStart") == {"before": [], "after": ["open title rec-7 start"]}


def test_back_works_where_the_browser_refuses_storage() -> None:
    assert _run("noStorage")["log"] == ["close grid pop"]


def test_typing_a_search_writes_the_address_once_for_each_change() -> None:
    assert _run("typing") == {"writes": 3, "at": "/watch?all=movies&q=amb"}


def test_whatever_opens_closes_a_preview_but_the_details_that_grow_out_of_it() -> None:
    assert _run("closesThePreview") == [1, 1, 2]


def test_a_page_drawn_anew_each_time_is_let_go_once_it_is_left() -> None:
    assert _run("pagesThatGo") == {"held": 0}


def test_a_page_drawn_anew_is_let_go_while_its_entry_stands() -> None:
    assert _run("pagesThatGoOn") == {"held": 0}


def test_pages_gone_for_good_do_not_push_out_the_scroll_of_those_under_them() -> None:
    assert _run("entriesThatGo") == {"scroll": 700}


def test_the_focus_comes_back_from_under_a_link_the_browser_followed() -> None:
    assert _run("focusUnderAFollowedLink") == {"at": "/watch?all=movies", "focus": "card"}


def test_a_second_back_while_the_first_is_on_its_way_steps_no_further() -> None:
    assert _run("twoBacksInARow") == {"at": "/watch", "calls": ["go -1"]}


def test_each_row_is_put_back_to_where_it_was_scrolled_once_it_is_shown_and_long_enough() -> None:
    out = _run("rowsComeBack")
    assert out["first"] == [1148, 500, 0]
    assert out["then"] == [1148, 1148, 1148]
    assert (out["held"], out["own"], out["fresh"]) == (1148, 10, 0)


def test_a_row_that_loads_late_is_put_back_unless_the_person_scrolls_it() -> None:
    out = _run("rowsThatComeLate")
    assert out == {"movies": 500, "recent": 1148}


def test_a_page_that_goes_on_growing_is_waited_for() -> None:
    assert _run("aSlowPageGrowsBack") == {
        "left": [0, 0],
        "y": 5000,
        "waits": 0,
        "stopped": 900,
    }


def test_a_link_to_the_player_carries_the_whole_address_it_was_followed_at() -> None:
    assert _run("playLinks") == [
        ["/watch/play/7", "1", "/watch?genre=action&decade=1990s#title=movie-7"],
        ["/watch/play/7", "1", "/watch?q=a%26b"],
        ["/watch/play/7", None, "/watch?all=movies"],
        ["/watch/movie/7", None, None],
    ]


def test_a_page_moved_while_it_fills_is_put_back_until_it_has_settled_or_the_person_takes_over() -> (
    None
):
    assert _run("aPageMovedWhileItFills") == {
        "swapping": 2400,
        "settled": 2400,
        "later": 1600,
        "taken": [800] * 5,
        "anchor": "",
    }


def test_a_row_off_the_screen_is_put_back_however_late_the_rest_of_it_loads() -> None:
    out = _run("aRowOffTheScreen")
    assert out["left"] == 1148
    # Inside a resize observer's own pass a read of the layout lays out what the pass had not:
    # Safari then reports the sizes that moved as a loop.
    assert out["told"] == 500


def test_closing_a_title_on_a_page_loaded_again_focuses_its_card_or_the_views_heading() -> None:
    at = "/watch?genre=action"
    assert _run("focusAfterTheTitleOfALoadedPage") == {
        "card": [at, "card"],
        "heading": [at, "heading"],
        "rows": [at, None],
        "shared": "heading",
    }


def test_what_scrolls_frame_after_frame_is_the_persons_and_the_page_is_held_5_s_at_most() -> None:
    assert _run("aPageTheyScrollWithoutAnEvent") == {
        "run": 1500,
        "kept": 1500,
        "shaken": 2400,
        "bounded": 700,
    }


def test_only_a_row_the_person_scrolled_is_kept_where_it_is() -> None:
    assert _run("aRowThatScrollsByItself") == {
        "held": 0,
        "snap": ["none", "", ""],
        "taken": [300, 300, 0],
        "alone": 0,
        "theirs": 164,
    }


def test_a_held_row_that_goes_on_moving_is_the_persons() -> None:
    assert _run("aRowTheyScrollWithoutAnEvent") == {"left": 600}


def test_a_held_row_scrolled_to_a_card_given_the_focus_without_a_key_is_the_persons() -> None:
    assert _run("aRowScrolledToAFocusedCard") == {"focused": 5000, "alone": 0}


def test_a_card_mostly_shown_at_the_held_place_does_not_make_the_row_the_persons() -> None:
    assert _run("aRowScrolledWithAFocusedCardMostlyShown") == {"left": 1148}


def test_a_card_mostly_hidden_at_the_held_place_makes_the_row_the_persons() -> None:
    assert _run("aRowScrolledWithAFocusedCardMostlyHidden") == {"left": 1200}


def test_a_row_that_grows_leaves_a_focused_card_off_the_screen_where_it_is() -> None:
    assert _run("aGrowingRowWithAFocusedCardOffTheScreen") == {"left": 500}


def test_a_swap_leaves_the_page_where_the_person_had_it() -> None:
    assert _run("aSwap") == {"back": 2000, "withTheRow": 1940, "theirs": 1700, "fromTheTop": 90}


def test_a_deep_linked_pane_gets_the_page_under_it_so_back_closes_it_and_stays() -> None:
    out = _run("paneDeepLinked")
    assert out["opened"] == ["open pane settings start"]
    assert out["entries"] == ["/?x=1", "/settings?x=1"]
    assert out["back"] == ["/?x=1", ["leave null", "close pane pop"]]
    # a reload of the pane's own entry puts nothing more under it
    assert (out["reloaded"], out["still"]) == (1, ["open pane profile start"])


def test_back_while_the_pane_holds_it_is_taken_back_and_made_again_only_when_let_go() -> None:
    out = _run("paneHoldsBack")
    assert out["asked"] == ["/settings", ["leave profile"], "go 1"]
    assert out["kept"] == ["/settings", []]
    assert out["twice"] == ["/settings", ["leave null"]]
    assert out["let"] == ["/", ["close pane pop"], "go -2"]


def test_closing_the_pane_steps_back_past_it_without_asking_it() -> None:
    assert _run("paneClosesWithoutAsking") == {"at": "/", "log": ["close pane pop"]}


def test_the_tab_names_what_is_open_and_goes_back_to_the_pages_own_title_when_it_closes() -> None:
    assert _run("theTabNamesWhatIsOpenAndRestoresItsOwnTitle")["seen"] == [
        "Watch \u00b7 mediaman",
        "Watch \u00b7 mediaman",  # a view with no heading of its own
        "Heat \u00b7 mediaman",
        "Watch \u00b7 mediaman",  # Back from the title
        "Watch \u00b7 mediaman",
        "Reclaimable \u00b7 mediaman",
        "Watch \u00b7 mediaman",
    ]


def test_the_bar_names_a_title_as_the_servers_links_do() -> None:
    vectors = json.loads((Path(__file__).parents[2] / "fixtures" / "title_paths.json").read_text())
    out = _run("sharedVectors")
    assert out["slugs"] == [slug for _, slug in vectors["slugs"]]
    assert out["paths"] == [[v["path"], True] for v in vectors["paths"]]


def test_each_kind_of_path_opens_what_its_old_address_did_and_stays_as_typed() -> None:
    by_path = {at: (log, bar, inner) for at, log, bar, inner in _run("typedPaths")}
    assert by_path["/movie/her-2013-1"] == (
        ["open title movie-1 start"],
        "/movie/her-2013-1",
        "#title=movie-1",
    )
    assert by_path["/show/x-1/season-2"][2] == "#title=show-1&season=2"
    assert by_path["/search?q=heat"][0] == ["open search heat start"]
    assert by_path["/genre/action?type=movie"][0] == ["open explore action movie start"]
    assert by_path["/person/12-jane-doe"] == (
        ["open explore 12 start"],
        "/person/12-jane-doe",
        "?person=12",
    )
    assert by_path["/all/movies?sort=az"][0] == ["open grid movies az start"]
    # a title over a grid keeps the grid under it
    assert by_path["/movie/1?all=movies"][0] == [
        "open grid movies start",
        "open title movie-1 start",
    ]
    assert by_path["/show/nope"][0] == []
    assert by_path["/person/9010-Silas-Thorne"][::2] == (
        ["open explore 9010 start"],
        "?person=9010",
    )
    assert by_path["/person/9010-%C3%A9"][::2] == (["open explore 9010 start"], "?person=9010")
    assert by_path["/genre/Drama"][1:] == ("/genre/drama", "?genre=drama")


def test_panes_and_pages_read_as_their_old_addresses_and_back_again() -> None:
    assert _run("paneAndPagePaths") == [
        ["/downloads", "/?you=downloads", "/downloads"],
        ["/library", "/?all=library", "/all/library"],
        ["/history?user=4&page=2", "/?you=history&h=user%3D4%26page%3D2", "/history?user=4&page=2"],
        [
            "/settings/integrations/plex",
            "/?you=settings%2Fintegrations%2Fplex",
            "/settings/integrations/plex",
        ],
        ["/account", "/?you=profile", "/profile"],
        ["/profile?h=x", "/?you=profile&h=x", "/profile"],
    ]


def test_the_pane_s_places_are_paths_and_its_old_addresses_lead_to_them() -> None:
    assert dict(_run("panePlaces")) == {
        "/storage": "/storage",
        "/storage/films": "/storage/films",
        "/#storage": "/storage",
        "/#storage-evicted": "/storage/evicted",
        "/?dl=1": "/downloads",
        "/tvs/pair": "/tvs/pair",
        "/settings/users/3": "/settings/users/3",
        "/downloads/copies/movie-12:better": "/downloads/copies/movie-12:better",
        "/settings/libraries/not-taken/library-2": "/settings/libraries/not-taken/library-2",
        "/storage/activity": "/history",
    }


def test_an_old_link_opens_as_before_and_the_bar_then_shows_its_path() -> None:
    assert _run("oldLinks") == [
        [["open grid movies start", "open title movie-1 start"], "/movie/1?all=movies", 1],
        [["open pane storage/reclaimable start"], "/storage/reclaimable", 2],
        [["open search heat start"], "/search?q=heat", 1],
        [["open explore action movie start"], "/genre/action?type=movie", 1],
        # a pane gets the page under it, as a deep link to it always did
        [["open pane history start"], "/history?user=4", 2],
    ]


def test_a_wrong_name_opens_the_title_and_its_own_name_corrects_the_bar_in_place() -> None:
    out = _run("wrongName")
    assert out["opened"] == ["open title movie-77 start"]
    assert (out["named"], out["other"]) == ("/movie/amelie-2001-77", "/movie/amelie-2001-77")
    assert (out["entries"], out["calls"]) == (1, [])


def test_any_name_opens_a_person_and_their_own_name_corrects_the_bar_in_place() -> None:
    out = _run("wrongPersonName")
    assert out["opened"] == ["open explore 9010 start"]
    assert (out["named"], out["entries"]) == ("/person/9010-silas-thorne", 1)


def test_what_opens_pushes_its_path_and_back_and_forward_follow_it() -> None:
    out = _run("pushAndBackByPath")
    assert out["pushed"] == ["push /all/movies", "push /movie/heat-1995-1?all=movies"]
    assert out["back"] == ["/all/movies", ["close title pop"]]
    assert out["forward"] == ["/movie/heat-1995-1?all=movies", ["open title movie-1 pop"]]


def test_the_player_is_sent_back_to_the_path_without_a_panel_over_it() -> None:
    assert _run("playFromPath") == [
        "/watch/play/7?from=%2Fshow%2Fseverance-9",
        "/watch/play/7?from=%2Fall%2Fmovies",
    ]


def test_a_close_says_once_when_it_has_run_its_course_whether_made_or_given_up() -> None:
    out = _run("closeSaysWhenDone")
    # Not before the step is made, then once, the title shut.
    assert (out["madeAtOnce"], out["made"]) == ([], [None])
    assert out["lost"] == [None]
    assert out["waited"] == [None]
    # A close that waited on a step lost, or was put aside, never came: the title is still open.
    assert out["waitedLost"] == ["movie-1"]
    assert out["putAside"] == ["movie-1"] and out["putAsideAfter"] == ["movie-1"]
    assert out["nothing"] == [None]
