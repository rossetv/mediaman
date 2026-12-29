"""Pairing a TV from the panel: six numbers, then two, and every refusal said in place.

The real scripts run under node against a small fake DOM.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_tvs_harness.js"
STOP = "/api/tvs/pair/stop"


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


def test_the_six_digits_then_the_two_pair_the_tv_which_can_then_be_named() -> None:
    out = _run("paired")
    assert out["first"] == [
        "Open mediaman.example.com/tv on the TV, then type the six digits it shows.",
        6,
        "Next",
        True,
    ]
    assert out["full"] is False
    assert out["second"] == [
        "Only if the TV is in front of you, type the two digits it shows now.",
        2,
        "Pair",
        True,
    ]
    assert out["posted"] == [
        ["/api/tvs/pair/open", {"code": "123456"}],
        ["/api/tvs/pair", {"code": "123456", "match": "42"}],
    ]
    assert (out["open"], out["cards"][-1]) == (False, "TV")
    assert out["toasts"] == ["The TV is pairedName it"]
    assert out["later"] == "On, nothing playing"  # read again once the TV has called
    assert out["patched"] == [["/api/tvs/9", {"name": "Kitchen"}]]
    assert "Kitchen is readyUndo" in out["named"]


def test_a_tv_others_are_paired_with_keeps_its_name() -> None:
    assert _run("paired", people=["amy", "bob"])["toasts"] == ["The TV is paired"]


@pytest.mark.parametrize(
    ("step", "error", "status", "said", "boxes"),
    [
        (1, "wrong_code", 404, "That code isn’t right", [""] * 6),
        (1, "too_many_tries", 429, "Too many wrong codes.", [""] * 6),
        (1, "too_many_tvs", 409, "You have as many TVs as you can.", [""] * 6),
        (1, "boom", 500, "Something went wrong.", list("123456")),
        (2, "wrong_match", 409, "That wasn’t the number, so nothing was paired.", [""] * 6),
        (2, "wrong_code", 404, "The code ran out, so nothing was paired.", [""] * 6),
        (2, "too_many_tries", 429, "Too many wrong codes.", [""] * 6),
    ],
)
def test_each_refusal_is_said_in_the_dialog_where_it_happened(
    step: int, error: str, status: int, said: str, boxes: list[str]
) -> None:
    out = _run("refused", step=step, error=error, status=status)
    assert out["open"] is True
    assert out["said"].startswith(said)
    assert out["boxes"] == boxes
    assert out["stopped"] == 0


@pytest.mark.parametrize("when", ["number", "leaving", "asking"])
def test_closed_half_way_the_pairing_is_stopped(when: str) -> None:
    out = _run("closed", when=when)
    assert out == {"open": False, "stopped": [[STOP, {"code": "123456"}]]}


@pytest.mark.parametrize(
    ("there", "expected"),
    [
        (True, {"open": False, "toasts": ["The TV is pairedName it"], "boxes": 0}),
        (False, {"open": True, "toasts": [], "boxes": 6}),
    ],
)
def test_with_the_last_answer_lost_the_list_of_tvs_says_whether_it_paired(
    there: bool, expected: dict[str, Any]
) -> None:
    assert _run("lost", there=there) == expected


def test_closed_before_the_tv_was_asked_there_is_nothing_to_stop() -> None:
    assert _run("closed", when="before") == {"open": False, "stopped": []}


def test_a_number_not_typed_in_time_goes_back_to_the_code() -> None:
    out = _run("ranOut")
    assert out["boxes"] == 6
    assert out["said"].startswith("The code ran out")
    assert out["stopped"] == 1  # the question alone: a code that ran out needs no stop


def test_the_address_of_pairing_opens_the_page_with_the_dialog() -> None:
    assert _run("address") == {"went": [["tvs", True]], "before": None, "after": "Pair a TV"}
