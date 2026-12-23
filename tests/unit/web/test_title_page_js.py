"""The title overlay with js/title/ on it: what a press sends, when the title is read again and
where an admin's card stands, under node over a fake DOM."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_page_harness.js"
FILM = {"media_type": "movie", "tmdb_id": 77, "title": "Meridian"}
SHOW = {"media_type": "tv", "tmdb_id": 90, "title": "Meridian"}


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_get_asks_once_and_the_same_button_then_says_how_it_stands() -> None:
    out = _run("askFilm")
    assert out["posts"] == [{"url": "/api/search/download", "body": FILM}]
    assert out["same"] and out["button"] == "Looking for a copy"
    # The page's cards hear of it.
    assert out["told"][-1] == "queued"
    assert out["says"] == {"text": "Looking for a copy", "icon": "i-magnifying-glass"}


def test_a_new_show_is_asked_for_whole_and_a_followed_one_or_one_season_by_number() -> None:
    assert _run("askShow") == {
        # No season lists, so that the seasons announced later come too.
        "whole": SHOW,
        "followed": {**SHOW, "search_seasons": [1, 2, 3]},
        "one": {**SHOW, "search_seasons": [2], "monitored_seasons": [2, 1]},
    }


def test_many_seasons_are_asked_about_first_and_a_no_sends_nothing() -> None:
    out = _run("askMany")
    assert (out["no"]["sent"], out["no"]["busy"]) == (0, None)
    assert out["yes"]["sent"] == 1
    assert out["no"]["asked"][0]["title"] == "Get 7 seasons?"
    # An admin alone is told what they take.
    assert "GB" not in out["no"]["asked"][0]["body"]
    assert out["yes"]["asked"][0]["body"].endswith("Usually 7 to 20 GB. 410 GB is spare.")


def test_a_refused_ask_says_why_under_the_button_and_one_sent_twice_says_nothing() -> None:
    out = _run("refused")
    assert out["said"] == "Couldn’t add Meridian. Deleted by an admin."
    assert (out["retry"], out["button"]) == (False, "Get this film")
    assert out["twice"] == {"said": "", "toasts": 0}


def test_the_title_is_read_again_when_it_lands_and_the_button_turns_into_play() -> None:
    assert _run("arrival") == {
        "before": "10% · Downloading",
        "after": "Play",
        "href": "/watch/play/120",
        "same": True,
    }


def test_an_admin_s_card_stands_beside_the_text_and_leaves_no_room_where_there_is_none() -> None:
    assert _run("adminCard") == {
        "drawn": True,
        "wide": True,
        "beside": "ASIDE",
        "neither": False,
    }


def test_an_admin_s_facts_are_drawn_on_the_open_season_and_sheet_as_they_come() -> None:
    assert _run("adminFacts") == {
        # The season's row of presses has its place before the facts say what it offers.
        "before": True,
        "come": ["Keep", "Delete"],
        "kept": ["Kept"],
        "sheet": "1 of 2 seasons kept",
        "focus": True,
        # The same row, still open.
        "stayed": "true",
    }


def test_a_film_deleted_from_under_its_page_stays_with_get() -> None:
    assert _run("deleted") == {
        "open": True,
        "hash": "#title=tmdb-movie-77",
        "button": "Get this film",
        "focus": "ttl-title",
    }


def test_a_viewer_joins_what_somebody_else_asked_for_and_is_then_told_of_the_mail() -> None:
    out = _run("joins")
    assert (out["way"], out["press"]) == (None, "Email me when it’s ready")
    assert out["says"].startswith("It was asked for already.")
    assert out["sent"] == 1
    assert "You’ll get an email" in out["then"] and "Couldn’t" not in out["then"]
    assert out["after"] == "/?dl=1"


def test_an_admin_has_the_card_of_a_film_as_soon_as_it_is_asked_for() -> None:
    assert _run("adminAsks") == {"before": False, "after": True, "rows": True}


def test_the_focus_stays_on_the_page_as_the_card_is_read_and_drawn_again() -> None:
    out = _run("cardFocus")
    assert "BODY" not in out.values()
    assert out["kept"] == "quality"
