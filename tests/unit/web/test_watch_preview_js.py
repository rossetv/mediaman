"""The preview a Watch card grows into under the mouse, run under node against a fake DOM and a
fake clock."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_preview_harness.js"
CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_watch_preview.css"


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_passing_over_many_cards_asks_nothing_and_opens_nothing() -> None:
    assert _run("passing") == {"gets": [], "open": None}


def test_resting_on_a_card_opens_its_preview_out_of_the_tab_order_and_of_screen_readers() -> None:
    assert _run("opens") == {
        "gets": ["movie-1"],
        "title": "Fieldwork",
        "meta": ["20241 h 56 min15IMDb 7.4RT 88%", "Drama"],
        "text": "A field.",
        "play": "/watch/play/1",
        "hiddenFromReaders": "true",
        "stops": 0,
    }


def test_the_narrowest_preview_still_says_the_rotten_tomatoes_score() -> None:
    assert _run("opensNarrow") == {"w": "360px", "meta": "20241 h 56 min15IMDb 7.4RT 88%"}


def test_a_card_left_before_its_reply_drops_the_request_and_the_late_answer() -> None:
    assert _run("leftBeforeReply") == {
        "asked": ["movie-1"],
        "aborted": ["movie-1"],
        "open": None,
        "askedAgain": 2,
    }


def test_a_slow_reply_opens_on_skeletons_and_fills_the_same_preview() -> None:
    out = _run("slow")
    assert out["early"] == {"title": "Fieldwork", "text": None, "skels": True}
    assert (out["same"], out["text"], out["skels"]) == (True, "A field.", 0)


def test_a_failure_leaves_the_card_alone_and_is_not_asked_again_for_a_minute() -> None:
    assert _run("failed") == {"open": None, "soon": 1, "later": 2}


def test_a_preview_open_on_skeletons_folds_away_when_its_reply_fails() -> None:
    assert _run("slowThenFailed") == {"before": "Fieldwork", "after": None, "layers": 0}


def test_a_server_that_asks_for_a_pause_gets_one_for_every_title() -> None:
    assert _run("refused") == {"soon": ["movie-1"], "later": ["movie-1", "movie-2"]}


def test_a_title_is_asked_once_until_it_changes_or_goes_stale() -> None:
    assert _run("cached") == {"first": 1, "second": 1, "marked": 2, "changed": 3, "stale": 4}


def test_a_mark_told_by_several_refs_asks_about_the_open_preview_once() -> None:
    assert _run("markedByRefs") == 2


def test_a_second_card_drops_the_request_of_the_first_and_only_it_is_open() -> None:
    assert _run("oneAtATime") == {
        "gets": ["movie-1", "movie-2"],
        "aborted": ["movie-1"],
        "title": "Orbit",
        "layers": 1,
    }


def test_a_press_on_the_card_is_never_overtaken_by_a_preview() -> None:
    assert _run("pressed") == {"open": None, "aborted": ["movie-1"]}


def test_a_card_of_the_top_picks_row_never_opens_this_preview_over_its_own() -> None:
    assert _run("topPick") == {"gets": [], "open": None}


def test_a_touch_or_a_touch_screen_never_opens_one() -> None:
    assert _run("touch") == [[], []]


def test_a_scroll_closes_it_and_another_opens_only_once_the_page_has_settled() -> None:
    assert _run("scrolled") == {"open": None, "tooSoon": None, "later": "Orbit"}


def test_a_card_that_moves_under_a_still_mouse_opens_nothing() -> None:
    assert _run("stillMouse") == []


def test_escape_and_tab_close_it_and_other_keys_do_not() -> None:
    assert _run("keys") == {"Escape": None, "Tab": None, "a": "Fieldwork"}


def test_nothing_opens_under_an_open_menu_the_detail_or_a_grid_on_the_move() -> None:
    assert _run("covered") == [[], []]


def test_a_card_in_the_open_detail_opens_its_preview_over_the_detail() -> None:
    assert _run("inDetail") == {
        "title": "Orbit",
        "over": True,
        "scrolled": True,
        "top": 120,
        "escClosed": True,
        "escTaken": True,
        "pinch": False,
        "underMenu": None,
    }


def test_a_scroll_over_a_detail_cards_preview_opens_it_as_on_the_page() -> None:
    assert _run("inDetailWheel") == {
        "notch": {"kept": True, "opened": 1, "top": 300},
        "early": {"kept": True, "opened": 0, "top": 420},
        "up": {"kept": True, "opened": 0, "top": 180},
    }


def test_a_hidden_tab_drops_the_preview_and_its_trailer_at_once() -> None:
    assert _run("hidden") == {"before": True, "layers": 0, "frame": False}


def test_a_title_the_library_holds_is_played_from_the_library() -> None:
    assert _run("follows") == {"gets": ["tmdb-movie-9"], "play": "/watch/play/1"}


def test_addresses_and_keys_from_a_reply_are_never_taken_on_trust() -> None:
    assert _run("hostile") == {
        "first": False,
        "trailer": False,
        "pictures": ["/api/poster/1?kind=art&w=1280"],
        "then": [],
        "posts": [],
    }


def test_the_trailer_is_youtubes_private_player_muted_and_only_after_a_look() -> None:
    out = _run("trailerWaits")
    assert (out["early"], out["shown"]) == (False, False)
    assert out["src"].startswith(
        "https://www.youtube-nocookie.com/embed/AbCdEfGhIjK?autoplay=1&mute=1"
    )
    assert "allow-top-navigation" not in out["sandbox"]


def test_the_trailer_shows_only_on_its_own_players_word_and_its_sound_by_a_press() -> None:
    out = _run("trailerPlays")
    assert (out["forged"], out["playing"], out["stillThere"], out["ended"]) == (
        False,
        True,
        True,
        True,
    )
    assert (out["before"], out["on"]) == ("Turn sound on", "Turn sound off")
    assert ["unMute", "https://www.youtube-nocookie.com"] in out["said"]


def test_a_trailer_left_is_muted_at_once_and_removed_with_the_preview() -> None:
    out = _run("trailerLeft")
    assert (out["said"][-1], out["frame"]) == ("mute", False)


def test_a_trailer_that_cannot_play_leaves_the_preview_and_is_not_tried_again() -> None:
    assert _run("trailerBad") == {
        "error": [True, False],
        "blocked": [True, False],
        "stuck": [True, False],
    }


def test_no_trailer_plays_by_itself_where_the_person_would_not_want_it() -> None:
    assert _run("trailerNot") == {
        "plain": True,
        "reduced": False,
        "saving": False,
        "off": False,
        "none": False,
    }


def test_the_switch_stops_the_trailer_playing_and_the_ones_to_come() -> None:
    out = _run("switchOff")
    assert out == {"frame": False, "kept": "off", "next": False, "title": "Orbit"}


def test_get_is_sent_once_and_every_card_is_told() -> None:
    out = _run("download")
    assert out["posts"] == [
        ["/api/search/download", {"media_type": "movie", "tmdb_id": 9, "title": "Salt"}]
    ]
    assert out["said"] == [["tmdb-movie-9", "queued"]]
    assert out["films"] == ["tmdb-movie-9"]
    assert out["now"] == "Still looking"


def test_a_second_asker_and_a_refused_viewer_read_what_the_server_says() -> None:
    assert _run("downloadSaid") == {
        "joined": ["‘Salt’ is already on its way. You’ll get an email when it’s ready."],
        "refused": ["Couldn’t add Salt. Only an admin can bring it back."],
    }


def test_a_lost_film_that_was_not_got_again_is_not_said_to_be_queued() -> None:
    assert _run("lostUnchanged") == {
        "away": {
            "offered": "Get it again",
            "toasts": ["The disk is away."],
            "told": [],
            "again": True,
        },
        "back": {
            "offered": "Get it again",
            "toasts": ["It is there again."],
            "told": [],
            "again": True,
        },
    }


def test_a_download_that_fails_can_be_tried_again_and_one_already_there_cannot() -> None:
    assert _run("downloadFails") == {
        "500": ["Get this film", True, 1],
        # Its way to Downloads now, which is no second Get.
        "409": ["Still looking", True, 1],
    }


def test_a_viewer_is_told_a_failed_add_without_the_service_that_failed() -> None:
    out = _run("downloadFailsToast")
    assert out["viewer"] == ["Couldn’t add Salt. Try again later."]
    assert out["admin"] == ["Couldn’t add Salt. Radarr is full."]


def test_a_final_refusal_of_a_preview_add_offers_no_try_again_and_names_no_service() -> None:
    out = _run("downloadFails4xx")
    assert out["viewer bare"] == ["Couldn’t add Salt. It can’t be added right now."]
    assert out["viewer named"] == ["Couldn’t add Salt. It can’t be added right now."]
    assert out["admin bare"] == ["Couldn’t add Salt."]
    assert out["admin named"] == ["Couldn’t add Salt. The download service doesn’t know this show."]
    assert out["viewer again"] == [
        "Couldn’t add Salt. That request was just sent. Wait a moment before trying again."
    ]


def test_get_on_a_whole_new_show_names_no_season_and_on_some_names_those() -> None:
    out = _run("asks")
    show = {"media_type": "tv", "tmdb_id": 7, "title": "Brightwater"}
    # No list: the seasons announced later are taken too.
    assert out["whole"] == ["Get the whole show", [show]]
    assert out["oneOfNew"] == [
        "Get Season 2",
        [{**show, "search_seasons": [2], "monitored_seasons": [2, 1]}],
    ]
    assert out["rest"] == ["Get the whole show", [{**show, "search_seasons": [2, 3]}]]
    assert out["fromLine"] == ["Get it", [{**show, "search_seasons": [2]}]]


def test_a_press_reads_how_the_title_stands_once_and_a_shut_preview_not_at_all() -> None:
    out = _run("after")
    assert out["open"] == ["Still looking", 1]
    assert out["shut"] == []
    # Unread, it is not pressed again on what it said before.
    assert out["lost"] == 1


def test_no_preview_opens_under_the_title_pages_sheet() -> None:
    assert _run("underTheSheet") == {"gets": [], "open": False}


def test_the_button_and_its_line_say_what_the_titles_page_does() -> None:
    mail = "You’ll get an email when it’s ready."
    out = _run("standings")
    viewer = {name: out[name] for name in out if not name.startswith("admin ")}
    assert viewer == {
        "none": ["Get this film", mail, None],
        # Asked for already with email on: nothing more to say of it.
        "looking": ["Still looking", None, "/?dl=1"],
        "downloading": ["34% · 12 min left", None, "/?dl=1"],
        "held": ["Play", None, "/watch/play/1"],
        "stuck": ["Getting it", None, "/?dl=1"],
        "partly": ["Get Season 2", "Season 2 is out, but not here yet. Get it", None],
        "off": [None, "This isn’t in the library yet.", None],
    }
    assert out["admin stuck"] == out["stuck"]
    assert out["admin off"] == [None, "Not here, and downloading is switched off. Turn it on", None]


def test_while_setup_lacks_something_a_preview_says_it_is_not_looked_for() -> None:
    said = ["Not looking yet", "It can’t be searched for yet."]
    assert _run("setup") == {"after": said, "reloaded": said}


def test_a_continue_watching_card_resumes_at_once_and_its_menu_works_the_episode() -> None:
    out = _run("going")
    assert out["gets"] == ["show-2"]
    assert (out["label"], out["href"]) == ("Resume", "/watch/play/22?resume=1")
    assert out["where"] == "S2 · E4, 23 min left · Drama"
    assert out["menu"] == [
        "Dismiss",
        "Details",
        "Play trailers on hover",
    ]
    assert out["pinned"] == "The Long Coast"
    assert out["asked"] == [
        ["data-mark-toggle", "episode/22"],
        ["data-mark-name", "The Long Coast, S2 · E4"],
        ["aria-pressed", "false"],
        ["data-watch-dismiss", "show-2"],
        ["data-mark-name", "The Long Coast"],
    ]
    assert out["closed"] is None


def test_details_opens_the_title_of_a_card_that_plays() -> None:
    assert _run("details") == {"opened": ["show-2"], "open": None}


def test_a_press_on_the_picture_or_words_is_the_cards_and_a_modified_one_the_links() -> None:
    assert _run("picture") == 2


def test_without_a_wide_picture_the_poster_stands_in() -> None:
    assert _run("art") == {
        "srcs": ["/api/poster/1?kind=art&w=1280", "/img/b.jpg"],
        "standIn": True,
    }


def test_an_own_pick_says_why_they_will_like_it() -> None:
    assert _run("ownPickWhy") == {
        "reason": "AI pickWhy you’ll like itYou loved Orbit, and this is as tense."
    }


def test_a_title_shown_for_another_reason_says_it_under_its_own_label() -> None:
    assert _run("otherWhy") == {
        "reason": "TrendingOne of the most watched titles on TMDB this week.",
        "ai": False,
        "icon": "#i-trend",
    }


def test_a_picks_reason_has_its_place_before_it_arrives() -> None:
    assert _run("pick") == {"held": True, "reason": "AI pickYou finished Fieldwork."}


def test_no_button_can_be_pressed_while_the_preview_grows_under_the_mouse() -> None:
    css = CSS.read_text(encoding="utf-8")
    rule = re.search(r"\.pv:not\(\.is-settled\) \.pv__body \{([^}]*)\}", css)
    assert rule is not None
    assert "pointer-events: none" in rule[1]


def test_the_page_closes_it_and_calls_off_the_next_when_it_moves_on() -> None:
    assert _run("movedOn") == {
        "before": "Fieldwork",
        "after": [None, False, True],
        "layers": 0,
        "gets": ["movie-1"],
    }


def test_a_pick_the_library_holds_keeps_its_reason_here_and_in_its_detail() -> None:
    assert _run("heldPick") == {
        "gets": ["rec-6"],
        "reason": "AI pickYou finished Fieldwork.",
        "opened": ["movie-3"],
        "pick": "rec-6",
        "kind": "movie",
    }


def test_escape_closes_the_preview_alone_before_the_grid_or_the_search_under_it() -> None:
    out = _run("escapeInGrid")
    assert out["page"] == ["Fieldwork", [None, True, 0, 0], [None, True, 1, 0]]
    assert out["search"] == ["Fieldwork", [None, True, 0, 0], [None, True, 0, 1]]


def test_it_opens_from_the_picture_alone_and_not_over_the_levels_or_once_one_was_given() -> None:
    assert _run("offPicture") == [None, None, None, None, "Fieldwork"]


def test_a_previews_menu_finds_more_like_its_title_first_of_all() -> None:
    out = _run("like")
    assert out["first"] == "Find more like this" != out["without"]
    assert out["asked"] == [["show-2", "The Long Coast", "/api/poster/1"]]
    assert not out["open"]


def test_a_previews_menu_is_marked_over_the_search_sheet_and_unmarked_on_the_page() -> None:
    # The menu hangs outside the preview, so the preview's own class cannot reach it.
    out = _run("menuOverSearch")
    assert out["over"] == ["Fieldwork", True, False, True]
    assert out["page"] == ["Orbit", True, False, False]


def test_a_preview_and_both_its_menus_stay_in_reach_under_the_search_sheet() -> None:
    out = _run("menuUnderSheet")
    assert [out["open"], out["menu"], out["keep"], out["preview"]] == [True, False, False, False]
    assert out["dialogGone"] == [False, False]


def test_a_dialog_over_the_search_sheet_takes_the_preview_and_its_menu_out_of_reach() -> None:
    assert _run("menuUnderSheet")["underDialog"] == [True, True]


def test_a_previews_menu_opens_scrolled_to_its_first_item() -> None:
    assert _run("menuOpensAtTop") == [True, 0, True]


def test_escape_closes_the_previews_menu_then_the_preview_then_goes_back() -> None:
    assert _run("escapeInGrid")["menu"] == [
        "Fieldwork",
        ["Fieldwork", True, 0, 0],
        [None, True, 0, 0],
        [None, True, 1, 0],
    ]


def test_an_escape_that_ends_a_composition_leaves_the_preview() -> None:
    assert _run("escapeComposing") == ["Fieldwork", False]


def test_an_escape_a_layer_over_the_preview_took_leaves_the_preview_for_the_next() -> None:
    assert _run("escapeTaken") == [["Fieldwork", False], [None, True]]


def _rule(selector: str) -> str:
    rule = re.search(r"^" + re.escape(selector) + r" \{([^}]*)\}", CSS.read_text("utf-8"), re.M)
    assert rule is not None
    return rule[1]


def test_a_preview_past_the_windows_edge_gives_the_page_no_sideways_scroll() -> None:
    assert _run("layer") == ["pv-layer", True]
    assert "position: absolute" in _rule(".pv-layer")
    assert "overflow-x: clip" in _rule(".pv-layer")


def test_the_trailers_frame_takes_no_press_so_the_focus_and_the_mouse_stay_the_pages() -> None:
    assert "pointer-events: none" in _rule(".pv__frame")


def test_focus_left_in_a_preview_or_its_menu_goes_to_the_card_as_it_closes() -> None:
    assert _run("focusBack") == {"escape": True, "scroll": True, "hidden": True, "menuOpen": True}


def test_a_preview_that_closes_leaves_a_focus_that_was_elsewhere() -> None:
    assert _run("focusElsewhere") == "watch-search"


def test_a_preview_whose_card_goes_fades_where_it_stands_with_its_trailer() -> None:
    out = _run("cardGone")
    assert out["removed"] == ["Fieldwork", None, True, True, False, 0]
    assert out["hidden"] == ["Fieldwork", None, True, True, False, 0]
    assert out["stays"] == ["Fieldwork", "Fieldwork", False, True, True, 1]


def test_a_preview_is_never_folded_into_a_card_that_has_gone() -> None:
    assert _run("escapeAfterGone") == [True, []]


def test_back_resize_typing_a_drag_and_a_mouse_out_of_the_window_close_it_or_call_it_off() -> None:
    assert _run("waysOut") == {
        "back": ["Fieldwork", "fades", False, 0, False, 0],
        "resize": ["Fieldwork", "fades", False, 0, False, 0],
        "typing": ["Fieldwork", "fades", False, 0, False, 0],
        "mouseOut": ["Fieldwork", "folds", False, 0, False, 0],
        "drag": ["Fieldwork", "folds", False, 0, False, 0],
        "pagehide": ["Fieldwork", "gone", False, 0, False, 0],
    }


def test_a_mouse_out_of_the_window_leaves_a_preview_whose_menu_is_open() -> None:
    assert _run("mouseOutPinned") == "Fieldwork"


def test_a_press_on_its_card_hands_it_to_the_detail_and_on_another_closes_it() -> None:
    assert _run("cardPressed") == {"film": [True, None, 0], "other": [False, None, 0]}


def test_back_on_the_card_mid_fold_the_same_preview_turns_round() -> None:
    assert _run("reopened") == {
        "folding": [None, False],
        "back": [True, True],
        "later": True,
        "layers": 1,
        "gets": 1,
    }


def test_a_card_crossed_fast_waits_until_the_mouse_rests() -> None:
    assert _run("crossingFast") == {"fast": 0, "atRest": "Fieldwork"}


def test_a_card_more_than_half_out_of_sight_or_with_no_room_opens_nothing() -> None:
    assert _run("noRoom") == {
        "whole": "Fieldwork",
        "justOver": "Fieldwork",
        "mostlyLeft": None,
        "mostlyRight": None,
        "mostlyUnder": None,
        "tooTall": [None, 0],
    }


def test_a_dialog_that_opens_while_the_mouse_rests_calls_it_off() -> None:
    assert _run("dialogWhileArmed") == []


def test_a_press_in_a_preview_takes_no_focus() -> None:
    assert _run("focusKept") is True


def test_a_trailer_leaves_no_timer_running_however_it_ends() -> None:
    out = _run("trailerTimers")
    assert out.pop("beforeItStarts") == [0, False]
    for running, left in out.values():
        assert running > 0
        assert left == 0


def test_a_trailer_frame_loading_after_the_preview_stops_leaves_no_poll_running() -> None:
    out = _run("trailerLoadAfterStop")
    assert out["gone"] is True
    assert out["started"] > 0
    assert out["after"] == out["stopped"]


def test_a_card_a_view_puts_under_a_mouse_at_rest_opens_nothing_until_it_moves() -> None:
    opened = [None, "Fieldwork"]
    assert _run("viewChanged") == {
        "fresh": opened,
        "detail": opened,
        "back": opened,
        "moved": opened,
    }


def test_a_card_of_a_season_that_is_not_leaving_offers_no_keep_of_another() -> None:
    out = _run("seasonsLeaving")
    assert out["onAnother"] == [None, None, None, None]
    assert out["keptSeason"] == [None, None, None, None]


def test_a_preview_stays_under_the_header_of_an_open_grid() -> None:
    out = _run("underGridHead")
    assert out["clear"] == "translate(275px,124px)"
    assert out["justOver"] == "translate(275px,124px)"
    assert out["mostlyUnder"] is None


def test_a_preview_of_a_card_at_the_windows_edge_stays_inside_it() -> None:
    assert _run("edges") == {"left": "12", "middle": "375", "right": "868"}


def test_what_the_keyboard_opens_over_the_cards_closes_a_preview_and_its_trailer() -> None:
    assert _run("keyboardCovers") == {
        "details": [None, False],
        "dialog": [None, False],
        "menu": [None, False],
        "ownMenu": ["Fieldwork", True],
        "nothing": ["Fieldwork", True],
    }


def test_a_card_pressed_still_hands_its_preview_over_when_the_page_is_told_first() -> None:
    assert _run("pressedThenTold") is True


def test_an_admin_action_asks_the_open_previews_title_again_only_once_done() -> None:
    assert _run("adminNotDone") == [1, 2]


def test_a_mark_is_in_the_open_preview_and_in_a_reply_on_its_way() -> None:
    out = _run("marked")
    going = ["Resume", "/watch/play/1?resume=1", "1 h 23 min left · Drama", 1]
    seen = ["Play", "/watch/play/1", "Drama", 0]
    assert (out["before"], out["another"]) == (going, 1)
    assert out["marked"] == [*seen, True, 1]
    assert out["undone"] == going
    assert out["failed"] is None
    assert out["onItsWay"] == seen


def test_a_title_asked_for_while_its_reply_is_on_the_way_is_read_again() -> None:
    assert _run("queuedOnItsWay") == "Waiting its turn"


def test_closing_folds_to_the_card_as_it_settles_not_as_it_is_lifted() -> None:
    out = _run("foldsToSettledCard")
    # Opening starts on the lifted 154.5px box; closing ends on the settled 150px one.
    assert out["opening"] == "translate(-2140.25px,300px) scale(11.5875)"
    assert out["closing"] == "translate(-2072.75px,303.375px) scale(11.25)"


def test_what_is_held_of_the_titles_rested_on_is_bounded() -> None:
    assert _run("many") == {"asked": 120, "latest": 0, "first": 1}


def test_a_trailer_is_given_up_only_when_its_player_stops_moving_on() -> None:
    assert _run("trailerBuffers") == {"told": True, "still": True, "silent": False}


def test_rate_opens_the_four_and_a_press_rates_and_folds_them() -> None:
    out = _run("rate")
    assert out["first"] == [False, "", "Only you see your rating.", False]
    assert out["stops"] == 0
    assert out["open"] is True
    assert out["loved"] == [True, "is-up", "I love it. Counts most in your picks.", False]
    assert out["folded"] is False
    assert out["levels"] == ["true", "false", "false", "false"]
    # Off them for a moment is not away.
    assert (out["back"], out["left"]) == (True, False)
    # A mouse that rests on the button opens them, and its own press then does not fold them.
    assert (out["crossed"], out["rested"], out["own"]) == (False, True, True)
    assert out["after"][1] == "is-down"
    assert out["rates"] == [["/api/watch/ratings/movie-1", level] for level in (2, -1)]
    assert out["title"] == "Fieldwork"


def test_only_the_lines_of_a_preview_s_head_a_level_s_name_lies_over_give_way_to_it() -> None:
    out = _run("coveredHead")
    # By place in the head: the title, then its facts; never the head as a whole.
    assert out["first"] == [0]
    # A head drawn anew as the details come, under a name that shows, is measured again.
    assert out["title"] == "Fieldwork" and out["drawn"] == [0]
    assert out["second"] == [1]
    assert out["none"] == []


def test_rate_shows_a_rating_from_before_and_is_not_there_for_a_title_that_cannot_be_rated() -> (
    None
):
    assert _run("ratedBefore") == [[False, "is-down", "Only you see your rating.", False], True]


def test_a_rating_that_fails_is_said_in_the_preview_or_in_a_toast_once_that_has_gone() -> None:
    said = "Your rating wasn’t saved. Try again."
    assert _run("rateFails") == [[0, ["", said]], [1, None]]


def test_levels_opened_again_stay_open_as_the_level_is_saved() -> None:
    assert _run("stripAgain") == [1, True]


def test_levels_opened_before_the_reply_stay_open_as_it_comes() -> None:
    assert _run("stripEarly") == ["A field.", True]


def test_a_preview_that_has_gone_leaves_no_rating_behind() -> None:
    assert _run("setsLeft") == [1, 0]


def test_a_title_known_not_to_be_rateable_has_no_rate_button() -> None:
    assert _run("cannotRate") == {"pick": 0, "again": 0}


def test_play_on_a_tv_is_there_for_what_can_be_played_and_its_sheet_keeps_the_preview() -> None:
    assert _run("playOn") == {
        "film": ["/watch/play/1", "-1"],
        "next": ["/watch/play/22?resume=1", "-1"],
        "outside": None,
        "without": None,
        "underSheet": [False, "Fieldwork"],
    }


def test_play_on_a_tv_plays_what_play_would_once_the_title_is_marked() -> None:
    assert _run("playOnMarked") == {
        "unmoved": True,
        "moved": ["/watch/play/2"],
        "sheetOpen": ["/watch/play/2"],
    }


def test_the_preview_stays_under_its_sheet_and_leaves_the_remote_its_escape() -> None:
    assert _run("playOnOver") == {
        "input": "Fieldwork",
        "scroll": "Fieldwork",
        "escape": False,
        "under": None,
    }


def test_the_levels_fold_as_the_server_says_the_title_cannot_be_rated() -> None:
    assert _run("stripNotRateable") == [False, True]


def test_a_short_scroll_is_followed_and_goes_back_and_a_longer_one_opens_the_page() -> None:
    out = _run("scrolledOpen")
    assert out["back"] == {
        "steps": ["ahead movie-1", "draw movie-1", "end", "undraw"],
        "kept": True,
        "followed": True,
        "under": "Fieldwork",
        "open": "Fieldwork",
        "hint": True,
        "still": 0,
    }
    assert out["early"] == ["draw movie-1"]
    assert out["steps"][:3] == ["draw movie-1", "end", "open"]
    assert (out["live"], out["hint"]) == ("Orbit", False)


def test_a_scroll_opens_a_preview_by_itself_at_140_pixels() -> None:
    assert _run("scrollOpens") == {"139": False, "140": True, "byItself": True}


def test_a_downloading_card_opens_its_preview_and_a_scroll_down_opens_its_title() -> None:
    opened = {"title": "Orbit", "gets": ["movie-2"], "opened": ["draw movie-2", "open"]}
    assert _run("downloadingCards") == {
        "row": opened,
        "noTitle": {"title": None, "gets": [], "opened": []},
    }


def test_a_scroll_up_too_soon_under_way_beside_it_or_with_a_menu_open_is_the_pages() -> None:
    assert set(map(tuple, _run("pagesScroll").values())) == {(False, False)}


def test_a_sideways_scroll_over_a_preview_moves_its_row_by_every_small_step() -> None:
    assert _run("scrolledSideways") == {
        "left": 115,
        "kept": True,
        "snaps": ["none"],
        "after": "",
        "drawn": False,
        "open": None,
    }


def test_what_is_left_of_the_push_that_opened_a_page_does_not_scroll_it_and_a_fresh_one_does() -> (
    None
):
    assert _run("momentum") == {"left": [0, True, 0], "reads": True, "fresh": [0, False, 0]}


def test_a_preview_on_its_way_is_taken_back_by_the_hand_and_escape_and_ended_at_once_by_the_rest() -> (
    None
):
    out = _run("scrolledBack")
    assert out["stopped"] is True
    assert out["hand"] == out["escape"] == ["draw movie-1,end,undraw", "Fieldwork"]
    for how in ("back", "resize", "hidden", "card"):
        assert out[how] == ["draw movie-1,end,undraw", None], how
    assert out["scroll"][0] == "draw movie-1,end,open"


def test_a_press_takes_a_preview_the_rest_of_its_way_and_presses_nothing_else() -> None:
    assert _run("pressedOnItsWay") == {"open": True, "swallowed": True, "next": False}


def test_with_less_motion_or_forced_colours_a_scroll_opens_the_page_as_a_press_does() -> None:
    assert _run("scrolledPlainly") == [[True, 0, ["movie-1"], False]] * 2


def test_a_gentle_scroll_on_a_busy_page_opens_it_once_and_never_runs_back_on_the_way() -> None:
    assert _run("busyPage") == {"steps": ["draw movie-1", "end", "open"], "back": False}


def test_a_page_whose_hand_cannot_be_staged_is_undrawn_and_opens_plainly() -> None:
    out = _run("stageThrows")
    assert out["steps"] == ["draw movie-1", "undraw"]
    assert out["details"] == ["movie-1"]


def test_with_less_motion_a_notched_wheel_opens_the_page_at_its_first_notch() -> None:
    assert _run("plainNotches") == [[True, 1]] * 3


def test_opened_plainly_the_rest_of_its_scroll_does_not_scroll_the_page_and_the_next_one_does() -> (
    None
):
    assert _run("plainRest") == [[1, True, False]] * 2


def test_a_trailer_plays_on_over_the_page_until_the_person_scrolls_presses_keys_or_leaves() -> None:
    assert _run("trailerGoesOn") == {
        "on": {"same": True, "film": True, "muted": False},
        "scrolled": [True, False, False],
        "pressed": [True, False, False],
        "keyed": [True, False, False],
        "ended": [False, False, False],
        "left": [False, False],
    }


def test_no_trailer_begins_while_a_preview_is_on_its_way() -> None:
    assert _run("noTrailerOnTheWay") == [False, True, False]


def test_a_films_page_is_asked_for_once_its_preview_stands_open_and_a_shows_is_not() -> None:
    assert _run("askedAhead") == {
        "film": ["ahead movie-1"],
        "passing": [],
        "show": [],
        "saving": [],
    }


def test_a_hard_flick_heard_late_is_not_taken_for_notches_and_reads_nothing_on() -> None:
    assert _run("flickNotNotches") == {"flick": 0, "notches": True}


def test_quick_notches_sideways_from_a_preview_take_its_row_a_card_each_its_snapping_kept() -> None:
    out = _run("notchedSideways")
    cards = [[164, "smooth"], [328, "smooth"], [492, "smooth"], [656, "smooth"]]
    assert out == {"px": {"asked": cards, "snaps": [""]}, "lines": {"asked": cards, "snaps": [""]}}


def test_a_page_picture_there_before_it_opens_comes_over_the_previews_a_frame_later() -> None:
    assert _run("loadedPictureFades") == [True, True, False, True]


def test_small_steps_sideways_over_a_preview_end_on_the_card_they_went_to_and_never_back() -> None:
    assert _run("smallStepsOn") == {
        "right": {"left": 115, "asked": [[164, "smooth"]], "snap": ""},
        "left": {"left": 385, "asked": [[328, "smooth"]], "snap": ""},
    }


def test_a_preview_on_its_way_offers_no_download_of_a_kind_that_cannot_be_downloaded() -> None:
    # films cannot be downloaded here, shows can
    assert _run("waitingWithoutRadarr") == {"film": [], "show": ["Get this film"]}


def test_the_preview_of_a_card_with_no_poster_stands_in_with_the_card_s_tint_and_kind() -> None:
    assert _run("standIn") == ["3", True, True]


def test_the_backdrop_is_asked_no_wider_than_the_panel_needs_on_a_big_screen() -> None:
    assert _run("artOnABigScreen") == ["/api/poster/1?kind=art&w=1280"]


def test_the_banners_own_title_reuses_the_backdrop_the_banner_loaded() -> None:
    assert _run("artOfTheBanner") == ["/api/poster/1?kind=art&w=1920"]


def test_a_title_kept_before_setup_is_finished_is_not_said_to_have_failed() -> None:
    [said] = _run("downloadKept")
    assert "asked for already" in said and "searched for yet" in said
    assert "Couldn’t" not in said


def test_a_card_of_up_next_grows_into_a_preview_that_plays_its_title_muted() -> None:
    assert _run("footPlays") == {
        "title": "Fieldwork",
        "meta": "1 h 10 min left · Drama",
        "pct": 40,
        "first": ["Resume", "/watch/play/1?resume=1&from=/"],
        "picture": "/watch/play/1?resume=1&from=/",
        "streams": ["/watch/play/1?resume=1&from=/"],
        "iframe": False,
        "before": [False, "Play preview"],
        "playing": [True, "Turn sound on"],
        "on": [False, "Turn sound off"],
        "off": True,
        "still": [1, False, False],
        "next": ["Play", "Drama"],
    }


def test_a_mouse_passing_along_up_next_begins_no_stream() -> None:
    assert _run("footPassed") == {"grown": ["Fieldwork", 0], "after": 0}


def test_a_newly_added_card_at_the_leads_foot_is_an_ordinary_card() -> None:
    assert _run("footNewlyAdded") == {
        "title": "Fieldwork",
        "streams": 0,
        "iframe": True,
        "first": "Play",
    }


def test_a_finger_held_on_a_card_of_up_next_opens_a_preview_that_plays_it_muted() -> None:
    out = _run("footFinger")
    assert out["held"] == ["Fieldwork", True, ["/watch/play/1?resume=1&from=/"], True]
    assert out["playing"] == [True, "Turn sound on"]
    assert out["sound"] == [True, "Turn sound off"]
    assert out["tapOutside"] == [None, True]
    assert (out["menuByFinger"], out["menuByMouse"]) == (True, False)
    assert out["newlyAdded"] == ["Fieldwork", 0, False]
    for quiet in ("reduced", "saving", "off"):
        assert out[quiet] == ["Fieldwork", 0, 1], quiet


def test_a_tap_a_swipe_or_a_scroll_from_a_card_of_up_next_opens_and_streams_nothing() -> None:
    assert _run("footFingerLet") == {how: [None, 0] for how in ("tap", "swipe", "scroll")}


def test_a_held_card_of_up_next_that_can_have_no_preview_gets_a_tap_not_a_play() -> None:
    assert _run("footFingerNoPreview") == [None, [["click", "touch", True, True]]]


def test_the_stream_stops_when_its_preview_the_page_or_a_full_play_ends_the_hover() -> None:
    out = _run("footStops")
    assert out == dict.fromkeys(out, True)
    assert len(out) == 9


def test_only_a_press_that_leaves_the_page_for_the_player_keeps_the_picture() -> None:
    kept = [True, 1, True, "Turn sound on"]
    still = [True, 0, False, "Play preview"]
    assert _run("footPressed") == {
        "resume": kept,
        "picture": kept,
        "card": kept,
        "middle": still,
        "newTab": still,
        "tv": still,
        "heldBack": [False, 1, True, "Turn sound on"],
    }


def test_a_page_left_while_the_preview_folds_stops_its_stream_at_once() -> None:
    assert _run("footHidesWhileFolding") == [1, True]


def test_a_card_pressed_before_the_preview_stands_grown_begins_no_stream() -> None:
    assert _run("footPlayPressedEarly") == 0


def test_a_stream_that_fails_leaves_the_still_and_a_button_but_no_trailer() -> None:
    assert _run("footGone") == {
        "after": [False, "Play preview"],
        "title": "Fieldwork",
        "iframe": False,
        "tried": 1,
        "again": 2,
        "nextHover": 3,
        "late": ["A field.", 1],
    }


def test_a_title_plays_by_its_button_alone_where_nothing_should_start_by_itself() -> None:
    assert _run("footNotByItself") == {
        "reduced": [0, 1, False],
        "saving": [0, 1, False],
        "off": [0, 1, False],
        "switched": [True, "off"],
    }


def test_dismiss_in_an_up_next_preview_takes_that_title_out_of_up_next() -> None:
    assert _run("footDismiss") == {
        "items": ["dismiss", "details"],
        "pressed": [["movie-1", "Fieldwork", True]],
        "faded": [True, True],
        "stopped": True,
    }


def test_a_pressed_play_preview_is_busy_until_the_stream_plays_or_fails() -> None:
    assert _run("footBusy") == {
        "before": False,
        "pressed": True,
        "playing": False,
        "failed": False,
        "byItself": False,
        "pressedWhileLoading": True,
        "trailer": False,
    }


def test_up_next_offers_no_preview_button_where_no_stream_can_play() -> None:
    assert _run("footNoPlayer") == {
        "at": ["Fieldwork", False, 0, False],
        "late": ["Fieldwork", False, 1, False],
    }


def test_a_preview_fading_or_handed_over_ends_its_stream_as_the_page_is_left_or_played() -> None:
    ways = ("fadingLeft", "handedLeft", "fadingPlayed", "handedPlayed")
    assert _run("footGoingOut") == {how: [False, True] for how in ways}


def test_a_preview_scrolled_open_keeps_its_stream_until_the_page_has_its_picture() -> None:
    assert _run("footScrolled") == {"moved": [True, False, "/api/poster/1"], "after": True}
