"""watch/activity.js runs with the real watch/space.js under node against a fake DOM: the Storage
panel's Activity tab, what it says and how, its presses, and its measures read over time."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_activity_harness.js"


@cache
def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_panel_asks_once_for_the_tabs_count_and_every_two_seconds_only_on_the_tab():
    out = _run("polls")
    assert out["before"] == {"asked": 1, "count": "2", "label": "Activity, 2 need you"}
    assert (out["onShow"], out["away"]) == (3, 0)
    assert out["foot"] == [True, False]  # the line about evicting is Storage's


def test_activity_asks_for_none_of_what_the_other_tabs_show_until_one_is_opened():
    assert _run("straight") == {"on": 0, "then": 1}


def test_a_hidden_page_asks_nothing_and_goes_on_once_it_is_shown():
    out = _run("hidden")
    assert out["away"] == 0
    assert out["back"] == 4  # at once and every two seconds: one round of asking, not two


def test_each_line_says_what_and_why_and_its_button_leads_to_where_it_is_mended():
    out = _run("lines")
    nzbget, stuck, indexer, disk, told = out["needs"]
    assert out["title"] == "5 things need you"
    # One problem alone is worded as Settings words it.
    assert nzbget["title"] == "NZBGet isn’t answering" and nzbget["button"] == "Try again"
    assert stuck["to"] == "/?dl=1"
    assert indexer["title"] == "ExampleIndexer isn’t answering"
    assert indexer["to"] == "/?you=settings/downloading/indexer-3"
    assert (disk["button"], disk["to"]) == ("Make room", "/storage")
    assert "button" not in told and "to" not in told


def test_what_comes_while_a_finger_or_a_button_is_down_is_drawn_once_it_is_lifted():
    out = _run("held")
    for how in ("finger", "mouse"):
        assert out[how] == {"still": 1, "reads": True, "then": 3}, how


def test_a_lift_that_is_never_heard_does_not_hold_the_page_still_for_ever():
    assert _run("neverLifted") == {"tab": 2, "hidden": 2, "dragged": 2}


def test_a_button_that_has_just_slid_under_a_press_does_not_take_it():
    assert _run("slid") == {"early": 0, "later": 1}


def test_who_is_watching_is_said_only_as_far_as_it_is_out_of_the_usual():
    mia, jo, own, downloading, scan = _run("lines")["now"]
    assert (mia["why"], mia.get("value")) == ("Mia · Living room TV", None)
    assert (jo["why"], jo["value"]) == ("Jo · iPhone · converting", "Away")
    assert own["why"] == "Playing in mediaman"
    assert (downloading["to"], downloading["value"]) == ("/?dl=1", "34 MB/s")
    assert "to" not in scan
    assert _run("lines")["art"] == [True, False, False]  # no match, no picture: the tint


def test_five_lines_show_and_the_rest_open_in_place_and_stay_open_over_an_answer():
    out = _run("few")
    assert (out["shown"], out["says"]) == (5, "Show 3 more")
    assert (out["all"], out["then"]) == (8, "Show fewer")
    # One line more than five takes no more room than the button would.
    assert (out["six"], out["button"]) == (6, False)


def test_the_focus_stays_on_its_button_and_passes_on_when_its_line_goes():
    assert _run("focus") == {"same": True, "next": "Make room: Films is full", "last": "verdict"}


def test_the_tick_draws_itself_only_where_the_last_thing_was_mended_while_one_looked():
    out = _run("tick")
    assert out["wrong"] == [False, False]
    assert out["mended"] == [True, True]
    assert out["found"] == [True, False]
    assert out["told"] == 1  # the header asks again, so its dot goes too


def test_resume_says_it_was_taken_and_its_line_stays_until_the_server_has_seen_it():
    out = _run("resume")
    assert out["posted"] == [["/api/engine/downloading/resume"]]  # once, however often pressed
    for line in (out["pressed"], out["waits"]):
        assert (line["button"], line["busy"]) == ("Resuming…", True)
    assert out["after"] == 1


def test_resume_gives_its_button_back_and_says_so_when_nothing_came_of_it():
    out = _run("stillPaused")
    assert out["waits"]["busy"] is True
    assert out["then"]["button"] == "Resume" and "busy" not in out["then"]
    assert out["then"]["why"] == out["heard"] == "NZBGet is still paused."


def test_try_again_says_on_its_own_line_what_still_stands_in_the_way():
    out = _run("retry")
    assert out["posted"] == ["/api/engine/downloading/check", {"what": "nzbget"}]
    assert out["still"]["why"].startswith("Still no answer")
    assert out["other"]["why"] == "NZBGet refuses the login"
    assert out["refused"]["why"] == "Too many checks. Try again in a minute."
    assert all(out[k]["button"] == "Try again" for k in ("still", "other", "refused"))


def test_what_a_press_got_for_an_answer_goes_away_by_itself():
    assert "The fault is with NZBGet." in _run("retry")["later"]["why"]


def test_make_room_goes_to_the_storage_tab_and_downloads_opens_once_the_panel_has_gone():
    out = _run("ways")
    assert out["tab"] == "true"
    assert out["pressed"] == [True, True]


def test_back_from_downloads_is_activity_again_with_the_focus_on_what_was_pressed():
    out = _run("ways")
    assert out["again"] == {"open": True, "on": "true", "focus": True}
    assert out["search"] is False  # led on to the page's search, it stays shut


def test_what_is_not_known_is_a_dash_and_never_nought():
    out = _run("unknown")
    assert (out["title"], out["under"]) == ("Can’t see everything", "Plex isn’t answering.")
    assert out["cpu"] == ["Plex isn’t answering", "–"]
    assert out["parts"] == {"Downloads": "12%", "Plex": "–", "mediaman": "1%", "The rest": "–"}


def test_a_share_that_cannot_be_told_apart_is_neither_listed_nor_drawn():
    out = _run("apart")
    assert out["parts"] == {"Plex": "22%", "mediaman": "1%", "The rest": "18%"}
    assert out["drawn"] == [False, True]
    assert out["down"] == {"downloads": "–", "drawn": False}
    assert out["note"] == "Downloads count as the rest here. Tell them apart"
    assert out["to"] == "/?you=settings/integrations/docker"


def test_an_open_measure_stays_open_and_the_past_is_asked_for_once():
    out = _run("open")
    assert out["open"] is True
    assert (out["hour"], out["week"]) == (1, 1)
    assert out["note"] == "6.4 of 16 GB free"
    assert out["one"] == ["net"]  # one at a time, on the period last chosen
    assert out["kept"] == "Week"


def test_a_graph_has_a_hole_where_nothing_was_recorded():
    out = _run("open")
    assert out["sparks"] == [2, 2, 2]
    assert out["area"] == 2


def test_the_line_reads_the_moment_under_the_finger_and_an_answer_does_not_take_it_away():
    out = _run("reads")
    assert out["now"] == ["Plex, converting a video", "41%"]
    assert out["middle"] == out["held"] == out["touched"] == ["11:30 · Not busy", "9%"]
    assert out["hole"] == ["11:24 · Nothing recorded", "–"]
    assert out["after"] == out["lifted"] == "88%"


def test_the_arrow_keys_read_the_past_and_a_screen_reader_hears_it():
    out = _run("reads")
    assert out["first"]["line"][0].startswith("11:00")
    assert out["first"]["value"] == "9%, 11:00 · Not busy"
    assert out["last"] == "Now, 88%, Plex, converting a video"


def test_the_periods_move_by_arrow_key_and_wrap_round():
    assert _run("periodKeys") == {"on": "Month", "focused": True}


def test_a_past_that_did_not_load_says_so_and_is_asked_for_again_in_place():
    out = _run("pastFails")
    assert out["failed"].startswith("The past didn’t load.")
    assert out["line"] == "41%"  # now is still known
    assert out["gone"] and out["drawn"]


def test_out_of_reach_keeps_the_last_answer_and_says_how_old_it_is():
    out = _run("lost")
    assert out["once"] == "One thing needs you"  # a restart is no news
    away = out["away"]
    assert (away["title"], away["under"]) == (
        "Can’t reach mediaman",
        "As it was 1 min ago.",
    )
    assert (away["off"], away["lines"], away["button"]) == (True, 1, "Try again")
    assert (out["back"]["title"], out["back"]["off"]) == ("One thing needs you", False)


def test_with_nothing_heard_yet_it_waits_and_try_again_shows_that_it_asks():
    out = _run("neverCame")
    assert out["wait"] is True
    assert out["first"] == [
        "Can’t reach mediaman",
        "It tries again by itself.",
        True,
        "Try again",
    ]
    assert (out["trying"], out["then"]) == ("Trying…", "Try again")


def test_signed_out_shows_nothing_of_before_and_stops_asking():
    out = _run("signedOut")
    assert out == {
        "title": "You’re signed out",
        "lines": False,
        "asked": 0,
        "left": 0,
        "went": ["/login?out=expired"],
    }


def test_a_press_that_is_refused_as_signed_out_says_so_and_stays():
    assert _run("pressSignedOut") == {"title": "You’re signed out", "went": []}


def test_a_server_that_never_answers_is_said_and_nothing_goes_on_looking_live():
    out = _run("hangs")
    assert out["away"]["title"] == "Can’t tell just now"
    assert "ago" in out["away"]["under"]
    assert out["away"]["off"] is True and out["away"]["count"] == ""
    assert out["back"] == {"title": "One thing needs you", "off": False}


def test_a_press_that_is_never_answered_gives_its_button_back():
    out = _run("hangs")
    assert out["pressed"] == "Resuming…"
    assert out["then"]["button"] == "Resume" and "busy" not in out["then"]


def test_a_past_that_never_comes_is_said_to_have_failed():
    assert _run("pastHangs")["said"].startswith("The past didn’t load.")


def test_a_reason_the_server_wants_read_is_whole_beside_its_button_and_others_are_cut():
    whole, other = _run("whole")
    assert whole == [True, True]
    assert other[1] is False


def test_what_is_on_hold_has_no_live_mark_and_no_speed():
    out = _run("onHold")
    assert out["line"] == {
        "title": "4 titles are on hold",
        "why": "A, B and 2 more",
        "to": "/?dl=1",
    }
    assert (out["sign"], out["live"]) == ("#i-pause", False)


def test_the_meters_dot_shows_only_what_is_known_to_need_somebody_and_is_said_too():
    out = _run("dot")
    assert out["yes"] == out["again"] == [True, True]
    assert out["unknown"] == out["no"] == [False, False]
