"""The Watch page's title detail overlay, run under node against a fake DOM with the real
template: opening and closing with the address, downloads, seasons, trailer, admin facts
and Share."""

from __future__ import annotations

import json
import re
from pathlib import Path

import jinja2

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_detail_harness.js"
TEMPLATES = Path(__file__).parents[3] / "src" / "mediaman" / "web" / "templates"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_play_on_a_tv_stands_beside_play_only_where_there_is_something_to_play_and_a_way() -> None:
    out = _run("playOn")
    assert out["shown"] == {"label": "Play on a TV", "hidden": False, "afterPlay": True}
    assert out["redrawn"] is True
    # Its row is laid out for it, and drawn again with it.
    assert out["wide"] == [True, True, False]
    assert out["noTvs"]["hidden"] is True
    assert out["notHeld"] is None
    assert out["without"] is None


def test_a_card_that_plays_opens_its_title_only_for_a_finger() -> None:
    assert _run("playCard") == {"followed": [False, False], "touched": True}


def test_a_card_opens_at_once_with_its_title_and_its_own_address() -> None:
    out = _run("openFromCard")
    assert out["afterModifiers"] == {"hidden": True, "gets": 0}
    loading = out["loading"]
    assert (loading["hidden"], loading["title"], loading["busy"]) == (False, "Meridian", "true")
    assert loading["focus"] is True
    assert loading["locked"] is True
    assert loading["hash"] == "#title=tmdb-movie-77"
    assert loading["history"] == [["push", "/#title=tmdb-movie-77"]]
    assert out["loaded"]["busy"] is None
    assert "2 h 19 min" in out["loaded"]["meta"]
    assert out["loaded"]["primary"]["text"] == "Get this film"


def test_closing_a_title_opened_from_a_card_goes_back_and_returns_focus_to_the_card() -> None:
    out = _run("backCloses")
    assert out["history"][-1] == ["go", -1]
    assert (out["leaving"], out["focusOnCard"]) == (True, True)
    assert (out["hidden"], out["unlocked"]) == (True, True)


def test_closing_twice_goes_back_once_and_a_double_click_does_not_reach_what_is_under_it() -> None:
    out = _run("doubleClose")
    assert out["backs"] == 1
    assert out["second"] == {"open": False, "prevented": True, "stopped": True}
    # Long after, a double click on a card is the card's own.
    assert out["later"]["open"] is True


def test_a_title_opened_from_the_shut_search_sheet_returns_focus_to_the_search_box() -> None:
    assert _run("sheetCardCloses") == "watch-search"


def test_a_title_opened_again_with_forward_returns_focus_to_its_card() -> None:
    assert _run("forwardThenEscape") == {"closed": True, "focus": "show-300"}


def test_a_person_takes_the_place_of_what_is_under_the_title() -> None:
    out = _run("peopleAndBack")
    assert out["who"] == [{"person": "9001"}]
    assert out["person"]["at"] == "?person=9001"
    # At once scrollable; gone once it has stepped aside.
    assert (out["aside"], out["unlocked"], out["hidden"]) == (True, True, True)


def test_back_from_a_person_finds_each_title_as_it_was_left() -> None:
    out = _run("peopleAndBack")
    second, first = out["second"], out["first"]
    assert (second["at"], second["title"]) == ("?person=9001#title=show-300", "Brightwater")
    assert out["personAgain"]["at"] == "?person=9001"
    assert out["personAgain"]["open"] is False
    assert (first["at"], first["open"], first["title"]) == (
        "#title=tmdb-movie-77",
        True,
        "Meridian",
    )
    assert (first["scroll"], first["focus"], first["busy"]) == (420, "cast-0", None)
    assert out["closed"] == {"open": False, "at": ""}


def test_back_from_a_title_opened_inside_another_finds_that_one_as_it_was_left() -> None:
    out = _run("titleOnTitle")
    assert out["second"] == {"title": "Brightwater", "scroll": 0}
    assert out["first"] == {"title": "Meridian", "scroll": 420, "hidden": False, "play": None}


def test_back_from_another_show_finds_the_seasons_opened_and_their_episodes() -> None:
    out = _run("otherShowBetween")
    as_left = {"title": "Brightwater", "open": ["sl-1"]}
    # The episodes are there as it comes back, so that the place in them can be found again.
    assert out["read"]["atOnce"] == {**as_left, "shown": True}
    # One read before is shown as it was and read again; one still being read is read again.
    assert out["read"]["reread"]
    assert out["reading"] == {"atOnce": {**as_left, "shown": False}, "then": True, "reread": True}


def test_a_title_found_again_is_brought_up_to_date() -> None:
    out = _run("peopleAndBack")
    assert out["first"]["overview"] == "As it was."
    assert out["upToDate"]["overview"] == "As it is now."
    # Come back to, the show's open season is read again too.
    assert out["gets"] == [
        "/api/watch/title/show-300/season/2",
        "/api/watch/title/show-300",
        "/api/watch/title/tmdb-movie-77",
    ]


def test_only_a_back_to_a_title_finds_it_waiting_under_the_page_that_closes() -> None:
    assert _run("waitingUnder") == [False, True]


def test_back_before_a_title_has_stepped_aside_turns_it_round() -> None:
    assert _run("backMidway") == {
        "hidden": False,
        "aside": False,
        "title": "Meridian",
        "cast": "Mara Ellison",
        "locked": True,
    }


def test_a_title_s_genres_lead_to_explore_and_back_to_them() -> None:
    out = _run("genreLinks")
    assert out["meta"].endswith("Drama, Sci-Fi & Fantasy, Noir12A")
    assert out["hrefs"] == ["/?genre=drama", "/?genre=science-fiction"]
    assert out["modified"] == {"prevented": False, "explored": []}
    assert out["explored"] == [{"genre": "science-fiction"}]
    assert out["gone"] is True
    assert (out["focus"], out["at"]) == ("genre-science-fiction", "#title=tmdb-movie-77")


def test_escape_closes_a_person_s_card_before_the_title() -> None:
    shown, card_gone, gone = _run("escapeAndTheCard")
    assert shown == {"card": True, "title": True}
    assert card_gone == {"card": False, "title": True}
    assert gone["title"] is False


