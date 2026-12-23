"""tv-remote.js run under node on its own template, against a fake TV and a stepped clock."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

import jinja2
import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_remote_harness.js"
TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"


@cache
def _template() -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True)
    return env.get_template("_tv_remote.html").render()


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, input=_template())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_page_asks_once_and_no_more_while_nothing_plays() -> None:
    assert _run("idle") == {"bar": False, "reads": 1}


def test_the_search_box_has_an_accessible_name() -> None:
    assert re.search(r'<input\b[^>]*data-ask-text[^>]*aria-label="Search on the TV"', _template())


def test_the_player_gets_no_bar_and_asks_for_nothing_but_can_open_the_remote() -> None:
    assert _run("player") == {"reads": 0, "open": True, "bar": False}


def test_the_bar_keeps_the_code_apart_from_the_title_and_says_what_it_counts() -> None:
    out = _run("miniWords")
    assert (out["name"], out["code"]) == ("Glass Orchard", " · S1 E4")
    assert out["says"] == "Living room"
    assert out["other"] == "TV 1/2"
    assert out["label"] == "Show the next TV, Bedroom TV (TV 1 of 2)"


def test_it_asks_often_with_the_remote_open_less_with_the_bar_and_least_while_hidden() -> None:
    out = _run("polling")
    assert out["bar"] == {"shown": True, "says": "Living room"}
    assert 11 <= out["barMinute"] <= 12
    assert 55 <= out["openMinute"] <= 61
    assert out["hiddenMinute"] <= 3


def test_a_drag_is_not_moved_by_polling_and_holds_until_the_tv_has_carried_it_out() -> None:
    out = _run("drag")
    assert out["held"] == "36:00"
    assert out["sentWhileHeld"] == 0
    assert out["sent"] == [{"kind": "seek", "position_s": 2160, "play_id": "p1"}]
    assert out["beforeTheTvDid"] == "36:00"
    assert out["after"] == "36:01"
    assert out["other"] == "1:00"


def test_a_drag_begun_on_one_episode_seeks_nothing_on_the_next() -> None:
    assert _run("dragOver") == {"sent": [], "at": "0:00"}


def test_a_drag_the_browser_takes_away_seeks_nothing() -> None:
    assert _run("cancelled") == {"sent": [], "at": "20:00"}


def test_arrows_pressed_in_a_row_are_one_seek() -> None:
    out = _run("arrows")
    # Four presses forward, of 30 s each.
    assert out["at"] == "22:00"
    assert out["sent"] == [{"kind": "seek", "position_s": 1320, "play_id": "p1"}]


def test_a_dragged_volume_sends_the_newest_once_the_last_is_answered() -> None:
    assert _run("volume")["levels"] == [0.41, 0.7]


def test_a_pause_shows_at_once_and_another_phones_play_is_followed() -> None:
    out = _run("pause")
    assert out["says"] == "Paused on Living room"
    assert out["sent"] == [{"kind": "pause", "play_id": "p1"}]
    assert out["other"] == "Living room"


def test_the_remotes_back_never_says_the_tv_keeps_playing_while_it_is_paused() -> None:
    assert "playing" not in _run("pause")["back"]


def test_anothers_film_is_named_as_theirs_and_their_pause_as_by_them() -> None:
    out = _run("anothers")
    assert out["says"] == "maren’s · on Living room"
    # It can still be watched here: their place is kept as it stops.
    assert out["bring"] is False and "Continue watching" not in out["hint"]
    assert out["sub"].endswith(" · maren’s")
    assert out["paused"] == "Paused by maren"


def test_the_remote_says_who_paused_anothers_film_and_whose_place_its_stop_kept() -> None:
    out = _run("anothers")
    assert out["on"] == "Paused by maren on Living room"
    assert out["toasts"] == ["Stopped. maren’s place is saved at 20:00."]


def test_a_refused_pause_is_taken_back_and_said() -> None:
    assert _run("refused") == {"says": "Living room", "toast": 1}


# With no chapter the line under the picture says nothing of a play that goes on.
USUAL_HINT = ""


@pytest.mark.parametrize("why", ["not_playing", "stale"])
def test_a_pause_refused_as_the_tv_changes_streams_is_sent_once_more_and_not_said(why) -> None:
    out = _run("refusedAMoment", why)
    assert out["first"] == 1
    assert out["sent"] == ["p1", "p1"]
    # The pause shows as it was asked for, with nothing said of the refusal.
    assert out["hint"] == "Paused" and out["toasts"] == []


def test_a_pause_sent_again_goes_to_the_new_stream_of_the_same_title() -> None:
    out = _run("refusedAMoment", "stale", "once", '{"play_id": "p2"}')
    assert out["sent"] == ["p1", "p2"]
    assert out["toasts"] == []


def test_a_pause_refused_twice_is_said_on_the_card_for_a_while() -> None:
    out = _run("refusedAMoment", "not_playing", "twice")
    assert out["sent"] == ["p1", "p1"]
    assert out["hint"] == "Nothing is playing on the TV now."
    assert out["toasts"] == []
    assert out["later"] == USUAL_HINT


def test_a_pause_refused_as_another_title_begins_is_not_sent_to_it_but_said() -> None:
    out = _run("refusedAMoment", "stale", "once", '{"play_id": "p2", "rating_key": "9002"}')
    assert out["sent"] == ["p1"]
    assert out["hint"] == "Something else plays on the TV now."


def test_a_pause_the_tv_never_takes_is_not_shown_for_ever() -> None:
    assert _run("unheard") == "Living room"


def test_a_tv_that_stops_answering_is_said_on_its_line_and_offers_try_again_after_a_while() -> None:
    out = _run("lost")
    # A line, not a wall: what is drawn stays, out of reach, and the way out lives.
    assert (out["card"], out["line"], out["retry"]) == (None, "Reconnecting to Living room…", False)
    assert (out["dead"], out["closeLives"]) == (True, True)
    assert out["later"] == {
        "line": "Living room isn’t answering · 0:20",
        "retry": True,
        "bar": "Living room isn’t answering",
    }
    assert out["asked"] == 1
    assert out["back"] == {"card": None, "line": USUAL_HINT, "dead": False}


def test_a_play_that_ended_with_its_tv_stays_on_the_bar_until_it_is_dismissed() -> None:
    out = _run("lostForGood")
    assert out["bar"] == {"shown": True, "says": "Stopped on Living room · tap to resume"}
    assert out["dismissed"] is False


def test_a_dismissed_tv_that_comes_back_is_shown_again() -> None:
    assert _run("dismissed") == {"shown": False, "back": True}


def test_a_tv_someone_else_took_is_said_and_asked_for_no_more() -> None:
    out = _run("taken")
    assert out["card"] == "Someone else is using Living room"
    assert "21:08" in out["hint"]
    assert out["asksOn"] == 0
    assert out["href"] == "/watch/play/9001?resume=1"


def test_a_stop_on_another_device_closes_the_remote_and_says_where_it_stopped() -> None:
    out = _run("stoppedElsewhere")
    assert (out["open"], out["bar"]) == (False, False)
    assert len(out["toasts"]) == 1
    assert "21:08" in out["toasts"][0]


def test_the_bar_says_once_who_else_stopped_your_film_and_that_your_place_is_saved() -> None:
    out = _run("stoppedByAnother")
    assert out["maren"] == {
        "bar": False,
        "toasts": ["maren stopped Glass Orchard on Living room. Your place is saved at 21:08."],
    }
    assert out["nobody"] == {"bar": False, "toasts": []}


def test_another_stopping_their_own_film_is_said_as_theirs_on_bar_and_remote() -> None:
    out = _run("stopsTheirOwn")
    said = ["maren stopped Glass Orchard. Their place is kept."]
    assert out["bar"] == {"open": False, "bar": False, "toasts": said}
    assert out["remote"] == {"open": False, "bar": False, "toasts": said}


def test_an_unpaired_person_is_told_who_unpaired_them_and_what_stopped_and_both_go_with_motion() -> (
    None
):
    out = _run("unpaired")
    removed = ["maren unpaired you from Living room. Glass Orchard stopped; your place is saved."]
    bar = {"leaving": True, "hidden": True, "toasts": removed, "over": [False], "asksOn": 0}
    assert out["removed"] == bar
    # Said once the remote has gone, so that it does not move from under its title to the foot.
    assert out["removedOpen"] == bar
    assert out["left"]["toasts"] == ["You left Living room."]


def test_a_film_started_over_yours_names_who_started_it_and_keeps_your_place() -> None:
    out = _run("takenOver")
    said = ["maren started Dune on Living room. Your place in Glass Orchard is kept."]
    assert out["bar"]["toasts"] == said
    # The hint shows only while it loads: the toast stays long enough to be read.
    assert out["remote"] == {
        "toasts": said,
        "over": [True],
        "hint": "maren started Dune. Your place in Glass Orchard is kept.",
    }
    assert out["loaded"] == []


def test_play_on_on_a_phone_on_its_side_grows_down_from_its_pill_and_stops_short_of_the_foot() -> (
    None
):
    out = _run("sheetHeight")
    # From the pill's top (8 of 402) to 12 short of the screen's foot, however tall its list.
    for tall in ("360", "200"):
        assert out[tall] == {"full": False, "top": "8px", "maxHeight": "382px"}


def test_play_on_from_the_remote_lists_this_device_last_with_its_place_and_says_what_moving_does() -> (
    None
):
    out = _run("sheetAsDrawn")
    assert out["remote"]["rows"] == [
        ["tv-7", "Living room", "Playing now"],
        ["cast", "Chromecast", "TVs with Chromecast or Google Cast"],
        ["here", "This laptop", "Goes on from 20:00 here"],
    ]
    assert out["remote"]["foot"] == "Your place moves with it. The TV you leave stops."
    # Grown down from the pill's top (660 to 780, from 60), centred on it inside the remote's card
    # (470 to 970), at least 340 wide.
    assert out["remote"]["at"] == {
        "left": "550px",
        "top": "60px",
        "bottom": "auto",
        "maxHeight": "828px",
        "width": "340px",
    }
    assert out["remote"]["card"] is True


def test_play_on_opened_by_another_page_keeps_this_device_first_pairing_and_its_place_by_the_button() -> (
    None
):
    out = _run("sheetAsDrawn")["other"]
    assert out["rows"] == [
        ["here", "This device", "Bring it back here"],
        ["tv-7", "Living room", "Playing here now"],
        ["cast", "Chromecast", "TVs with Chromecast or Google Cast"],
        ["pair", "Pair a TV", "With the code it shows"],
    ]
    assert out["foot"] is None
    assert out["at"] == {
        "left": "420px",
        "top": "106px",
        "bottom": "",
        "maxHeight": "620px",
        "width": "",
    }
    assert out["card"] is False


def test_stop_takes_the_bar_away_says_so_once_and_undo_plays_it_again_where_it_was() -> None:
    out = _run("stop")
    assert (out["open"], out["bar"]) == (False, False)
    assert out["toasts"] == ["Stopped. Your place is saved at 20:00."]
    assert out["sent"] == [{"kind": "stop", "play_id": "p1"}]
    assert out["undo"] == 1
    assert out["again"] == [
        {
            "rating_key": "9001",
            "position_s": 1200,
            "quality": "auto",
            "autoplay": True,
            "after": "p1",
        }
    ]
    assert out["back"] is True


def test_undo_of_a_stop_refused_as_the_tv_was_used_since_does_not_say_something_plays() -> None:
    assert _run("undoStopStale")["toasts"] == ["! Something else has played on the TV since."]


def test_bringing_it_here_stops_the_tv_first_and_then_opens_the_player() -> None:
    out = _run("bring")
    assert [b["kind"] for b in out["sent"]] == ["stop"]
    assert out["href"] == "/watch/play/9001?resume=1"
    assert out["toasts"] == []


def test_an_offline_device_is_said_after_a_moment_and_until_it_is_back() -> None:
    out = _run("offline")
    assert (out["once"], out["back"]) == (USUAL_HINT, USUAL_HINT)
    assert out["lasts"].startswith("You’re offline. As it was ")


def test_a_silence_is_said_only_once_it_lasts_and_goes_by_itself() -> None:
    out = _run("gap")
    assert out["short"] == [USUAL_HINT, "Living room", False]
    assert out["stands"] is True
    # The phone cannot know what the TV does meanwhile.
    assert out["long"] == ["Can’t reach mediaman. As it was 1 min ago.", "Can’t reach mediaman"]
    assert out["back"] == USUAL_HINT


def test_a_press_in_a_silence_says_it_was_not_sent_and_is_never_sent_later() -> None:
    out = _run("gap")
    assert out["press"] == "That wasn’t sent. mediaman isn’t answering right now."
    # What it pressed for is not shown as if it were so.
    assert (out["label"], out["sent"]) == ("Pause", 0)
    assert _run("lateTracks") == 0


def test_a_press_behind_one_that_got_no_answer_is_never_sent() -> None:
    assert _run("lateSteer") == ["pause"]


def test_a_poll_that_finds_the_session_gone_asks_before_leaving_unsaved_edits() -> None:
    out = _run("unsavedEdits")
    password = "You must change your password before continuing."
    assert out["redirect"] == {"href": "", "asked": [password], "asksOn": 0}
    assert out["signedOut"] == {"href": "", "asked": ["Your session has expired."], "asksOn": 0}
    assert out["signedOutLeave"]["href"].startswith("/login")
    assert out["signedOutSaved"]["href"].startswith("/login")
    assert out["signedOutSaved"]["asked"] == []


def test_on_the_page_a_read_is_sent_to_the_remote_never_reloads_it_and_stops_asking() -> None:
    out = _run("onTheWayPage")
    assert out["/force-password-change"] == {"went": "", "reads": 1}
    assert out["/login"] == {"went": "", "reads": 1}


def test_opening_a_tv_while_mediaman_does_not_answer_blames_that_not_the_tv() -> None:
    (toast,) = _run("phoneOffline")["toasts"]
    assert "TV" not in toast
    assert "mediaman didn’t answer" in toast


def test_nothing_is_asked_for_after_signing_out() -> None:
    assert _run("signedOut") == 0


def test_the_next_episode_is_offered_without_taking_the_focus_and_starts_once() -> None:
    out = _run("upnext")
    assert out["card"] == "Next episode in 8 s"
    # Play now is the main one, as waiting is: Not now is beside it.
    assert out["acts"] == [["Play now", True], ["Pause", False], ["Not now", False]]
    assert out["line"] == "S1 E5 · Windfall. Starts by itself on Living room."
    assert out["focusKept"] is True
    assert out["status"] is True
    assert out["sent"] == [{"kind": "next", "play_id": "p1"}]


def test_pause_on_the_countdown_card_holds_it_and_leaves_the_way_to_go_on() -> None:
    out = _run("holdUpnext")
    assert out["counting"][:3] == ["Play now", "Pause", "Not now"]
    assert (out["held"], out["when"], out["focus"]) == ("Next episode", False, "Play now")
    assert out["acts"][:2] == ["Play now", "Not now"]
    assert [c["kind"] for c in out["sent"]] == ["pause", "next"]


def test_pause_on_a_chromecast_s_countdown_holds_it() -> None:
    out = _run("castHold")
    assert (out["card"], out["did"]) == ("Next episode", ["pause"])
    assert out["acts"][:2] == ["Play now", "Not now"]


def test_a_chromecast_that_ends_before_a_missing_episode_says_which() -> None:
    out = _run("castEndsAtGap")
    assert (out["card"], out["line"]) == ("Finished", "Episode 5 isn’t here.")


def test_still_watching_is_answered_from_the_remote() -> None:
    out = _run("still")
    assert out["card"] == "Still watching?"
    assert (
        out["line"]
        == "Living room paused at the end of The Grafting Knife. It stops by itself in 9 minutes and keeps your place."
    )
    assert out["focus"] == "Continue"
    assert out["sent"] == [{"kind": "next", "play_id": "p1"}]


def test_the_subtitle_menu_takes_the_focus_gives_it_back_and_sends_the_track() -> None:
    out = _run("subtitles")
    assert out["focus"].startswith("Off")
    # The seek row, the middle, play, quality and next: none is reached under the chooser.
    assert out["under"] == [True] * 5
    assert out["polled"] == {"reads": True, "under": [True] * 5}
    assert out["after"] == [False] * 5
    assert out["escape"] == {"menu": False, "open": True, "focus": "subtitles"}
    assert out["sent"] == [{"kind": "subtitles", "subtitle": "11", "play_id": "p1"}]


def test_back_closes_an_open_menu_then_the_remote_and_the_page_hears_of_neither() -> None:
    out = _run("back")
    assert out["out"] == [
        {"at": 2, "entries": 3, "open": True, "menu": True},
        {"at": 1, "entries": 3, "open": True, "menu": False},
        {"at": 0, "entries": 3, "open": False, "menu": False},
    ]
    assert out["page"] == []
    assert out["mark"] == {"id": "a"}


def test_back_closes_audio_and_subtitles_before_the_remote() -> None:
    out = _run("backChooser")
    # Back, then Escape, then the remote's own close button, each with the chooser open
    assert [(t["at"], t["open"], t["chooser"]) for t in out["out"]] == [
        (2, True, True),
        (1, True, False),
        (1, True, False),
        (0, False, False),
    ]
    assert out["page"] == []


def test_the_phone_warns_of_a_restart_only_where_a_change_makes_one() -> None:
    all_text, two_audio, a_picture_subtitle = _run("restartSaid")
    assert "restarts" not in all_text
    assert "Another audio track restarts the picture" in two_audio
    assert "The picture restarts" in a_picture_subtitle


def test_closing_by_a_button_steps_back_out_of_its_own_entries() -> None:
    out = _run("closedOtherwise")
    # a chosen row, a menu another episode closed, a remote opened again before the step was made
    assert [(t["at"], t["open"], t["menu"]) for t in out["out"]] == [
        (1, True, False),
        (1, True, False),
        (1, True, False),
        (0, False, False),
    ]
    assert out["page"] == []


def test_forward_opens_the_remote_again_and_steps_back_where_nothing_plays() -> None:
    out = _run("forward")
    assert [(t["at"], t["open"]) for t in out["out"]] == [(1, True), (0, False)]
    assert out["page"] == []


def test_the_pages_own_entries_stay_its_own() -> None:
    out = _run("otherEntries")
    assert out["own"] == [0]
    assert out["both"] == [0, 0]
    assert (out["trail"]["at"], out["trail"]["open"]) == (0, False)


def test_a_reload_with_the_remote_open_leads_to_the_page_it_was_opened_on() -> None:
    out = _run("reloaded")
    assert out == {"at": 0, "open": False, "bar": True, "page": []}


def test_closed_opened_and_closed_in_one_breath_it_steps_back_once() -> None:
    assert _run("hasty") == {"at": 1, "open": False}


def test_bringing_it_here_puts_the_player_in_the_place_of_the_remotes_entry() -> None:
    out = _run("bringTrail")
    assert out == {"left": 2, "replaced": True, "href": "/watch/play/9001?resume=1"}


def test_a_tv_that_is_not_answering_stands_still_and_takes_no_presses() -> None:
    assert _run("stands") == {"stands": True, "sent": 0, "inert": True}


def test_a_request_that_never_ends_is_said_stops_the_clock_and_is_asked_again() -> None:
    out = _run("hang")
    assert out == {
        "card": None,
        "short": USUAL_HINT,
        "stands": True,
        "line": "Can’t reach mediaman. As it was 2 min ago.",
        "back": USUAL_HINT,
    }


def test_an_answer_cut_off_in_its_body_takes_nothing_away() -> None:
    assert _run("cutOff") == {"bar": [True, True], "open": True, "card": None}


def test_at_the_end_what_follows_is_offered_and_never_the_last_second_again() -> None:
    out = _run("atTheEnd")
    on = [{"rating_key": "9002", "position_s": 0, "autoplay": True, "quality": "auto"}]
    for case, label in (
        ("still", "Continue watching"),
        ("lost", "Play next episode"),
        ("unseen", "Play next episode"),
    ):
        assert out[case]["labels"] == [label, "Watch here", "Close"], case
        assert out[case]["sent"] == on, case
        assert out[case]["href"] == "/watch/play/9002?resume=1", case
    for case in ("none", "unknown"):
        assert out[case] == {"labels": ["Close"], "sent": [], "open": False}, case


def test_a_play_lost_midway_goes_on_from_its_place() -> None:
    assert _run("midway") == [
        {"rating_key": "9001", "position_s": 1268, "autoplay": True, "quality": "auto"}
    ]


def test_a_lost_tv_leaves_the_way_to_another_that_plays() -> None:
    out = _run("lostOfTwo")
    assert out["says"][0].startswith("Stopped on Living room")
    assert out["other"] == "TV 1/2"
    assert out["asks"] == 3
    assert out["says"][1:] == ["Bedroom TV", "Bedroom TV"]


def test_a_dismissed_tv_gives_the_bar_to_another_that_plays() -> None:
    out = _run("dismissedOfTwo")
    assert out["live"] == "Bedroom TV"
    assert out["ended"] == {"shown": True, "says": "Bedroom TV"}


def test_a_tv_that_starts_after_another_was_lost_is_found_on_looking_again() -> None:
    assert _run("anotherStarts") == {"before": False, "after": True}


def test_a_tv_lost_under_the_open_remote_still_finds_another_that_began_meanwhile() -> None:
    assert _run("beganMeanwhile") == "TV 1/2"


def test_a_play_button_draws_its_ring_or_its_icon_and_the_cards_its_ring_round_it() -> None:
    out = _run("waiting")
    # The bar's small button gives way to its ring; the card's keeps its icon inside the ring.
    assert out["waits"] == [["player-btn-ring"], ["ico", "player-btn-ring"]]
    assert out["plays"] == [["ico"], ["ico"]]


def test_what_closes_leaves_with_motion_out_of_reach_and_at_once_under_reduced_motion() -> None:
    out = _run("leaves")
    gone = ["gone"] * 3
    asks = ["gone", "gone", "there"]
    assert out["moves"]["menu"] == [["leaving", "leaving", "gone"], True, gone, "there"]
    assert out["moves"]["card"] == [
        asks,
        ["gone", "gone", "leaving"],
        True,
        asks,
        False,
    ]
    # Under reduced motion the menu has gone within its short fade, as the card at once.
    assert out["still"]["menu"] == out["moves"]["menu"]
    assert out["still"]["card"][1] == gone


def test_still_watching_draws_the_play_icon_as_what_is_paused_does() -> None:
    assert _run("stillIcon") == ["#i-play", "#i-play"]


def test_a_tv_that_is_gone_keeps_the_options_it_had() -> None:
    before, after, hint = _run("takenOptions")
    assert before == [True, True, True, "480p", "#i-pause"]
    assert after == [True, True, True, "480p", "#i-play"]
    assert "21:08" in hint


def test_at_the_end_the_focus_goes_to_play_again() -> None:
    assert set(_run("endFocus").values()) == {"Play again"}


def test_up_next_stands_over_the_controls_and_says_whether_the_tv_goes_on_by_itself() -> None:
    counted, waits = _run("upnextHint")
    assert "Starts by itself" in counted[0]
    assert "Starts by itself" not in waits[0]
    # In the place of the controls, at their height, as is what asks.
    assert counted[1:] == waits[1:] == [True, True]


def test_closed_by_a_mouse_that_gives_no_focus_the_bar_has_it() -> None:
    assert _run("mouseClose") == [True, True]


def test_a_tv_the_person_drops_leaves_the_bar_quietly_and_the_others_stay() -> None:
    out = _run("ownUnpair")
    assert out[:2] == ["Bedroom TV"] * 2
    assert out[2].startswith("Stopped on Bedroom TV")
    assert out[3:] == [False, 0]


def test_a_takeover_of_a_tv_which_stays_listed_is_said() -> None:
    bar, card = _run("listedTaken")
    assert bar.startswith("Stopped on Living room")
    assert card == "Someone else is using Living room"


def test_a_paired_tv_says_why_it_stopped_in_words_of_pairing_and_of_its_browser() -> None:
    assert _run("pairedWords") == {
        "taken": "Someone else is using Living room. They paired it, and yours stopped at 20:00.",
        "unpaired": "Living room was unpaired. It was unpaired in Settings, or in your Profile, "
        "or on the TV. To use it again, pair it.",
        "signed_out": "Living room stopped. You signed out everywhere, which ends what plays on a TV.",
        "lost": "Living room stopped answering. It was off or away for 2 minutes, so it stopped. "
        "Your place is saved at 20:00.",
        "live": "Living room isn’t answering · 0:20",
        "off": "! The TV isn’t answering. Check it still shows mediaman.",
    }


def test_the_bar_says_that_mediaman_is_out_of_reach_and_offers_nothing_it_cannot_do() -> None:
    out = _run("barOffline")
    assert out["says"] == ["Living room", "Can’t reach mediaman"]
    assert out["down"] == []
    assert out["back"] == "Living room"
    assert out["up"] == ["[data-mini-play]", "[data-mini-back]", "[data-mini-fwd]"]


def test_a_restart_of_mediaman_is_said_with_the_place_and_a_way_to_go_on_from_it() -> None:
    out = _run("restarted")
    said = "Your place in Glass Orchard is kept."
    assert out["card"] == ["mediaman restarted", said]
    assert out["sent"][0]["rating_key"] == "9001"
    # Where it was, run on for as long as the TV was last heard of.
    assert 1276 < out["sent"][0]["position_s"] < 1280
    assert out["bar"] is False
    assert out["toasts"] == ["mediaman restarted. " + said]
    assert out["same"] == []
    assert out["both"].startswith("Stopped on")


@pytest.fixture(scope="module")
def restart_resumes():
    return _run("restartResumes")


@pytest.mark.parametrize("where", ["open1000", "bar1000"])
def test_a_tv_that_picks_itself_up_after_a_restart_is_shown_carrying_on_and_never_said_stopped(
    restart_resumes, where
) -> None:
    out = restart_resumes[where]
    assert out["held"]["card"] is None and out["waited"]["card"] is None
    assert out["toasts"] == []
    assert out["card"] is None
    assert out["bar"] == {"shown": True, "says": "Living room"}
    assert out["sent"] == []


@pytest.mark.parametrize("where", ["open60000", "bar60000"])
def test_a_restart_the_tv_is_slow_to_pick_up_is_said_and_then_followed_as_it_plays_again(
    restart_resumes, where
) -> None:
    out = restart_resumes[where]
    assert out["held"]["card"] is None
    if where == "open60000":
        assert out["waited"]["card"] == "mediaman restarted"
        assert out["playShown"] is True
        assert out["at"] == "23:20"
    else:
        assert out["waited"]["toasts"] == [
            "mediaman restarted. Your place in Glass Orchard is kept."
        ]
    # It plays from where the TV went on: nothing is started over it from an older place.
    assert out["card"] is None
    assert out["bar"] == {"shown": True, "says": "Living room"}
    assert out["sent"] == []


def test_an_idle_tv_opened_after_a_restart_on_another_is_not_watched_every_second() -> None:
    out = _run("restartThenIdle")
    assert out["card"] == "mediaman restarted"
    assert out["reads"] < 5


@pytest.mark.parametrize(("why", "status"), [("lost", "410"), ("not_playing", "409")])
def test_a_press_refused_while_a_restart_is_held_keeps_holding_and_then_says_restarted(
    why, status
) -> None:
    out = _run("restartRefused", why, status)
    assert out["held"] == {"card": None, "bar": "Living room", "toasts": []}
    assert out["card"] == "mediaman restarted"
    assert out["toasts"] == []


def test_a_press_refused_as_not_yours_while_a_restart_is_held_does_not_say_restarted() -> None:
    out = _run("restartNotYours")
    assert out["at"]["card"] != "mediaman restarted" and out["at"]["bar"]["shown"] is False
    assert out["card"] != "mediaman restarted"


def test_stop_pressed_while_a_restart_is_held_stops_the_tv_once_it_picks_itself_up() -> None:
    out = _run("restartStopped", "same")
    assert out["held"]["bar"] is False and out["held"]["card"] is None
    # No Undo: the restart forgot the play, so the server could not give it back.
    assert out["held"]["undos"] == 0
    assert out["sent"][1:] == [{"kind": "stop", "play_id": "r1"}]
    assert out["plays"] is None
    assert out["bar"]["shown"] is False and out["card"] is None
    assert len(out["toasts"]) == 1


def test_a_stop_held_through_a_restart_leaves_alone_another_title_started_since() -> None:
    out = _run("restartStopped", "other")
    assert out["sent"] == [{"kind": "stop", "play_id": "p1"}]
    assert out["plays"] == "r1"


def test_a_stop_held_through_a_restart_stops_polling_and_leaves_a_later_start_alone() -> None:
    out = _run("restartStoppedNeverPickedUp")
    assert out["reads"] == 0
    assert out["sent"] == [{"kind": "stop", "play_id": "p1"}]
    assert out["plays"] == "f1"


def test_a_title_started_again_soon_after_the_hold_of_a_stop_is_left_to_play() -> None:
    out = _run("restartStoppedNeverPickedUp", "soon")
    assert out["sent"] == [{"kind": "stop", "play_id": "p1"}]
    assert out["plays"] == "f1"


def test_a_stop_refused_as_stale_during_a_restart_shows_what_plays_and_says_no_stop() -> None:
    out = _run("restartStopStale")
    assert out["sent"] == [{"kind": "stop", "play_id": "p1"}]
    assert not any("Stopped" in t for t in map(str, out["toasts"]))
    assert out["open"] is True
    assert out["title"] == "Other Shore"


def test_continue_watching_after_a_restart_follows_a_tv_that_picked_itself_up() -> None:
    out = _run("restartedPickedUp")
    assert out["card"] == "mediaman restarted"
    assert out["after"] is None
    assert out["sent"] == []
    assert out["at"] == "23:20"


def test_continue_watching_after_a_restart_keeps_autoplay_and_subtitles_as_they_were() -> None:
    out = _run("restartedAgain")
    assert out["autoplay"] is False
    assert out["subtitle"] == "off"


def test_a_pressed_round_button_comes_back_once_its_ring_has_spread() -> None:
    assert _run("pressReturns") == {"down": True, "after": False}


def test_a_remote_opened_at_the_end_begins_on_play_again() -> None:
    assert _run("openEnded") == [["Play again"], ["Pause"]]


def test_what_was_announced_of_a_card_goes_with_it() -> None:
    assert _run("statusCleared") == {"said": True, "left": ""}


def test_with_two_tvs_the_bar_goes_to_the_other_and_steers_that_one() -> None:
    out = _run("two")
    assert out["says"] == ["Living room", "Bedroom TV"]
    assert out["to"] == "/api/tvs/8/commands"
    assert out["stays"].endswith("Bedroom TV")


def test_a_chromecast_has_the_bar_and_the_remote_of_what_it_can_do_without_a_request() -> None:
    out = _run("cast")
    assert out["bar"] == {"shown": True, "says": "Den"}
    assert out["title"] == "Glass Orchard · S1 E4"
    assert out["asks"] == 0
    assert out["subtitle"] == "S1 · E4 · The Grafting Knife"
    # all of the remote's controls
    assert out["shown"] == 13
    assert out["nextName"] == "Next episode, S1 · E5 — Windfall"
    assert out["paused"] == "Paused on Den"
    assert out["byItsOwnRemote"] == "Den"
    assert (out["at"], out["follows"]) == ("21:00", "21:40")
    assert (out["quality"], out["next"]) == ("720p", "S1 · E5 · The Grafting Knife")
    assert out["did"] == [
        "pause",
        ["seek", 1260],
        ["volume", 0.7],
        ["mute", True],
        ["start", {"subtitle": "11"}],
        ["start", {"quality": "medium"}],
        ["start", {"next": True}],
    ]
    assert out["sent"] == []
    # A film with no volume of its own and no quality to choose: no row of either, nor chapters.
    # A Chromecast's play that has no quality offers none: no Quality pill.
    assert (
        out["least"]
        == '[data-volume],[data-mute],[data-menu="chapters"],[data-av],[data-menu="quality"],[data-vol]'
    )
    assert out["more"] is None


def test_of_a_series_on_a_chromecast_no_more_is_promised_than_the_episode() -> None:
    out = _run("cast")
    assert out["hint"] == "You can lock this laptop. Keep this tab open for the next episode."
    assert out["filmHint"] == "You can lock this laptop. The TV carries on."
    # Said by the first remote only.
    assert out["film"] == ""


def test_a_press_on_pause_does_not_start_a_chromecast_its_own_remote_has_paused() -> None:
    assert _run("castRaced") == {"did": [], "says": "Paused on Den"}


def test_a_refused_change_on_a_chromecast_is_said_and_leaves_what_plays() -> None:
    out = _run("castRefused")
    assert len(out["toasts"]) == 1
    assert "three screens" in out["toasts"][0]
    assert (out["on"], out["quality"]) == ("Den", "Automatic")


def test_the_remote_says_which_episode_is_missing_before_the_next() -> None:
    assert _run("missingEpisode") == "Episode 4 isn’t here."


def test_the_next_episode_on_a_chromecast_is_offered_and_the_question_after_three() -> None:
    out = _run("castUpnext")
    assert (out["card"], out["line"]) == (
        "Next episode in 8 s",
        "S1 · E5 — Windfall. Starts by itself on Den.",
    )
    assert out["waits"] == "Finished"
    assert out["playing"] == "Den"
    assert out["still"] == ["Still watching?", True, True]
    assert out["did"] == ["cancel", ["start", {"next": True}]]


def test_a_chromecast_is_stopped_and_brought_here_from_the_remote() -> None:
    out = _run("castStop")
    assert out["bar"] is False
    assert out["toasts"] == ["Stopped. Your place is saved at 20:00."]
    # Its session is let go of with the stop: nothing is offered back.
    assert out["undos"] == 0
    assert out["did"] == [["stop"], ["stop"]]
    assert out["href"] == "/watch/play/9001?resume=1"
    assert out["said"] == []
    assert out["unsaved"] == ["Stopped. Your place couldn’t be saved."]


def test_a_stop_that_takes_long_leaves_the_remote_on_what_is_being_stopped() -> None:
    out = _run("castStopSlow")
    assert (out["on"], out["dead"], out["open"]) == ("Den", True, True)
    assert out["after"] == [False, "Living room"]
    assert (out["sent"], out["did"], len(out["toasts"])) == ([], ["stop"], 1)


def test_a_lost_chromecast_may_come_back_and_past_that_is_offered_here() -> None:
    out = _run("castLost")
    # Chrome looks for it meanwhile, with nothing to try again: the line and the bar say so until
    # it is found.
    assert (out["card"], out["line"], out["retry"], out["dead"]) == (
        None,
        "Reconnecting to Den…",
        False,
        True,
    )
    assert out["back"] is None
    assert out["bar"] == ["Reconnecting to Den…", "Den"]
    title, line, acts = out["over"]
    assert title == "Den went off the network"
    assert "21:08" in line
    assert acts == ["Watch here", "Close"]
    assert out["hidden"] == {"shown": True, "says": "Stopped on Den · tap to see why"}
    assert out["dismissed"] == [False, True]


def test_a_chromecast_that_ended_is_said_and_one_another_tab_follows_is_not() -> None:
    out = _run("castOver")
    shut = {"open": False, "bar": False, "card": None}
    assert out["ended"] == {**shut, "toasts": ["Nothing is playing on Den now."]}
    assert out["stopped"] == {**shut, "toasts": ["Stopped."]}
    assert (out["taken"]["open"], out["taken"]["card"]) == (True, "Den plays something else")
    assert out["elsewhere"] == {**shut, "toasts": []}


def test_a_chromecast_is_found_later_beside_a_tv_and_with_mediaman_out_of_reach() -> None:
    out = _run("castBeside")
    assert out["late"] == [False, {"shown": True, "says": "Den"}]
    assert out["says"] == ["Living room", "Den", "Den"]
    assert out["after"] == ["Living room"] * 2 + ["Den"] * 4
    assert out["did"] == ["pause"]
    assert out["alone"] is False


def test_play_on_in_the_remote_moves_what_plays_to_another_tv_or_here() -> None:
    out = _run("playOn")
    assert out["shown"] == [False, True]
    assert (out["on"], out["at"]) == ("tv-7", 1200)
    assert out["what"] == {
        "quality": "auto",
        "autoplay": True,
        "asked_s": 0,
        "rating_key": "9001",
        "position_s": 1200,
    }
    # the TV that gives it up says nothing of it meanwhile
    assert out["between"] == [None, True]
    assert out["moved"] == "Bedroom TV"
    assert out["failed"] == [False, False]
    assert out["cast"] == ["cast", False]
    assert out["fromCast"] == [["stop"], "Bedroom TV"]
    assert out["toCast"] == ["Den", []]
    assert out["unpressed"] == 0
    assert out["failedThenStopped"] == 1
    assert out["besideMove"] == "Living room"
    assert out["without"] is True
    assert out["here"] == "/watch/play/9001?resume=1"
    here = "/watch/play/9001?resume=1"
    assert out["calledOff"] == [[1, "stop", here], [1, "", here]]
    assert out["said"] == ["Stopped. Your place is saved at 20:00."]
    assert out["upnext"] == ["9002", 0]
    # Moved with no subtitle showing, the server picks the person's own again: "off" would be
    # kept on to the next episodes and hide their signs and songs.
    assert out["subtitleShown"] == "11"


@cache
def _called_off() -> dict:
    return _run("calledOff")


START, STOP_NEW, STOP_OLD = "tvs/8/play", "tvs/8/commands stop p8", "tvs/7/commands stop p1"


def test_what_is_called_off_is_stopped_before_the_page_is_left() -> None:
    out = _called_off()
    assert out["stopSent"] == [START, STOP_NEW]
    assert out["unanswered"] == [START, STOP_NEW, STOP_OLD, "go"]


def test_what_the_new_tv_took_before_the_page_heard_is_brought_here_the_same() -> None:
    assert _called_off()["given"] == [START, STOP_NEW, STOP_OLD, "go"]


def test_a_start_refused_as_it_is_called_off_is_waited_for_no_longer_and_not_said() -> None:
    assert _called_off()["refused"] == [[START, STOP_OLD, "go"], []]


def test_a_start_that_is_not_answered_is_waited_for_ten_seconds() -> None:
    before, after = _called_off()["limit"]
    assert before == [START]
    assert after == [START, STOP_OLD, "go"]


def test_a_chromecast_that_is_starting_is_waited_for_once_it_is_chosen() -> None:
    out = _called_off()
    waiting, over = out["cast"]
    # Its stream is asked for while the title's page is read, and stopped as it is called off.
    assert waiting == ["cast/stream"]
    assert over == ["cast/stream", "watch/stream/c1/stop", STOP_OLD, "go"]
    assert out["unchosen"] == [STOP_OLD, "go"]


def test_the_remote_says_it_waits_and_takes_no_second_press() -> None:
    assert _called_off()["waits"] == {
        "did": [START],
        "says": "Stopping the TV that was starting.",
        "ring": True,
        "dead": [True, True],
        "focus": True,
        "bar": "Bringing it here",
        "sheets": 0,
    }


def test_a_titles_button_says_whether_a_tv_plays_it() -> None:
    assert _run("paintsTitles") == [
        [True, "Playing on a TV", False, True],
        [False, "Play on a TV", False, False],
    ]


def test_a_tv_that_cannot_set_its_volume_gets_words_and_no_slider() -> None:
    assert _run("noVolume") == {"slider": False, "words": True}


def test_the_remote_opens_on_a_tv_given_whole_or_by_id() -> None:
    out = _run("opens")
    assert out["given"] == {"open": True, "on": "Starting on Playroom…"}
    assert out["byId"] is True


@pytest.mark.parametrize("node_id", ["tv-mini", "tv-remote"])
def test_both_are_hidden_until_something_plays(node_id: str) -> None:
    tag = _template().split(f'id="{node_id}"')[1].split(">")[0]
    assert tag.endswith(" hidden")


def test_cancel_comes_before_taking_a_tv_from_someone() -> None:
    got = _run("takeOrder")
    assert (got["busy"], got["pair"]) == (["unsay", "take"], ["unsay", "take"])


def test_a_pairing_that_would_take_a_tv_from_someone_starts_on_cancel() -> None:
    assert _run("takeOrder")["focus"] == "unsay"


def test_the_page_says_while_the_bar_and_the_remote_show_and_while_the_bar_goes() -> None:
    # the styles that make room for them read these, not the page itself
    assert _run("pageMarks") == {
        "shown": ["has-tv-mini"],
        "open": ["has-tv-mini", "has-tv-rem"],
        "closing": ["has-tv-mini", "has-tv-rem"],
        "closed": ["has-tv-mini"],
        "stopping": ["has-tv-mini", "is-tv-mini-leaving"],
        "stopped": [],
    }


def test_playing_over_a_film_of_someone_the_tv_is_shared_with_asks_by_name() -> None:
    out = _run("takeNamed")
    assert "maren is watching Dune" in out["said"] and "Their place is kept" in out["said"]
    assert (out["take"], out["primary"]) == ("Play mine instead", True)
    # Those who watch it together are named as one.
    assert "maren and tobias are watching Dune" in _run("takeNamed", "tobias")["said"]
    assert "maren and 2 others are watching Dune" in _run("takeNamed", "tobias,ines")["said"]


def test_a_phone_sent_on_to_a_page_closes_the_remote_with_motion_and_goes_there() -> None:
    out = _run("sentAway")
    away = {
        "leaving": True,
        "before": "",
        "href": "/force-password-change",
        "hidden": True,
        "toasts": [],
        "asksOn": 0,
    }
    assert out["redirect"] == away
    assert out["redirectStill"] == away
    assert out["refused"] == away
    assert out["signedOut"] == {**away, "href": "/login?out=expired&next=%2Fwatch%3Fq%3D1"}
    # A path that would read as another host is not kept for after signing in.
    assert out["signedOutOddPath"]["href"] == "/login?out=expired"


def test_nothing_playing_said_while_the_remote_closes_waits_until_it_has_gone() -> None:
    out = _run("reopenedClosing")
    said = ["Nothing is playing on Living room now."]
    assert out["moves"] == {"early": 0, "toasts": said, "over": [False]}
    assert out["still"] == {"early": 0, "toasts": said, "over": [False]}


def test_audio_picked_on_the_remote_plays_on_the_tv_and_is_then_kept() -> None:
    out = _run("tracksTv")
    assert out["label"] == "English"
    assert out["foot"].startswith("Changes play on Living room.")
    assert out["kept"] == [["PUT", "/api/watch/tracks/9001", {"audio": "62"}]]
    # Kept once it plays: a restart of mediaman between the two never leaves it kept unplayed.
    assert out["order"] == ["POST command", "PUT kept"]
    # Not subtitles "off", which would go on to the next episodes and hide their signs and songs.
    assert out["sent"] == [{"kind": "subtitles", "subtitle": None, "audio": "62", "play_id": "p1"}]
    assert out["toasts"] == ["Deutsch audio on Living room."]


@pytest.mark.parametrize("scenario", ["tracksKeepSubtitle", "tracksDropSubtitle"])
def test_audio_picked_while_subtitles_show_leaves_the_subtitles_to_the_persons_choice(
    scenario: str,
) -> None:
    # The server picks the person's subtitles for the audio named, as it would once it is kept.
    out = _run(scenario)
    assert out["sent"] == [{"kind": "subtitles", "subtitle": None, "audio": "62", "play_id": "p1"}]


def test_audio_picked_for_a_chromecast_is_asked_of_its_next_stream() -> None:
    out = _run("tracksCast")
    assert out["did"] == [["start", {"subtitle": None, "audio": "62"}]]
    assert out["toasts"] == ["Deutsch audio on Den."]


def test_subtitles_picked_on_the_remote_play_on_the_tv_and_are_then_kept() -> None:
    out = _run("tracksSubtitleTv")
    assert out["sent"] == [{"kind": "subtitles", "subtitle": "11", "play_id": "p1"}]
    assert out["order"] == ["POST command", "PUT kept"]
    assert out["kept"] == [{"subtitle": "11"}]


def test_audio_the_tv_cannot_play_is_never_kept() -> None:
    out = _run("tracksRefused")["track_unavailable"]
    assert out["kept"] == []
    assert "! Couldn’t change the audio. Staying on English." in out["toasts"]


def test_audio_kept_when_the_tv_fails_for_another_reason_stays_kept() -> None:
    out = _run("tracksRefused")["tv_off"]
    assert out["kept"] == [["PUT", "/api/watch/tracks/9001", {"audio": "62"}]]
    assert out["toasts"] == ["! The TV isn’t answering. Check it still shows mediaman."]


def test_subtitles_the_tv_cannot_play_are_never_kept_whatever_was_kept_before() -> None:
    out = _run("tracksRefused")
    # Nothing was kept, so nothing is put back: a kept choice of any kind stays as it was.
    for kept in ("audioKept", "offKept", "onKept", "unknown"):
        assert out[kept] == [], kept


def test_a_choice_kept_for_the_title_can_go_back_to_the_defaults_from_the_remote() -> None:
    out = _run("tracksDefaults")
    for on in ("tv", "cast"):
        assert "Your default" in out[on]["tag"]
        assert out[on]["foot"].endswith("Use my defaults")
        assert out[on]["kept"] == [["DELETE", "/api/watch/tracks/9001"]]
    assert out["tv"]["sent"] == [{"kind": "subtitles", "subtitle": None, "play_id": "p1"}]
    assert out["cast"]["did"] == [["start", {"subtitle": None, "audio": "61"}]]
    assert out["tv"]["toasts"][-1] == "Back to your defaults: English."


def test_defaults_the_tv_cannot_play_put_back_the_choice_kept_before() -> None:
    choice = {
        "rating_key": "9001",
        "subtitle": "on",
        "subtitle_id": "11",
        "subtitle_lang": "en",
        "subtitle_forced": False,
        "subtitle_hearing_impaired": False,
    }
    assert _run("tracksDefaultsRefused") == [
        ["DELETE", None],
        ["PUT", {"audio": "62", "subtitle_choice": choice}],
    ]


def test_signs_and_songs_are_capitalised_only_where_a_sentence_begins() -> None:
    assert _run("saidSigns") == [
        "Back to your defaults: English, signs & songs only.",
        "Signs & songs only. Kept for Glass Orchard.",
    ]


def test_a_file_plex_cannot_play_is_said_with_no_try_again_unlike_an_outage() -> None:
    out = _run("failed")
    assert "Dolby Vision picture" in out["unplayable_dolby_vision_5"]["line"]
    assert "Try again" not in out["unplayable_dolby_vision_5"]["labels"]
    assert "Try again" in out["unreachable"]["labels"]


def test_a_file_plex_has_under_another_title_is_said_with_no_try_again() -> None:
    card, sheet = _run("failed")["another_title"], _run("sheetRefused")["another_title"]
    says = "Plex has this file under the wrong title. An admin can put it right in Plex with Fix Match."
    assert says in card["line"] and says in sheet
    assert "Try again" not in sheet
    # Here it would be refused as it was there.
    assert (card["labels"], card["bring"]) == ([], False)
    assert _run("failed")["unreachable"]["bring"] is True
    # Not as if another screen would play it, nor as if nothing had come of the press.
    assert card["title"] == card["bar"] == "Wrong title in Plex"
    assert "Wrong title in Plex" in sheet and "Nothing changed here" not in sheet


def test_an_admin_is_told_what_to_do_about_a_wrong_title_themselves() -> None:
    out = _run("wrongTitleAdmin")
    for said in (out["card"], out["sheet"]):
        assert "Put it right in Plex with Fix Match" in said and "An admin" not in said
    # A TV that could not play a title is not said to be playing it.
    assert out["row"].startswith("Couldn’t play ")


def test_a_stream_the_tv_gave_up_on_as_it_stopped_coming_is_said_so_not_called_the_tvs() -> None:
    out = _run("failed")
    assert out["cut_off"]["title"] == "This stopped coming to Living room"
    assert out["cut_off"]["line"].startswith("mediaman couldn’t get the rest of it from Plex.")
    assert out["not_coming"]["title"] == "This didn’t start on Living room"
    assert out["not_coming"]["line"].startswith("mediaman couldn’t get it from Plex.")
    assert "Try again" in out["cut_off"]["labels"] and "Try again" in out["not_coming"]["labels"]
    assert out["tv"]["title"] == "This can’t play on Living room"
    assert out["tv"]["line"].startswith("The TV couldn’t open the picture.")


def test_tracks_the_tv_cannot_play_are_said_as_audio_or_subtitles() -> None:
    assert _run("failed")["track_unavailable"]["line"].startswith(
        "Plex can’t play the audio or subtitles chosen."
    )
    assert "audio or subtitles" in _run("refusedAMoment", "track_unavailable")["hint"]


def test_the_bar_and_status_line_say_a_stream_that_stopped_coming_as_its_card_does() -> None:
    out = _run("failed")
    assert out["cut_off"]["bar"] == "Stopped coming to Living room"
    assert out["cut_off"]["status"] == "Stopped coming to Living room"
    assert out["not_coming"]["bar"] == "Didn’t start on Living room"
    assert out["not_coming"]["status"] == "Didn’t start on Living room"
    assert out["tv"]["bar"] == "Can’t play on Living room"
    assert out["tv"]["status"] == "Couldn’t play on Living room"


def test_no_chromecast_answering_says_so_in_one_line_that_comes_in_once() -> None:
    out = _run("sheetNoCast")
    assert out["looking"] == ["Looking for TVs…", ""]
    assert out["none"] == ["No Chromecast found on this network", "is-new"]
    assert out["again"] == ["No Chromecast found on this network", ""]


def test_a_tv_that_cannot_start_a_file_plex_cannot_play_offers_no_try_again() -> None:
    out = _run("sheetRefused")
    assert "Dolby Vision picture can’t play on Bedroom" in out["unplayable_dolby_vision_5"]
    assert "Try again" not in out["unplayable_dolby_vision_5"]
    assert "Nothing changed here" not in out["unplayable_dolby_vision_5"]
    assert "Try again" in out["unreachable"]


# The bar's box and the card's, as the harness lays them out.
# The bar on a laptop (left 340, top 822, 760 x 62) as it stands in the card (450, 214, 540 x 670).
ON_BAR = {"top": "608px", "left": "-110px", "width": "760px", "height": "62px"}


def test_the_card_grows_out_of_the_bar_its_glass_alone_laid_out_as_it_goes() -> None:
    out = _run("grows")
    assert out["from"] == ON_BAR
    assert out["to"] == {"top": "0px", "left": "0px", "width": "540px", "height": "670px"}
    # The picture, title and line travel from the bar's; the bar itself fades as the card grows.
    for part in ("data-morph-art", "data-title", "player-seek-track", "data-veil"):
        assert part in out["moved"], part
    assert out["bar"] == [["1", "0"]]
    # The glass holds nothing, so its box can move; all else moves by transform and opacity alone.
    assert out["glass"] == ["height", "left", "opacity", "top", "width"]
    assert out["others"] == ["opacity", "transform"]


def test_a_closed_card_shrinks_into_the_bar_and_is_hidden_only_once_it_has() -> None:
    assert _run("shrinks") == {
        "to": ON_BAR,
        "shownMeanwhile": True,
        "focus": True,
        "hiddenAfter": True,
        "left": 0,
    }


def test_a_card_closed_as_it_opens_turns_round_from_where_it_is() -> None:
    assert _run("turnsRound") == {"from": "300px", "to": ON_BAR["top"]}


def test_with_less_motion_the_card_only_fades() -> None:
    out = _run("growsCalm")
    assert out["props"] == ["opacity"]
    assert {"data-veil", "data-glass"} <= set(out["moved"])
    assert "data-morph-art" not in out["moved"]


def test_on_the_player_with_no_bar_the_card_rises_from_the_foot() -> None:
    out = _run("rises")
    assert out["from"] == ["translateY(48px)"]
    # Its glass fades on its own, never under a fading sheet, where it would blur nothing.
    assert {"data-veil", "data-sheet", "data-glass", "data-hero"} <= set(out["moved"])


def test_a_tap_beside_the_card_closes_it_and_gives_the_bar_the_focus() -> None:
    assert _run("veil") == {"open": False, "focus": True}


def test_a_sheet_pulled_down_far_closes_and_a_short_pull_springs_back() -> None:
    out = _run("pulled")
    assert out["40"] == {"held": "translateY(40px)", "open": True, "from": ["translateY(40px)"]}
    assert out["160"]["open"] is False
    assert out["160"]["from"] == ["translateY(160px)"]
    # A mouse does not pull.
    assert out["mouse"] == {"held": "", "open": True, "from": []}


def test_a_press_begun_before_the_card_settled_stops_nothing_and_a_later_one_does() -> None:
    assert _run("doublePress") == {
        "early": [],
        "late": ["stop"],
        "at1s": ["stop"],
        "keyed": ["stop"],
    }


def test_a_slow_double_tap_on_the_bar_presses_nothing_on_the_card_it_opens() -> None:
    assert _run("slowDoubleTap") == {"early": [], "open": True, "late": ["stop"]}


def test_as_the_card_grows_a_tap_beside_it_closes_it_but_not_one_where_the_bar_stood() -> None:
    out = _run("tapBeside")
    assert out["onBar"] == {"growing": True, "open": True, "grown": True}
    assert out["beside"]["open"] is False


def test_a_card_closed_as_it_opens_is_measured_with_the_opening_stopped() -> None:
    assert _run("measuredStopped")[-1] == 0


def test_the_bar_leans_under_a_mouse_and_back_but_not_under_a_finger_nor_with_less_motion() -> None:
    out = _run("leans")
    # The glass swells; the words on it are drawn back to their size.
    assert out["mouse"] == {
        "to": ["scale(1.016, 1.08)"],
        "words": ["scale(0.984, 0.926)"],
        "back": ["none"],
    }
    for still in ("finger", "still", "noHover"):
        assert out[still] == {"to": [], "words": [], "back": []}, still


def test_opened_from_the_lean_the_bar_is_held_there_until_the_card_is_back_in_it() -> None:
    assert _run("heldBar") == {
        "held": "matrix(0.5, 0, 0, 0.5, 10, 20)",
        "still": "none",
        "leaning": 0,
        "closing": "matrix(0.5, 0, 0, 0.5, 10, 20)",
        "after": "",
    }


def test_the_glass_is_drawn_before_the_bar_goes_and_one_title_is_always_there() -> None:
    out = _run("spans")
    opening, closing = out["open"], out["close"]
    # Opening: the glass is whole before the bar starts to fade, and the bar's title goes along with
    # the card's as the card's comes, so the one fades into the other in one place.
    assert opening["glass"][1] <= opening["bar"][0]
    assert opening["barTravels"] == opening["travels"]
    assert opening["title"][0] == 0 and opening["title"][1] <= opening["bar"][1]
    # Closing: all is home, or nearly, before the bar comes back; the bar is back before the glass
    # goes, and the card's title goes as the bar's comes, so a title is always there.
    assert closing["barTravels"] == closing["travels"]
    assert closing["bar"][0] < closing["travels"][1] <= closing["glass"][1]
    assert closing["bar"][0] < closing["glass"][0]
    assert closing["bar"][0] < closing["title"][1] and closing["title"][0] < closing["bar"][1]
    film = _run("spans", "film")["close"]
    assert film["bar"][0] < film["title"][1] and film["title"][0] < film["bar"][1]


def test_the_rest_comes_in_row_by_row_from_the_foot_up_the_transport_soon_and_goes_first() -> None:
    out = _run("rows")
    opening, closing = out["open"], out["close"]
    starts = [row[0] for row in opening["rows"]]
    # The transport first, then up from the foot, each after the last, once the glass has begun.
    assert starts == sorted(set(starts))
    assert starts[0] >= opening["grows"][1] / 10
    # Play is all there within the first 40% of the glass's growing, about 200 ms.
    assert opening["rows"][0][1] <= opening["grows"][1] * 0.4
    # Each comes in to how the page draws it (here half-faint), never to full and then back.
    assert opening["drawn"] == "0.5"
    # Closing, every row is gone within the first eighth of the glass's going, long before it fades.
    assert all(row[1] <= closing["grows"][1] / 8 for row in closing["rows"])
    assert max(row[1] for row in closing["rows"]) < closing["glass"][0]


def test_a_click_with_no_press_before_it_acts_once_the_card_has_settled() -> None:
    assert _run("unpressed") == ["stop"]


def test_a_title_too_long_for_the_bar_s_room_does_not_travel_into_it() -> None:
    out = _run("longTitle")
    assert any(t.startswith("translate(") and "scale(" in t for t in out["short"])
    assert out["long"] == ["translateY(12px)"]


def test_closed_with_the_mouse_still_on_the_bar_the_bar_swells_again() -> None:
    out = _run("rearmed")
    assert out["still"] == ["scale(1.016, 1.08)"]
    assert out["gone"] == []


def test_a_card_that_follows_the_next_episode_leaves_no_old_countdown_in_the_status() -> None:
    out = _run("statusFollows")
    assert out["still"]["card"] == "Still watching?"
    assert out["failed"]["card"].startswith("This can’t play on")
    assert "Next episode" not in out["still"]["status"]
    assert "Next episode" not in out["failed"]["status"]


def test_the_remote_s_title_can_be_read_whole_where_it_is_cut_short() -> None:
    assert _run("titleWhole") == "A Very Long Title That Runs On and On Past Two Lines of the Card"


def test_a_chromecast_in_an_intro_is_offered_skip_and_its_own_count_can_be_cancelled():
    out = _run("castSkip")
    assert out["offered"] == "Skip intro"
    assert out["pressed"] == [["seek", 150]]
    assert out["counting"] == ["Skipping intro in 4 · Cancel", True]
    assert out["kept"] == ["Skip intro", ["keepSkip"]]


def test_the_search_box_stands_above_a_phone_s_keyboard_and_goes_back_with_it() -> None:
    out = _run("typeKeyboard")
    assert out["up"] == ["300px", True]
    # The page scrolled under the keyboard: what it covers is the same.
    assert out["scrolled"] == ["300px", True]
    assert out["down"] == ["0px", False]


KEPT = {"quality": "low", "autoplay": False, "subtitle": "off"}


def _left(over: str) -> list:
    return ["/api/tvs/7/play", {"rating_key": "9001", "position_s": 1200, **KEPT, "over": over}]


@pytest.mark.parametrize("how", ["previous", "previousKey"])
def test_the_previous_episode_starts_from_its_beginning_keeping_what_plays_and_undo_goes_back(
    how: str,
) -> None:
    out = _run("episodes")[how]
    assert out["posts"] == [["/api/tvs/7/play", {"rating_key": "9000", "position_s": 0, **KEPT}]]
    assert out["toasts"] == ["Previous: S1 E3 · Seeds"]
    assert out["undone"] == [_left("started1")]


@pytest.mark.parametrize("how", ["next", "nextKey"])
def test_the_next_episode_is_said_and_undo_plays_the_one_left_where_it_was(how: str) -> None:
    out = _run("episodes")[how]
    assert out["posts"] == [["/api/tvs/7/commands", {"kind": "next", "play_id": "p1"}]]
    assert out["toasts"] == ["Next: S1 E5 · Windfall"]
    assert out["undone"] == [_left("next1")]


def test_the_episodes_either_side_are_offered_only_where_there_is_one_to_start() -> None:
    out = _run("episodeButtons")
    assert out["both"]["prev"] == ["live", "Previous episode, S1 E3, Seeds"]
    assert out["both"]["next"] == ["live", "Next episode, S1 E5, Windfall"]
    # The first episode has none before; a film keeps their places with neither drawn.
    assert (out["first"]["prev"][0], out["first"]["sent"]) == ("dead", 0)
    assert (out["film"]["prev"][0], out["film"]["next"][0], out["film"]["sent"]) == (
        "away",
        "away",
        0,
    )
    # Someone else's show goes on as theirs: nothing is started over it from before.
    assert (out["theirs"]["prev"][0], out["theirs"]["sent"]) == ("dead", 0)
    # A stream that buffers can still be stepped from.
    assert (out["buffering"]["prev"][0], out["buffering"]["sent"]) == ("live", 1)


def test_the_previous_episode_on_a_chromecast_is_started_by_it_and_undo_goes_on_again() -> None:
    out = _run("castPrevious")
    assert out["label"] == "Previous episode, S1 E3, Seeds"
    assert out["did"] == [["start", {"previous": True}]]
    assert (out["toasts"], out["sent"]) == (["Previous: S1 E3 · Seeds"], [])
    # Undo goes back to the episode left, where it was left, not to its start.
    assert [(d[0], d[1].get("next"), round(d[1].get("position_s", 0))) for d in out["undone"]] == [
        ("start", True, 1200)
    ]


def test_undo_names_the_play_the_step_started_though_a_poll_overtook_its_answer() -> None:
    out = _run("undoOvertaken")
    assert out["polled"]
    assert out["offered"] == 1
    assert [body["over"] for _url, body in out["undone"]] == ["next1"]


def test_a_step_whose_answer_shows_no_new_play_is_offered_no_undo() -> None:
    assert _run("undoOfNothing") == {"toasts": [], "undos": 0}


def test_undo_of_a_step_does_nothing_but_say_so_where_something_else_plays_now() -> None:
    out = _run("undoAfterChange")
    assert out["tv"] == ["! Something else plays on the TV now."]
    assert out["cast"] == {"toasts": ["! Something else plays on the TV now."], "started": 0}


def test_skips_in_a_row_are_summed_over_the_bar_and_a_rest_starts_a_new_sum() -> None:
    out = _run("skipSum")
    assert out["forward"] == ["+1:30", True]
    assert out["back"] == ["−0:20", True]
    assert out["sent"] == [1290, 1270]


def test_m_mutes_the_tv_and_a_question_mark_opens_more_with_the_keys() -> None:
    assert _run("keys") == {"sent": ["mute"], "more": [True, "Keys", True]}


@pytest.mark.parametrize("which", ["quality", "chapters", "tracks"])
def test_a_second_tap_on_a_pill_does_nothing_to_the_row_its_card_grew_under(which) -> None:
    out = _run("pillTwice", which)
    assert out["second"] == 0
    assert out["later"] >= 1


def test_under_reduced_motion_a_pill_stays_under_its_fading_card() -> None:
    assert _run("pillUnder") == {"moving": False, "still": True}


def test_question_mark_opens_nothing_where_the_keys_button_is_not_shown() -> None:
    assert _run("keysTouch") == {"more": True, "card": False}


def test_only_the_first_remote_says_the_tv_carries_on_and_only_for_a_while() -> None:
    assert _run("hintOnce") == {
        "first": "You can lock this laptop. The TV carries on.",
        "after": USUAL_HINT,
        "again": USUAL_HINT,
    }


def test_a_finger_drawn_up_the_bar_opens_the_remote_but_not_from_its_buttons() -> None:
    assert _run("lift") == {"bar": [False, True], "button": [False, False]}


def test_a_dragged_bar_says_how_far_it_moves_from_where_it_was() -> None:
    # From 20:00 of 48:00, to its middle and then to 14:24.
    assert _run("dragBy") == ["+4:00", "−5:36"]


def test_chapters_are_cut_apart_on_the_bar_and_numbered_ones_say_where_they_stand() -> None:
    out = _run("chapterCuts")
    # None at the start or within 8px of the end, one of two 5px apart, and the two near the intro's
    # end and the credits' start on those edges.
    assert out["cuts"] == [42, 104, 500, 903]
    # On a phone's bar the one 10s before the intro's end is nearer it than the intro's start 50s
    # back, and takes that end, however near the two edges come.
    assert out["phone"] == [17, 42, 200, 361]
    assert out["narrow"] == [13, 31, 150, 271]
    assert out["line"] == "Chapter 4 of 7"
    # However long its name, the chapter keeps to one line over the bar.
    assert out["oneLine"] is True
    assert out["spoken"].endswith(", Chapter 4 of 7")
    assert out["button"] == "Chapters: Chapter 4 of 7"
    assert out["bubble"] == "Chapter 5 of 7"
    # The bar lights up from its start to the pointer.
    assert out["lit"] == "60%"


def test_the_chapter_menu_shows_each_chapters_picture_and_marks_the_one_playing() -> None:
    assert _run("chapterMenu") == [
        ["/api/tvs/7/chapter/9001/0.jpg", "1", "Arrival", "0:00", False],
        [None, "2", "Chapter 2", "10:00", True],
        ["/api/tvs/7/chapter/9001/2.jpg", "3", "The Knife", "30:00", False],
    ]


def test_a_long_menu_scrolls_under_its_title_and_fades_at_the_end_that_has_more() -> None:
    assert _run("menuFades") == {"open": ["has-more-below"], "end": ["has-more-above"]}


def test_a_finger_scrubbing_the_bar_takes_the_bubble_with_it_as_it_lifts() -> None:
    assert _run("touchScrub") == [True, False]


def test_original_heads_a_tvs_qualities_as_the_default_and_a_cast_has_none() -> None:
    out = _run("qualities")
    assert out["never"][0] == ["OriginalAs it is, where the TV plays it", True]
    assert [ticked for _, ticked in out["never"][1:]] == [False] * 6
    # Sent as it is: Original is what plays, and is ticked as such.
    assert out["stored"][0] == ["OriginalAs it is, where the TV plays it", True]
    assert [ticked for _, ticked in out["stored"][1:]] == [False] * 6
    # Converted in its place: Automatic is what plays, and Original says why it does not.
    too_big = "Too big to level: turn off Reduce loud sounds"
    assert out["tooBig"][0] == ["Original" + too_big, False]
    assert [text for text, ticked in out["tooBig"] if ticked] == [
        "AutomaticConverted, smoother on weak Wi-Fi"
    ]
    unlevelled = "Can’t level its sound: turn off Reduce loud sounds"
    assert out["unlevelled"][0] == ["Original" + unlevelled, False]
    assert out["fellBack"][0] == ["OriginalDidn’t play on this TV · try again", False]
    assert [text for text, ticked in out["fellBack"] if ticked] == [
        "AutomaticConverted, smoother on weak Wi-Fi"
    ]
    # Said why, not just that it plays converted; the row that plays is the one ticked.
    assert out["cannotShow"][0] == ["OriginalDolby Vision 5 · this TV can’t show it", False]
    assert [text for text, ticked in out["cannotShow"] if ticked] == ["1080p8 Mbps"]
    assert out["stepped"][1] == ["AutomaticPlaying 1080p \u00b7 5 Mbps now", True]
    assert out["steppedOriginal"][0] == [
        "OriginalPlaying 720p \u00b7 4 Mbps for now: connection too slow",
        True,
    ]
    # A Chromecast is offered neither of the new steps.
    assert not any(text in ("1080p5 Mbps", "720p2 Mbps") for text, _ in out["cast"])
    assert not any(text.startswith("Original") for text, _ in out["cast"])
    assert out["cast"][0] == ["AutomaticConverted, smoother on weak Wi-Fi", True]


def test_the_remote_sheet_shows_reduce_loud_sounds_saves_a_press_and_puts_it_back_on_a_refusal() -> (
    None
):
    out = _run("tracksLoud")
    assert out["absent"] is True
    assert out["initial"] == "false"
    assert "Quieter explosions, clearer speech" in out["sub"]
    assert out["stored"] == "true"
    assert out["after"] == "true"
    assert out["saved"] == [{"reduce_loud": True}]
    assert out["failed"]["on"] == "false"
    assert out["failed"]["toasts"] == ["! Couldn’t change Reduce loud sounds. Try again."]


def test_a_press_of_reduce_loud_starts_the_picture_at_once_and_a_press_meanwhile_is_ignored() -> (
    None
):
    out = _run("tracksLoudMore")
    assert out["starting"].startswith("Starting on")
    assert out["tv"]["saved"] == [{"reduce_loud": True}]


def test_a_save_of_reduce_loud_starts_a_chromecast_again_once() -> None:
    out = _run("tracksLoudMore")
    assert out["cast"]["saved"] == [{"reduce_loud": True}]
    assert [d[0] for d in out["cast"]["did"]] == ["start"]


def test_reduce_loud_is_known_before_the_sheet_opens() -> None:
    assert _run("tracksLoudMore")["askedBeforeSheet"] is True


def test_a_failed_save_of_reduce_loud_ends_the_starting_and_goes_back_with_one_message() -> None:
    out = _run("tracksLoudMore")["failed"]
    assert out["saved"] == [{"reduce_loud": True}]
    assert out["on"] == "false"
    assert not out["line"].startswith("Starting on")
    assert out["toasts"] == ["! Couldn’t change Reduce loud sounds. Try again."]


def test_a_stop_the_page_s_player_says_itself_is_not_said_twice() -> None:
    out = _run("stopSaidByPage")
    assert (out["toasts"], out["heard"], out["open"]) == ([], [7], False)
    # The page's note is given the Undo, which plays it on the TV again where it stopped.
    assert out["undo"] == "function"
    assert out["again"] == [
        {
            "rating_key": "9001",
            "position_s": 1200,
            "quality": "auto",
            "autoplay": True,
            "after": "p1",
        }
    ]
    assert out["told"] == 7


def test_each_picture_on_the_remote_is_asked_at_twice_the_width_it_is_drawn() -> None:
    assert _run("pictures") == {
        "hero": "/api/watch/thumb/9001?w=1280",
        "mini": "/api/watch/thumb/9001?w=200",
        "next": "/api/watch/thumb/9002?w=200",
        "film": "/api/poster/9001?kind=art&w=1280",
        "filmMini": "/api/poster/9001?kind=art&w=1280",
    }


def test_a_file_the_tv_cannot_play_offers_the_swap_with_one_press_and_follows_it_to_the_new_copy() -> (
    None
):
    out = _run("anotherCopy")
    offered = out["offered"]
    assert offered["labels"] == ["Get another copy", "Watch here"] and offered["main"] == [
        "Get another copy"
    ]
    assert "Dolby Vision picture can’t play on the TV" in offered["line"]
    # One request and no question; the steps show at once and follow the server.
    assert out["pressed"]["posts"] == 1 and out["pressed"]["confirms"] == 0
    assert out["pressed"]["card"]["title"] == "Getting another copy"
    assert "Downloading it" in out["downloading"]["line"]
    assert out["done"]["labels"] == ["Play", "Watch here"]
    assert out["sent"] == [{"kind": "again", "play_id": "p1"}]


def test_a_file_the_tv_cannot_play_whose_swap_is_done_offers_another_copy_not_the_old_one() -> None:
    out = _run("anotherCopyAgain")
    assert out["labels"] == ["Get another copy", "Watch here"]
    assert "didn’t play here either" in out["line"]


def test_the_card_offers_no_swap_before_the_server_has_said_what_can_be_done() -> None:
    out = _run("anotherCopyBeforeAnswer")
    assert "Get another copy" not in out["waiting"]["labels"]
    assert out["answered"]["title"] == "This can’t be swapped"
    assert out["answered"]["labels"] == ["Watch here"]


def test_a_converted_stream_that_took_the_originals_place_and_fails_on_the_tv_offers_the_swap() -> (
    None
):
    out = _run("failedAfterConversion")
    assert out["left"]["labels"] == ["Get another copy", "Watch here"]
    assert "neither did a converted copy" in out["left"]["line"]
    # A setting the person holds left nothing; and an original that never failed is told as before.
    assert "Get another copy" not in out["kept"]["labels"]
    assert "Get another copy" not in out["never"]["labels"]


def test_each_end_of_the_swap_is_said_on_the_card_with_only_the_way_to_watch_here() -> None:
    out = _run("anotherCopyEnds")
    assert [step for step, v in out.items() if "Getting another copy" in v["title"]] == [
        "downloading"
    ]
    assert out["waiting"]["title"] == "No other copy yet"
    assert out["retry"]["title"] == "Couldn’t finish getting a copy"
    assert out["limit"]["title"] == "Swapped as often as allowed"
    assert "doesn’t have this film" in out["not_in_arr"]["line"]
    for v in out.values():
        assert v["labels"] == ["Watch here"] and v["posts"] == 0


def test_the_card_closed_while_the_swap_goes_on_asks_the_server_no_more() -> None:
    assert _run("anotherCopyClosed") == {"asked": 0}


def test_a_press_refused_for_a_file_that_cannot_play_offers_the_swap_in_a_toast() -> None:
    out = _run("anotherCopyToast")
    assert out["label"] == "Get another copy" and out["posts"] == 1
    assert out["after"][0].startswith("Getting another copy of Glass Orchard S1 E4")
    assert out["after"][1].startswith("Swapped as often as allowed")


def test_an_original_the_tv_did_not_get_cannot_be_asked_for_again_from_more() -> None:
    assert _run("originalOff") == {"off": "true", "sent": []}


def test_an_original_that_once_failed_to_start_can_be_tried_again_from_more() -> None:
    assert _run("originalAgain") == {"off": None, "sent": [["quality", "original"]], "open": False}


def test_more_lists_the_keys_only_where_there_is_a_keyboard() -> None:
    assert _run("keysShown") == {"mouse": True, "touch": False}


def test_more_is_titled_keys_with_no_second_keys_heading_unless_the_volume_note_comes_first() -> (
    None
):
    assert _run("moreHeads") == {
        "keys": ["Keys", False],
        "both": ["More", True],
        "note": ["More", False],
    }


def test_the_arrows_in_a_menu_with_no_rows_leave_the_focus_on_its_close_button() -> None:
    assert _run("menuNoRows") == {"rows": 0, "open": True, "focus": True}


def test_tab_goes_round_a_menus_buttons_and_escape_gives_the_focus_back_to_its_pill() -> None:
    assert _run("menuFocus") == {
        "forward": "close",
        "back": "480p1.5 M",
        "escape": [False, "quality"],
    }


def test_escape_closes_play_on_from_the_remote_and_gives_the_focus_back_to_its_pill() -> None:
    assert _run("playOnEscape") == {"open": False, "focus": True, "expanded": "false"}


def test_the_quality_pill_says_what_plays_and_its_card_changes_it() -> None:
    out = _run("qualityPill")
    assert out["auto"] == [False, "Auto", "Quality: Automatic"]
    # Quality is its own card now; More, with neither keys nor a note to give, is not there.
    assert out["moreHidden"] is True
    assert (out["title"], out["group"]) == ("Quality", "On Living room")
    assert out["sent"] == ["best"]
    assert out["best"] == [False, "1080p", "Quality: 1080p"]
    # The original asked for but not sent: what plays is converted, and the pill says so.
    assert out["fellBack"] == [False, "Auto", "Quality: Automatic"]
    assert out["steppedAuto"] == ["Auto \u00b7 1080p", "1080p"]
    assert out["steppedOriginal"] == ["Original \u00b7 720p", "720p"]
    assert out["original"] == ["Original", None]
    assert out["picked"] == ["1080p", None]
    # A Chromecast's play with no quality offers none.
    assert out["cast"] is True


def test_a_pill_pressed_while_a_card_goes_back_opens_its_own_card_which_stays() -> None:
    out = _run("tapMidClose")
    assert out["other"] == out["otherAfter"] == ["Chapters", 1]
    # The pill of the card that went is back; the open card's own stands hidden under it.
    assert out["pills"] == ["", "0"]
    assert out["own"] == ["Chapters", 1]


def test_a_card_wider_than_the_remote_s_column_is_narrowed_to_it_and_kept_in_it() -> None:
    # The remote is 470 to 830 with 16 px either side of its controls: 486 to 814.
    assert _run("cardInColumn") == {"left": "486px", "width": "328px"}


def test_a_card_grows_out_of_its_pill_and_goes_back_into_it_and_fades_under_reduced_motion() -> (
    None
):
    out = _run("cardGrows")
    moves, still = out["moves"], out["still"]
    # Above its pill, its foot on the pill's (746 of 800), centred on it.
    assert moves["opens"]["at"] == still["opens"]["at"] == ["475px", "54px", "340px"]
    pill = ["600px", "700px", "90px", "46px", "23px"]
    assert moves["opens"]["shape"] == [[pill, ["475px", "400px", "340px", "346px", "20px"]]]
    # The words start cut to the pill, unseen; when they show is the eased test's below.
    assert moves["opens"]["clip"] == "inset(300.0px 125.0px 0.0px 125.0px round 23px)"
    assert moves["opens"]["unseen"] > 0
    assert moves["closes"]["shape"] == [pill]
    # Going back, the words are gone before the glass starts to shrink, and nothing cuts them.
    assert 0 < moves["closes"]["gone"] <= moves["closes"]["moves"] < 0.5
    assert moves["closes"]["card"] == ["opacity,transform"]
    # Less motion: a fade, and nothing moves or grows.
    assert still["opens"] == {**still["opens"], "shape": None, "card": ["opacity"], "clip": None}
    assert still["closes"] == {**still["closes"], "shape": None, "card": ["opacity"]}


def _eased(easing: str, t: float) -> float:
    """How far a CSS easing has gone at time *t*, for the two the remote's card uses."""
    if easing.startswith("linear("):
        v = [float(n) for n in easing[7:-1].split(",")]
        at = t * (len(v) - 1)
        i = min(int(at), len(v) - 2)
        return v[i] + (v[i + 1] - v[i]) * (at - i)
    easing = {"ease-out": "cubic-bezier(0, 0, .58, 1)"}.get(easing, easing)
    x1, y1, x2, y2 = (float(n) for n in easing[13:-1].split(","))
    lo, hi = 0.0, 1.0
    for _ in range(60):
        u = (lo + hi) / 2
        x = 3 * (1 - u) ** 2 * u * x1 + 3 * (1 - u) * u**2 * x2 + u**3
        lo, hi = (u, hi) if x < t else (lo, u)
    return 3 * (1 - u) ** 2 * u * y1 + 3 * (1 - u) * u**2 * y2 + u**3


