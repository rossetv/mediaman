"""The panel's parts and controls: what changes something is marked so it can be put out of use,
a menu takes Escape before the panel does, and each control reports only what the person did."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "panel_parts_harness.js"


@cache
def _seen() -> dict:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_what_changes_something_is_marked_and_what_only_looks_is_not() -> None:
    marks = _seen()["marks"]
    assert marks["toggle"] == ["tog on"]
    assert marks["choice"] == ["inp"]
    assert marks["number"] == ["inp inp--num"]
    assert marks["stepper"] == ["aio-step-b", "aio-step-v", "aio-step-b"]
    assert marks["segments"] == ["aio-seg-b", "aio-seg-b"]
    assert marks["field"] == ["inp", "gl-btn gl-btn--main"]
    # Show, Cancel and Replace only look.
    assert marks["secret"] == ["inp inp--lg", "inp-remove", "gl-btn gl-btn--main"]


def test_a_control_at_rest_takes_no_press_and_keeps_a_rest_set_by_another() -> None:
    rest = _seen()["rest"]
    assert rest["resting"] == {"disabled": "true", "seen": 0, "on": False}
    assert rest["after"] == [True]
    assert rest["others"] == "true"


def test_a_number_is_held_to_its_bounds_and_an_emptied_field_keeps_its_value() -> None:
    number = _seen()["number"]
    # 900 is held at 500, emptied says nothing, 500 again is no change; the stepper stops at 2.
    assert number["seen"] == [500, 2]
    assert number["shown"] == "500"
    assert number["atTop"] is True and number["lessFree"] is False


def test_arrows_move_the_choice_of_a_segmented_control_round_and_it_stays_one_tab_stop() -> None:
    segments = _seen()["segments"]
    assert segments["seen"] == ["d"] and segments["now"] == "d"
    assert segments["checked"] == ["true", "false"]
    assert segments["stops"] == [0, -1]


def test_a_text_field_offers_save_only_while_its_text_differs() -> None:
    field = _seen()["field"]
    assert field["before"] is True and field["differs"] is False and field["after"] is True
    assert field["saved"] == ["b.example.com"]


def test_the_yes_of_a_question_and_the_undo_of_a_message_are_marked() -> None:
    asks = _seen()["asks"]
    assert (asks["no"], asks["yes"], asks["undo"]) == (False, True, True)
    assert asks["undone"] == 1 and asks["byKeys"] == 1


def test_a_menu_takes_escape_before_the_panel_and_gives_the_focus_back() -> None:
    menu = _seen()["menu"]
    assert menu["changes"] == [True, False]
    assert menu["stopped"] is True and menu["shut"] is True
    # With no menu open, Escape is the panel's again.
    assert menu["after"] is False
    assert menu["chosen"] == ["see"] and menu["focused"] is True


def test_a_dialog_stays_open_on_a_refusal_and_closes_on_a_yes() -> None:
    sheet = _seen()["sheet"]
    assert sheet["open"] == [True, True, True, False]
    assert sheet["ok"] is True and sheet["words"] == "Check and save"


def test_more_opens_its_fold_and_a_waiting_button_takes_no_second_press() -> None:
    seen = _seen()["moreAndWait"]
    assert seen["opened"] == {"expanded": "true", "inert": False}
    assert seen["busy"] == {"words": "Sending…", "disabled": "true", "heard": 0}
    assert seen["back"] == {"words": "Send", "disabled": None}


def test_only_the_panels_and_its_dialogs_busy_buttons_are_held() -> None:
    # A title's page keeps the menu of a button that is busy.
    assert _seen()["busyWhere"] == {"outside": 1, "inside": 0, "row": 0, "dialog": 0}


def test_show_and_hide_turn_a_secret_to_text_and_back_and_cancel_keeps_the_saved_one() -> None:
    secret = _seen()["secret"]
    assert secret["shown"] == ["text", "Hide", "Hide Token"]
    assert secret["hidden"] == ["password", "Show", "Show Token"]
    assert secret["cancelled"] == ["password", "Show", "Show Token"]
    assert secret["value"] == "" and secret["save"] is False
    assert secret["saved"] is True and secret["replacing"] is False


def test_the_eye_shows_a_key_and_hides_it_again_and_closing_the_panel_does_too() -> None:
    eye = _seen()["eye"]
    assert eye["at"] == eye["hidden"] == eye["closed"] == ["password", "false", "Show API key"]
    assert eye["shown"] == ["text", "true", "Show API key"]
    # It only looks, and never sends the form it stands in.
    assert eye["inPlace"] is True and eye["button"] == ["button", []]