def test_a_direct_link_opens_the_title_and_closing_drops_the_hash_without_history() -> None:
    out = _run("directLink")
    assert out["opened"]["hidden"] is False
    assert out["opened"]["gets"][0] == "/api/watch/title/movie-120"
    # the bar is put to the title's path first, with no entry of its own
    assert {step[0] for step in out["history"]} == {"replace"}
    assert out["history"][-1] == ["replace", "/"]
    assert out["hash"] == ""


def test_a_title_no_card_opened_gives_the_focus_to_one_of_its_cards_that_shows() -> None:
    assert _run("directLinkFocus") == {"library": "shown", "scanned": "tmdb-movie-77"}


def test_an_old_recommendation_link_opens_the_plain_title_with_no_why_and_no_share() -> None:
    out = _run("oldRecommendationLink")
    assert out["history"][0] == ["replace", "/#title=rec-5"]
    assert out["gets"][0] == "/api/watch/title/rec-5"
    assert (out["why"], out["share"]) == (False, False)


def test_a_person_s_own_pick_is_labelled_and_names_what_they_played() -> None:
    out = _run("ownPick")
    assert (out["label"], out["icon"]) == ("AI pick", True)
    assert "A slow mystery by the sea." in out["reason"]
    assert out["because"] == "Because you played Salt and <b>Harbour</b>"


def test_a_pick_says_why_it_suits_them_and_names_their_titles_once() -> None:
    out = _run("pickWhy")
    own = out["own"]
    assert own["head"] == "AI pickWhy you’ll like it"
    assert own["box"].endswith("You loved Salt, and this is the same slow sea.")
    assert "A slow mystery by the sea." not in own["box"]
    assert own["because"] is None


def test_a_pick_is_labelled_even_with_no_reason_to_give() -> None:
    out = _run("pickWithLess")
    assert out["label"] == "AI pick"
    assert out["one"].endswith("Because you played Salt")


def test_a_pick_the_library_holds_says_why_it_is_one_wherever_it_is_opened_from() -> None:
    out = _run("pickInLibrary")
    assert out["held"] is False
    assert out["late"] == {"play": True, "box": "AI pick", "busy": "true"}
    assert "Because you played Salt" in out["then"]["box"] and out["then"]["busy"] is None
    assert out["forward"].startswith("Because you played Salt")
    assert out["reloaded"].startswith("Because you played Salt")
    assert out["refused"] == "AI pick"
    # The same title opened from a card that is not a pick.
    assert out["notAPick"] is None


def test_a_pick_opened_from_its_card_names_its_kind_while_loading() -> None:
    out = _run("recKind")
    assert out["fromCard"] == "TV series"
    assert out["fromColdLink"] == ""
    assert out["loaded"] == "TV series"


def test_every_open_starts_at_the_top_of_the_title() -> None:
    assert _run("opensAtTop") == {"afterClose": 0, "overAnother": 0}


def test_a_tmdb_title_in_the_library_opens_as_the_library_title() -> None:
    out = _run("libraryMatchSwitches")
    assert out["gets"][:2] == ["/api/watch/title/tmdb-movie-77", "/api/watch/title/movie-120"]
    assert out["hash"] == "#title=movie-120"
    assert out["primary"]["text"] == "Play"


def test_escape_closes_the_trailer_first_then_the_overlay() -> None:
    out = _run("escapeOrder")
    playing = out["playing"]
    assert playing["trailer"] is True
    assert playing["src"] == (
        "https://www.youtube-nocookie.com/embed/abcdefghijk?autoplay=1&rel=0&playsinline=1"
        "&enablejsapi=1&origin=https%3A%2F%2Fmediaman.test"
    )
    assert playing["sandbox"].split() == [
        "allow-scripts",
        "allow-same-origin",
        "allow-presentation",
        "allow-popups",
        "allow-popups-to-escape-sandbox",
    ]
    assert playing["allow"] == "autoplay; encrypted-media; fullscreen"
    assert playing["referrer"] == "strict-origin"
    assert out["afterFirst"] == {
        "trailer": False,
        "frame": False,
        "open": True,
        "close": ["Close", None],
        "focus": True,
    }
    assert out["closedSecond"] is True


def test_a_playing_trailer_is_left_from_close_or_from_its_own_button() -> None:
    playing = _run("escapeOrder")["playing"]
    assert (playing["close"], playing["focus"]) == (["Close trailer", "Close trailer"], True)
    assert (playing["faces"], playing["usable"]) == (["Trailer", "Stop trailer"], True)


def test_back_close_and_a_press_outside_take_the_trailer_before_the_title() -> None:
    out = _run("trailerHistory")
    title = "#title=tmdb-movie-77"
    details = {"open": True, "trailer": False, "hash": title}
    gone = {"open": False, "trailer": False, "hash": ""}
    assert out["back"] == details
    assert out["forward"] == {**details, "trailer": True}
    assert out["backTwice"] == gone
    assert out["button"] == {**details, "asked": 1}
    for way in ("close", "closeLink", "outside"):
        assert out[way] == [details, gone], way
    assert out["doubleClick"] == [details, details]
    assert (out["trailerTwice"], out["stopTwice"]) == ({**details, "trailer": True}, details)
    # Loaded again mid-trailer: the title alone, and one Back still leaves it.
    assert (out["reload"], out["reloadBack"]) == (details, gone)


def test_a_trailer_that_ends_gives_way_to_the_artwork() -> None:
    out = _run("trailerEnds")
    to = "https://www.youtube-nocookie.com"
    assert out["ended"]["playing"] is False
    # Asked to report, then paused, so that it is silent while it fades.
    assert out["ended"]["sent"] == [["listening", None, to], ["command", "pauseVideo", to]]
    assert out["ended"]["focus"] == "trailer"
    # A press beside a button can leave the focus on the title, which the trailer hides.
    assert out["endedOnTitle"]["focus"] == "trailer"
    assert (out["endedInfo"]["playing"], out["endedInfo"]["focus"]) == (False, "primary")
    for other in ("paused", "otherOrigin", "otherFrame", "junk"):
        assert out[other]["playing"] is True, other


def test_a_trailer_started_from_further_down_is_brought_into_view() -> None:
    out = _run("trailerInView")
    assert out["moving"] == {"top": 0, "behavior": "smooth"}
    assert out["still"] == {"top": 0, "behavior": "auto"}


