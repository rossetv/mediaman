"""The tiles in the browser: the disk and the downloads move with the top bar's feeds, what is wrong
is said on the tile it affects, and the rest is read anew when the tiles are shown."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "panel_tiles_harness.js"


@cache
def _seen() -> dict:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_nothing_to_wait_for_is_said_only_once_it_is_known() -> None:
    seen = _seen()["downloads"]
    assert seen["unread"] == ""
    assert seen["empty"] == "Nothing to wait forWhat you ask for shows here until it is ready"


def test_the_first_two_titles_move_with_the_feed_and_their_posters_stay_put() -> None:
    seen = _seen()["downloads"]
    assert seen["running"] == "The Weather House12 min leftThornfield RowSeason 2, 34 min"
    assert seen["width"] == "40%" and seen["moved"] == "50%"
    assert seen["kept"] is True


def test_nzbget_not_answering_is_said_on_downloads_and_on_connections() -> None:
    stopped = _seen()["downloads"]["stopped"]
    assert stopped["mark"] == "NZBGet isn’t answering"
    assert stopped["line"] == "NZBGet isn’t answering" and stopped["bad"] is True
    assert stopped["words"] == "The Weather HouseOn hold at 40%Thornfield RowSeason 2, on hold"


def test_a_download_that_failed_marks_the_tile_and_connections_recovers() -> None:
    failed = _seen()["downloads"]["failed"]
    assert failed["mark"] == "One didn’t download" and failed["line"] == "Everything answers"
    assert (
        failed["words"] == "The Weather HouseDidn’t downloadThornfield RowSeason 2, didn’t download"
    )


def test_shown_twice_at_once_what_is_due_is_tested_once_each() -> None:
    assert _seen()["checks"]["posted"] == [
        "/api/settings/test/plex?auto=1",
        "/api/settings/test/email?auto=1",
    ]


def test_the_setup_line_says_what_is_left_and_goes_once_nothing_is() -> None:
    seen = _seen()["setup"]
    assert seen["two"] == {"words": "2 things left to set up", "go": "/?you=settings/setup"}
    assert seen["gone"] is True
    assert seen["one"] == "1 thing left to set up"
    assert seen["fetched"] == "/pane/tiles"


def test_shown_again_a_tile_takes_the_new_answer_and_stays_the_same_element() -> None:
    seen = _seen()["reread"]
    assert seen["email"] == "Mon 21 Dec, 09:00"
    assert seen["same"] is True
    assert seen["libraries"] == "Plex isn’t answering"


def test_while_mediaman_is_silent_connections_says_when_it_last_answered() -> None:
    assert _seen()["offline"] == {"away": "Answered at 21:50", "back": "Everything answers"}


def test_the_disk_tile_counts_the_disks_it_can_read_and_names_the_one_it_cannot() -> None:
    seen = _seen()["disks"]
    assert seen["figure"] == "12 TB available of 16 TB on TV"
    assert seen["mark"] == "The Films disk can’t be read"
    assert seen["part"] == "0.5"
    assert seen["anime"] is True
    assert seen["ends"] == [True, True]
    assert seen["label"] == "4 TB Films, 7 TB TV, 1 TB Other, 4 TB free"


def test_a_disk_tile_without_figures_says_why() -> None:
    assert _seen()["noDisks"] == ["Can’t load the disks", "Not set up", "The disks can’t be read"]


def test_the_disk_tile_asks_first_then_tells_of_errors_and_names_what_it_leaves_out() -> None:
    seen = _seen()["pooled"]
    assert seen["asked"] == {
        "mark": "Is Passport coming back?",
        "figure": "12 TB available of 16 TB, without Passport",
    }
    assert seen["errors"]["mark"] == "Archive is giving errors"
    assert seen["empty"]["mark"] == "You can unplug Passport"
    # Something stays on it, and all that can be moved off it has been.
    assert seen["moved"]["mark"] == "You can unplug Passport"
    # Errors matter less once the disk can go.
    assert seen["failing_empty"]["mark"] == "You can unplug Passport"
    assert seen["failing_moved"]["mark"] == "You can unplug Passport"
    assert seen["failing_moving"]["mark"] == "Passport is giving errors"
    assert seen["quiet"]["mark"] == ""
