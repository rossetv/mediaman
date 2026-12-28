"""The Watch page's search bar, its results and the category and person pages, run under
node against a fake DOM."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness
from tests.unit.web._css import rules as css_rules
from tests.unit.web._css import style

HARNESS = Path(__file__).parent / "js" / "watch_search_harness.js"


_run = partial(run_harness, HARNESS)


def test_the_library_group_shows_before_tmdb_answers_and_tmdb_fills_its_own_place() -> None:
    out = _run("libraryFirst")
    assert out["debounce"] == 200
    assert out["urls"] == ["/api/watch/search?q=orchard", "/api/watch/search/tmdb?q=orchard"]
    early = out["afterLibrary"]
    assert early["heads"] == ["More in your library", "Not in your library"]
    assert early["libraryRefs"] == ["movie-1"]
    assert early["skeleton"] is True
    assert early["shown"] is True
    # Keep is an admin's, and never on a search card, whatever the title carries.
    late = out["afterTmdb"]
    assert late["heads"] == ["More in your library", "Not in your library"]
    assert late["counts"] == ["1 title", "1 title"]
    assert late["skeleton"] is False
    assert late["href"] == "#title=tmdb-movie-9"
    assert late["badge"] is True
    assert late["sub"] == "Movie · 2020"
    assert late["status"] == ("2 in your library, 1 not in your library for “orchard”")


def test_two_titles_read_in_the_same_words_are_told_apart_and_no_other_is_added_to() -> None:
    out = _run("twoOfAName")

    assert out["cards"] == [
        ", in English",
        ", original title La Route, in French",
        "",
        ", 1 of 2 with this name",
        ", 2 of 2 with this name",
    ]


def test_a_library_group_that_shows_only_some_of_what_was_found_says_of_how_many() -> None:
    out = _run("someOfMany")
    assert out["count"] == "296 titles"
    assert out["status"].startswith("3 of 297 in your library for")
    # Asked again, it says so until the answer is in.
    assert out["again"] == "296 titles"
    # Of a category's own titles, one that matches by name was counted already.
    assert out["category"] == "297 titles"


def test_a_title_watch_cannot_open_leads_nowhere_and_has_its_menu() -> None:
    out = _run("unheld")
    assert out["titles"] == ["Orchard Keepers", "Orchard Elsewhere", "Orchard Other"]
    assert (out["href"], out["ref"], out["tabIndex"]) == (None, None, 0)
    assert (out["more"], out["id"]) == ("More for Orchard Elsewhere", "900")
    assert out["libraryHasNone"] is True
    assert out["best"] == "Zeta Front"


def test_a_change_to_a_title_watch_cannot_open_shows_where_it_was_found() -> None:
    out = _run("unheld")
    assert out["busy"] == [True, "true", False]
    assert out["failed"] == [False, None, False, 1]
    assert out["done"] == [False, None, False, 2]
    assert out["kept"] == [True, True, ["More in your library"]]
    assert out["gone"] == [["Orchard Keepers", "Orchard Other"], True]
    assert out["other"] == 0


def test_an_undo_from_a_leaving_toast_gives_the_focus_to_its_title() -> None:
    assert _run("unheldFocus")["afterUndo"] == "Orchard Elsewhere"


def test_the_last_library_title_deleted_gives_the_focus_to_a_card_not_a_heading() -> None:
    titles, focused = _run("unheldFocus")["afterDelete"]
    assert "Orchard Elsewhere" not in titles
    assert focused in {"Orchard Keepers", "Orchard Road"}


def test_the_only_title_found_deleted_gives_the_focus_to_the_search_field() -> None:
    assert _run("onlyCardDeleted") == {"cards": [], "focused": "watch-search"}


def test_a_reply_to_an_older_or_shorter_query_is_dropped() -> None:
    out = _run("staleReply")
    assert out["afterOlder"] == ["New"]
    assert out["shortCalls"] == ["/api/watch/search?q=a", "/api/watch/search/tmdb?q=a"]
    assert out["afterShort"] == {"titles": ["Short"], "heads": ["More in your library"]}


def test_a_failed_tmdb_group_keeps_the_library_and_retries_alone() -> None:
    out = _run("tmdbFailed")
    assert out["heads"] == ["More in your library", "Not in your library"]
    assert out["libraryCards"] == ["Orchard Keepers"]
    assert out["alert"] == 1
    assert out["retryUrls"] == ["/api/watch/search/tmdb?q=orchard"]
    assert out["retrying"] is True
    assert out["after"]["titles"] == ["Orchard Keepers", "Orchard Road"]


def test_nothing_found_shows_only_when_both_groups_are_empty() -> None:
    out = _run("nothing")
    assert out["whileWaiting"] is None
    assert out["help"] is True
    assert out["line"] == "No matches for “zzqx”"
    assert out["status"] == "No matches for “zzqx”"
    assert out["tmdbOnly"] == {"line": None, "heads": ["Not in your library"]}


def test_what_a_misspelt_title_may_have_meant_is_offered_as_a_guess_to_press() -> None:
    assert _run("meant") == {
        "atOnce": 0,
        "asked": 1,
        "line": "Did you mean",
        "names": ["Orchard Road", "Orchard"],
        "status": "No matches for “orchrd”. Did you mean Orchard Road, or Orchard?",
        "typed": "Orchard Road",
        "whenFound": 0,
    }


def test_without_tmdb_the_hint_links_for_admins_and_never_says_tmdb_to_viewers() -> None:
    out = _run("notConfigured")
    # The one other question is the best match's preview.
    assert out["admin"]["calls"] == 2
    assert out["admin"]["href"] == "/settings#setg-integrations"
    assert "Connect TMDB" in out["admin"]["text"]
    assert out["viewer"]["calls"] == 2
    assert out["viewer"]["href"] is None
    assert "tmdb" not in out["viewer"]["text"].lower()
    assert out["empty"]["admin"]["line"] == "No matches for “zzqx”"
    assert out["empty"]["admin"]["href"] == "/settings#setg-integrations"
    assert "Connect TMDB" in out["empty"]["admin"]["text"]
    assert out["empty"]["viewer"]["href"] is None
    assert "tmdb" not in out["empty"]["viewer"]["text"].lower()
    assert "library" in out["empty"]["viewer"]["text"]
    assert out["fromReply"] is True


def test_a_title_of_one_letter_is_searched_for_outside_the_library_too() -> None:
    out = _run("short")
    assert [u for u in out["urls"] if "/search" in u] == [
        "/api/watch/search?q=M",
        "/api/watch/search/tmdb?q=M",
    ]
    assert (out["best"], out["titles"]) == ("M", ["Zeta Front"])


def test_clearing_returns_to_browse_keeps_focus_and_drops_q_from_the_address() -> None:
    out = _run("clear")
    assert out["withQ"] == "/movie/2?foo=1&q=orchard"
    assert out["url"] == "/movie/2?foo=1"
    assert (out["value"], out["focus"], out["browse"], out["results"]) == ("", True, True, True)
    assert (out["status"], out["groups"]) == ("", 0)
    assert out["index"] == 0  # typing and clearing leave nothing for Back to undo


def test_a_search_is_one_entry_back_is_the_rows_and_forward_the_search() -> None:
    out = _run("searchEntry")
    assert out["typed"] == ["/search?q=o", 2, 0]
    assert out["more"] == ["/search?q=orchard+road", 2]
    assert out["back"] == ["/", "", "browse", 700]
    assert out["forward"] == [
        "/search?q=orchard+road",
        "orchard road",
        "results",
        "/api/watch/search?q=orchard%20road",
    ]
    assert out["linked"] == ["/", 1]
    assert out["restored"] == ["/search?q=orchard", 1]


def test_a_search_typed_while_the_last_is_still_leaving_is_not_lost() -> None:
    assert _run("emptiedAndTyped") == [
        "/search?q=lantern",
        "lantern",
        "results",
        2,
        ["orchard", "lantern"],
    ]


def test_what_was_typed_over_an_emptied_search_outlives_the_step_back_to_a_category() -> None:
    assert _run("emptiedAndTypedOnCategory") == ["/search?q=lantern", "lantern", "results", True]


def test_search_cards_put_the_title_ref_on_the_link_so_focus_can_return_to_it() -> None:
    out = _run("cardLink")
    assert out["refs"] == ["movie-1", "tmdb-movie-9"]
    assert out["tags"] == ["A", "A"]
    assert out["onArticle"] == 0


def test_after_a_retry_focus_goes_to_the_rebuilt_group() -> None:
    out = _run("retryFocus")
    assert out["whileLoading"] is True  # nowhere to go until the answer is in
    assert out["tmdbOk"] == "results-group__title|Not in your library"
    assert out["tmdbOkInGroup"] is True
    assert out["heldPage"] == {"preventScroll": True}
    assert out["headingFocusable"] == -1
    assert out["failedAgain"] is True
    assert out["library"] == "results-group__title|More in your library"


def test_both_searches_failing_is_one_line_with_one_try_again_that_runs_both() -> None:
    out = _run("bothFailed")
    assert out["text"] == "Couldn’t search just now.Try again"
    assert (out["alerts"], out["groups"], out["buttons"]) == (1, 0, 1)
    assert out["status"] == "Couldn’t search just now."
    assert out["retryUrls"] == ["/api/watch/search?q=orchard", "/api/watch/search/tmdb?q=orchard"]
    assert out["focus"] is True
    assert out["heldPage"] == {"preventScroll": True}


def test_an_empty_library_with_tmdb_down_says_so_in_the_status_and_above_the_error() -> None:
    out = _run("libraryEmptyTmdbFailed")
    assert out["waiting"] is True
    assert out["status"] == "No matches in your library for “zephyrine”"
    assert out["line"] == "Nothing in your library matches"
    assert out["above"] is True
    assert out["heads"] == ["Not in your library"]
    assert out["alerts"] == 1


def test_the_results_are_there_at_once_while_the_rows_leave_and_clearing_brings_them_back() -> None:
    out = _run("viewFade")
    assert out["during"] == ["browse,results", True]
    assert out["after"] == ["results", False]
    # Cleared, the rows come back once the results have faded from over them.
    assert out["leaving"] == ["", False]
    assert out["back"] == ["browse", False]
    # Cleared half-way: the timer that would have hidden the rows is off.
    assert out["quick"] == ["browse", False]
    assert out["left"] == 0
    assert out["reduced"] == ["results", False]


def test_rows_coming_back_under_a_title_wait_for_what_flies_over_them() -> None:
    assert _run("rowsWaitToComeBack") == {
        "waiting": ["", False],
        "landed": ["browse", False],
        "reduced": "browse",
    }


def test_a_result_leaving_or_crossing_the_page_keeps_its_thumb_s_mask_under_an_id_of_its_own() -> (
    None
):
    out = _run("ghostMasks")
    drawn = [g for g in out["ghosts"] if g["used"]]
    assert len(drawn) == 2 and all(g["own"] for g in drawn)
    assert out["unique"]


def test_a_new_search_while_the_last_results_leave_ends_in_one_clean_view() -> None:
    out = _run("settledAfterFade")
    clean = {"skeleton": 0, "pages": 1, "leaving": 0}
    assert out["nothing"] == {"heads": [], "titles": [], "line": "No matches for “zzqx”", **clean}
    # What is leaving is a picture: nothing finds a title or a Keep button in it.
    assert out["midway"] is False
    assert out["chained"] == {
        "heads": ["More in your library"],
        # Named in full, it is the best match; the other stays a card.
        "best": "Harrow",
        "titles": ["Zeta Front"],
        "line": None,
        **clean,
    }


def test_enter_searches_at_once_and_on_a_phone_puts_the_keyboard_away() -> None:
    out = _run("enter")
    for where in ("phone", "desk"):
        assert out[where]["urls"] == [
            "/api/watch/search?q=orchard",
            "/api/watch/search/tmdb?q=orchard",
        ]
        assert out[where]["prevented"] is True
    assert (out["phone"]["focus"], out["desk"]["focus"]) == (False, True)


def test_a_search_in_the_address_opens_on_its_results_with_the_rows_never_shown() -> None:
    out = _run("openedOnResults")
    assert out["urls"] == ["/api/watch/search?q=orchard", "/api/watch/search/tmdb?q=orchard"]
    assert out["before"] == {"results": False, "browse": True, "skeleton": False}
    assert out["waited"] is True
    assert out["clear"] is True
    assert out["after"] == {"results": False, "browse": True, "titles": ["Orchard Keepers"]}
    assert out["cleared"] == {"results": True, "browse": False}
    assert out["none"] == {"skeleton": 0, "line": "No matches for “zzqx”"}


def test_what_radarr_or_sonarr_has_is_never_under_available_to_download() -> None:
    out = _run("heldByArr")
    assert out["heads"] == ["More in your library", "Not in your library"]
    assert out["titles"] == ["in_library", "partial", "null"]
    assert out["counts"] == ["2 titles", "1 title"]
    assert out["badge"] == "Ready"


def test_a_download_badge_names_its_percentage_and_a_library_one_its_class() -> None:
    out = _run("stateBadges")
    assert out["texts"] == ["Downloading 95%", "Downloading", "Almost ready"]
    assert out["said"] == [["Downloading "], [], []]
    assert out["owned"].endswith("watch-badge--in")


def test_a_download_that_stands_still_says_so_beside_how_far_it_got() -> None:
    assert _run("stateBadges")["held"] == ["34% · On hold", "On hold"]


def test_a_badge_says_importing_by_the_rule_every_page_shares() -> None:
    assert _run("stateBadges")["shared"] == "Almost ready"


def test_a_download_radarr_will_not_import_says_it_needs_attention_and_never_importing() -> None:
    text, cls = _run("stateBadges")["stuck"]
    assert text == "Needs attention"
    assert cls.endswith("watch-badge--queued")


def test_a_poster_both_searches_found_stays_and_one_whose_state_changed_is_drawn_anew() -> None:
    out = _run("kept")
    assert out["waiting"] is True
    assert out["dimmed"] == "true"
    # The library's answer waits a moment for TMDB's, over the results there were.
    assert out["held"] == ["Orchard Keepers", "Orchard Road"]
    # TMDB has not answered yet: what it said before and still fits is not taken away.
    assert out["early"] == [["Orchard Rise", "Orchard Keepers", "Orchard Road"], True]
    assert out["same"] is True
    assert out["redrawn"] == "Downloading 4%"
    assert out["titles"] == ["Orchard Rise", "Orchard Keepers", "Orchard Road"]


def test_a_held_title_that_only_tmdb_found_stands_in_the_library_group() -> None:
    out = _run("heldByTmdb")
    assert out["heads"] == ["More in your library", "Not in your library"]
    assert out["titles"] == ["Orchard Keepers", "Le Verger", "Orchard Road"]
    assert out["counts"] == ["2 titles", "1 title"]
    assert out["status"].startswith("3 in your library, 1 not in your library")
    assert out["alone"] == [[], None, "/watch/movie/2", "Amélie"]
    assert out["again"] == "Amélie"
    assert out["many"] == "80 titles"


def test_without_motion_a_typed_search_draws_nothing_until_the_library_answers() -> None:
    out = _run("firstDrawWaits")
    assert out["still"] == [0, []]
    assert out["stillAnswered"][0][0] == "More in your library"
    assert out["stillAnswered"][1] == ["Mara Rises"]
    assert out["stillSlow"] is True


def test_a_search_the_address_opened_waits_a_moment_for_the_library_when_tmdb_answers_first() -> (
    None
):
    out = _run("firstWaitsForLibrary")
    assert out["early"] == [True, 0, ["More in your library", "Not in your library"], 0]
    assert out["late"] == [True, 0, ["More in your library", "Not in your library"], 0]
    assert out["slow"] == [["In your library", "Not in your library"], True]


def test_the_library_landing_under_a_shown_skeleton_glides_what_follows_into_place() -> None:
    assert _run("libraryLandingGlidesHeading") == {"opened": True}


def test_a_typed_search_the_library_has_nothing_for_never_shows_a_heading_over_nothing() -> None:
    out = _run("typedSearchOutsideTheLibrary")
    # Skeletons stand alone while the library is out, whichever answers first.
    assert out["tmdb"] == [[[], True], [[], True], [["Not in your library"], False]]
    assert out["lib"] == [[[], True], [[], True], [["Not in your library"], False]]


def test_a_typed_search_with_titles_in_both_sections_draws_the_library_first_in_either_order() -> (
    None
):
    out = _run("typedSearchBothSections")
    both = [["More in your library", "Not in your library"], False, 0]
    assert out["tmdb"] == [[[], True], both]
    assert out["lib"] == [[["More in your library", "Not in your library"], True], both]


def test_a_library_that_never_answers_does_not_hold_back_what_tmdb_found() -> None:
    out = _run("typedLibraryHangs")
    assert out["held"] == [[], False]
    assert out["capped"] == [["Not in your library"], False]
    assert out["late"] == [["More in your library", "Not in your library"], False]


def test_no_matches_is_drawn_once_though_the_wait_for_the_library_runs_out_after_it() -> None:
    assert _run("nothingSaidOnce") == {"said": True, "kept": True, "count": 1}


def test_no_matches_comes_in_only_once_the_results_it_replaces_have_faded() -> None:
    out = _run("nothingAfterTheResultsGo")
    assert len(out["fade"]) == 1 and len(out["rise"]) == 1
    delay, fill = out["rise"][0]
    assert delay >= out["fade"][0]
    assert fill == "backwards"


def test_results_going_out_hold_what_moves_in_them_and_leave_without_a_list_of_animations() -> None:
    out = _run("leavingHoldsWhatMoves")
    # A rise inside them stops where it shows; a shimmer that never ends is left alone.
    assert out["listed"] == {
        "held": [["kept", "rise"], ["stopped", "rise"]],
        "left": True,
        "gone": True,
    }
    # A browser that animates but cannot list its animations still fades them out and takes them away.
    assert out["unlisted"] == {"held": [], "left": True, "gone": True}


def test_neighbours_that_swap_leave_and_arrive_in_place_and_a_row_moving_along_slides() -> None:
    out = _run("glideSwapAndShift")
    assert out["swap"] == {"slid": [], "left": ["b", "c"], "waits": [["b", True], ["c", True]]}
    # Each slides one place along, and the one that arrives first lets the first leave its place.
    assert out["shift"] == {"slid": ["a", "b", "c"], "left": [], "waits": [["x", True]]}


def test_a_card_gone_from_where_another_slides_fades_before_their_words_meet() -> None:
    assert _run("glideOverAFadingCopy") == {"a": True, "z": False}


def test_a_card_leaving_dimmed_results_fades_from_its_dim_and_what_arrives_comes_as_one_set() -> (
    None
):
    out = _run("glideDimmedAndOneSet")
    assert out["from"] <= 0.5
    keys = [k for k, _ in out["rise"]]
    delays = [d for _, d in out["rise"]]
    assert keys == ["c", "d", "e"]
    # c lands where b fades, so the whole set waits for it, and keeps its order.
    assert delays[0] > 0 and delays == sorted(delays) and delays[1] > delays[0]


def test_a_skeleton_rises_only_once_its_answer_is_late_and_a_redraw_does_not_hurry_it() -> None:
    out = _run("glideLateStaysLate")
    assert len(out["first"]) == 1 and out["first"][0] >= 100
    assert out["again"] == 0


def test_a_card_gone_and_back_in_the_next_step_stays_where_it_was() -> None:
    assert _run("glideGoneAndBack") == {"rose": [], "left": 0, "shown": ["a", "g"]}


def test_a_phrase_that_names_a_category_lists_its_titles_each_once() -> None:
    out = _run("phraseResults")
    assert out["urls"][2] == "/api/watch/explore?genre=action&type=movie"
    assert out["waiting"] is True
    assert out["titles"] == ["Orchard Keepers", "Held", "Staying", "Not held"]
    assert out["counts"] == ["3 titles", "1 title"]
    assert out["status"].startswith("3 in your library, 1 not in your library")
    assert out["failed"] == [1, None]


def test_arrows_move_one_highlight_esc_undoes_a_step_at_a_time_and_enter_opens_it() -> None:
    out = _run("keys")
    # The rows behind the sheet are hidden from assistive tech, not made inert, which restyles them all.
    assert out["open"] == [True, False, False, "true", "true"]
    assert out["tile"] == [["watch-option-try-0=true"], "watch-option-try-0"]
    assert out["dropped"] == [[], True]
    # The sheet closes and the focus stays in the field, so Tab goes on from there.
    assert out["closed"] == [False, False, None, True]
    assert out["script"] is False
    # With nothing left to undo and no sheet, Escape is left to the page.
    assert out["left"] == [True, False, True, True]
    assert out["row"] == ["watch-option-c-action=true"]
    assert out["none"] == []
    assert out["cleared"] == ["", "browse", True]
    assert out["opened"] == "/genre/action"


def test_escape_in_an_empty_field_closes_what_is_open_keeps_the_focus_and_then_is_the_page_s() -> (
    None
):
    out = _run("escapeInEmptyField")
    # Each row: Escape taken, focus in the field, field open, sheet on.
    # A category's page on a desk: the first Escape goes on to the page, which goes back.
    assert out["deskPage"]["first"] == [False, True, True, False]
    # On a phone the open field covers the bar: the first closes it and the next is the page's.
    assert out["phonePage"]["before"] == [True, True, False]
    assert out["phonePage"]["first"] == [True, True, False, False]
    assert out["phonePage"]["second"] == [False, True, False, False]
    # Over the rows the first closes the sheet, the focus left in the field.
    assert out["deskSheet"]["before"] == [True, True, True]
    assert out["deskSheet"]["first"] == [True, True, True, False]
    assert out["deskSheet"]["second"] == [False, True, True, False]
    assert out["phoneSheet"]["first"] == [True, True, False, False]
    assert out["phoneSheet"]["second"] == [False, True, False, False]
    # A letter typed after opens the field again.
    assert out["phoneSheet"]["typed"][:2] == [True, True]


def test_slash_goes_to_the_field_but_not_from_a_field_or_behind_a_dialog() -> None:
    out = _run("slash")
    assert (out["plain"], out["sheet"]) == (True, True)
    assert (out["modified"], out["field"], out["dialog"]) == (False, False, False)
    assert out["inert"] is False


def test_without_tmdb_the_field_opens_no_sheet() -> None:
    assert _run("noSheet") == {"sheet": False, "suggested": []}


def test_a_category_opened_from_a_search_goes_back_to_the_search_and_its_results() -> None:
    out = _run("categoryAndBack")
    assert (out["url"], out["entries"]) == ("/genre/action", 3)
    assert (out["value"], out["token"], out["title"]) == ("", "Action", "Action")
    assert out["shown"] == "results"
    assert out["cards"] == []  # nothing of the search is left beside it
    # Its results stand again before the server has answered.
    assert out["back"] == {
        "url": "/search?q=action",
        "value": "action",
        "token": None,
        "titles": ["Orchard Keepers", "Orchard Road"],
        "explore": False,
        "stopped": True,
    }


def test_typing_on_a_category_is_an_entry_of_its_own_and_the_cross_goes_to_the_rows() -> None:
    out = _run("typeOnCategory")
    genre = "/genre/action?sort=newest"
    assert out["first"] == [
        genre,
        1,
        ["/api/watch/explore?genre=action&sort=newest&after="],
        "results",
    ]
    assert out["typed"] == ["/search?q=o", 2, False, True]
    assert out["more"] == ["/search?q=orchard", 2]
    assert out["back"] == [genre, "", True, False]
    assert out["cleared"] == ["/", "browse", True]


def test_a_category_s_place_that_is_no_longer_read_starts_its_list_anew_as_chosen() -> None:
    out = _run("stalePlace")
    assert out["asked"] == "/api/watch/explore?genre=action&sort=newest&decade=2010s&after="
    assert out["url"] == "/genre/action?sort=newest&decade=2010s"
    assert out["years"] == "2010s"
    assert (out["set"], out["next"]) == ([[1, "2,2", True]], "2,2")


def test_a_person_s_title_that_only_radarr_or_sonarr_has_is_in_the_library() -> None:
    assert _run("personHeldByArr") == [
        "In your library2 titles",
        "T1Movie · 2020",
        "T2Movie · 2020",
        "Not in your library1 title",
        "T3Movie · 2020",
    ]


def test_films_and_tv_in_one_order_are_asked_to_go_on_from_where_each_stands() -> None:
    assert _run("orderedPages") == [
        ["&sort=newest&after=", "&sort=newest&after=1-5%2C1-9"],
        ["&type=movie&sort=newest", "&type=movie&sort=newest&page=2"],
        ["", "&page=2"],
    ]


def test_the_filters_change_the_address_in_place_and_the_last_one_pressed_wins() -> None:
    out = _run("filters")
    assert out["before"] == "Popular movies and TV"
    assert out["loaded"] == ["Popular movies and TV · 1,280 titles", 1, 2]
    assert out["asked"] == [
        "/api/watch/explore?genre=action&type=movie",
        "/api/watch/explore?genre=action&type=movie&sort=top_rated",
    ]
    assert out["address"] == ["/genre/action?type=movie&sort=top_rated", 1]
    assert out["set"][0] == [1, 2, True]
    assert out["said"] == "Top rated movies · 7 titles"  # not the late answer's 9
    assert out["pressed"] == ["Movies", "Top rated", "Anywhere"]
    # After a failure the grid says what is wrong, without asking once more.
    assert out["failed"] == [0, 1, False]
    assert out["again"] == 4


def test_a_category_of_films_alone_offers_no_kind_to_choose() -> None:
    out = _run("oneKind")
    assert out["hidden"] is True
    assert out["says"] == "Popular movies"
    assert out["url"] == "/api/watch/explore?genre=horror"
    # A link that asks for a kind it has not lists all it has.
    assert out["linked"] == ["/genre/horror", "/api/watch/explore?genre=horror"]


def test_a_persons_page_lists_what_the_library_holds_first_under_its_own_heading() -> None:
    out = _run("person")
    assert (out["title"], out["token"]) == ("Mara Ellison", "Mara Ellison")
    # Under the photo, for when it does not load: after it, which is how its style hides them.
    assert out["letters"] == ["IMG", "ME"]
    assert out["facts"] == "Actor · 3 in your library, 2 more"
    assert out["status"] == "Mara Ellison, 5 titles"
    assert out["photo"] == "/api/watch/img/tmdb/w342/p.jpg"
    assert [t.split("Movie")[0] for t in out["first"]] == ["In your library3 titles", "T1", "T2"]
    # The heading that was printed on the first page is not printed again on the second.
    assert [t.split("Movie")[0] for t in out["second"]] == [
        "T3",
        "Not in your library2 titles",
        "Waiting its turnT4",
        "Waiting its turnT5",
    ]


def test_a_persons_page_says_what_the_cards_of_a_cast_say() -> None:
    out = _run("personAbout")
    told = {
        "born": "Born 1950, died 2019, aged 69",
        "bio": "A long life.",
        "known": [["movie-1", "Salt"], ["tmdb-movie-9", "Road"]],
        "hidden": [False, False, False],
        "skeletons": 0,
    }
    assert (out["told"], out["again"], out["retried"]) == (told, told, told)
    waiting = out["waiting"]
    assert (waiting["hidden"], waiting["skeletons"] > 0) == ([False, False, False], True)


def test_a_persons_story_opens_only_where_it_is_cut() -> None:
    out = _run("personAbout")
    assert out["more"] == [
        ["More", "false", False, False],
        ["Less", "true", False, True],
        ["More", "false", False, False],
    ]
    assert out["short"] is True


def test_nothing_stands_where_nothing_is_known_of_a_person() -> None:
    out = _run("personAbout")
    for state in ("bare", "failed"):
        assert (out[state]["hidden"], out[state]["skeletons"]) == ([True, True, True], 0)


def test_what_a_person_is_known_for_is_a_row_of_watch_cards_in_who_they_are() -> None:
    out = _run("personKnownRow")
    assert out["cards"] == ["movie-1", "tmdb-movie-9"]
    assert (out["inHead"], out["beforeTitles"]) == (True, True)


def test_who_a_person_is_comes_though_their_titles_wait_below_the_fold() -> None:
    out = _run("personKnownRow")
    assert (out["title"], out["grid"]) == ("Mara Ellison", 0)


def test_a_person_who_cannot_be_had_is_said_so_though_their_titles_wait_below_the_fold() -> None:
    out = _run("personEarlyFails")
    assert out["failed"] == {
        "title": "Couldn’t load this person",
        "skeletons": 0,
        "known": True,
        "stopped": False,
    }
    assert (out["gone"]["title"], out["gone"]["stopped"]) == ("Person not found", True)


def test_a_first_answer_about_someone_no_longer_open_is_not_shown() -> None:
    out = _run("personEarlyStale")
    for how in ("answer", "fail"):
        assert out[how] == {
            "title": "Tomas Adeyemi",
            "facts": "",
            "known": 0,
            "bio": True,
            "token": "Tomas Adeyemi",
            "said": False,
        }, how


def test_no_titles_are_counted_of_a_person_who_has_none() -> None:
    assert _run("personBare") == "Actor"


def test_a_persons_story_is_cut_only_once_it_has_closed() -> None:
    assert _run("storyCloses") == [[True, False], [False, True], [True, False], [False, False]]


def test_every_category_has_its_own_drawing_and_no_picture() -> None:
    tiles = _run("categoryTiles")
    assert [t[:3] for t in tiles] == [
        [name, 0, "watch-line"] for name in ("Action", "War", "Made up")
    ]
    assert len({t[3] for t in tiles}) == 3


def test_people_who_lead_stay_while_more_is_typed() -> None:
    out = _run("peopleLead")
    assert [out[state]["leads"] for state in ("asked", "half", "still", "title", "nobody")] == [
        True,
        True,
        True,
        False,
        False,
    ]
    assert out["half"]["none"] == ["No title matches “mara”"]


def test_a_persons_titles_are_asked_for_again_and_who_they_are_is_not() -> None:
    out = _run("person")
    assert out["kept"] == [2, ["known_for", "person"]]
    assert out["again"] == ["/api/watch/person/9001"]
    assert [t.split("Movie")[0] for t in out["now"]] == ["In your library1 title", "T1"]
    assert out["back"] == "Mara Ellison"


def test_a_persons_title_is_listed_once_and_a_page_of_repeats_leads_on_to_the_next() -> None:
    out = _run("personPages")
    assert [t.split("Movie")[0] for t in out["first"]] == [
        "In your library2 titles",
        "T1",
        "Not in your library4 titles",
        "T2",
    ]
    # Held, but found after the rest had begun: no heading, and its badge says so.
    assert [t.split("Movie")[0] for t in out["cards"]] == ["T3", "ReadyT4"]
    assert (out["next"], out["calls"]) == (4, 4)
    assert out["last"] == [0, None]


def test_esc_and_back_leave_a_category() -> None:
    out = _run("leaveCategory")
    assert out["menus"] == "/genre/action?type=tv"
    assert out["linked"] == ["/", 1, "browse", True]
    assert out["opened"] == [["/genre/action", 1], "/", 0, "browse"]


def test_what_is_typed_is_read_as_a_category_a_kind_an_order_and_a_decade() -> None:
    assert _run("phrases") == [
        ["action", "action", "movie", "popular", None],
        ["science-fiction", "science-fiction", "all", "popular", None],
        ["science-fiction", "science-fiction", "tv", "popular", None],
        ["horror", "horror", "all", "newest", "1990s"],
        ["action", "action", "movie", "popular", "2010s"],
        ["", None, "tv", "popular", None],
        ["news", None, "all", "newest", None],
        ["horror", "horror", "all", "popular", None],  # horror has no TV of its own
        ["", None, "all", "popular", None],
        ["", None, "all", "popular", None],
    ]


def test_an_enter_held_down_or_ending_a_composition_searches_nothing() -> None:
    assert _run("enterNotAsked") == 0


def test_a_library_result_carries_its_mark_and_eye() -> None:
    assert _run("marks") == [["movie/1", True, 1], [None, False, 0]]


def test_an_evicted_card_is_drawn_as_any_title_s_with_the_badge_of_its_download() -> None:
    out = _run("evictedCard")
    resting, coming, queued = out["resting"], out["coming"], out["queued"]
    assert resting["classes"] == "watch-card has-tools"
    assert (resting["sub"], resting["badges"], resting["imgs"]) == ("Movie · 2019", [], 1)
    assert all(b.startswith("card-tool ") for b in resting["buttons"])
    assert coming["badges"] == ["Downloading 40%"]
    assert queued["badges"] == ["Waiting its turn"]


def test_a_search_before_the_categories_are_in_waits_for_them_and_lists_its_own() -> None:
    out = _run("lateCategories")
    assert out["waiting"] == [None, True]
    assert out["asked"] == ["/api/watch/explore?genre=action&type=movie"]
    assert out["suggested"] == "Action movies | Category · Popular"
    assert out["titles"] == ["Held"]


def test_categories_that_come_late_are_suggested_for_what_was_typed_meanwhile() -> None:
    out = _run("lateCategories")
    assert (out["early"], out["typed"] > 0) == ([], True)


def test_a_search_ends_without_the_categories_when_they_cannot_be_had() -> None:
    assert _run("lateCategories")["without"] == [None, False, 1]


def test_a_category_that_is_not_there_says_so_with_a_way_back_and_nothing_to_try_again() -> None:
    out = _run("badLinks")
    genre = out["genre"]
    assert (genre["title"], genre["pill"]) == ("Category not found", "Category")
    assert (genre["stopped"], genre["filters"], genre["back"]) == (True, 0, 1)
    assert "not found" in genre["status"]
    assert out["away"] == ["/", "browse"]
    # A touch screen's keyboard would come up over the rows.
    assert out["focus"] == ["watch-search", "main-content"]


def test_a_person_who_is_not_there_is_said_to_be_so() -> None:
    person = _run("badLinks")["person"]
    assert (person["title"], person["stopped"], person["back"]) == ("Person not found", True, 1)
    assert person["outline"] is False


def test_a_person_who_cannot_be_had_just_now_has_a_heading_and_may_be_tried_again() -> None:
    failed = _run("badLinks")["failed"]
    assert failed["title"] != ""
    assert (failed["stopped"], failed["back"], failed["outline"]) == (False, 0, False)
    assert _run("badLinks")["broken"]["title"] == "Action"


def test_a_decade_that_is_not_listed_is_dropped_from_the_link() -> None:
    out = _run("badLinks")
    first = "/api/watch/explore?genre=action"
    assert out["decade"] == ["/genre/action", [first]]
    assert out["late"][0] == "/genre/action"
    assert out["late"][1][-1] == first
    assert out["listed"][0] == "/genre/action?decade=1990s"


def test_the_sheet_closes_an_open_preview() -> None:
    assert _run("sheetOverPreview") == [1, True]


def test_keys_pressed_during_a_composition_are_left_to_it() -> None:
    untouched = [0, [False, False], "act", 0]
    page = "/genre/action"
    assert _run("composing") == [untouched, page, untouched, page]


def test_any_year_stays_chosen_when_the_years_arrive() -> None:
    assert _run("anyYear") == ["", "/genre/action", 4]


def test_the_field_names_a_list_only_while_it_can_be_seen() -> None:
    out = _run("combobox")
    sheet, shut = ["true", "watch-sheet", True], ["false", "watch-sheet", True]
    assert out["sheet"] == sheet
    assert out["suggestions"] == ["true", "watch-suggestions", True]
    assert out["category"] == shut
    assert out["nothing"] == shut
    assert out["titles"] == ["false", "watch-sheet"]


def test_what_loads_on_a_category_or_person_is_said_after_what_the_page_is() -> None:
    assert _run("spoken") == [
        "Action, Popular movies and TV · 5 titles. 1 loaded.",
        "1 more loaded.",
        "Mara Ellison, 1 title. 1 loaded.",
    ]


def test_a_search_emptied_over_a_grid_returns_to_that_grid() -> None:
    back = ["/all/movies?sort=az", 0, 2, "", True, 120, False]
    assert _run("emptiedOverGrid") == [back, back, back]


def test_a_person_who_could_not_be_had_is_asked_for_again() -> None:
    assert _run("personAgain") == [2, True, "Mara Ellison"]


def test_a_category_is_narrowed_to_the_library_in_the_address() -> None:
    out = _run("where")
    assert out["shown"] is True
    assert out["asked"] == "/api/watch/explore?genre=action&where=library"
    assert out["address"] == ["/genre/action?where=library", 1]
    assert out["said"] == "Popular movies and TV in your library · 12 titles"
    assert out["anywhere"] == ["/api/watch/explore?genre=action", "/genre/action"]


def test_a_link_to_the_librarys_part_of_a_category_opens_on_it() -> None:
    out = _run("where")
    assert out["linked"] == ["/api/watch/explore?genre=action&where=library", ["In library"]]
    assert out["bogus"] == "/api/watch/explore?genre=action"
    assert out["left"] == "/search?q=o"


def test_the_library_is_not_offered_until_it_is_known_and_a_link_to_it_says_so() -> None:
    out = _run("where")
    assert out["hidden"] == [True, 0]
    assert out["early"] == [True, True]
    assert out["out"] == ["/genre/action", "/api/watch/explore?genre=action", True]


def test_the_people_the_library_has_most_of_stand_in_the_sheet() -> None:
    out = _run("libraryPeople")
    assert out["heads"] == [
        "Your library",
        "Try",
        "Browse by category",
        "People in your library",
    ]
    assert len(out["sheet"]) == 6
    assert (out["first"], out["option"]) == ("P1Person 18 titles", "option")
    assert out["opened"] == ["/person/9001-person-1", "Person 1"]
    assert out["bare"] == ["Your library", "Try", "Browse by category"]


def test_a_category_suggested_alone_offers_who_is_often_in_it() -> None:
    out = _run("libraryPeople")
    assert out["alone"] == [
        "Action | Category · Popular",
        "Action | Category · Top rated",
        "Action | Category · Newest",
        "Person 1 | In 4 action titles",
        "Person 2 | In 3 action titles",
        "Person 3 | In 2 action titles",
    ]
    assert out["none"] == 3
    assert out["actor"] == ["/person/9001-person-1", "Person 1"]


def test_a_search_emptied_over_a_grid_takes_the_focus_on_no_later_back() -> None:
    out = _run("emptiedStepLost")
    assert (out["url"], out["other"]) == ("/all/movies", True)


def test_a_search_emptied_by_a_step_back_that_is_never_made_leaves_the_search_usable() -> None:
    out = _run("emptiedStepLost")
    assert out["next"] == [["/search?q=lantern", "results", "/api/watch/search?q=lantern"]] * 2


def test_what_is_typed_before_a_slow_step_back_is_made_stays_and_is_searched_for() -> None:
    searched = ["lantern", "/search?q=lantern", "results", "/api/watch/search?q=lantern"]
    assert _run("emptiedStepLate") == [searched, searched]


def test_a_back_long_after_a_step_that_was_never_made_closes_the_search() -> None:
    assert _run("emptiedLongAgo") == ["/all/movies", "", "browse"]


def test_a_search_emptied_twice_during_a_slow_step_back_goes_back_once() -> None:
    # The second time before, then after, the step is given up on.
    back = [1, "/all/movies", "", "browse"]
    assert _run("emptiedTwice") == [back, back]


def test_a_search_typed_over_a_category_opened_during_a_lost_step_is_sent() -> None:
    assert _run("emptiedThenCategory") == [
        "/search?q=lantern",
        "results",
        "/api/watch/search?q=lantern",
    ]


def test_a_place_is_held_for_people_unless_the_library_had_none_the_last_time() -> None:
    # Waiting, then shown: failed, not counted yet, none, some, none, none.
    assert _run("placeHeldForPeople") == [
        [True, False],
        [True, False],
        [False, False],
        [False, True],
        [True, False],
        [False, False],
    ]


def test_the_place_of_late_categories_is_held_and_the_highlight_stays_where_it_was() -> None:
    out = _run("redrawnUnderTheHighlight")
    heads = ["Your library", "Try", "Browse by category", "People in your library"]
    assert out["before"] == ["watch-option-try-2", heads, [24, 6, 2]]
    assert out["after"] == ["watch-option-try-2", True, [0, 0, 2]]
    assert out["entered"] == "top rated sci-fi"
    assert out["failed"] == ["watch-sheet__title", "watch-tries", "results-fail"]


def test_categories_that_fail_say_so_and_try_again_asks_once_more() -> None:
    out = _run("categoriesRetried")
    assert out["line"] == "Couldn’t load the categories just now."
    assert out["option"] == "option"  # the arrows reach it, and Return presses it
    # Said once: the sheet drawn again keeps the line, no longer an alert to say again.
    assert out["alert"] == "alert"
    assert out["kept"] == [True, True, None]
    assert out["reached"] is True
    assert out["waiting"] == [0, True]
    assert out["tiles"] is True


def test_a_category_s_name_is_not_said_to_match_nothing_while_the_categories_cannot_be_had() -> (
    None
):
    out = _run("categoriesFailed")
    assert out["text"] == out["status"] == "Couldn’t load the categories just now."
    assert out["line"] is None
    assert out["asked"] == "/api/watch/explore?genre=action"
    assert out["titles"] == ["Orchard Road"]
    assert out["person"] == [None, 1]
    assert out["one"] == [None, "No matches for “z”"]


def test_a_category_s_page_shows_nothing_that_would_move_before_it_is_known() -> None:
    out = _run("drawnOnceKnown")
    assert out["order"] == ["Type", "Order", "Where", "Years"]
    assert out["any"] == [[False, True], [True, True]]
    assert out["library"] == [[False, False], [True, True], True, False]
    assert out["page"] == [[True, True], None, False]
    assert out["failed"] == [False, True]
    assert out["late"] == [True, True]
    assert out["room"] == ["Popular movies and TV", "Popular movies and TV · 10,000 titles"]


def test_tab_goes_on_from_the_field_into_the_rows_behind_the_sheet() -> None:
    # In reach before the key is let through, which is when the browser looks for the next stop.
    assert _run("tabOut") == [[[False, "true"], False, [False, None], False]] * 2


def test_the_rows_are_gone_though_a_category_opens_while_they_fade() -> None:
    assert _run("pageDuringFade") == ["results", False]


def test_a_search_emptied_over_a_category_or_person_returns_to_their_page() -> None:
    genre = ["/genre/action?sort=newest", 0, 2, True, True]
    assert _run("emptiedOverPage") == [genre, genre, ["/person/9001", *genre[1:]]]


def test_the_cards_of_the_library_alone_do_not_say_they_are_in_the_library() -> None:
    out = _run("where")
    # Not before its own cards are there.
    assert out["held"] == [False, True]
    assert out["heldLinked"] is True


def test_a_word_being_composed_is_searched_for_when_it_is_done_or_rested_on() -> None:
    out = _run("composition")
    assert (out["during"], out["calls"]) == ([400], 0)
    assert out["ended"] == [200]
    assert out["asked"][0].endswith("q=%E6%97%A5")
    assert out["paused"] == 2
    assert out["searched"] == 0
    assert out["page"] == ["/genre/action", False]


def test_every_category_stands_in_one_list() -> None:
    assert _run("libraryPeople")["bareTiles"] == [
        ["Browse by category", ["action", "science-fiction", "horror", "news"]],
    ]


def test_the_page_holds_still_behind_the_sheet_and_the_cross_shuts_it() -> None:
    shut, opened = [False, False, "Clear search"], [True, True, "Close search"]
    # The cross of a search empties it, which opens the sheet again.
    assert _run("sheetHolds") == [shut, opened, [*shut, False], shut, opened]


def test_the_sheet_stays_in_reach_under_a_menu_of_a_preview_over_it() -> None:
    out = _run("sheetUnderPreviewMenu")
    # Open, the focus in the menu, not the field, and the menu not inert.
    for case in out.values():
        assert case["menu"] == [True, True, False, False]


def test_focus_dropped_from_a_preview_s_menu_stays_in_the_sheet_or_the_sheet_goes() -> None:
    out = _run("sheetUnderPreviewMenu")
    assert out["nowhere"]["after"] == [True, True, True]
    # With a finger the sheet stays too, the focus not in the field.
    assert out["finger"]["after"] == [True, True, False]
    assert out["elsewhere"]["after"] == [False, False, False]


def test_a_keep_over_the_sheet_leaves_it_open_where_a_press_takes_no_focus() -> None:
    assert _run("sheetAfterSafariKeep") == [True, True, True]


def test_a_keep_over_the_sheet_with_a_finger_leaves_it_open_without_the_keyboard() -> None:
    out = _run("sheetAfterTouchKeep")
    # Open, the focus on the sheet itself: the field would raise the on-screen keyboard.
    assert out["keep"] == [True, True, False, True]
    # A press outside the sheet and the preview still closes it.
    assert out["outside"][:2] == [False, False]


def test_words_changed_again_before_they_were_seen_are_never_faded_out() -> None:
    out = _run("hintSwap")
    label, first, second = (
        "Search films and shows",
        "Try “popular action movies”",
        "Try “an actor’s name”",
    )
    assert out["first"] == {"hint": first, "old": [label], "coming": 1}
    # The words fading out are still the ones that were on show, not the ones never seen.
    assert out["again"] == {"hint": second, "old": [label], "coming": 1}
    # Once the new words are in view, they are the ones that fade out next.
    assert out["later"]["old"] == [second] and out["later"]["coming"] == 1
    # Without motion the words change at once, with nothing fading.
    assert out["reduced"] == {"hint": first, "old": 0, "moved": 0}
    # Words not yet in view, as a phone's field grows, change at once: no ghost of them fades out.
    assert out["unseen"] == {"hint": first, "old": 0, "moved": 0}


def test_only_words_that_fit_stand_in_the_empty_field() -> None:
    out = _run("hintFits")
    assert out["narrow"] == ["Search", "Search films and shows"]
    label = "Search films and shows"
    # One round of the two examples that are short enough, then it rests.
    assert out["rows"] == [
        label,
        "Try “an actor’s name”",
        "Try “something scary”",
        label,
        label,
    ]


def test_a_category_or_person_refused_for_now_says_so_and_is_asked_for_again() -> None:
    out = _run("tooMany")
    soon = "That’s a lot at once. Trying again in a moment."
    for page in (out["genre=action"], out["person=9001"]):
        assert page["first"] == [soon, [5000], 1]
        assert page["second"] == [soon, [10000], 2, 1]
        assert page["pressed"] == [[], 3]
        assert page["done"] == [None, [], 1, 0]
        assert page["focus"] == "watch-card__link"  # the button that had it is gone
        assert page["left"] == []
    assert out["ended"] == ["That’s a lot at once. Wait a minute, then try again.", []]
    assert out["times"] == 6


def test_a_filter_whose_titles_could_not_be_had_is_asked_for_once() -> None:
    out = _run("tooMany")
    assert out["filter"] == ["That’s a lot at once. Trying again in a moment.", 2, [5000]]
    assert out["changed"] == []
    assert out["broken"] == ["Couldn’t load the titles.", 3, []]


def test_scrolling_never_takes_the_field_away() -> None:
    out = _run("barStays")
    assert len(out) == 36
    assert all(out)


def test_the_bar_s_elements_stand_in_the_order_they_are_read_at_every_width() -> None:
    out = _run("barOrder")
    # one order at every width: the brand, the search, then the island at the end
    wide = ["brand", "search", "watch-sheet", "end"]
    phone = ["brand", "search", "watch-sheet", "end"]
    assert out["out"] == [wide, wide, phone]
    assert (out["back"], out["focused"]) == (wide, True)


def test_the_open_field_on_a_desktop_leaves_the_meter_showing() -> None:
    # It stops short of the island, so nothing there gives way to it; only below the desktop
    # breakpoint, where the open field takes the whole line, is the island faded.
    for where, selectors, decls in css_rules("_watch_search.css"):
        if decls.get("opacity") == "0" and any("space-meter" in s for s in selectors):
            bounds = [re.fullmatch(r"\(max-width: ([\d.]+)px\)", w) for w in where]
            assert bounds and all(bounds), (where, selectors)
            assert all(float(m.group(1)) < 1100 for m in bounds if m), (where, selectors)


def test_what_the_phones_open_field_fades_it_fades_by_opacity_and_not_by_visibility() -> None:
    sheet = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch_search.css"
    rules = re.findall(
        r"([^{}]*(?:space-meter|nav-end|brand)[^{}]*) \{([^}]*)\}", sheet.read_text()
    )
    hidden = [body for _, body in rules if "opacity: 0" in body]
    assert hidden and not [body for body in hidden if "visibility" in body]
    # Faded, never hidden, and a pointer passes through the whole of each to the field.
    letting = {sel.strip() for sel, body in rules if "pointer-events: none" in body}
    assert ".wbar:has(> .watch-search.is-focus) > :is(.brand, .nav-end)" in letting


def test_the_field_is_measured_again_when_the_bars_padding_moves_the_islands() -> None:
    assert _run("barPaddingWatched") is True


def test_the_meter_and_the_download_chip_beside_it_are_watched_for_the_room_they_leave() -> None:
    assert _run("meterRoomWatched") == [True, True]


def test_the_field_stays_between_the_brand_and_the_meter_which_drops_its_words_for_it() -> None:
    out = _run("barBetween")
    assert out["wide"] == [
        ["312px", "878px", False],
        ["522px", "638px", True],
        ["522px", "798px", True],
        [False],
    ]
    assert out["tablet"] == out["wide"]


def test_the_meter_is_fitted_anew_as_the_page_is_turned_and_as_its_words_change() -> None:
    assert _run("barRefits") == {
        "wide": [False, False],
        "upright": [True, True],
        "sideways": [False, False],
        "grown": [True, True],
        "shorter": [False, False],
    }


def test_a_phone_s_meter_drops_the_word_free_and_then_a_figure_that_would_be_cut() -> None:
    assert _run("barCutFigure") == {
        "fits": [False, False],
        "figureFits": [True, False],
        "neither": [True, True],
    }


def test_slash_keeps_the_page_s_place_unless_the_bar_has_gone_with_it() -> None:
    out = _run("slashKeepsThePlace")
    assert out == {"sticky": [400, True], "gone": [0, True]}


def test_what_the_bar_covers_is_its_one_line_however_far_the_page_is_scrolled() -> None:
    assert _run("barCovers") == [52, 52]


def test_the_field_and_its_sheet_keep_to_what_a_keyboard_leaves_to_be_seen() -> None:
    out = _run("barSeen")
    assert (out["first"]["--seen"], out["first"]["--seen-top"]) == ("844px", "0px")
    assert (out["typing"]["--seen"], out["typing"]["--seen-top"]) == ("500px", "120px")


# ── Ask AI ──

Q = "a gentle heist films"


WAITING = f"Ask AI: “{Q}” | Answers when you stop typing, or press ↵"


def test_the_hint_says_ai_answers_are_paused_while_the_months_cap_is_spent() -> None:
    assert _run("askPausedHint") == "AI answers are paused until 1 January"


def test_a_wish_turns_the_field_the_ais_and_holds_the_place_of_its_answer() -> None:
    out = _run("askOffered")
    # Two plain words may be asked for: the pill shows, plain, and nothing else does.
    plain = {"ai": False, "tab": 0, "hidden": "false", "described": None, "mode": ""}
    assert out["two"] == [None, plain]
    assert out["less"] == [None, plain]
    # A wish: the field turns the AI's, its pill a stop for Tab, said once, and its answer's place shows.
    assert out["three"] == [
        f"Ask AI: “{Q}” | Answers when you stop typing, or press ↵",
        {
            "ai": True,
            "tab": 0,
            "hidden": "false",
            "described": "watch-search-ai-hint",
            "mode": "AI search: AI answers once you pause, or press Return",
        },
    ]
    assert out["like"] is True
    assert out["searched"] == ["/api/watch/search", "/api/watch/search/tmdb"]


def test_return_or_the_pill_of_the_ai_field_asks_the_ai() -> None:
    out = _run("askOffered")
    assert out["enter"] == [Q]
    assert out["pill"] == [Q]


def test_without_a_key_nothing_of_the_ai_shows() -> None:
    assert _run("askOffered")["without"] == [None, False]
    # The sheet as ever, with the person's own searches before it.
    tonight, heads = _run("askPanel")["off"]
    assert tonight is None
    assert heads == ["Recent", "Your library", "Or try", "Browse by category"]


def test_tonight_shows_without_an_ai_where_tmdb_is_set() -> None:
    shown, heads = _run("askPanel")["noAi"]
    assert shown is True
    assert "Browse by category" in heads


def test_an_answer_shows_titles_owned_first_and_return_asks_once() -> None:
    out = _run("askAnswered")
    assert out["sent"] == [["POST", "/ask", {"q": Q}]]
    assert out["search"] == 1  # beside the search itself
    assert (out["thinking"].endswith("Reading what you watch…"), out["busy"]) == (True, "true")
    assert out["head"] == f"“{Q}” | 2 titles"
    assert [t[0] for t in out["titles"]] == ["Nine Locks", "<b>Thunder</b>"]
    # Each is the poster card every row has, marked as the AI's pick.
    assert out["marked"] == [["AI pick"], ["AI pick"]]
    assert out["said"] == "2 titles"
    assert out["recorded"] == [["POST", "/searches", {"q": Q}]]
    assert out["asksAgain"] == 1


def test_an_answer_s_words_stay_words_and_its_addresses_stay_on_the_site() -> None:
    out = _run("askAnswered")
    # What the AI said of it goes with the card, as words, for its preview and its page.
    assert out["titles"][1][2] == "<img src=x onerror=alert(1)>"
    assert out["markup"] == [0, 0]
    assert out["links"] == [
        ["movie-1", "/watch/movie/1", 1],
        ["tmdb-movie-2", "#title=tmdb-movie-2", 0],
    ]


def test_a_newer_question_stops_the_one_before_and_only_its_own_answer_shows() -> None:
    out = _run("askNewer")
    assert out["waitsForOld"] == 1
    assert out["stopped"] == [["DELETE", "/runs/7", None]]
    assert out["asked"] == [Q, "much newer heist films"]
    assert "Finishing your last question" in out["stopping"]
    assert out["head"].startswith("“much newer heist films” | 2 titles")
    # Back at the old question its answer's place is held again, with no titles of the other's.
    assert out["old"] == [WAITING, 0, True]


def test_a_question_can_be_stopped_even_before_its_run_is_known() -> None:
    out = _run("askStop")
    assert out["sent"] == [["DELETE", "/runs/7", None]]
    assert (out["head"].startswith("Ask AI"), out["polls"]) == (True, 0)
    assert (out["early"][0].startswith("Ask AI"), out["early"][1]) == (True, ["DELETE"])
    assert out["late"].startswith("Ask AI")


def test_a_question_goes_on_while_the_bar_is_cleared_and_is_there_again() -> None:
    out = _run("askSurvives")
    assert out["closed"] == ["", None]
    assert out["still"] is None
    assert out["again"] == [f"“{Q}” | 2 titles", 1]


def test_esc_stops_an_answer_being_thought_of_before_it_clears_the_field() -> None:
    assert _run("askSurvives")["esc"] == [Q, f"Ask AI: “{Q}” | Press ↵ to ask AI", ["DELETE"], ""]


def test_a_question_left_for_another_page_is_shown_again_but_a_link_asks_nothing() -> None:
    out = _run("askReloaded")
    assert out["mine"] == [Q]
    assert out["recorded"] == 0  # it was when it was asked
    assert out["link"] == [0, WAITING, True]  # its place held, not asked
    assert out["left"] == ["DELETE/runs/7"]


def test_a_question_of_another_tab_is_stopped_only_by_the_person() -> None:
    out = _run("askReloaded")
    assert out["tab"][0] == 0 and out["tab"][1].startswith("Another question of yours")
    assert out["taken"] == 2


def test_taking_the_place_of_another_tab_s_question_can_be_stopped_and_is_asked_once() -> None:
    out = _run("askTakeover")
    assert out["stop"].startswith("Ask AI")
    assert out["stopped"][0] == [Q] and out["stopped"][1].startswith("Ask AI")
    assert out["twice"] == 2  # as asked the first time, and once more


def test_another_question_asked_meanwhile_is_the_one_that_goes_on() -> None:
    newer = "much newer heist films"
    for asked, head, runs in _run("askTakeover")["other"]:
        assert asked == [Q, newer]
        assert head.startswith(f"“{newer}” | Reading")
        assert runs == []  # nor is it stopped


def test_a_question_asked_straight_after_stop_waits_till_the_server_was_told() -> None:
    out = _run("askAfterStop")
    for waits, head, stopped in out["same"] + out["other"]:
        assert waits == [1, 1, 2]
        assert head.endswith("2 titles")
        assert stopped == ["/runs/7"]


def test_a_limit_names_the_number_in_force_and_when_it_ends() -> None:
    out = _run("askRefused")
    assert out["limit"]["head"].startswith("That’s today’s 12 AI answers")
    assert "come back after midnight. Search below works as always." in out["limit"]["head"]
    assert out["one"]["head"].startswith("That’s today’s 1 AI answer |")
    assert not re.search(r"\d", out["noNumber"]["head"])
    assert "40" in out["everyone"]["head"]
    for way in ("limit", "one", "noNumber", "everyone"):
        assert (out[way]["again"], out[way]["offered"]) == (None, True)


def test_a_limit_of_none_and_no_key_read_as_unavailable_and_offer_it_no_more() -> None:
    out = _run("askRefused")
    # An admin is told where it is switched off; with no reason given, what anyone is told.
    for way in ("zero", "everyoneZero"):
        assert out[way]["head"].startswith("AI in search is switched off")
    for way in ("zero", "everyoneZero", "unavailable"):
        assert (out[way]["again"], out[way]["offered"]) == (None, False)
    assert out["unavailable"]["head"].startswith("AI isn’t available right now")


def test_what_may_work_the_next_time_can_be_tried_again() -> None:
    out = _run("askRefused")
    for way in ("busy", "quick", "tmdb"):
        assert out[way]["again"] == "Try again"
    assert out["failed"].startswith("AI couldn’t answer just now")
    assert out["retried"] == 2


def test_an_answer_of_nothing_offers_simpler_questions() -> None:
    out = _run("askNothing")
    assert out["head"].startswith("No title fits")
    assert Q in out["note"]
    assert out["asked"] == ["a western musical film", [Q, "a western musical film"]]


def test_a_refused_key_reads_as_unavailable_and_is_not_offered_again() -> None:
    out = _run("askOutcomes")["refused"]
    assert out["head"].startswith("AI isn’t available right now")
    assert "key" not in out["head"].lower()
    assert (out["again"], out["offered"]) == (None, False)


def test_an_answer_that_did_not_come_may_be_tried_again() -> None:
    out = _run("askOutcomes")["failed"]
    assert out["head"].startswith("AI couldn’t answer just now")
    assert (out["again"], out["offered"]) == ("Try again", True)


def test_an_answer_of_no_titles_says_none_fits_and_keeps_the_question() -> None:
    out = _run("askOutcomes")["empty"]
    assert out["head"].startswith("No title fits")
    assert (out["again"], out["kept"]) == (None, Q)


def test_a_chip_narrows_the_answer_and_pressed_again_gives_all_of_it_back() -> None:
    out = _run("askNarrow")
    assert out["sent"] == {"q": Q, "refine": "Funnier"}
    # What is there stays till the narrower answer is in.
    assert out["narrowing"] == ["Narrowing…", ["Nine Locks", "<b>Thunder</b>"], ["Funnier"]]
    assert out["narrowed"] == ["1 title", ["<b>Thunder</b>"], ["Funnier"]]
    whole = ["2 titles", ["Nine Locks", "<b>Thunder</b>"], []]
    assert out["back"] == [whole, 2]
    assert out["refused"] == [whole, "That’s today’s 5 AI answers"]
    assert out["none"][1] == "Nothing here fits “Newer”"


def test_a_film_of_an_answer_queued_from_its_page_says_so_on_its_card() -> None:
    out = _run("askDownload")
    assert out["before"] == [["Ready"], []]
    assert out["queued"] == [["Ready"], ["Waiting its turn"]]
    # the card follows the page's word alone: nothing is read or posted for it
    assert out["calls"] == []


def test_the_sheet_opens_on_tonight_the_recent_searches_and_the_person_s_own_phrases() -> None:
    out = _run("askPanel")
    assert out["titles"][:3] == ["Recent", "Your library", "Or try"]
    assert out["tries"] == [
        ["heist", "option", False],
        ["tessera", "option", False],
        ["a heist that goes wrong, gently", "option", True],
        ["more by Ilse", "option", True],
    ]
    # A phrase of one's own is asked; a search of before is searched for.
    assert out["asked"][0] == out["asked"][1][0] == "a heist that goes wrong, gently"
    assert out["recent"] == ["heist", 0]
    assert out["stranger"] == [
        ["popular action movies", False],
        ["popular comedy movies", False],
        ["top rated sci-fi", False],
    ]


def test_clearing_takes_the_searches_and_the_phrases_made_from_them() -> None:
    out = _run("askPanel")
    assert out["notCleared"] == 2  # the server did not
    assert out["cleared"] == ["popular action movies", "popular comedy movies", "top rated sci-fi"]
    assert out["clearedTitle"] == "Try"


def test_the_ai_known_late_moves_nothing_in_an_open_sheet() -> None:
    assert _run("askLate") == {"open": True, "next": True}


def test_a_search_is_kept_when_it_is_meant_and_not_at_every_key() -> None:
    out = _run("askRecorded")
    assert out["typed"] == []
    assert out["entered"] == ["orchard"]
    assert out["opened"] == ["orchard", "salt"]
    assert out["recent"] == ["salt", "orchard", "heist", "tessera"]
    assert out["off"] == 0  # the person's history is not used, or nothing can use it


def test_a_longer_search_replaces_the_half_typed_one_in_recent_at_once() -> None:
    out = _run("askFolds")
    assert out["soon"] == ["star wars", "heist", "tessera"]
    assert out["late"][:2] == ["sea salt", "sea"]


def test_tonight_shows_what_fits_the_time_pressed_last() -> None:
    out = _run("tonight")
    assert out["first"] == "watch-option-recent-0"
    assert out["names"] == ["30 min", "1 h", "1½ h", "2 h", "All evening"]
    assert out["times"] == [
        "option,false",
        "option,false",
        "option,false",
        "option,true",
        "option,false",
    ]
    assert out["sent"] == [
        ["/tonight?minutes=60", "/tonight?minutes=120"],
        ["/tonight/elsewhere?minutes=60", "/tonight/elsewhere?minutes=120"],
    ]
    # each card links to its title and says in a line what it is and how long
    assert [(c[0], c[1]) for c in out["ready"]] == [
        ("Film 1", "/watch/movie/1"),
        ("Film 2", "/"),
        ("Film 3", "/watch/movie/3"),
    ]
    assert [c[2] for c in out["ready"]] == [
        "2020 · 1 h 40 min",
        "S7 · E4 · 43 min",
        "S2 · E3 · 20 min left",
    ]
    assert [c[2] for c in out["away"]] == ["Movie · 1 h 35 min", "TV · 22 min episodes"]
    assert out["opened"] == [["movie-1"], True]


def test_tonight_is_hidden_for_the_account_on_every_device_and_brought_back() -> None:
    out = _run("tonightHidden")
    put = "/api/search/assist/history"
    assert out["button"] == ["Hide this", "option"]
    assert out["first"] == "watch-option-recent-0"
    hidden, saved = out["hidden"]
    assert hidden["card"] is False
    assert hidden["note"] == "Tonight is hiddenUndo"
    # the focus and the highlight go to Undo, where the card was, not to the page
    assert hidden["picked"] == hidden["active"] == "watch-option-tonight-undo"
    assert saved == [[put, {"tonight": False}]]
    undone, saved = out["undone"]
    assert undone["card"] is True
    assert undone["note"] is None
    assert undone["picked"] == undone["active"] == "watch-option-tonight-hide"
    assert saved == [[put, {"tonight": False}], [put, {"tonight": True}]]
    assert out["reopened"]["card"] is False
    assert out["reopened"]["note"] is None
    assert out["reloaded"]["card"] is False
    assert out["reloaded"]["note"] is None
    assert out["switchedBack"] is True


def test_tonight_names_its_longest_time_the_same_in_its_long_short_and_spoken_words() -> None:
    source = (Path(__file__).parents[3] / "src/mediaman/web/static/js/watch/tonight.js").read_text(
        encoding="utf-8"
    )
    assert "name: 'All evening'" in source
    assert "short: 'Evening'" in source
    assert "said: 'the evening'" in source


def test_tonight_puts_what_plays_now_on_poster_cards_before_what_is_not_in_the_library() -> None:
    out = _run("tonight")
    assert out["groups"] == ["Ready to play", "Not in your libraryOpen one to download it"]
    # Each row of cards has its ends marked as the page's rows do (one for the set that was replaced).
    assert out["followed"] == ["tn__list"] * len(out["followed"]) and len(out["followed"]) >= 2
    assert out["ready"] == [
        ["Film 1", "/watch/movie/1", "2020 · 1 h 40 min", "option"],
        ["Film 2", "/", "S7 · E4 · 43 min", "option"],
        # An episode begun: as its neighbours say an episode, and what it has left.
        ["Film 3", "/watch/movie/3", "S2 · E3 · 20 min left", "option"],
    ]
    # Where "All evening" would wrap, the panel shows this word in its place.
    assert out["short"] == [None, None, None, None, "Evening"]
    assert out["away"] == [
        ["Away 1", "#title=tmdb-movie-1", "Movie · 1 h 35 min", "option"],
        ["Away 2", "#title=tmdb-tv-2", "TV · 22 min episodes", "option"],
    ]
    # Their buttons would stand among the options.
    assert out["tools"] == 0


def test_tonight_has_others_and_says_when_little_or_nothing_fits() -> None:
    out = _run("tonight")
    # A set is as long as the server's: the next starts where it says.
    assert out["foot"] == ["", "Three others"]
    # The others of the library: what is not in it stays, and is not asked again.
    assert out["more"] == ["/tonight?minutes=120&skip=3", 2]
    assert out["back"] == [["", "Back to the first"], 2]
    # What is not in the library failing leaves what is, and says nothing.
    assert out["few"] == [["Only 1 title fits in an hour and a half", None], 1, None, 0]
    assert out["unchecked"] == ["", None]
    assert out["keptAway"] == [2, 1]
    assert "The shortest is Film 4, 1 h 28 min." in out["none"][0]
    assert out["way"] == "/tonight?minutes=90"
    assert out["evening"] == "/tonight?minutes=720"
    assert out["failed"].startswith("Couldn’t look just now")
    # Try again asks for what is not in the library too, where that failed.
    assert out["retried"] == [1, 2]


def test_titles_like_one_have_a_page_that_back_leaves() -> None:
    out = _run("like")
    assert out["can"] == [True, True, False, False]
    assert out["none"] is False
    assert out["sent"] == [{"ref": "movie-1"}]
    assert out["page"][:2] == ["/?like=movie-1", "Like Nine Locks"]
    assert out["answer"] == "More like Nine Locks | 2 titles"
    assert out["back"] == ["/", "browse", True]


def test_a_link_to_titles_like_one_asks_nothing_but_the_way_back_to_them_does() -> None:
    out = _run("like")
    assert out["linked"] == [0, "/", "browse"]
    assert out["again"][0] == ["movie-1"]
    assert out["again"][1:] == [
        "More like Nine Locks | Reading what you watch…",
        "Like Nine Locks",
    ]


def test_the_title_s_poster_stands_in_the_search_field_and_comes_back_with_the_page() -> None:
    out = _run("like")
    assert out["face"] == ["/api/poster/1", "#i-sparkles"]
    assert out["againFace"] == ["/api/poster/1", "#i-sparkles"]


def test_the_chip_in_the_search_field_loads_its_picture_at_once() -> None:
    assert _run("like")["faceLoading"] == ""


def test_a_broken_poster_in_the_search_field_lets_the_sparkle_show() -> None:
    css = (
        Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch_search.css"
    ).read_text()
    assert (
        ".watch-face > img:not([data-broken]) ~ :is(.watch-face__letters, .ico) { visibility: hidden; }"
        in css
    )
    assert _run("like")["posterHides"] == [True, False]


def test_a_title_with_no_poster_shows_the_sparkle_in_the_search_field_not_an_empty_box() -> None:
    assert _run("like")["noPoster"] == [None, "#i-sparkles"]


def test_what_is_remembered_is_the_person_s_own_and_goes_at_sign_out() -> None:
    out = _run("askNextPerson")
    # Nothing is asked, kept or stopped for the next person of the tab.
    assert (out["asked"], out["recorded"], out["runs"]) == (0, 0, 0)
    assert (out["head"], out["field"]) == (WAITING, True)  # its place held, not asked
    assert out["like"] == [0, "/"]
    assert out["kept"] is False
    assert out["signedOut"] == ["other"]


def test_where_no_title_has_the_words_return_is_still_said_to_ask() -> None:
    out = _run("askNoTitle")
    assert out["status"] == f"No matches for “{Q}”. Press Return to ask AI"
    # Once asked, the AI's own line is the one read out, not this one.
    assert out["asked"] == ""


def test_a_card_of_an_answer_drawn_again_keeps_the_focus() -> None:
    out = _run("askFocus")
    assert out == {"ref": "tmdb-movie-2", "there": True, "badge": "Waiting its turn"}


def test_clearing_forgets_the_answers_and_the_question_remembered() -> None:
    out = _run("askForgotten")
    assert (out["head"], out["field"]) == (WAITING, True)  # its place held anew
    assert (out["kept"], out["asked"]) == (False, 0)


def test_a_page_back_brings_is_brought_up_to_date() -> None:
    out = _run("askRestored")
    assert out["head"].startswith("Ask AI")
    assert out["tries"] == ["popular action movies", "popular comedy movies", "top rated sci-fi"]
    assert out["other"] == [["/"], None]
    assert out["first"].endswith("| 2 titles")


def test_titles_like_one_can_be_found_from_all_titles() -> None:
    out = _run("askLibrary")
    assert out["can"] is True
    assert out["page"][0] == "/?like=movie-1"
    assert out["page"][1].startswith("More like Nine Locks")


def test_what_is_read_out_stands_outside_what_is_busy() -> None:
    out = _run("askStatus")
    assert out["text"] == [
        "AI search: AI answers once you pause, or press Return",
        "Reading what you watch…",
    ]
    assert out["busy"] == [False, False]


def test_a_page_of_someone_else_s_is_left_when_it_is_looked_at_again() -> None:
    out = _run("askOtherTab")
    assert out["hidden"] == []
    for way in ("visible", "focused", "opened"):
        # With none of their words in the address, the bar or what the tab remembers.
        assert out[way] == [["/"], "", False], way
    assert out["sheet"] == 0
    assert out["same"] == []


def test_what_is_sent_says_whose_page_it_is_of_and_a_refusal_leaves_it() -> None:
    out = _run("askOtherTab")
    for way, urls in (
        ("record", ["/searches"]),
        ("ask", ["/searches", "/ask"]),
        ("like", ["/like"]),
    ):
        sent, left = out[way]
        assert [url for _, url, _ in sent] == urls
        assert all(headers == {"X-Assist-Account": "a1"} for _, _, headers in sent), way
        assert left == [["/"], "", False], way


def test_words_that_came_with_the_address_are_not_kept_for_a_press_on_a_result() -> None:
    out = _run("askArrived")
    assert out["arrived"] == []
    assert out["typed"] == ["salt"]
    assert out["entered"] == ["orchard"]


def test_a_title_picked_from_half_its_name_is_kept_by_its_name() -> None:
    out = _run("askPicked")
    assert out["start"] == ["Orchard Keepers"]
    assert out["middle"] == ["Orchard Keepers"]
    # Words that only sit inside the name, or are not in it, were what was searched.
    assert out["within"] == ["rchard"]
    assert out["other"] == ["salt"]


def test_what_is_downloading_leads_the_results_from_what_the_page_knows_already() -> None:
    out = _run("downloading")
    gate = ["The Órchard Gate", "42% · 14 min left", "tmdb-movie-9", "/#title=tmdb-movie-9"]
    salt = ["Salt", "Waiting its turn", None, "/?dl=1"]
    # Shown as it is typed, before anything is asked, and nothing is asked for it.
    assert out["typed"] == [gate]
    # The two searches, and then the best match's preview.
    assert out["calls"] == [0, 5]
    assert out["asked"] == ["/api/watch/search?q=orchard", "/api/watch/search/tmdb?q=orchard"]
    # The title is there once, not again among those to download.
    assert out["heads"] == ["Downloading", "More in your library"]
    assert out["status"].startswith("1 downloading, 2 in your library")
    assert out["later"] == "50% · 14 min left"
    assert out["allIn"] == "100% · <1 min left"
    assert out["done"] == [[], ["More in your library", "Not in your library"]]
    # Found alone, it is not said that nothing matches.
    assert out["alone"] == [[salt], ["On the way"], False]
    assert out["gone"] == [[], True]


def test_only_a_title_coming_in_stands_under_downloading_and_the_rest_as_downloads_has_them() -> (
    None
):
    out = _run("downloadingStands")
    assert out["shown"] == [
        "Ready to watch",
        ["Orchard Done", "Ready to watch"],
        "Downloading",
        ["Orchard Coming In", "42% · 14 min left"],
        "On the way",
        ["Orchard Sought", "Still looking"],
        ["Orchard Waiting", "Waiting for space"],
        ["Orchard Held", "On hold"],
        ["Orchard Stopped", "Getting it"],
        # All in is coming in no more, and says what Downloads says of it.
        ["Orchard Nearly", "Almost ready"],
        ["Orchard Unfiled", "Can’t be filed yet"],
        ["Orchard Still Coming", "42% · Can’t be filed yet"],
        ["Orchard Halted", "On hold"],
        ["Orchard Unlisted", "Almost ready"],
        ["Orchard Row", "Almost ready"],
        "Still looking",
        ["Orchard Wanted", "Still looking"],
        ["Orchard Broke", "Still looking"],
        "Coming up",
        ["Orchard Unmade", "Out 10\u00a0Mar 2099"],
    ]
    # Read out under the same names, so a wanted title is never counted as downloading.
    assert out["status"].startswith(
        "1 ready to watch, 1 downloading, 10 on the way, 2 still looking, 1 coming up"
    )
    assert out["held"] == ["On the way", ["Orchard Coming In", "42% · On hold"]]


def test_a_title_downloading_shows_what_critics_scored_it_over_its_name() -> None:
    out = _run("downloadingScores")
    assert out["typed"] == [["B", ["Rotten Tomatoes 88%", "IMDb 7.4"]], None]
    assert out["later"][0] == ["B", ["Rotten Tomatoes 52%", "IMDb 7.4"]]


def test_the_empty_search_leads_to_all_titles_and_to_downloads() -> None:
    out = _run("libraryBlock")
    # Downloads holds what is looked for and what is ready too: nothing is said to be downloading.
    assert out["look"] == [["All titles36", None, False], ["Downloads", "/?dl=1", True]]
    assert out["column"] is True
    assert out["later"] == "Downloads"
    # All titles opens in place, with the sheet shut, and nothing is asked for.
    assert out["opened"] == [[["", "", {"fromSearch": True}]], False, 0]
    assert out["changed"] == ["All titles1", None, "All titles2"]
    assert out["bare"] == "Downloads"


def test_an_answer_offers_no_download_of_a_kind_that_cannot_be_downloaded() -> None:
    out = _run("askNoDownload")
    assert out["films"] == [["Ready", ""], "2 titles"]
    assert out["shows"] == [
        ["Ready", "", ""],
        "3 titles",
    ]


def test_the_field_hint_for_asking_is_short_enough_for_a_narrow_phone() -> None:
    # 320 wide shows about 25 characters of it before it is cut mid-word.
    assert len(_run("askPanel")["hint"]) <= 22


# ── For one person ──


def test_the_sheet_leads_with_what_the_person_s_taste_suggests() -> None:
    out = _run("forYou")["withAi"]
    assert out["heads"][:3] == ["Recent", "Your library", "For you"]
    assert "Or try" not in out["heads"]
    # Four made without the AI, "More like" after the first, then two of the AI's phrases.
    assert [text for text, _ai, _role in out["forYou"]] == [
        "Feel-good comedies",
        "More like Rick and Morty",
        "Top-rated sci-fi series",
        "IVWith Ines Varga",
        "New comedies",
        "a heist that goes wrong, gently",
        "more by Ilse",
    ]
    assert [ai for _text, ai, _role in out["forYou"]] == [
        False,
        True,
        False,
        False,
        False,
        True,
        True,
    ]
    assert {role for _t, _a, role in out["forYou"]} == {"option"}


def test_without_a_key_for_you_keeps_its_four_plain_searches_alone() -> None:
    out = _run("forYou")["noKey"]
    assert [text for text, _ai, _role in out["forYou"]] == [
        "Feel-good comedies",
        "Top-rated sci-fi series",
        "IVWith Ines Varga",
        "New comedies",
    ]


def test_a_suggestion_for_you_opens_its_category_sorted_its_person_or_titles_like_one() -> None:
    out = _run("forYou")
    assert out["opened"] == "/genre/science-fiction?type=tv&sort=top_rated"
    assert out["person"] == "/person/77-ines-varga"
    assert out["like"] == ["/?like=tmdb-tv-60625", [{"ref": "tmdb-tv-60625"}]]
    # The title's poster in the search field, the sparkle under it for when it does not load.
    assert out["likeFace"] == ["/api/poster/60625", "#i-sparkles"]


def test_categories_stand_in_the_person_s_order_and_none_is_left_out() -> None:
    out = _run("forYou")["withAi"]
    assert out["order"] == [
        "comedy", "anime", "science-fiction", "fantasy", "animation", "family",
        "action", "thriller", "drama", "crime", "romance", "documentary",
        "mystery", "war", "horror",  # rated down, last
    ]  # fmt: skip
    assert out["favs"] == [
        ["comedy", "You watch a lot", "Comedy, one of your favourites"],
        ["anime", "You watch a lot", "Anime, one of your favourites"],
    ]


def test_a_category_tile_shows_its_short_name_and_is_still_called_by_its_full_one() -> None:
    tiles = _run("forYou")["withAi"]["tiles"]
    assert tiles["science-fiction"] == ["Sci-fi", "Sci-fi, Science Fiction"]
    assert tiles["drama"] == ["Drama", "Drama"]
    assert tiles["comedy"] == ["Comedy", "Comedy, one of your favourites"]


def test_a_short_named_tile_s_spoken_name_starts_with_the_word_it_shows() -> None:
    out = _run("shortFav")
    assert out["fav"] == "Sci-fi, Science Fiction, one of your favourites"
    assert out["plainFav"] == "Comedy, one of your favourites"


@pytest.mark.parametrize("name", [".watch-tile > b", ".watch-tile__text > b"])
def test_a_category_tile_s_name_never_wraps_and_trails_off_when_it_must(name: str) -> None:
    rule = style(name, "_watch_search.css")
    assert (rule["white-space"], rule["overflow"], rule["text-overflow"]) == (
        "nowrap",
        "hidden",
        "ellipsis",
    )
    assert "overflow-wrap" not in rule


def test_a_new_person_is_given_plain_searches_and_told_why_with_the_usual_order() -> None:
    out = _run("forYouNewbie")["newbie"]
    assert "For you" not in out["heads"]
    assert out["heads"][:5] == [
        "Recent",
        "Your library",
        "Try",
        "Watch a few things and ideas for you will show here.",
        "Tonight",
    ]
    assert out["tries"] == [
        ["popular action movies", False],
        ["popular comedy movies", False],
        ["top rated sci-fi", False],
    ]
    assert out["order"][:3] == ["action", "comedy", "thriller"]
    assert out["order"][-3:] == ["anime", "mystery", "war"]
    assert out["favs"] == []


def test_with_history_not_used_the_sheet_is_as_it_is_for_anyone() -> None:
    out = _run("forYouNewbie")["off"]
    assert out["heads"][:3] == ["Recent", "Your library", "Or try"]
    assert (out["hint"], out["favs"]) == (None, [])


def test_where_no_title_has_a_wish_s_words_it_says_how_the_ai_answers_and_does_on_a_pause() -> None:
    out = _run("aiNoTitle")
    none = ["No title has these words in its name."]
    assert out["desk"] == [none, WAITING, [True]]
    assert out["phone"] == [
        none,
        f"Ask AI: “{Q}” | Answers when you stop typing, or tap Search",
        [True],
    ]


def test_a_found_title_shows_what_critics_scored_it_and_nothing_where_none_is_known() -> None:
    under = ["watch-card__poster", "watch-card__title", "watch-card__sub", "watch-card__scores"]
    assert _run("scores") == [
        [under, ["Rotten Tomatoes 91%", "IMDb 8.1"]],
        None,
        [under, ["Rotten Tomatoes 40%", "TMDB 6.3"]],
    ]


# ── Asked on its own ──


def test_the_intent_rules_ask_for_a_wish_and_never_for_a_title() -> None:
    out = _run("intentTable")
    assert [q for q, wish, ready in out["asks"] if not (wish and ready)] == []
    assert [q for q, wish, _ in out["plain"] if wish] == []


def test_a_wish_ending_in_a_joining_word_waits_for_more() -> None:
    assert [ready for _, _, ready in _run("intentTable")["waits"]] == [False, False, False]


def test_a_long_request_with_a_joining_word_is_a_wish_unless_a_title_has_its_words() -> None:
    assert [wish for _, wish, _ in _run("intentTable")["long"]] == [True, False]


def test_a_wish_is_asked_once_the_person_pauses_and_its_search_is_in() -> None:
    out = _run("autoAsk")
    assert (out["typing"], out["pause"], out["beforeSearch"]) == (0, [700], 0)
    assert out["asked"] == [{"q": "feel good pixar movies", "auto": True}]
    assert out["head"].endswith("Reading what you watch…")
    # Asked on its own, it is not kept as one of the person's searches.
    assert out["recorded"] == 0


def test_an_answered_wish_is_not_asked_again_on_a_later_pause() -> None:
    assert _run("autoAsk")["again"] == 2  # the wish, and the other words paused on between


def test_a_newer_wish_that_settles_stops_the_run_of_the_one_before() -> None:
    assert _run("autoNewer") == {"stopped": 1, "asked": ["netflix originals", "korean thrillers"]}


def test_a_title_found_with_all_its_words_is_not_asked_but_a_strong_cue_asks_under_it() -> None:
    out = _run("autoExact")
    assert {k: out["plain"][k] for k in ("asked", "head", "top")} == {
        "asked": 0,
        "head": None,
        "top": "The Dark Knight",
    }
    assert out["strong"]["asked"] == 1
    assert out["strong"]["top"] == "In the Mood for Love"
    assert out["strong"]["tops"] == 1


def test_a_title_begun_or_named_with_its_year_is_not_asked_of_the_ai() -> None:
    out = _run("autoExact")
    assert (out["begun"]["asked"], out["begun"]["head"]) == (0, None)
    assert (out["year"]["asked"], out["year"]["head"]) == (0, None)


def test_a_wish_over_its_top_match_names_that_title_as_the_one_the_person_likes() -> None:
    out = _run("autoExact")
    like = {"tmdb_id": 843, "kind": "movie", "title": "In the Mood for Love"}
    assert out["strong"]["sent"] == [{"q": "in the mood for love", "like": like, "auto": True}]
    assert out["strong"]["because"] == "In the Mood for Love"
    assert out["elsewhere"]["sent"][0]["like"] == like


def test_switched_off_or_with_few_answers_left_a_wish_waits_for_return() -> None:
    out = _run("autoHeld")
    for way in ("off", "low"):
        assert out[way] == {
            "asked": 0,
            "head": "Ask AI: “netflix originals” | Press ↵ to ask AI",
            "pill": 0,
            "enter": [False],
        }
    assert out["plenty"]["enter"] == [True]


def test_with_no_answers_left_today_a_wish_says_so_in_one_line() -> None:
    none = _run("autoHeld")["none"]
    assert (none["asked"], none["pill"]) == (0, -1)
    assert none["head"].startswith("That’s today’s AI answers")


def test_switched_off_elsewhere_the_refusal_is_quiet_and_return_still_asks() -> None:
    out = _run("autoRefused")["off"]
    assert out == {
        "head": "Ask AI: “netflix originals” | Press ↵ to ask AI",
        "asked": [True, False],
    }


def test_with_few_answers_left_or_another_run_going_an_answer_asked_on_its_own_waits_quietly() -> (
    None
):
    out = _run("autoRefused")
    for way in ("low", "running"):
        assert out[way] == {
            "head": "Ask AI: “netflix originals” | Press ↵ to ask AI",
            "asked": [True, False],
        }, way


def test_a_single_word_may_be_asked_of_the_ai_when_the_person_asks() -> None:
    out = _run("askPlain")
    assert out["oneWord"] == 1
    assert out["oneAsked"] == [{"q": "dune"}]


def test_the_pill_asks_then_thinks_and_goes_once_answered() -> None:
    out = _run("pill")
    assert out["wish"][:4] == ["Ask AI", "false", False, True]
    assert out["thinking"][:4] == ["Thinking", "false", True, True]
    assert out["done"][1:4] == ["true", False, True]


def test_the_pill_is_named_for_a_screen_reader_where_it_shows_its_sparkle_alone() -> None:
    out = _run("pill")
    assert (out["wish"][4], out["thinking"][4]) == ("Ask AI", "AI is thinking")


def test_a_viewer_s_answer_says_how_many_are_left_and_different_picks_asks_again() -> None:
    out = _run("answerWays")
    assert out["line"].endswith("· 7 AI answers left today")
    assert out["chips"][-1] == "Different picks"
    assert out["again"] == [{"q": Q}, {"q": Q, "fresh": True}]


def test_different_picks_keeps_the_chips_and_the_answer_in_place_while_it_works() -> None:
    out = _run("answerWays")
    assert out["busy"] == {
        "chips": 3, "pressed": "true", "disabled": True, "dim": True,
        "cards": 2, "outlines": 0, "sameGrid": True, "kicker": "AI picks",
    }  # fmt: skip
    after = out["after"]
    assert (after["pressed"], after["disabled"], after["dim"], after["cards"]) == (
        "false",
        False,
        False,
        1,
    )
    assert after["sameGrid"] is True


def test_answers_left_fall_as_a_run_starts_and_follow_what_each_reply_says() -> None:
    out = _run("answersLeft")
    assert (out["started"], out["polled"]) == (9, 8)
    assert out["line"].endswith("· 7 AI answers left today")
    assert out["kept"] == 10


def test_a_question_asked_on_its_own_is_asked_again_on_its_own_as_the_page_comes_back() -> None:
    assert _run("autoRestored") == {"plenty": [True], "low": [], "off": []}


def test_a_wish_typed_before_the_ai_is_known_is_asked_once_it_is() -> None:
    out = _run("autoLate")
    assert out["before"] == 0
    assert out["after"] == [{"q": "netflix originals", "auto": True}]


def test_one_group_of_titles_under_an_answer_is_named_by_the_line_over_them() -> None:
    out = _run("oneGroup")
    assert out["one"] == {"line": "Matching your words1 title", "heads": []}
    assert out["two"]["heads"] == ["More in your library", "Not in your library"]


def test_the_tab_names_a_search_and_a_like_page_and_follows_the_words() -> None:
    out = _run("tabNames")
    assert out["search"] == "Search: har · mediaman"
    assert out["typed"] == "Search: harbour · mediaman"
    assert out["like"] == "Like Nine Locks · mediaman"


def test_a_picture_with_no_poster_stands_in_with_its_tint_and_kind() -> None:
    out = _run("standIns")
    assert out["mini"] == [[True, True, True]]
    assert out["cards"] and all(card[:2] == [True, True] for card in out["cards"])
    assert out["because"] == [True, True, True]


def test_the_poster_beside_because_you_like_is_asked_for_at_thumbnail_size() -> None:
    assert _run("becausePicture") == "/api/poster/5?w=100"


def test_a_found_poster_s_title_breaks_only_between_its_words() -> None:
    word = "watch-card__word"
    assert _run("titleWords") == [
        [[word, "Orchard"], [word, "Supercalifragilistic"]],
        [[word, "Supercalifragilistic"], [word, "Road"]],
    ]


def test_the_field_is_shown_once_its_room_is_measured() -> None:
    # Hidden till then (_watch_search.css), so it is never seen to move into its room.
    assert _run("barFit") is True


def test_a_heading_over_a_card_that_arrives_with_tmdb_does_not_glide_beside_it() -> None:
    assert _run("headingStaysWithItsArrivingCard") == {"measured": True, "slid": False}


def test_a_badge_says_a_download_held_for_room_waits_for_space() -> None:
    # With no words from the server, nothing says that titles are going for it.
    assert _run("stateBadges")["room"] == "Waiting for space"


def test_the_best_match_stands_once_above_its_groups_and_is_asked_about_once_settled() -> None:
    out = _run("bestMatch")

    assert out["typing"] == []
    assert out["waiting"]["ref"] == "movie-1"
    assert out["waiting"]["label"] == "Top match · in your library"
    assert [b[2] for b in out["waiting"]["buttons"]] == ["Play", "Details"]
    assert out["answered"]["buttons"] == [
        ["A", "/watch/play/1", "Play"],
        ["A", "/#title=movie-1", "Details"],
    ]
    # A second search asks once more.
    assert out["asked"] == ["/api/watch/preview/movie-1"] * 2
    assert out["panels"] == 1
    assert out["carriers"] == [False, [True]]
    assert out["cards"] == ["movie-2", "tmdb-movie-9"]
    assert out["heads"] == ["More in your library", "Not in your library"]


def test_a_title_watch_cannot_open_is_never_the_best_match() -> None:
    assert _run("bestMatchNeverUnheld")["ref"] == "movie-2"


def test_download_on_the_best_match_asks_once_and_then_says_how_the_title_stands() -> None:
    assert _run("bestMatchDownload") == {
        "before": ["Download", "Details"],
        "sent": 1,
        "after": ["Waiting its turn", "Details"],
        "disabled": "true",
    }


def test_a_preview_that_is_refused_leaves_details_alone() -> None:
    out = _run("bestMatchRefused")
    assert out["buttons"] == [["A", "/#title=movie-1", "Details"]]
    # A library film's year is known before any preview, from the line under its card.
    assert out["facts"] == "Movie · 2014"


def test_the_filter_counts_titles_asks_no_search_and_goes_back_to_all_on_new_words() -> None:
    out = _run("filtered")

    assert out["all"] == ["4", "3", "1"]
    assert out["heads"] == ["More in your library", "Not in your library"]
    assert out["tvPanel"] == "tmdb-tv-5"
    assert out["tv"] == []
    assert [u for u in out["asked"] if "/search" in u] == []
    assert out["newWords"] == "all"


def test_show_all_asks_for_the_titles_past_the_first_answer() -> None:
    out = _run("theRest")

    assert out["count"] == "61 titles"
    assert out["asked"] == ["/api/watch/search?q=orchard&offset=60"]
    assert out["cards"] == 61
    assert out["after"] == "61 titles"


def test_a_deleted_title_leaves_its_group_or_the_panel_and_the_counts_follow() -> None:
    out = _run("dropped")

    assert out == {"focus": "movie-3", "count": "1 title", "panel": "movie-3"}


def test_categories_are_pills_on_the_keystroke_and_people_stand_once_they_are_known() -> None:
    out = _run("suggestions")
    assert out["atOnce"] == [
        "Action | Category · Popular",
        "Action | Category · Top rated",
        "Action | Category · Newest",
    ]
    assert out["calls"] == 0
    assert out["expanded"] == "true"
    assert out["named"] == [["Mara Ellison | Actor · Salt"], "Marrow"]
    assert out["known"] == ["Mara Ellison | Actor · Salt"]
    assert out["phrase"][0] == "Action movies | Category · Top rated"
    assert out["alias"][0] == "Horror | Category · Popular"
    assert out["begun"] == "Action | Category · Popular"


def test_how_many_suggestions_there_are_is_said_at_once_and_with_the_results() -> None:
    assert _run("suggestions")["status"] == "1 in your library for “mar”"
    waiting, early, done = _run("lateCategories")["status"]
    assert (waiting, early) == ("", "3 suggestions")
    assert done == "1 not in your library for “popular action movies”. 3 suggestions"


def test_what_is_typed_begins_a_word_whatever_its_accents_and_punctuation() -> None:
    found = [True] * 10 + [False] * 3 + [True] * 3
    assert _run("foldedSuggestions") == found


def test_people_stand_alone_where_no_title_matches() -> None:
    out = _run("peopleLead")
    assert out["person"] == {
        "leads": True,
        "empty": 0,
        "none": ["No title matches “mara”"],
        "people": 1,
        "pills": [],
    }
    assert (out["both"]["leads"], out["both"]["none"]) == (False, [])
    assert (out["mixed"]["leads"], out["mixed"]["people"], out["mixed"]["pills"]) == (
        True,
        1,
        ["category"],
    )
    assert (out["category"]["leads"], out["category"]["empty"]) == (False, 1)


def test_the_best_match_plays_a_library_title_and_downloads_any_other() -> None:
    out = _run("autoExact")
    assert out["strong"]["go"] == "Play"
    assert out["strong"]["previews"] == ["/api/watch/preview/movie-5"]
    assert out["strong"]["href"] == "/watch/play/5?from=%2F%23title%3Dmovie-5"
    assert out["elsewhere"]["go"] == "Download"


def test_a_held_best_match_that_cannot_be_played_keeps_details() -> None:
    out = _run("autoExact")
    for way in ("unplayable", "unknown"):
        assert (out[way]["go"], out[way]["details"]) == (None, "movie-5")


def test_a_plain_query_may_be_asked_of_the_ai_from_the_pill_after_the_groups() -> None:
    out = _run("askPlain")
    assert out["rows"] == ["Not what you meant? Ask AI about “salt and ember”"]
    assert out["head"] is None
    assert out["pill"] == ["false", True]
    assert out["enter"] == 0  # Return searches
    assert out["asked"] == [
        [{"q": "salt and ember"}],
        ["salt and ember"],
        "“salt and ember” | Reading what you watch…",
    ]
    assert out["rowsAfter"] == 0


def test_the_best_match_stands_over_the_answer_and_the_loose_matches_in_page_and_key_order() -> (
    None
):
    out = _run("order")
    shown = [c for c in out["column"] if not c.endswith(":hidden")]
    order = ["results-lead", "ask", "ordinary", "results-body"]
    assert [c for c in shown if c in order] == order
    # The best match's buttons, the ways to narrow the answer, its picks, then the loose matches.
    assert out["keys"] == [
        "btn:null",
        "btn:movie-5",
        "chip:Funnier",
        "chip:Newer",
        "chip:null",
        "watch-card__link:movie-1",
        "watch-card__link:tmdb-movie-2",
        "watch-card__link:movie-8",
    ]


def test_a_download_s_fill_stays_inside_the_best_match_s_button() -> None:
    button = style(".results-top__go.ttl-go", "_watch_search.css")
    assert (button["position"], button["overflow"]) == ("relative", "hidden")


def test_the_open_sheet_holds_searches_and_library_apart_from_everything_to_find() -> None:
    out = _run("sheetColumns")
    assert out["heads"] == [
        ["Recent", "Your library"],
        ["Or try", "Browse by category"],
    ]
    # Every category in the one list, with none held back under another heading.
    assert out["tiles"] == ["action", "science-fiction", "horror", "news"]
    # Only what is on its way is counted: not what is looked for or not yet out.
    assert out["rows"] == [["All 36 titles", "36"], ["Downloads, 1 on the way", "1"]]


def test_the_first_key_down_lands_on_a_search_and_not_on_clear() -> None:
    assert _run("sheetColumns")["first"] == "watch-option-recent-0"


def test_recent_says_what_will_show_there_only_where_searches_are_kept() -> None:
    out = _run("sheetNoRecent")
    assert out["kept"] == ["RecentWhat you search for shows here.", 2]
    assert out["off"] == [None, 1]


def test_a_button_picked_while_it_loads_stays_picked_and_return_presses_it() -> None:
    out = _run("pickedWhileLoading")
    assert out["waiting"] == ["Play", True, True]
    assert out["answered"] == ["Play", True, True]
    assert out["redrawn"] == ["Play", True, True]
    assert out["pressed"] == 1


def test_the_arrows_reach_the_offer_to_ask_ai_after_the_groups() -> None:
    assert _run("lastStop") == ["orchard", True]


def test_all_goes_on_past_a_page_of_titles_another_filter_already_had() -> None:
    out = _run("pageOfHeld")
    assert out["onward"] == [60, 120]
    assert out["asked"] == [60, 120]


def test_a_preview_that_fails_after_the_words_changed_leaves_no_button_loading() -> None:
    assert _run("previewLostLate") == {"asked": 2, "buttons": ["Details"]}


def test_the_ai_answer_stands_under_the_filter_and_the_category_pills() -> None:
    assert _run("askUnderPills") == [
        "results-filter",
        "watch-suggestions",
        "ask",
        "ordinary",
        "results-lead",
    ]


def test_a_best_match_that_is_downloading_is_not_also_said_to_be_missing() -> None:
    assert _run("onlyMatchComing") == {"panel": "tmdb-movie-9", "saysNone": False}


def test_the_best_match_s_percent_moves_with_the_downloads_poll_one_read_at_a_time() -> None:
    assert _run("bestMatchPercent") == {
        "same": 0,
        "inFlight": 1,
        "read": ["Downloading 50%", True],
        "after": [2, "Downloading 60%", 1],
    }


def test_each_search_asks_how_the_best_match_stands_and_an_older_answer_never_wins() -> None:
    assert _run("previewEachSearch") == {
        "asked": 2,
        "meanwhile": "/watch/play/1",
        "after": "/watch/play/3",
    }


def test_marking_the_best_match_watched_asks_again_what_play_starts() -> None:
    assert _run("previewAfterMark") == {"late": "/watch/play/2", "again": "/watch/play/3"}


def test_an_admin_s_change_asks_how_the_best_match_stands_with_its_button_left_drawn() -> None:
    assert _run("previewAfterAdmin") == {
        "busy": 1,
        "meanwhile": [2, ["Play", "Details"], "/watch/play/1"],
        "after": "/watch/play/2",
        "lost": ["Details"],
    }


def test_the_offer_to_ask_the_ai_waits_for_the_results_it_follows() -> None:
    assert _run("askAfterResults") == {
        "none": False,
        "waiting": False,
        "answered": True,
        "typing": True,
    }


def test_show_all_goes_by_where_the_cards_are_laid_out_and_follows_the_window() -> None:
    assert _run("showAllWhileSliding") == {"fits": False, "narrowed": True, "widened": False}