def test_the_head_eases_between_the_heights_it_really_has_as_its_trailer_comes_and_goes() -> None:
    out = _run("trailerHeight")
    grow = {"from": "234px", "to": "552px", "ms": 250, "cut": False}
    shrink = {"from": "552px", "to": "234px", "ms": 250, "cut": False}

    assert out["openAndClose"] == [grow, shrink]
    halfway = {**shrink, "from": "400px"}
    assert out["closedHalfway"] == [{**grow, "cut": True}, halfway]
    # The next title's head stands at its own height at once.
    assert all(ease["cut"] for ease in out["anotherTitle"])
    assert out["still"] == []


def test_a_title_without_a_trailer_has_no_trailer_button() -> None:
    assert _run("noTrailerKey") == {"trailer": False, "primary": "Get this film"}


def test_the_bar_of_a_tv_may_have_the_focus_over_a_title_and_escape_still_closes_the_title() -> (
    None
):
    assert _run("tvBar") == {"bar": "tv-pause", "behind": "ttl-title", "closed": True}


def test_a_title_finds_more_like_itself_beside_play_once_there_is_an_ai_to_ask() -> None:
    assert _run("like") == {
        "before": False,
        "acts": ["primary", "like"],
        "focus": "primary",
        "asked": [
            ["movie-120", "Glass Harbour: Restored", "/api/watch/poster/120"],
            ["tmdb-movie-77", "Meridian", None],
            ["tmdb-movie-77", "Meridian", None],
        ],
        "undownloadable": ["tmdb-movie-78"],
        "off": False,
    }


def test_escape_handled_by_an_open_keep_menu_leaves_the_overlay_open() -> None:
    assert _run("keepMenuEscapeFirst")["open"] is True


def test_a_failed_load_says_so_with_try_again_and_close() -> None:
    out = _run("loadFails")
    assert out["failed"] == {"line": "Couldn’t load details", "buttons": ["Try again", "Close"]}
    assert out["retried"]["text"] == "Get this film"


def test_a_title_that_is_gone_offers_no_try_again() -> None:
    assert _run("loadNotFound") == ["Close"]


def test_a_download_somebody_else_has_on_its_way_says_so_and_that_an_email_comes() -> None:
    assert _run("downloadJoined") == [
        "Meridian is already on its way. You’ll get an email when it’s ready."
    ]


def test_the_loading_view_names_the_kind_of_title() -> None:
    assert _run("loadingKind") == {"movie": "Movie", "show": "TV series"}


def test_a_films_collection_stands_above_its_cast_and_its_place_is_held() -> None:
    out = _run("collectionPlace")
    held = ["ttl__lead", "ttl__collsec", "ttl__castsec"]
    bare = ["ttl__lead", "ttl__castsec"]
    assert out["film"] == {"loading": bare, "drawn": held}
    assert out["lone"] == {"loading": bare, "drawn": bare}
    show = ["ttl__lead", "ttl__seasons", "ttl__castsec"]
    assert out["show"] == {"loading": show, "drawn": show}


def test_a_series_shows_no_director() -> None:
    assert _run("showDirector") == {"credit": None}


def test_a_download_the_arr_refused_outright_names_it_and_offers_no_try_again() -> None:
    assert _run("downloadRefused") == {
        "text": "Couldn’t add Meridian. Radarr didn't take it.",
        "retry": False,
    }


def test_a_viewer_is_not_told_which_service_failed_to_add_a_title() -> None:
    assert "Couldn’t add Meridian. Try again later." in _run("downloadFailsForViewer")


def test_a_viewer_whose_add_is_refused_for_good_is_not_told_to_try_again() -> None:
    assert _run("downloadRefusedForViewer") == {
        "text": "Couldn’t add Meridian. It can’t be added right now.",
        "retry": False,
    }


def test_opening_a_title_brings_its_cards_into_line() -> None:
    assert _run("openedTellsCards") == {
        "gone": [["rec-5", None, "Meridian"]],
        "noAnswer": [],
        "inLibrary": [["rec-5", "in_library", "Meridian"]],
    }


def test_a_title_plex_no_longer_has_offers_no_watched_mark_which_plex_would_refuse() -> None:
    out = _run("nothingToPress")
    assert out["gone"]["mark"] is False
    assert out["unreachable"]["mark"] is True


def test_a_library_title_plex_cannot_give_says_why_there_is_no_play() -> None:
    out = _run("nothingToPress")
    assert "reach Plex" in out["unreachable"]["under"]
    assert "reach Plex" in out["show"]["under"]
    assert "not in the library any more" in out["gone"]["under"]
    assert out["gone"]["primary"] is None


def test_a_title_its_card_says_is_in_the_library_loads_as_one() -> None:
    held, not_held, viewer = _run("loadingPlaces")["trending"]
    # The place of the admin's card, and the buttons.
    assert (held, not_held, viewer) == ([1, 3], [1, 2], [0, 3])


def test_a_viewer_never_asks_for_admin_facts() -> None:
    out = _run("viewerNoAdmin")
    assert not any("/admin/" in g for g in out["gets"])
    assert out["facts"] is False
    # A viewer has no Keep.
    assert out["keep"] is False


def test_a_title_that_arrives_moves_neither_its_name_nor_its_buttons() -> None:
    out = _run("arrival")
    held = {"tagline": "held", "first": "ttl__actions"}
    for run in (out["tagline"], out["without"]):
        assert (run["loading"], run["loaded"]) == (held, held)
        # An empty tagline gives its place to the meta line, so one that is to come is drawn.
        assert run["bars"] == [1, 0]


def test_the_bar_of_close_is_marked_once_the_titles_text_reaches_it() -> None:
    assert _run("scrolledPastHead") == [False, False, True, True, False]


def test_the_bar_of_close_is_marked_anew_when_the_window_turns() -> None:
    assert _run("turnedPastHead") == [True, False, True]


def test_a_link_that_names_a_season_opens_the_show_on_it() -> None:
    out = _run("openOnSeason")
    assert out["named"] == {"on": ["sl-1", "sl-2"], "first": True, "asked": 1}
    own = {"on": ["sl-2"], "first": False, "asked": 0}
    assert (out["own"], out["none"], out["gone"]) == (own, own, own)
    assert out["failed"] == {"on": ["sl-1", "sl-2"], "first": False, "asked": 1}
    assert out["path"] == out["named"]
    # A show whose name is "Season" names no season in its own path.
    assert out["slug"] == own