@pytest.mark.parametrize(
    ("can", "push", "fade"),
    [
        # The spring reaches within half a pixel at 0.62 of the glass's time: its fade fits.
        ("linear", None, 440),
        # A slower end leaves the words' fade running on past the glass's 440 ms.
        ("no-linear", None, 455),
        ("no-linear", "ease-out", 497.5),
    ],
)
def test_a_card_s_words_are_cut_with_its_glass_and_seen_only_once_the_glass_is_whole(
    can: str, push: str | None, fade: float
) -> None:
    out = _run("cardGrowsEased", can, *([push] if push else []))
    # The cut moves as the glass does, the whole way, on a browser without linear() too.
    assert out["clip"] == {**out["glass"], "offsets": [None, None]}
    # Until the words show, the glass (300 px from the pill at its deepest) is within half a pixel
    # of its full size; then they fade in, not jump.
    duration = out["glass"]["duration"]
    shows = out["shows"] / duration
    assert round(300 * (1 - _eased(out["glass"]["easing"], shows)), 6) <= 0.5
    # And they show as soon as it is: not held to the end of the glass's time.
    first = next(
        t / 1000 for t in range(1001) if 300 * (1 - _eased(out["glass"]["easing"], t / 1000)) <= 0.5
    )
    assert abs(shows - first) < 0.005
    assert out["read"] - out["shows"] >= 60
    assert out["fade"] == pytest.approx(fade, abs=1)


