"""What is downloading, asked for once per tab (downloading.js), and how Watch tells and links a
download (watch/downloading.js), run under node against a fake DOM with a clock that is stepped."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.unit.web._css import style

HARNESS = Path(__file__).parent / "js" / "downloads_feed_harness.js"
_WHY = "Single episode file contains all episodes in seasons"


@pytest.fixture(scope="module")
def out() -> dict:
    result = subprocess.run(["node", str(HARNESS)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_state_is_told_in_words(out) -> None:
    assert out["lines"] == {
        "Down": "71% · 6 min left",
        "Unknown": "40%",
        "Almost": "Importing",
        "All": "Importing",
        "Waits": "Waiting to import",
        "Queued": "Queued",
        "Paused": "Paused",
        "Looking": "Looking for a copy",
        "Stuck": "Looking for a copy · next attempt in ~4h",
        "Finding": "Finding another copy",
        "Ready": "Ready to watch",
        "Part": "Some episodes ready",
        "Told": "Needs attention · " + _WHY,
        "Viewer": "Needs attention",
        "Fixing": "Finding another copy · " + _WHY,
        # One mediaman stopped replacing says so alone, without the long reason.
        "Stopped": "Stopped trying after 3 copies failed",
    }


def test_a_download_leads_to_its_title_or_to_downloading_when_none_is_known(out) -> None:
    assert out["links"] == {
        "own": {"ref": "tmdb-movie-1", "href": "/watch#title=tmdb-movie-1"},
        "library": {"ref": "movie-12", "href": "/watch#title=movie-12"},
        "noRef": {"ref": "", "href": "/?dl=1"},
        "elsewhere": {"ref": "tmdb-movie-1", "href": "/?dl=1"},
        "picture": ["/api/poster/1", ""],
    }


def test_signed_out_it_stops_and_asks_again_only_when_the_tab_is_shown(out) -> None:
    assert out["signedOut"] == {
        "asks": 2,
        "lost": [True, True],
        "titles": ["A"],
        "shownAgain": 3,
        "signedIn": [False, False],
    }


def test_a_refusal_is_not_called_signed_out(out) -> None:
    assert out["refused"] == {"asks": 2, "lost": [True, False]}


def test_on_the_downloads_page_it_is_told_and_asks_nothing(out) -> None:
    assert out["fed"] == {
        "asks": 0,
        "got": [[1, False], [2, False], [2, True], [0, False]],
    }


def test_a_service_that_does_not_answer_is_named_until_it_answers(out) -> None:
    assert out["outage"] == {"first": "Can't reach Radarr", "after": ""}


def test_one_failed_ask_is_no_news_and_two_are_lost_until_it_answers(out) -> None:
    assert out["failed"] == {
        "once": {"titles": ["A"], "lost": [False, False]},
        "twice": {"titles": ["A"], "lost": [True, False]},
        "after": [False, False],
    }
    assert out["failedFirst"] == {"first": 0, "titles": ["A"]}


def test_it_asks_often_only_while_something_moves(out) -> None:
    pace = out["pace"]
    assert (pace["busy"], pace["idle"], pace["stuck"]) == (6, 2, 2)


def test_it_slows_down_once_everything_is_ready(out) -> None:
    assert out["pace"]["ready"] == out["pace"]["idle"]


def test_it_backs_off_when_it_fails_and_ends_when_refused(out) -> None:
    assert out["pace"]["refused"] == 0
    assert out["pace"]["failing"] <= 12


def test_a_hidden_tab_asks_nothing_and_asks_at_once_when_shown(out) -> None:
    assert out["hidden"] == {"during": 0, "back": 1}
    assert out["hiddenWhileAsking"] == {"aborted": 1, "titles": ["A"]}


def test_an_answer_that_never_comes_is_given_up(out) -> None:
    assert out["hung"] == {"given": 1, "titles": ["A"]}


def test_after_something_was_asked_for_it_looks_soon_and_for_a_while(out) -> None:
    assert out["justAsked"]["soon"] == 1
    assert out["justAsked"]["then"] >= 4


def test_the_page_is_told_the_answer_it_came_with_before_asking(out) -> None:
    assert out["drawn"] == {"now": {"titles": ["A"], "asks": 0}, "titles": ["Later"]}


def test_a_download_just_started_is_heard_soon_on_a_page_drawn_with_none(out) -> None:
    assert out["drawnIdle"] == {"asks": 0, "titles": ["New"]}


def test_an_old_answer_of_nothing_is_soon_asked_for_again_and_a_new_one_is_not(out) -> None:
    assert out["heldIdle"] == {"titles": ["New"], "asks": 1, "down": 1}


def test_all_readers_share_one_asking_and_one_that_breaks_stops_no_other(out) -> None:
    assert out["readers"] == {"got": [1, 2], "after": [1, 2, 2], "asks": 3, "last": 2}


# The player's language cards are drawn as these download cards.
def test_a_card_that_is_stuck_has_no_full_bar_that_reads_as_done() -> None:
    assert style(".dw.is-stuck .dw__bar i", "_watch_downloading.css")["opacity"] == "0"
    assert style(".dw.is-stuck .dw__bar i", "_watch_downloading.css")["opacity"] == "0"


def test_where_to_fix_it_is_plain_text_not_the_colour_of_a_link() -> None:
    colour = style(".dw__fix", "_watch_downloading.css")["color"]
    assert "--warning" not in colour and "--accent" not in colour


def test_a_stuck_card_gives_what_happens_next_two_lines_and_grows_to_hold_them() -> None:
    fix = style(".dw.is-stuck .dw__fix", "_watch_downloading.css")
    link = style(".dw__link", "_watch_downloading.css")
    assert fix["-webkit-line-clamp"] == "2" and fix["white-space"] == "normal"
    assert "min-height" in link and "height" not in link