def test_an_address_that_names_a_season_opens_the_show_on_it() -> None:
    assert _run("openOnSeasonByAddress") == {
        "open": True,
        "title": "/api/watch/title/show-300",
        "on": ["sl-1", "sl-2"],
        "first": True,
    }


def test_the_bar_of_close_is_left_alone_while_a_title_goes() -> None:
    assert _run("turnedWhileLeaving") is False


def test_a_link_to_a_shows_episodes_opens_it_at_them_unless_the_person_has_moved_on() -> None:
    out = _run("openAtEpisodes")
    assert out["show"] == {"to": 876, "focus": "Seasons", "hash": "#title=show-300"}
    assert (out["scrolled"]["to"], out["scrolled"]["focus"]) == (None, "Brightwater")
    assert (out["film"]["to"], out["film"]["focus"]) == (None, "Glass Harbour")


def test_tab_stays_inside_the_overlay() -> None:
    out = _run("focusTrap")
    assert (out["wrappedToFirst"], out["wrappedToLast"]) == (True, True)
    assert out["prevented"] == [True, True]
    assert out["pulledBack"] is True
    assert (out["held"], out["freed"]) == (True, True)


def test_safe_path_keeps_only_same_site_paths_and_refuses_ones_with_tabs_or_newlines() -> None:
    out = dict(_run("safePath"))
    assert out.pop("/watch/movie/1") == "/watch/movie/1"
    for refused in ("/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/watch\t/x"):
        assert out.pop(refused) == "", refused
    assert set(out.values()) == {""}


PLEX_ART = "/api/poster/120?kind=art&w=1280"
BACKDROP = "/api/watch/img/tmdb/w1280/a.jpg"
POSTER = "/api/poster/120"


def test_a_library_title_shows_the_banners_picture_then_the_backdrop_then_the_poster() -> None:
    out = _run("pictures")

    assert {name: run["first"]["art"] for name, run in out.items()} == dict.fromkeys(out, PLEX_ART)
    assert out["plex"]["end"] == {"art": PLEX_ART, "fill": None, "poster": None, "loaded": True}
    assert out["tmdb"]["end"] == {"art": BACKDROP, "fill": None, "poster": None, "loaded": True}
    stand_in = {"art": None, "fill": POSTER, "poster": POSTER, "loaded": False}
    assert out["poster"]["end"] == stand_in


def test_a_phone_asks_for_the_backdrop_at_the_narrower_width() -> None:
    assert _run("pictureOnAPhone") == "/api/poster/120?kind=art&w=1280"


def test_the_backdrop_is_asked_at_the_width_the_banner_picks_for_the_screen() -> None:
    assert _run("pictureOnABigScreen") == {
        "wide": "/api/poster/120?kind=art&w=1920",
        "sharp": "/api/poster/120?kind=art&w=1920",
        "plain": "/api/poster/120?kind=art&w=1280",
    }


def test_art_that_is_no_wide_picture_gives_way_to_the_backdrop_before_the_poster() -> None:
    out = _run("pictures")

    assert out["unfit"]["end"] == {"art": BACKDROP, "fill": None, "poster": None, "loaded": True}
    assert out["unfitBoth"]["end"] == {
        "art": None,
        "fill": POSTER,
        "poster": POSTER,
        "loaded": False,
    }


def test_the_heads_height_is_settled_before_the_buttons_come_and_stays() -> None:
    out = _run("headHeight")
    waiting = {"buttons": False, "short": False, "late": False}
    tall = {"buttons": True, "short": False, "late": False}
    late = {"buttons": True, "short": False, "late": True}

    assert out["none"] == [waiting, waiting, {"buttons": True, "short": True, "late": False}]
    assert out["slow"] == [waiting, late, late, late]
    assert out["wide"] == [waiting, tall]
    assert out["failed"] is True


def test_a_title_outside_the_library_never_stretches_its_poster() -> None:
    out = _run("picturesOutsideTheLibrary")

    assert out["backdrop"]["art"] == BACKDROP
    poster = "/api/watch/img/tmdb/w500/p.jpg"
    assert (out["posterOnly"]["art"], out["posterOnly"]["poster"]) == (None, poster)
    assert (out["none"]["art"], out["none"]["poster"]) == (None, None)


def test_a_title_scanned_while_its_trailer_plays_is_not_opened_again_by_back() -> None:
    out = _run("scannedDuringTrailer")
    assert out["loaded"] == "#title=movie-120"
    assert out["afterBack"] == {
        "hash": "#title=movie-120",
        "trailer": False,
        "busy": None,
        "again": 0,
    }
    assert (out["closed"], out["end"]) == (True, "")


def test_a_mark_loads_the_title_again_and_keeps_the_mark_and_the_focus_on_it() -> None:
    out = _run("marks")
    assert out["opened"] == ["show/300", "false"]
    assert out["otherTitle"] == 0
    assert out["after"] == {
        "pressed": "true",
        "play": "Play S2 · E1",
        "same": True,
        "focus": True,
        "painted": [["show/300", True]],
    }
    assert out["outside"] == 0


def test_a_marks_tip_stays_away_after_a_press_until_the_pointer_leaves() -> None:
    assert _run("saidUntilLeft") == {"blurred": True, "left": False, "keys": False}


def test_the_page_is_drawn_again_after_a_mark_only_once_the_mark_has_drawn_itself() -> None:
    out = _run("marksWaitForTheirDrawing")
    assert out == {"waiting": "Play S1 · E1", "after": "Play S2 · E1", "ep": "true"}


def test_a_card_that_is_gone_is_let_go_with_the_page_it_stood_on() -> None:
    assert _run("cardsThatGo") == {"held": 0}


def test_a_persons_card_goes_with_the_title_it_stands_on() -> None:
    out = _run("cardOfAPersonGoes")
    assert out["title"] == [True, False]
    assert out["closed"] == [True, False]


SECOND = ["3020", "Keep Brightwater, Season 2", "Season 2 leaves in 9 days."]
THIRD = ["3030", "Keep Brightwater, Season 3", "Season 3 leaves in 2 days."]


def _keeps(shown: list) -> list:
    return [*shown[:2], shown[2] and shown[2].split(" Keep")[0]]