def test_anothers_play_names_whose_it_is_apart_from_the_tv() -> None:
    assert _run("chipWhose") == ["maren’s · ", "Living room"]


# ── whom it is watched with ──

_ASK = {"text": "Watching with someone?", "chips": [["wes", "false", "/a/wes.png"]]}
_TICKED = {"text": "Watching with", "chips": [["wes", "true", "/a/wes.png"]]}
_NOBODY = {"label": "Who’s watching", "open": "false", "on": False, "face": None}
_WITH_WIL = {
    "label": "Watching with wes, change",
    "open": "false",
    "on": True,
    "face": "/a/wes.png",
}
_EPISODE = "S1 · E4 · The Grafting Knife"
_TIE = ["/api/tvs/7/together", {"play_id": "p1", "person": "wes", "on": True}]


def _together(name: str, *args: str):
    return _run("together", name, *args)


def test_a_play_they_started_asks_once_whom_it_is_watched_with_and_goes_by_itself() -> None:
    out = _together("asks")
    assert out["row"] == _ASK
    assert out["who"] == {**_NOBODY, "open": "true"}
    assert out["sub"] == _EPISODE
    # It stands in the place of the line under the picture, which is back once it has gone.
    assert out["hidesTheLine"] and out["lineBack"]
    assert out["stillAt8s"]
    assert out["after"] is None and out["whoAfter"] == _NOBODY
    # Neither a later poll nor the remote opened again asks a second time, and nothing was sent.
    assert out["later"] is None and out["reopened"] is None
    assert out["sent"] == []


