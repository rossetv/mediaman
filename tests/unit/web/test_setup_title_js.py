"""Setup's first title (static/js/setup/title.js), driven with made-up answers."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_title_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_only_titles_that_can_be_fetched_and_are_not_here_are_suggested():
    out = _out()["suggestions"]
    assert out["both"] == [
        "Get movie-5, film, 2019",
        "Get tv-6, show, first season, 2019",
        "Get tv-7, show, first season, 2019",
    ]
    assert out["films"] == ["Get movie-5, film, 2019"]


def test_a_search_shows_what_the_library_holds_as_held_and_not_to_be_fetched():
    out = _out()["searched"]
    assert out["cards"] == ["Get movie-8, film, 2019", "Held, Already in your library"]
    assert out["disabled"] == [False, True]
    # Under each poster its title, then what it is.
    assert out["under"] == [["watch-card__poster", "watch-card__title", "watch-card__sub"]] * 2
    assert out["captions"] == ["Movie · 2019", "Already in your library"]


def test_a_show_picked_before_downloads_are_connected_waits_and_then_goes():
    out = _out()["pickedEarly"]
    assert out["posts"] == [
        [
            "/api/search/download",
            {
                "media_type": "tv",
                "tmdb_id": 6,
                "title": "tv-6",
                "monitored_seasons": [1],
                "search_seasons": [1],
            },
        ]
    ]
    assert out["stage"] == "track"
    assert out["early"]["say"] == "Starts once you’ve connected NZBGet and an indexer."
    assert out["early"]["points"] == ["", "", "", ""]
    assert out["after"]["say"] == "38% · 9 min left"
    assert out["after"]["points"] == ["ok", "now", "", ""]


def test_a_title_on_its_way_is_shown_at_the_point_it_has_reached():
    out = _out()["watched"]
    assert out["stage"] == "track"
    # Filed, not yet listed by Plex: the last point waits.
    assert out["arriving"]["points"] == ["ok", "ok", "now", ""]
    assert out["none"]["points"] == ["warn", "", "", ""]
    assert out["none"]["acts"] == ["Choose another"]
    # With the downloader away the list comes empty: the title stays where it was.
    assert out["away"]["say"] == "outage engine. because engine"
    assert out["away"]["points"] == ["ok", "now", "", ""]
    assert out["away"]["acts"] == ["Choose another"]
    assert out["ready"]["points"] == ["ok", "ok", "ok", "ok"]
    assert (out["ready"]["say"], out["ready"]["acts"]) == ("Ready to watch", ["Watch it"])
    assert out["finished"] == ["/watch/play/9"]
    # What the page's heading is told.
    assert out["first"] == {"phase": "ready", "title": "Harbour Lights"}


def test_a_title_that_does_not_arrive_can_be_tried_again_or_swapped_for_another():
    out = _out()["failed"]
    assert out["before"]["say"] == "why it stopped"
    assert out["before"]["acts"] == ["Try again", "Choose another"]
    assert out["again"]["acts"] == ["Choose another"]
    assert out["stage"] == "pick"
    assert out["posts"] == [
        ["/api/downloads/movie-501/another", {"smaller": False}],
        ["/api/downloads/movie-501/forget", {}],
    ]


def test_three_minutes_at_nothing_points_at_nzbgets_news_server():
    assert _out()["nothingArrives"] == [False, False, True]


def test_no_title_is_offered_before_the_library_is_read():
    out = _out()["notYet"]
    assert (out["unread"], out["read"]) == ("wait", "pick")


def test_a_downloader_that_is_off_is_named_with_the_way_to_the_row_that_puts_it_right():
    out = _out()["watched"]
    assert out["off"]["say"] == "outage client. because client"
    assert out["off"]["acts"] == ["Check NZBGet", "Choose another"]
    assert out["shownRows"] == ["nzbget"]


def test_a_search_that_is_not_answered_takes_the_last_searchs_words_away():
    out = _out()["searchUnanswered"]
    assert "zzz" in out["first"]["found"]
    assert out["then"] == {"found": "", "said": "mediaman didn’t answer. Try again."}


def test_a_library_never_read_is_read_again_so_that_the_first_title_can_be_chosen():
    seen = _out()["scanLost"]
    assert (seen["moving"], seen["started"], seen["button"]) == ([0, 0], 1, "Read my library")


def test_the_read_the_page_starts_by_itself_asks_nothing_and_the_button_stands_in_its_place():
    seen = _out()["scanLost"]
    assert seen["byItself"] == [{"ask": False}]
    assert seen["lead"].endswith("Your files stay as they are.")


def test_reading_the_library_again_by_hand_says_what_is_confirmed_and_what_failed():
    press = _out()["scanLost"]["press"]
    assert press["words"] == {"what": "read your Plex library"}
    assert (press["said"], press["cleared"]) == ("Plex didn’t answer.", "")
    # The keyboard stays with the reading the button started, and one library is not counted.
    assert (press["kept"], press["shown"]) == (True, "Reading your library")


def test_a_waiting_title_names_what_is_saved_and_does_not_work_too():
    assert _out()["refusedLogin"] == "Starts once you’ve connected NZBGet and an indexer."