def test_the_director_leads_to_their_titles_and_back() -> None:
    assert _run("directorLink") == {
        "text": "DirectorAda Rimmington",
        "href": "/?person=9008",
        "modified": False,
        "explored": [{"person": 9008}],
        "focus": "director",
        "plain": ["DirectorAda Rimmington", False],
    }


def test_ratings_that_come_late_take_the_places_held_for_them_and_reach_no_other_title() -> None:
    out = _run("lateRatings")
    # Their line is held, with no stand-in for a rating that may never come.
    assert out["before"] == {"shown": ["★TMDB 7.4"], "line": True, "held": True, "waiting": []}
    assert out["asked"] == 1
    shown = ["★TMDB 7.4", "★IMDb 8.3", "🍅RT 91%"]
    assert out["after"] == {"shown": shown, "line": True, "held": False, "waiting": []}
    assert out["failed"] == {"shown": ["★TMDB 7.4"], "line": True, "held": False, "waiting": []}
    assert out["renewed"] == ["★IMDb 8.2", "★TMDB 7.4", "Metascore 70"]
    assert out["brief"] == ["Meta", "true"]
    assert out["moved"] == "★IMDb 5.0"
    assert out["others"] == ["/api/watch/title/movie-120/ratings"]


def test_no_place_is_left_for_ratings_when_none_came() -> None:
    out = _run("lateRatings")
    assert (out["held"]["line"], out["held"]["held"]) == (True, True)
    assert out["empty"] == {"shown": [], "line": False, "held": False, "waiting": []}


def test_late_ratings_are_no_longer_asked_for_once_the_title_is_left_and_again_when_it_is_back() -> (
    None
):
    out = _run("lateRatings")
    assert out["dropped"] == [True, True]
    assert out["again"] == [2, True]


def test_a_title_s_thumbs_stand_between_its_actions_and_its_overview_from_the_start() -> None:
    out = _run("thumbs")
    assert (out["skel"], out["waits"]) == (True, False)
    order = out["order"]
    assert order.index("ttl__actions") < order.index("rate") < order.index("ttl__overview")
    assert out["rated"] == ["false", "false", "true", "false"]


def test_a_thumb_pressed_stays_on_and_keeps_the_focus_when_the_title_is_drawn_again() -> None:
    out = _run("thumbs")
    loved = ["false", "false", "false", "true"]
    assert out["pressed"] == [
        loved,
        [{"url": "/api/watch/ratings/movie-120", "body": {"level": 2}}],
    ]
    assert out["redrawn"] == [True, True, loved]


def test_the_thumbs_place_is_held_where_they_will_be_while_a_title_loads() -> None:
    assert _run("thumbsWait") == {
        "admin": {"columns": True, "buttons": 3},
        "viewer": {"columns": False, "buttons": 3},
        "tmdb": {"columns": True, "buttons": 2},
    }


def test_thumbs_go_with_their_title() -> None:
    out = _run("thumbs")
    assert out["next"] == ["false"] * 4
    assert out["old"] == "false"
    assert out["back"] == ["true", "false", "false", "false"]
    assert out["closed"] == out["back"]


def test_a_title_that_cannot_be_rated_has_no_thumbs_and_waits_for_that_only_so_long() -> None:
    out = _run("thumbsNone")
    assert out["before"] is False
    assert out["late"] == [True, True]
    assert out["told"] is True
    assert out["again"] == [True, False]


def test_a_page_drawn_on_its_way_leaves_no_trace_until_it_opens_as_a_press_would_open_it() -> None:
    out = _run("drawnThenOpened")
    drawn = {
        "hidden": False,
        "locked": True,
        "hash": "",
        "pushes": 0,
        "focus": False,
        "inert": False,
        "title": "Glass Harbour",
        "words": "A survey crew maps a drifting station.",
    }
    assert out["drawn"] == drawn
    assert out["back"] == {**drawn, "hidden": True, "locked": False, "words": None, "empty": 0}
    assert out["untouched"] == 0
    assert out["open"] == {
        **drawn,
        "hash": "#title=movie-120",
        "pushes": 1,
        "focus": True,
        "inert": True,
        "busy": None,
    }
    assert out["gets"] == 1
    assert out["closed"] == [True, True]


def test_a_page_drawn_in_full_is_not_drawn_again_and_asks_for_the_rest_only_once_open() -> None:
    assert _run("drawnInFull") == {
        "drawn": {"director": "DirectorAda Rimmington", "cast": 1, "gets": 1},
        "kept": True,
        "gets": ["/api/watch/title/movie-120", "/api/watch/title/movie-120/ratings"],
    }


def test_the_words_a_preview_was_read_by_stay_as_its_page_fills_in() -> None:
    out = _run("wordsGoOn")
    assert out["before"] == {"words": "What was read.", "play": "Play", "skels": 1, "busy": "true"}
    assert out["after"] == {
        "words": "What was read.",
        "director": "DirectorAda Rimmington",
        "busy": None,
        "faded": ["ttl__credit"],
        "swapped": False,
    }


def test_a_drawn_page_that_cannot_be_had_keeps_what_its_preview_said_and_can_be_tried_again() -> (
    None
):
    out = _run("drawnThenFailed")
    assert out["failed"] == {
        "line": "Couldn’t load details",
        "words": "A survey crew maps a drifting station.",
        "play": "Play",
        "skels": 0,
    }
    assert out["then"] == {"line": None, "director": "DirectorAda Rimmington"}


def test_a_page_drawn_from_an_early_reply_opens_up_to_date_after_a_change_made_while_it_was_drawn() -> (
    None
):
    assert _run("changedWhileDrawn") == {
        "mm:watch-marked": "true",
        "mm:watch-kept": "true",
        "mm:title-changed": "true",
        "own": 1,
    }


def test_a_title_is_asked_for_ahead_once_one_at_a_time_few_a_minute_and_again_when_it_changes() -> (
    None
):
    assert _run("askedAhead") == {
        "oneAtATime": ["900"],
        "once": ["1"],
        "most": 10,
        "changed": ["2", "2"],
    }


def test_only_a_title_asked_for_on_the_chance_it_opens_says_so_to_the_server() -> None:
    assert _run("aheadMarked") == {"hovered": ["/api/watch/title/movie-120?ahead=1"], "drawn": 1}