def test_a_play_that_does_not_ask_shows_only_the_button_and_a_tv_of_one_person_not_that() -> None:
    assert _together("unasked") == {"row": None, "who": _NOBODY}
    assert _together("alone") == {"row": None, "who": None}


def test_a_press_ticks_at_once_tells_the_server_once_and_the_line_then_goes() -> None:
    out = _together("tick")
    assert out["atOnce"] == _TICKED
    assert out["subAtOnce"] == _EPISODE + " · with wes"
    assert out["sent"] == [_TIE]
    assert out["sentOnce"] == 1
    assert out["row"] == _TICKED
    assert out["who"] == {**_WITH_WIL, "open": "true"}
    assert out["stillAt8s"] and out["after"] is None
    assert out["subAfter"] == _EPISODE + " · with wes"
    assert out["whoAfter"] == _WITH_WIL


def test_a_title_watched_together_before_is_asked_ticked_and_a_press_unticks_it() -> None:
    out = _together("sticky")
    assert out["row"] == _TICKED
    assert out["who"] == {**_WITH_WIL, "open": "true"}
    assert out["sub"] == _EPISODE + " · with wes"
    assert out["unticked"] == _ASK
    assert out["sent"] == [[_TIE[0], {**_TIE[1], "on": False}]]
    assert out["subAfter"] == _EPISODE
    assert out["whoAfter"] == {**_NOBODY, "open": "true"}


