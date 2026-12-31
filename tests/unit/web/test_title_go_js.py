"""A title's one button, the line under it and what keeps them current
(static/js/title/go.js and now.js), under node over a fake DOM and a hand-stepped clock."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_go_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.replace("\xa0", " "))


def test_how_often_a_title_is_read_follows_what_is_wanted_of_it() -> None:
    assert _run("paces") == {
        "ttl_coming": 5000,
        "ttl_lost": 30000,
        "ttl_soon_asked": 30000,
        "ttl_here": None,
        "ttl_none": None,
        "ttl_off": 30000,
        "ttl_mixed": 5000,
        "plexToPutRight": 30000,
    }


def test_a_downloader_still_starting_is_asked_five_times_and_then_slowly() -> None:
    assert _run("starting") == {"delays": [2000] * 5 + [30000] * 3, "stalled": True}


def test_after_a_press_it_reads_at_once_and_fast_only_for_a_minute() -> None:
    assert _run("afterAPress") == {
        "before": 30000,
        "during": None,
        "atOnce": 1,
        "soon": 2000,
        "quick": 30,
        "later": 30000,
    }


def test_an_answer_older_than_a_press_changes_nothing() -> None:
    assert _run("stale") == {"changed": 0, "whileOneIsOut": 1, "thenReads": 1}


def test_a_hidden_tab_and_a_closed_title_are_not_read() -> None:
    assert _run("hiddenTab") == {
        "hidden": None,
        "shown": 1,
        "afterStop": {"next": None, "changed": 0},
    }


def test_a_press_on_get_and_the_title_landing_are_said_aloud() -> None:
    assert _run("spoken") == ["", "Still looking", "Ready to play"]


def test_what_a_press_brings_a_moment_later_is_read_for_a_minute() -> None:
    assert _run("pressOnIdle") == {"before": None, "soon": 5000, "after": None}


def test_a_page_shown_again_is_read_though_nothing_of_it_was_on_its_way() -> None:
    assert _run("shownAgain") == {"idle": [None, 1], "off": [30000, 1]}


def test_the_page_is_told_it_is_out_of_date_only_while_mediaman_is_lost() -> None:
    assert _run("unreached") == {"failed": [], "lost": [True, 5000], "back": False}


def test_a_title_that_is_gone_is_not_asked_about_again() -> None:
    assert _run("gone") == {"next": None}


def test_the_title_is_read_again_once_something_of_it_lands() -> None:
    out = _run("landing")
    assert (out["seasons"], out["changed"], out["copy"]) == (1, 1, 1)


def test_a_film_that_lands_stands_as_it_did_until_it_can_be_played() -> None:
    out = _run("landing")
    assert (out["held"], out["drawn"], out["film"]) == ("downloading", 0, 2)


def test_one_button_goes_from_get_to_play_where_it_stands() -> None:
    out = _run("oneButton")
    assert [(f["text"], f["mode"], f["href"], f["role"]) for f in out["seen"]] == [
        ("Get this film", "is-get", None, "button"),
        ("Still looking", "is-way", "/?you=downloads", None),
        ("34% · 12 min left", "is-way", "/?you=downloads", None),
        ("Play", "is-play", "/watch/play/501", None),
    ]
    assert out["fill"] == "scaleX(0.34)"
    assert out["sameWords"] and out["same"] and out["focused"]


def test_a_press_is_sent_once_shows_at_once_and_says_why_it_was_refused() -> None:
    out = _run("pressed")
    # Enter sends it; Space and a click while it is out send nothing more. Then Try again.
    assert out["asked"] == [{"seasons": None, "from": "main"}] * 2
    assert out["sending"]["busy"] == "true"
    assert "That is your limit for today.Try again" in out["refused"]
    assert out["final"] == {"text": "Deleted by an admin.", "retry": False}


def test_the_button_takes_the_keyboard_while_it_is_no_link() -> None:
    out = _run("keyboard")
    assert out == {"asked": [{"seasons": None, "from": "main"}], "tab": "0"}


def test_a_title_that_opens_under_a_finger_is_not_asked_for_by_the_rest_of_the_press() -> None:
    assert _run("justDrawn") == {"early": 0, "asked": 1}


def test_the_line_s_get_and_try_again_wait_out_a_double_tap_as_they_come() -> None:
    assert _run("underDrawn") == [0, 1, 1, 2]


def test_what_is_looked_for_leads_to_downloads_and_its_line_is_not_said_twice() -> None:
    out = _run("line")
    assert out["button"] == {
        "href": "/?you=downloads",
        "label": "Still looking. See it in Downloads",
    }
    assert out["text"] == "No copy found yet. We’ll keep looking." and out["kept"]


def test_the_line_s_get_asks_for_its_season_and_says_why_it_was_refused_under_play() -> None:
    assert _run("lineGet") == {
        "button": "Play S2 E1",
        "asked": [{"seasons": [15], "from": "main"}],
        "under": "No indexer answered.Try again",
    }


def test_only_a_held_film_has_more_and_its_languages_made_once() -> None:
    out = _run("held")
    assert out["before"]["more"] is True and "languages" not in out["before"]["under"]
    assert out["after"] == {"more": False, "under": "languages of 501"}
    assert (out["lines"], out["opened"]) == (1, ["501"])


def test_an_admin_is_told_what_a_film_would_take_asked_for_once() -> None:
    out = _run("size")
    assert out["urls"] == ["/api/watch/admin/title/tmdb-movie-501/size"]
    assert out["viewer"] == 0
    assert out["line"] == "Usually 7 to 20 GB. 410 GB is spare."


def test_try_again_leaves_the_focus_on_the_button_above_it() -> None:
    assert _run("retryFocus") == {"asked": 2, "onButton": True}


def test_a_film_evicted_as_it_is_read_has_the_whole_title_read_again() -> None:
    assert _run("evicted") == {"changed": 0, "arrived": 1, "held": True}


def test_the_line_of_a_show_that_plays_keeps_its_room_while_there_is_nothing_to_say() -> None:
    out = _run("roomKept")
    assert (out["quiet"]["text"], out["quiet"]["hidden"]) == ("", False)
    assert "is on its way" in out["then"]["text"]


def test_a_button_that_goes_leaves_the_focus_on_the_line_that_says_why():
    assert _run("buttonGone") == {
        "hidden": True,
        "at": True,
        "takes": "-1",
        "said": "It waits to be listed.",
    }


def test_cancel_is_sent_at_the_press_and_its_undo_asks_again() -> None:
    out = _run("cancelFilm")
    over, viewer = out["over"], out["viewer"]
    assert (over["shown"], over["said"], over["over"]) == (True, "Cancelling…", True)
    assert over["sent"] == [["/api/downloads/movie-501/stop", {}]]
    assert viewer["sent"] == [["/api/downloads/movie-501/forget", {}]]
    for one in (over, viewer):
        assert (one["toast"], one["asked"]) == (
            "Quarry is cancelled",
            [{"seasons": None, "from": "main"}],
        )
    # What came in as it was pressed is here, with nothing to undo.
    assert out["late"] == ["Quarry is already here", []]


def test_a_cancel_says_what_had_arrived_and_undoes_only_what_was_cancelled() -> None:
    out = _run("cancelShow")
    episodes = [[1, n] for n in (1, 2, 3, 4)]
    assert out["sent"][0][1] == {"seasons": [1, 2], "episodes": episodes}
    assert out["toast"] == "Harbour Lights: 2 arrived, the rest is cancelled"
    assert out["again"] == [
        [
            "/api/watch/manage/tmdb-tv-601/wanted",
            {"wanted": True, "season": 1, "episodes": [3, 4]},
        ]
    ]


def test_a_viewer_s_undo_asks_for_the_seasons_their_request_named() -> None:
    sent, asked = _run("cancelAskedShow")
    assert sent == ["/api/downloads/tv-601/forget", {"episodes": []}]
    assert asked == [{"seasons": [2], "from": "main"}]


def test_a_refused_cancel_says_why_and_can_be_pressed_again() -> None:
    assert _run("cancelRefused") == [["The download engine is starting."], "Cancel"]


def test_looking_again_in_an_outage_does_not_pile_up_reads() -> None:
    assert _run("shownInAnOutage") == {"held": 1, "afterStop": 0}


def test_a_film_that_cannot_be_played_just_now_is_got_again_at_the_address_it_is_given() -> None:
    out = _run("getAgain")
    url = "/api/watch/title/tmdb-movie-501/again"
    # Its "..." stands, without the line of its languages, which are read from the file.
    assert out["before"] == {"button": "Get it again", "more": False, "languages": False}
    assert out["sent"] == [[url, {}], [url, {}]] and out["asked"] == 0
    assert "No room." in out["refused"]
    assert out["toasts"] == ["Already on its way."] and out["refreshed"] == 2