def test_work_for_the_page_held_while_a_preview_was_drawn_runs_once_it_is_taken_back() -> None:
    assert _run("pageWorkAfterUndraw") == {"ran": ["held", "later"]}


def test_a_title_opened_on_what_was_asked_ahead_and_then_refused_is_asked_again_and_opens() -> None:
    assert _run("aheadRefusedOnOpen") == {
        "meanwhile": {"asked": 2, "failed": False},
        "director": "DirectorAda Rimmington",
        "failed": False,
    }


def test_a_refused_early_ask_stops_asking_ahead_for_a_minute_but_never_holds_back_an_opening() -> (
    None
):
    assert _run("aheadBacksOff") == {
        "meanwhile": 1,
        "drawn": 1,
        "after": ["/api/watch/title/movie-2?ahead=1"],
    }


def test_a_title_asked_ahead_and_not_found_is_not_asked_again_when_opened() -> None:
    assert _run("aheadNotFoundOnOpen") == {"asked": 1, "failed": True}


def test_a_trailer_whose_player_never_answers_or_cannot_play_goes_back_to_the_artwork() -> None:
    out = _run("trailerStuck")
    gone = {"playing": False, "told": ["Trailer unavailable."], "focus": "trailer"}
    # Asked again to report while it has not answered; not once it has.
    assert out["silent"] == {**gone, "asked": 2}
    assert out["refused"] == {**gone, "asked": 1}
    assert out["heard"] == {"playing": True, "told": [], "focus": None, "asked": 1}
    assert out["stopped"]["told"] == []
    # A frame slow to load is waited for: the player's wait starts once it has loaded.
    assert out["slowThenHeard"] == {
        "loaded": True,
        "playing": True,
        "told": [],
        "focus": None,
        "asked": 1,
    }
    assert out["slowThenSilent"] == {"loaded": True, **gone, "asked": 2}
    # One that never loads gives way in the end.
    assert out["neverLoads"] == {**gone, "asked": 0}


def test_a_trailer_shows_a_named_loading_mark_until_its_player_speaks_or_it_gives_way() -> None:
    out = _run("trailerLoadingMark")
    mark = {"text": "Loading trailer", "role": "status", "spinner": True}
    # From the moment the frame is added, through its load, until the player's first word.
    assert out["waiting"] == {"pressed": mark, "loaded": mark, "after": mark, "playing": True}
    for answer, playing in (("heard", True), ("refused", False)):
        assert out[answer] == {"pressed": mark, "loaded": mark, "after": None, "playing": playing}
    # Gone when the wait ends, whether the player stayed silent or the frame never loaded.
    for ended in ("silent", "never", "closed"):
        assert out[ended]["pressed"] == mark
        assert out[ended]["after"] is None
        assert out[ended]["playing"] is False


def test_a_title_s_page_brings_its_cards_up_to_what_it_learns_of_it_not_to_its_preview() -> None:
    assert _run("arrivalPaints") == {"drawn": [], "opened": [["movie/120", True]]}


def test_a_title_s_page_takes_its_rating_from_the_server_each_time_it_loads() -> None:
    assert _run("ratedElsewhere") == {"first": [1, 1], "again": [2, -2]}


def test_a_film_opened_before_radarr_answered_is_asked_once_more_and_drawn_in_place() -> None:
    out = _run("radarrLate")
    assert out["late"] == {
        "waits": 1,
        "asked": 2,
        "primary": "Waiting its turn",
        "focus": "primary",
        "told": 1,
    }
    # Radarr had answered: nothing more is asked.
    assert (out["answered"]["waits"], out["answered"]["asked"]) == (0, 1)
    # Another title opened meanwhile: the late answer is dropped.
    assert (out["moved"]["asked"], out["moved"]["told"]) == (2, 0)
    assert out["moved"]["primary"] == "Resume S2 · E4"
    # No Download to press until Radarr has answered; its answer then brings it.
    assert (out["pressed"]["asked"], out["pressed"]["primary"]) == (2, "Get this film")


def test_a_title_opens_and_closes_without_touching_every_card_on_the_page() -> None:
    out = _run("opensOverManyCards")
    assert out["open"]["kind"] == "TV series"
    # what holds the cards is hidden from assistive tech under the title, not made inert
    assert out["open"]["inert"] is False and out["open"]["hidden"] == "true"
    assert out["closed"] == {"inert": False, "hidden": None}
    # its kind and its card are found by its ref, not by going through every card
    assert out["sweeps"] == []


def test_on_a_phone_the_sheet_at_its_top_pulled_down_far_or_flicked_closes_from_where_it_was_let_go() -> (
    None
):
    out = _run("pullToClose")
    content = out["content"]
    assert content["kept"] == [True, True, True]
    assert (content["left"], content["open"], content["leaving"], content["after"]) == (
        "translateY(300px)",
        False,
        True,
        "",
    )
    for way in ("flick", "far"):
        assert (out[way]["open"], out[way]["leaving"], out[way]["after"]) == (False, True, ""), way


def test_a_slow_pull_ending_in_a_flick_closes_and_one_that_stopped_before_it_was_let_go_does_not() -> (
    None
):
    out = _run("pullToClose")
    assert (out["slowThenFlick"]["open"], out["slowThenFlick"]["leaving"]) == (False, True)
    assert (out["stopped"]["open"], out["stopped"]["leaving"]) == (True, False)


def test_a_flicked_sheet_carries_on_down_at_the_pace_it_was_let_go_with() -> None:
    out = _run("pullToClose")
    fast = int(out["slowThenFlick"]["pace"].removesuffix("ms"))
    far = int(out["far"]["pace"].removesuffix("ms"))
    assert 120 <= fast <= 420 and 120 <= far <= 420
    assert out["short"]["pace"] == "" and out["stopped"]["pace"] == ""
    # The curve opens no steeper than the speed of the release: no lurch on the first frame.
    for way in ("slowThenFlick", "far", "flick"):
        x1, y1, _, _ = (float(n) for n in re.findall(r"[\d.]+", out[way]["ease"]))
        assert 0 < y1 / x1 <= 3, way
    assert out["short"]["ease"] == ""