def test_anothers_play_asks_whether_they_watch_too_and_they_join_only_themselves() -> None:
    out = _together("join")
    assert out["row"] == {
        "text": "wes is playing this. You too?",
        "chips": [["Me too", "false", "/a/noa.png"]],
    }
    assert out["sub"] == _EPISODE + " · wes’s"
    assert out["sent"] == [[_TIE[0], {"play_id": "p1", "person": "noa", "on": True}]]
    assert out["joined"] == _TICKED
    assert out["subAfter"] == _EPISODE + " · with wes"
    assert out["whoAfter"] == {**_WITH_WIL, "open": "true"}


def test_anothers_title_is_asked_of_once_and_not_again_at_each_next_episode() -> None:
    out = _together("joinOnce")
    assert out["first"] and out["next"] is None and out["other"]
    assert out["who"]["label"] == "Who’s watching"


def test_a_play_they_watch_too_already_is_not_asked_of_them_again() -> None:
    assert _together("joined") == {
        "row": None,
        "who": _WITH_WIL,
        "sub": _EPISODE + " · with wes",
    }


def test_the_round_button_shows_the_line_and_the_keyboard_goes_into_it_and_holds_it() -> None:
    out = _together("button")
    assert out["opened"] == _ASK
    assert out["who"] == {**_NOBODY, "open": "true"}
    assert out["focusByPointer"] is None
    assert out["closed"] is None
    assert out["focus"] == "wes"
    assert out["heldByKeyboard"]
    assert out["afterBlur"] is None


