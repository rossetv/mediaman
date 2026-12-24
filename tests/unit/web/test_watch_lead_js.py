"""The Watch home's lead and the Up next cards at its foot, run under node with the marks against
a fake DOM."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_marks_harness.js"
ALL = ["Fieldwork", "Brightwater", "Salt"]


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _foot(lead: str, foot: list[str], current: str) -> dict:
    count = f"{len(foot)} you’re in the middle of"
    return {"lead": lead, "foot": foot, "current": [current], "count": count}


def test_only_a_finger_or_a_pen_on_an_up_next_card_takes_the_lead() -> None:
    out = _run("leadPresses")
    for followed in ("mouse", "key", "fingerAgain", "newTab"):
        assert out[followed]["held"] is False, followed
        assert out[followed]["lead"] == "Fieldwork", followed
    for taken in ("finger", "pen", "webkit", "webkitPen", "untyped"):
        assert out[taken]["held"] is True, taken
        assert (out[taken]["lead"], out[taken]["current"]) == ("Brightwater", ["Brightwater"])
        assert out[taken]["label"] == "Resume Brightwater"


def test_a_title_dismissed_from_elsewhere_leaves_the_foot_and_undo_brings_it_back() -> None:
    out = _run("dockDismiss")
    left = _foot("Fieldwork", ["Fieldwork", "Salt"], "Fieldwork")
    assert out["gone"] == {**left, "focus": "Fieldwork", "fetched": 0}
    assert out["back"] == _foot("Fieldwork", ALL, "Fieldwork")
    assert out["focus"] == "Brightwater"


def test_a_dismiss_and_its_undo_name_the_row_the_title_was_dismissed_from() -> None:
    out = _run("dockDismissSaid")
    for row, said in (("Up next", out["upNext"]), ("Continue watching", out["elsewhere"])):
        assert [row in line for line in said] == [True, True], said


def test_dismissing_the_title_in_the_lead_from_elsewhere_moves_the_lead_on() -> None:
    out = _run("dockDismissShown")
    assert out["gone"] == _foot("Brightwater", ["Brightwater", "Salt"], "Brightwater")
    assert out["back"] == _foot("Fieldwork", ALL, "Fieldwork")


def test_dismissing_the_only_title_brings_the_server_s_lead_until_undo() -> None:
    out = _run("dockDismissOnly")
    assert out["gone"][0] == "Other"
    assert out["back"] == _foot("Fieldwork", ["Fieldwork"], "Fieldwork")


def test_an_undo_after_the_lead_was_replaced_takes_the_server_s() -> None:
    out = _run("dockUndoAfterAnotherLead")
    assert out["between"] == _foot("Salt", ["Salt"], "Salt")
    assert out["back"] == _foot("Salt", ["Brightwater", "Salt"], "Salt")


def test_an_undone_title_that_was_not_in_the_lead_does_not_take_it() -> None:
    out = _run("dockUndoKeepsTheLead")
    assert out["fetched"] == 1
    assert out["back"] == _foot("Fieldwork", ALL, "Fieldwork")


@pytest.mark.parametrize(
    ("order", "feet"),
    [
        ("first", [ALL[:1], ALL[:2], ALL]),
        ("last", [ALL[2:], ALL[1:], ALL]),
    ],
)
def test_after_every_title_was_dismissed_each_undo_brings_its_card_back_in_its_place(
    order: str, feet: list[list[str]]
) -> None:
    out = _run("dockDismissAll")[order]
    assert [step["foot"] for step in out["steps"]] == feet
    assert all("is back in Continue watching" in step["said"] for step in out["steps"])
    assert out["end"]["count"] == "3 you’re in the middle of"
    assert len(out["end"]["current"]) <= 1


def test_a_card_s_button_puts_its_title_in_the_lead_and_the_buttons_say_which_is_there() -> None:
    out = _run("leadShow")
    assert out["own"]["lead"] == "Fieldwork"
    assert (out["taken"]["lead"], out["taken"]["current"]) == ("Brightwater", ["Brightwater"])
    assert out["taken"]["buttons"] == [
        ["Show Fieldwork in the lead", False],
        ["Brightwater, in the lead", True],
        ["Show Salt in the lead", False],
    ]


def test_on_a_touch_screen_an_up_next_card_is_named_for_what_a_tap_does() -> None:
    out = _run("leadNames")
    assert out["touch"]["before"] == [
        "Fieldwork, in the lead",
        "Brightwater, show it in the lead",
        "Salt, show it in the lead",
    ]
    assert out["touch"]["replaced"] == [
        "Brightwater, show it in the lead",
        "Salt, in the lead",
    ]
    assert out["mouse"]["before"] == ["Resume Fieldwork", "Resume Brightwater", "Resume Salt"]
    assert out["mouse"]["replaced"] == ["Resume Brightwater", "Resume Salt"]