def test_a_sheet_scrolled_down_pulled_short_or_on_a_wide_screen_stays_open_and_goes_back() -> None:
    out = _run("pullToClose")
    assert out["scrolled"]["kept"] == [False, False, False]
    assert out["short"]["moved"] == "translateY(60px)"
    for way in ("scrolled", "short", "wide", "grabScrolled"):
        assert (out[way]["left"], out[way]["open"], out[way]["leaving"]) == ("", True, False), way
    assert out["wide"]["moved"] == ""


def test_back_with_a_question_open_over_the_title_takes_only_the_question_away() -> None:
    out = _run("backOnConfirm")
    assert out["first"] == {
        "answer": False,
        "asking": False,
        "hash": "#title=show-300",
        "open": True,
    }
    assert out["second"] == {"hash": "", "leaving": True}


def test_the_title_s_hero_takes_its_cards_tint_and_glyph_for_when_it_has_no_picture() -> None:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES))
    tint = env.get_template("_watch_card.html").module.tint  # type: ignore[attr-defined]
    loaded = _run("openFromCard")["loaded"]
    assert (loaded["tint"], loaded["tv"]) == (str(tint("Meridian")), False)


def test_a_title_with_no_picture_anywhere_drops_the_skeleton_for_a_short_head() -> None:
    assert _run("openWithNoPicture") == {"skeleton": False, "short": True}


def test_a_title_opened_from_elsewhere_keeps_why_it_is_here_and_the_season_it_opens_on() -> None:
    out = _run("openWithWhatIsKnown")
    assert "A slow mystery at sea." in out["why"]
    assert out["season"] is True
    assert out["toEpisodes"] is True


def test_only_the_latest_fifty_titles_left_come_back_as_they_were_left() -> None:
    out = _run("keptAreCapped")
    # The sixtieth is on show; of the fifty-nine left, the first nine are let go.
    assert (out["first"], out["ninth"]) == (False, False)
    assert (out["tenth"], out["fiftyNinth"]) == (True, True)


def test_opening_a_title_over_another_calls_off_what_that_one_asked_for() -> None:
    assert _run("openCallsOffTheLast") == {"asked": True, "aborted": True}


def test_back_to_a_title_left_during_its_trailer_does_not_play_the_trailer_again() -> None:
    out = _run("backToATrailerLeft")
    assert out["playing"] is True
    assert out["title"] == "Meridian"
    assert (out["trailer"], out["frame"]) == (False, False)


def test_one_title_fades_in_over_the_one_it_takes_the_place_of_both_ways() -> None:
    out = _run("crossFadeBetweenTitles")
    left = {"before": True, "hidden": "true", "inert": True, "ids": 0, "sheetFades": True}
    assert out["forward"] == {"title": "Meridian", "scroll": 420, **left}
    assert out["afterForward"] is False
    assert out["back"] == {"title": "Brightwater", "scroll": 0, **left}
    assert out["afterClose"] is False


def test_a_fade_between_titles_is_called_off_by_the_next_title_or_a_close() -> None:
    out = _run("crossFadeCalledOff")
    assert out["copy"] == {"trailer": False, "admin": False}
    assert (out["firstOff"], out["secondOff"]) == (True, True)


def test_a_title_grows_out_of_its_card_and_shrinks_back_into_it() -> None:
    out = _run("growsFromItsCard")
    # The sheet, 980 wide with 860 of it in sight, drawn in the 120 by 180 poster at 100,500.
    in_card = {
        "transformOrigin": "0 0",
        "transform": "translate(-50px, 460px) scale(0.20930232558139536)",
        "clipPath": "rect(0px 573.3333333333333px 860px 0px round 38.22222222222222px)",
    }
    assert out["growing"] == {
        "growing": True,
        "first": in_card,
        "last": "none",
        "duration": 400,
        "focus": True,
    }
    assert out["grown"] == {"growing": False, "cancelled": True}
    assert out["closing"] == {
        "shrinking": True,
        "last": in_card,
        "fill": "forwards",
        "duration": 360,
        "focus": True,
        "hidden": False,
    }
    assert out["shut"] is True


def test_a_title_fades_as_before_under_reduced_motion_without_a_card_or_with_its_card_out_of_sight() -> (
    None
):
    out = _run("growFallsBack")
    assert out["still"] == {"moved": 0, "leaving": True}
    assert out["noCard"] == {"moved": 0, "entering": True}
    assert out["offScreen"] == {"moved": 1, "leaving": True, "shrinking": False}


def test_a_press_while_a_title_grows_is_answered_at_once() -> None:
    out = _run("growInterrupted")
    assert out["swapped"] == {
        "title": "Brightwater",
        "firstOff": True,
        "ghost": {
            "transform": "matrix(0.5, 0, 0, 0.5, 10, 20)",
            "clip": "inset(1px 2px 3px 4px)",
            "to": 0,
            "ms": 150,
        },
        "from": "translate(110px, 460px) scale(0.20930232558139536)",
        "growing": True,
        "gone": True,
    }
    assert out["back"] == {
        "growOff": True,
        "from": {
            "transformOrigin": "0 0",
            "transform": "matrix(0.5, 0, 0, 0.5, 10, 20)",
            "clipPath": "inset(1px 2px 3px 4px)",
        },
        "fades": 0.6,
        "shrinking": True,
        "growing": False,
    }


def test_a_press_while_a_title_moves_opens_only_a_card_and_reaches_nothing_else() -> None:
    out = _run("pressWhileGrowing")
    # Over the card beside it, it opens that card's title, grown from that card.
    assert out["card"] == {
        "title": "Brightwater",
        "at": "#title=show-300",
        "prevented": True,
        "from": "translate(110px, 460px) scale(0.20930232558139536)",
    }
    # On the page behind (a Keep button), the dim or the moving sheet's Close: nothing happens.
    assert out["elsewhere"] == {
        "title": "Meridian",
        "open": True,
        "at": "#title=tmdb-movie-77",
        "menu": False,
    }
    assert out["settled"] == {"leaving": True}
    # Shrinking, a card pressed opens its own title, grown from it.
    assert out["shrinking"] == {
        "title": "Brightwater",
        "hidden": False,
        "from": "translate(110px, 460px) scale(0.20930232558139536)",
    }