def test_the_next_episode_does_not_ask_and_says_whom_it_is_still_watched_with() -> None:
    assert _together("nextPlay") == {
        "row": None,
        "sub": "S1 · E5 · The Grafting Knife · with wes",
        "who": _WITH_WIL,
    }


def test_a_tick_the_server_refuses_is_undone_and_said() -> None:
    out = _together("refused")
    assert out["row"] == _ASK
    assert out["sub"] == _EPISODE
    assert len(out["toasts"]) == 1 and out["toasts"][0].startswith("! ")


def test_nothing_is_asked_over_what_went_wrong() -> None:
    out = _together("overTrouble")
    assert out["before"]
    assert out["lost"] is None
    assert out["line"].startswith("Living room isn’t answering")
    # The button stays while the play may come back; a play that failed has none.
    assert out["who"] == _NOBODY
    assert out["byHand"]
    assert out["failed"] == {"row": None, "who": None}


def test_several_people_stay_on_one_line_and_are_named_as_a_group() -> None:
    out = _together("many")
    assert out["many"] and not out["one"]
    assert out["chips"] == ["max", "sof", "wes"]
    assert out["sub"] == _EPISODE + " · with max and 2 others"
    assert out["who"]["label"] == "Watching with max and 2 others, change"
    assert out["two"] == _EPISODE + " · with sof and wes"


