"""Recommended's hero of top picks, run under node against a fake DOM: how it turns by itself,
what makes it wait, what stops it, the order of its picks, and how it is named to a screen reader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_spotlight_harness.js"


def _run(scenario: str) -> Any:
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_it_keeps_turning_by_itself_round_and_round() -> None:
    steps = _run("turns")

    assert [s["at"] for s in steps] == [0, 1, 2, 0, 1, 2]
    assert all(s["running"] for s in steps)
    # A turn of its own is not read out.
    assert all(s["live"] == "off" for s in steps)
    assert all(s["pause"] == "Pause the top picks" for s in steps)
    assert all(s["shown"] == 1 for s in steps)
    assert steps[1]["focusable"] == [-1, 0, -1]


def test_it_waits_under_a_mouse_the_focus_a_hidden_page_or_an_open_menu() -> None:
    out = _run("holds")

    # Past a whole round, a mouse still holds it, and it goes on once the mouse leaves.
    assert (out["mouse"], out["mouseGone"], out["touch"]) == (True, False, False)
    assert out["goesOn"] is True
    assert (out["focus"], out["focusWithin"], out["focusGone"]) == (True, True, False)
    assert out["hidden"] is True
    assert out["menu"] is True
    assert out["menuShut"]["held"] is False and out["menuShut"]["running"] is True
    assert out["title"] is True


def test_choosing_a_pick_turns_on_from_it_and_acting_on_one_does_not_stop_it() -> None:
    out = _run("takenOver")

    assert (out["chose"]["at"], out["chose"]["running"]) == (2, True)
    assert out["afterFill"] == 0
    # Chosen with a mouse, it waits while the mouse is on it, then goes on from there.
    assert (out["mouseChose"]["at"], out["mouseChose"]["held"]) == (1, True)
    assert out["mouseChose"]["live"] == "polite"
    assert (out["mouseGone"]["at"], out["mouseGone"]["held"], out["mouseGone"]["running"]) == (
        1,
        False,
        True,
    )
    assert out["acted"] == [True, ["pick-1"]]


def test_pause_alone_stops_it_until_play() -> None:
    out = _run("takenOver")

    assert out["paused"]["running"] is False
    assert out["paused"]["live"] == "polite"
    assert out["paused"]["pause"] == "Play the top picks"
    assert out["pausedFill"] == 0
    assert out["pausedChose"] is False
    assert out["played"]["running"] is True
    assert out["played"]["pause"] == "Pause the top picks"
    assert out["playedFill"] == 2


def test_the_picks_come_in_a_new_order_each_load_with_the_strip_and_count_following() -> None:
    one, two = _run("shuffled")

    assert one["titles"] != two["titles"] and one["shown"] != two["shown"]
    assert [f"Pick {n}" for n in range(1, 6)] not in (one["titles"], two["titles"])
    for order in (one, two):
        assert sorted(order["titles"]) == [f"Pick {n}" for n in range(1, 6)]
        assert order["strip"] == order["titles"]
        assert order["labels"] == [f"{n} of 5" for n in range(1, 6)]
        assert order["shown"] == order["titles"][0]


def test_with_motion_reduced_it_never_turns_by_itself_and_offers_no_pause() -> None:
    before, after = _run("reduced")

    assert before["running"] is False and before["pause"] is None
    assert after["at"] == 0 and after["running"] is False


def test_the_arrows_move_along_the_strip_round_from_either_end_with_the_focus() -> None:
    out = _run("keys")

    assert out["moves"] == [
        ["ArrowLeft", 2, True],
        ["ArrowRight", 0, True],
        ["Home", 0, True],
        ["End", 2, True],
        ["ArrowDown", 2, True],
    ]
    # It goes on turning, held by the focus while that is in it.
    assert out["running"] is True


def test_it_is_named_a_carousel_and_each_pick_its_place_among_them() -> None:
    out = _run("names")

    assert (out["role"], out["label"]) == ("carousel", "Top picks for you")
    assert out["slides"] == [["tabpanel", "slide", f"{n} of 3"] for n in (1, 2, 3)]
    assert out["controls"] == [True, True, True]
    assert out["count"] == "1 of 3"
    assert out["kicker"] == "Top pick1 of 3"


def test_the_first_picture_comes_with_the_small_ones_and_each_other_as_its_turn_nears() -> None:
    out = _run("pictures")

    big = [f"/api/watch/img/tmdb/w1280/w{n}.jpg" for n in (1, 2, 3, 4)]
    assert out["before"]["bg"] == [big[0], None, None, None]
    # The strip's small pictures do not wait for the big one.
    assert out["before"]["thumbs"] == [f"/api/watch/img/tmdb/w185/w{n}.jpg" for n in (1, 2, 3, 4)]
    # On a tablet the pictures grow with the screen, past what w185 serves at twice the density.
    sizes = (
        "(max-width: 599.98px) calc(20vw - 23px), (max-width: 1199.98px) calc(18.5vw - 38px), 72px"
    )
    assert out["before"]["sets"] == [
        [
            f"/api/watch/img/tmdb/w185/w{n}.jpg 185w, /api/watch/img/tmdb/w342/w{n}.jpg 342w",
            sizes,
        ]
        for n in (1, 2, 3, 4)
    ]
    # On a phone the strip shows each title's poster, the one its slide shows, which carries its name.
    assert out["before"]["phone"] == [
        ["(max-width: 599.98px)", f"/api/watch/img/tmdb/w342/p{n}.jpg", None] for n in (1, 2, 3, 4)
    ]
    assert out["before"]["posters"] == ["/api/watch/img/tmdb/w342/p1.jpg", None, None, None]
    # Once it has come: the next pick's.
    assert out["loaded"]["bg"] == [big[0], big[1], None, None]
    assert out["loaded"]["thumbs"] == out["before"]["thumbs"]
    assert out["loaded"]["phone"] == out["before"]["phone"]
    assert out["loaded"]["sets"] == out["before"]["sets"]
    assert out["loaded"]["posters"][2:] == [None, None]
    assert out["turned"] == [big[0], big[1], big[2], None]
    assert out["chosen"] == big
    # The pick shown and the next are ready; the one after is asked for when it is next.
    assert out["previews"] == ["/api/watch/preview/pick-1", "/api/watch/preview/pick-2"]
    assert out["later"][0] == "/api/watch/preview/pick-3"


def test_one_pick_is_the_hero_alone_and_none_is_no_hero() -> None:
    out = _run("single")

    assert out["strip"] is False and out["role"] is None
    assert out["labelledBy"] == "Pick 1"
    assert out["kicker"] == "Top pick"
    assert out["none"] is None


def test_a_swipe_across_a_pick_goes_on_or_back_and_a_short_or_upward_one_does_not() -> None:
    out = _run("swipes")

    assert (out["left"], out["right"], out["again"]) == (1, 0, 2)
    assert (out["short"], out["up"], out["strip"]) == (2, 2, 2)
    assert out["running"] is True


def test_a_click_on_pause_is_not_lost_to_the_hold_the_press_itself_makes() -> None:
    out = _run("pauseClick")

    assert out["kept"] is True
    assert out["redrawn"] is True and out["label"] == "Play the top picks"


def test_a_swipe_takes_the_focus_to_the_same_control_of_the_next_pick_or_its_tab() -> None:
    out = _run("swipeFocus")

    assert (out["more"], out["get"], out["tab"]) == (True, True, True)
    assert out["at"] == 1


def test_it_waits_once_most_of_it_is_scrolled_out_of_view() -> None:
    out = _run("away")

    assert (out["part"], out["most"], out["gone"]) == (True, False, True)


def test_a_touch_holds_it_until_it_leaves_view_or_the_page_is_hidden_and_focus_in_the_pick_holds_it() -> (
    None
):
    out = _run("touchHold")

    assert out["tapped"]["held"] is True and out["tapped"]["live"] == "polite"
    assert out["backInView"]["held"] is False and out["backInView"]["live"] == "off"
    assert out["pen"] is True and out["afterHidden"] is False
    assert out["mouseDown"] is False
    assert out["replayed"]["running"] is True and out["replayed"]["held"] is False
    assert out["replayed"]["at"] == 1
    assert out["slideFocus"]["held"] is True and out["slideFocus"]["live"] == "polite"
    assert out["slideFocusGone"] is False


def test_menus_are_watched_only_while_it_turns_and_again_once_played() -> None:
    out = _run("menuWatch")

    assert out["start"]["observe"] > 0 and out["start"]["disconnect"] == 0
    assert out["paused"]["disconnect"] == 1
    # Played again under an open menu: watched again, and held by the menu at once.
    assert out["played"]["observe"] == 2 * out["start"]["observe"]
    assert out["heldByMenu"] is True
    assert out["reduced"]["observe"] == 0


def test_a_pick_already_asked_for_says_how_it_is_getting_on_and_cannot_be_asked_again() -> None:
    out = _run("alreadyAsked")

    assert out == {
        "queued": ["Waiting its turn", True, 0],
        "downloading": ["34% · 12 min left", True, 0],
        "needs_attention": ["Getting it", True, 0],
    }


def test_while_setup_lacks_something_a_pick_says_it_is_not_looked_for() -> None:
    said = ["Not looking yet", "It can’t be searched for yet."]
    assert _run("setup") == {"after": said, "reloaded": said}


def test_get_on_a_pick_that_is_a_new_show_names_no_season() -> None:
    assert _run("wholeShow") == {
        "label": "Get the whole show",
        "sent": [{"media_type": "tv", "tmdb_id": 7, "title": "Brightwater"}],
        "after": "Still looking",
        # The previews of the pick shown and the next, and how this one stands once after.
        "reads": 3,
        "told": ["queued"],
    }


def test_a_pick_is_asked_about_again_only_as_it_turns_elsewhere() -> None:
    # The previews of the pick shown and the next, then once for the first word of the download.
    assert _run("toldElsewhere") == 3


def test_a_pick_somebody_else_has_on_its_way_says_so_and_that_an_email_comes() -> None:
    assert _run("joined") == ["It is already on its way. You’ll get an email when it’s ready."]


def test_a_pick_kept_before_setup_is_finished_is_not_said_to_have_failed() -> None:
    [said] = _run("kept")
    assert "asked for already" in said and "searched for yet" in said
    assert "Couldn’t" not in said


def test_a_pick_follows_its_own_title_and_not_a_namesake_of_another_id() -> None:
    assert _run("namesakes") == {"otherRef": False, "otherPick": False, "same": True, "noId": True}


def test_a_pick_it_queues_is_told_with_its_tmdb_title() -> None:
    assert _run("tellsOfItsTitle") == ["tmdb-movie-1"]


def test_a_strip_picture_has_the_stand_in_its_card_would_have() -> None:
    assert _run("thumbs") == [[True, False], [True, True]]
