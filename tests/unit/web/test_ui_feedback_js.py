"""ui-feedback.js run under node against a fake DOM: when Ctrl+Z presses a toast's Undo,
and confirms asked together."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "ui_feedback_harness.js"


_run = partial(run_harness, HARNESS)


def test_dismissing_answers_every_confirm_still_open_and_no_other() -> None:
    assert _run("stacked") == [
        {"ids": 2, "answers": [False, True]},
        {"ids": 2, "answers": [True, False]},
        {"ids": 2, "answers": [False, False]},
    ]


def test_back_answers_a_confirm_no_and_a_yes_waits_for_the_history_to_step_back() -> None:
    assert _run("back") == {"back": [False, 0], "yesBeforeTheStep": None, "yes": [True, 0]}


def test_a_confirm_is_named_by_its_title_and_described_by_its_body() -> None:
    assert _run("named") == {"body": ["Delete it?", "For good."], "none": ["Delete it?", None]}


def test_a_confirm_is_not_answered_by_the_rest_of_a_double_click_on_what_asked() -> None:
    out = _run("stray")
    assert out["doubleClick"] == [None, None, None]
    # nor by a second tap, which a touch screen does not number
    assert out["early"] == [None, None, None]
    # but a key on Cancel shuts it that soon
    assert out["cancelKey"] is False
    assert out["meant"] == [True, False, False]
    assert out["byKey"] == [True, False]


def test_a_confirm_can_be_answered_after_the_clock_was_put_back_under_it() -> None:
    assert _run("stray")["meant"] == [True, False, False]


def test_a_confirm_is_answered_by_a_run_of_clicks_that_began_in_it_and_not_on_what_asked() -> None:
    out = _run("stray")
    assert out["run"] is True
    assert out["strayRun"] == [None, None, None]


def test_a_long_unbroken_name_wraps_in_a_confirm_s_title() -> None:
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_ui_feedback.css").read_text()
    title = css.split(".ui-confirm-title {")[1].split("}")[0]
    assert "overflow-wrap: anywhere" in title


def test_a_confirm_holds_the_width_of_the_page_s_scrollbar_until_it_closes() -> None:
    assert _run("bar") == {"held": "15px", "after": None}


def test_an_error_stays_while_the_pointer_is_on_it_and_goes_once_it_has_left() -> None:
    assert _run("held") == {
        "error": [True, False],
        "errorAfterATap": [False, False],
        "plain": [False, False],
    }


def test_undo_answers_ctrl_z_unless_a_dialog_on_screen_or_a_text_field_has_the_keyboard() -> None:
    assert _run("pressed") == {
        "nothingOpen": True,
        # a dialog in something that is not shown
        "closedInside": True,
        "open": False,
        # a toast from the dialog that is open
        "itsOwn": True,
        "anotherOverItsOwn": False,
        "confirmOverItsOwn": False,
        "textFieldInItsOwn": False,
        "ariaHidden": True,
        "invisible": True,
        "notModal": True,
        "confirm": False,
        "textField": False,
        "redo": False,
    }


def test_toasts_are_inside_whatever_is_full_screen_and_come_back_with_their_focus() -> None:
    assert _run("fullscreen") == {
        "shownIn": "player",
        "after": "body",
        "focusKept": True,
        "webkit": "player",
        "video": "body",
        "hosts": 1,
    }


def test_a_confirm_shows_inside_whatever_is_full_screen() -> None:
    assert _run("confirmFullscreen") == {"full": "player", "after": "body"}


def test_at_most_two_toasts_on_a_phone_where_a_new_undo_takes_the_place_of_the_oldest() -> None:
    assert _run("onPhone") == {
        "wide": ["b", "c", "d"],
        # The cap of three holds with Undos too: the oldest Undo goes for a new Undo or error,
        # and a plain toast gives way itself.
        "wideUndo": ["2 Undo", "3 Undo", "4 Undo"],
        "wideError": ["2 Undo", "3 Undo", "Error"],
        "widePlain": ["1 Undo", "2 Undo", "3 Undo"],
        "phone": ["b", "c"],
        "phoneUndo": ["2 Undo", "3 Undo"],
        "undoStays": ["1 Undo", "b"],
        # plain ones go first, then older errors, then the oldest Undo; the newest error stays
        "errorStays": ["Error", "2 Undo"],
        "undoErrorPlain": ["1 Undo", "Error"],
        "errorUndoUndo": ["Error", "2 Undo"],
        "undoOverError": ["1 Undo", "Other Error"],
        "errorLast": ["Error", "b"],
        "errorOverUndo": ["Error", "1 Undo"],
    }


def test_an_undo_out_of_use_while_mediaman_is_away_stays_and_has_its_full_time_once_back() -> None:
    assert _run("away") == {
        "waits": [8000, 2000, 2000, 8000],
        "there": [True, True, True, False],
    }


def test_a_message_taken_away_while_mediaman_is_away_waits_no_more() -> None:
    assert _run("awayDismissed")["waits"] == [8000, 2000]


def test_a_toast_that_stays_is_never_dropped_to_make_room_for_newer_ones() -> None:
    assert _run("kept") == {
        "phone": ["Stays", "c"],
        "phoneUndo": ["Stays", "2 Undo"],
        "wide": ["Stays", "c", "d"],
    }


def test_the_undo_shortcut_is_told_and_pressed_for_the_newest_undo_and_no_other_action() -> None:
    out = _run("shortcuts")
    assert out["other"] == {"told": [["Try again", None]], "pressed": []}
    assert out["undoThenOther"] == {
        "told": [["Undo (Ctrl+Z)", "Control+Z Meta+Z"], ["Try again", None]],
        "pressed": ["Undo"],
    }
    assert out["undos"]["told"] == [["Undo", None], ["Undo (Ctrl+Z)", "Control+Z Meta+Z"]]
    assert out["undos"]["pressed"] == ["Undo"]


def test_the_undo_that_answers_the_shortcut_once_a_newer_one_has_gone_is_told_with_it() -> None:
    assert _run("shortcutPassesOn") == [["c"], ["b"], ["b"], ["b"]]


def test_a_confirm_whose_yes_leaves_the_page_fades_slower_behind_it_and_only_on_a_yes() -> None:
    out = _run("leaving")
    assert out["yes"] == {"marked": True, "staysMs": 400}
    assert out["no"] == {"marked": False, "staysMs": 100}
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_ui_feedback.css").read_text()
    rule = re.search(r"\.ui-confirm-overlay\[data-leave\]\.is-leaving\s*\{([^}]*)\}", css).group(1)
    assert "transition-duration: calc(var(--dur) * 1.1)" in rule
    assert "transition-delay: calc(var(--dur) * .4)" in rule


def test_a_message_shown_again_while_it_is_up_restarts_that_toast_and_adds_no_copy() -> None:
    assert _run("same") == {
        "count": 1,
        "reused": True,
        "stillUp": 1,
        "goneAtLast": 0,
        "others": 3,
    }


def test_a_message_shown_again_takes_the_new_stay_and_time_and_an_error_is_said_again() -> None:
    assert _run("sameAgain") == {
        "stay": True,
        "wait": 9000,
        "emptied": "",
        "said": "Nope",
    }


def test_an_error_that_counts_down_shown_again_is_one_toast_with_the_new_count() -> None:
    assert _run("countdown") == {"count": 1, "said": "Try again in 47 seconds."}


def test_errors_that_differ_in_a_number_that_is_not_a_countdown_are_two_toasts() -> None:
    assert _run("numbered") == {"count": 2}


def test_a_message_stays_as_long_as_it_takes_to_read_and_goes_when_pressed() -> None:
    out = _run("read")
    short, long, longest = out["stays"]
    assert short == 8000 < long < longest == 20000
    assert (out["kept"], out["gone"]) == (False, True)


def test_an_error_shown_three_times_in_one_tick_is_one_toast() -> None:
    assert _run("sameThrice") == {"count": 1, "same": True}


def test_a_toast_held_hidden_waits_and_gets_its_full_time_once_shown() -> None:
    assert _run("waits") == {
        "held": [True, True],
        "hidden": "hidden",
        "shown": "",
        "waits": [4000, 4000],
        "after": [False, False],
    }


def test_a_hidden_toast_has_its_timer_cancelled_until_shown_again() -> None:
    assert _run("heldTimers") == {
        "held": {"cancelled": True, "running": 0, "still": True, "stillAfter": True},
        "waits": 8000,
        "resumed": True,
    }


def test_the_toasts_that_stay_slide_to_their_new_place_and_a_leaving_one_fades_where_it_stood() -> (
    None
):
    out = _run("slides")
    # the older one is carried from where it was (30px up) over 180ms on the page's ease
    assert out["entry"] == [["a", ["0 30px", "0 0"], 180, "ease-x"]]
    # the newest leaves: out of the flow at its own width, and the older one slides back
    assert out["pinned"] == ["absolute", "0px", "20px", "0"]
    assert out["leaving"] is True and out["kept"] == ""
    assert out["afterLeave"] == [["a", ["0 -30px", "0 0"]]]


@pytest.mark.parametrize("scenario", ["leavingStill", "leavingStillReduced"])
def test_a_leaving_toast_stays_where_it_stood_as_others_come_and_go_in_a_bottom_anchored_stack(
    scenario,
) -> None:
    out = _run(scenario)
    assert len(set(out["tops"])) == 1, out["tops"]


def test_under_reduced_motion_the_stack_changes_without_a_slide() -> None:
    assert _run("slidesReduced") == {"moved": 0, "pinned": "absolute"}


def test_a_toast_pushed_out_by_the_height_budget_leaves_the_flow_and_nothing_is_hidden_to_measure() -> (
    None
):
    out = _run("pushedOut")
    assert out["live"] == ["b", "c"]
    assert out["leavingPinned"] == "absolute"
    assert out["display"] == ["", ""] and out["host"] == ""


def test_back_closes_a_sheet_opened_under_a_toast_and_no_entry_is_left_behind() -> None:
    assert _run("sheetUnderToast") == {"byBack": {"closed": True, "at": 0}, "byButton": {"at": 0}}


def test_a_message_closed_from_the_keyboard_gives_the_focus_back_to_where_it_was() -> None:
    assert _run("focusBack") == [True, True]