def test_what_a_change_of_the_lines_words_moves_glides_there_and_cuts_with_less_motion() -> None:
    out = _together("glide")
    # "Watching with someone?" became "Watching with": nine letters shorter, each side its own way.
    # What it no longer says goes with it, covered from its end by the button that comes.
    assert out["moves"] == [
        [
            "was: Watching with someone?",
            "translateX(45px)",
            "inset(0 0px 0 130px)",
            "inset(0 90px 0 130px)",
            250,
        ],
        ["words", "translateX(-45px)", "none", 250, "inset(0 0px 0 0)"],
        ["button", "translateX(45px)", "none", 250, "inset(0 0px 0 0)"],
    ]
    # Once there, nothing of what it said is left over the line.
    assert out["left"] == [0]
    # Longer again, the words are uncovered from where they ended, under the button that goes.
    assert out["back"] == [
        ["words", "translateX(45px)", "none", 250, "inset(0 90px 0 0)"],
        ["button", "translateX(-45px)", "none", 250, "inset(0 0px 0 0)"],
    ]
    assert out["still"] == []


def test_another_sentence_fades_in_after_the_one_it_takes_the_place_of() -> None:
    """Two sentences never stand over each other: the old is all but gone as the new comes."""
    fade_in, moved, fade_out, *rest = _together("glide")["other"]
    assert fade_in == ["words fade", 0, 1, 150, 100, "backwards"]
    assert moved[0] == "was: wes is playing this. You too?" and moved[2] == "inset(0 0px 0 0px)"
    assert fade_out == ["was: wes is playing this. You too?", 0, None, None, 100]
    assert [move[0] for move in rest] == ["words", "button"]