def test_a_growing_title_shows_its_words_only_over_whole_glass() -> None:
    out = _run("growWordsAfterGlass")
    grow = out["grow"]
    assert grow["glassWhole"] <= 80
    assert grow["words"] == 3
    assert grow["wordsHidden"] == [0, 0, 0]
    assert grow["wordsStart"] >= grow["glassWhole"]
    assert grow["solid"] is True
    shrink = out["shrink"]
    assert shrink["words"] == 3
    assert shrink["wordsGone"] <= shrink["glassFrom"]
    # And no bare glass lies over the card long: it fades as soon as its words are gone.
    assert shrink["glassFrom"] - shrink["wordsGone"] <= 30


def test_a_title_is_cut_by_the_screen_as_it_grows_and_shrinks() -> None:
    out = _run("growCutByTheScreen")
    # Loading, 300 tall at 40 on a 900 screen: its cut reaches the screen's foot and a fifth past it.
    assert out["grown"] == "rect(-48px 1028px 1040px -48px round 60px)"
    # Scrolled 181 deep: only what is on the screen, from its top edge, flat and square to the page.
    assert out["shrink"] == {
        "transformOrigin": "0 0",
        "transform": "none",
        "clipPath": "rect(181px 1028px 1081px -48px round 60px)",
    }


def test_a_title_stepping_aside_for_another_page_never_shrinks() -> None:
    assert _run("growAsideStepsBack") == {"moved": 1, "aside": True, "shrinking": False}


def test_a_title_opened_from_inside_another_fades_rather_than_shrink_into_its_card() -> None:
    out = _run("growNotIntoAnothersCard")
    assert out == {"moved": 1, "leaving": True, "shrinking": False, "focus": True}


def test_a_slow_title_grows_with_its_cards_poster_till_its_own_picture_comes() -> None:
    out = _run("growWithTheCardsPoster")
    card = "/api/poster/77?w=300"
    assert out["growing"] == {"art": None, "fill": card, "poster": card, "loaded": False}
    assert out["skel"] is True
    assert out["come"]["art"] is not None
    assert (out["come"]["fill"], out["come"]["poster"], out["come"]["loaded"]) == (None, None, True)


def test_a_title_grows_out_of_a_card_at_the_leads_foot_and_shrinks_back_into_it() -> None:
    out = _run("growsFromTheFoot")
    card = "/api/poster/77?kind=art&w=640"
    # The same box as the poster card's: the card's picture, not the whole link.
    assert out["growing"] == "translate(-50px, 460px) scale(0.20930232558139536)"
    assert out["shrinking"] == out["growing"]
    # A wide picture stands where the wide one comes, never in the poster's place.
    assert out["standing"] == {"art": card, "fill": None, "poster": None, "loaded": True}
    assert out["coming"]["art"] not in (None, card)
    assert (out["coming"]["fill"], out["coming"]["poster"], out["coming"]["loaded"]) == (
        None,
        None,
        True,
    )


def test_an_up_next_card_pressed_while_a_title_moves_plays_with_a_mouse() -> None:
    assert _run("footPressedWhileGrowing") == {
        "mouse": {"followed": ["/watch/play/1"], "title": "Brightwater"},
        "touch": {"followed": [], "title": "Meridian"},
    }


def test_a_click_for_a_new_tab_while_a_title_moves_opens_one_and_leaves_this_page() -> None:
    asked = {
        "opened": [["/watch/play/1", "_blank", "noopener"]],
        "followed": 0,
        "title": "Brightwater",
    }
    assert _run("modifiedPressWhileGrowing") == {
        "metaKey": asked,
        "ctrlKey": asked,
        "shiftKey": asked,
    }


def test_a_title_opened_from_a_suggestion_row_fades_in() -> None:
    assert _run("growNotFromARow") == {"moved": 0, "entering": True}


def test_a_card_poster_loading_late_does_not_settle_the_title_before_its_own_picture() -> None:
    out = _run("growStandInLoadsLate")
    assert out["waiting"] is None
    assert out["come"] is not None


EVICTED = Path(__file__).parent / "js" / "watch_detail_evicted_harness.js"


def _evicted(scenario: str) -> dict:
    result = run_node(EVICTED, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_lost_film_is_got_again_by_a_press_that_says_what_came_of_it() -> None:
    out = _evicted("lost")
    assert (out["offered"]["primary"], out["offered"]["under"]) == (
        "Get it again",
        "Its file is lost.",
    )
    assert out["refused"] == "The disk is away.Try again"
    # What trying again cannot help offers no other try.
    assert out["final"] == "Only an admin can."
    assert out["posts"] == ["/api/watch/title/tmdb-movie-6001/again"] * 3
    assert out["toasts"] == ["It is there again."]


def test_a_library_film_evicted_since_opens_as_its_tmdb_title_never_as_in_the_library() -> None:
    out = _evicted("evictedSince")
    assert out["events"].count("in_library") == 0
    assert (out["primary"], out["kind"], out["hash"]) == (
        "Get it back",
        "Movie",
        "#title=tmdb-movie-6001",
    )
    assert out["admin"] is False


def test_a_title_that_came_without_tmdb_details_is_read_again() -> None:
    out = _evicted("detailsRetried")
    assert (out["first"], out["then"]) == ("", "Some things come back.")


def test_the_thumbs_stay_and_rate_by_tmdb_ref_once_listed_under_a_library_ref() -> None:
    assert _evicted("thumbsStayAcrossTheRef") == {
        "shown": True,
        "rated": ["/api/watch/ratings/tmdb-movie-6001"],
    }


def test_at_ready_the_same_cast_keeps_its_pictures_and_another_waits_for_its_own() -> None:
    assert _evicted("castKeptAtReady") == {
        "same": {
            "atReady": {"kept": True, "names": "AMAda MossSelf"},
            "after": "AMAda MossSelf",
        },
        "other": {
            "atReady": {"kept": True, "names": "AMAda MossSelf"},
            "after": "BTBen TarnSelf",
        },
    }


def test_a_pick_on_its_way_is_told_with_its_tmdb_title() -> None:
    assert _run("eventOfAPickNamesItsTitle") == [["rec-5", "tmdb-movie-78"]]


def test_the_cards_of_a_film_not_out_yet_hear_its_day_in_few_words() -> None:
    assert _run("aFilmNotOutTellsCards") == ["Home 15\xa0Jan\xa02031"]


def test_the_cards_of_a_title_plex_keeps_from_playing_hear_so() -> None:
    assert _run("aHeldFileTellsCards") == [["in_library", "Needs you"]]