def test_whoever_unticks_themselves_is_not_asked_again_as_the_line_goes() -> None:
    out = _together("leaves")
    assert out["unticked"]["chips"] == [["Me too", "false", "/a/noa.png"]]
    assert out["sent"] == [["/api/tvs/7/together", {"play_id": "p1", "person": "noa", "on": False}]]
    assert out["after"] is None and out["later"] is None


def test_a_second_press_right_after_the_first_is_its_bounce() -> None:
    out = _together("twice")
    assert (out["bounced"], out["ticked"]) == (1, "true")
    assert (out["later"], out["unticked"]) == (2, "false")


def test_a_tick_for_someone_who_left_the_tv_keeps_the_remote_and_asks_the_tv() -> None:
    out = _together("leftTv")
    assert out == {"open": True, "ticked": "false", "asked": True, "toasts": []}


def test_a_tick_never_answered_is_given_up_on_and_said() -> None:
    out = _together("hung")
    assert out == {"atOnce": True, "waited": True, "after": False, "said": 1}


def test_it_is_not_asked_over_the_first_remotes_hint_nor_under_a_sheet() -> None:
    out = _together("waits")
    assert out["overHint"] is None and out["hint"].startswith("You can lock this")
    assert out["afterHint"] is True
    assert out["underSheet"] == {"sheet": True, "row": None}


def test_what_was_asked_is_kept_for_the_next_page() -> None:
    assert _together("kept") == {"kept": "p1"}


def test_the_tvs_people_are_in_the_servers_order_by_name() -> None:
    out = _together("order")
    assert out["chips"] == ["Al", "bea", "Zed"]
    assert out["sub"] == _EPISODE + " · with Al and Zed"


def test_a_mouse_that_came_to_the_line_holds_it_and_a_finger_does_not() -> None:
    assert _together("hover") == {"held": True, "left": None, "finger": None}


def test_a_wheel_goes_along_a_line_too_long_for_its_room_and_looking_through_it_holds_it() -> None:
    out = _together("wheel")
    assert (out["to"], out["stopped"]) == (120, 1)
    # At its end the wheel is the page's again, and one already sideways is the browser's.
    assert (out["end"], out["atEnd"], out["sideways"]) == (300, 2, 2)
    assert out["heldByScroll"] is True


def test_asked_by_itself_the_line_is_read_out_once_and_its_words_go_with_it() -> None:
    out = _together("readOut")
    assert out == {
        "asked": "Watching with someone?",
        "gone": "",
        "byHand": "",
        "ticked": "Watching with wes",
    }


def test_whose_it_is_is_a_part_of_its_own_under_the_title() -> None:
    out = _together("subLine")
    assert out["alone"] == {"tail": False, "parts": []}
    assert out["together"] == {"tail": True, "parts": [_EPISODE, " · with wes"]}
    # With nothing before it, it is the whole line.
    assert out["film"] == {"tail": False, "says": "with wes"}


def test_names_too_long_for_the_line_leave_the_question_whole() -> None:
    out = _together("longNames")
    assert out["long"] == "Watching this too?"
    assert out["sub"].endswith(" · maximiliana-josephine and sof’s")
    assert out["short"] == "wes is playing this. You too?"
    assert out["joined"] == "Watching with"


def test_a_face_is_the_apps_avatar_and_a_tick_its_drawn_check() -> None:
    """One with no picture is their letter; a face is not made twice; only a tick made here pops."""
    assert _together("faces") == {
        "round": "W",
        "chip": "W",
        "classes": "avatar avatar--letter",
        "tick": "#i-check-draw",
        "liveAtOpen": False,
        "kept": True,
        "unticked": {"round": None, "pressed": "false", "live": True},
    }


def test_one_who_watches_it_too_is_told_their_own_place_is_saved() -> None:
    out = _together("stopped")
    assert out["joined"] == ["Stopped. Your place is saved at 20:00."]
    assert out["apart"] == ["Stopped. wes’s place is saved at 20:00."]


def test_another_tvs_play_says_whose_it_is_or_with_whom_in_the_list_of_where_to_play() -> None:
    assert _run("sheetWhose") == {
        "theirs": "Playing Salt Road for wes and 2 others",
        "joined": "Playing Salt Road with wes and sof",
        "one": "Playing Salt Road for wes",
    }


def test_a_play_several_watch_is_named_as_theirs_together_and_joined_as_one() -> None:
    out = _together("group")
    asked = "wes and sof are playing this. You too?"
    assert out["row"] == {"text": asked, "chips": [["Me too", "false", "/a/noa.png"]]}
    assert out["sub"] == _EPISODE + " · wes and sof’s"
    assert out["chip"] == "wes and sof’s · "
    assert out["who"] == {**_NOBODY, "open": "true"}
    # Having joined, it is watched with them all, and is no longer said to be theirs.
    joined = {"text": "Watching with", "chips": [["wes and sof", "true", "/a/wes.png"]]}
    assert out["joined"] == joined
    assert out["subAfter"] == _EPISODE + " · with wes and sof"
    assert out["chipAfter"] == ""
    assert out["whoAfter"] == {
        "label": "Watching with wes and sof, change",
        "open": "true",
        "on": True,
        "face": "/a/wes.png",
    }
    assert out["bar"] == "With wes and sof · on Living room"
    # More than two are its person and how many others.
    assert out["three"] == [
        "wes and 2 others are playing this. You too?",
        _EPISODE + " · wes and 2 others’",
    ]
    assert out["barApart"] == "wes and 2 others’ · on Living room"


def test_back_puts_away_a_question_over_the_remote_and_leaves_the_pages_own_alone() -> None:
    assert _run("backOverAQuestion") == {"shut": True, "open": False}
