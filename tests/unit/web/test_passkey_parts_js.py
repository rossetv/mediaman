"""The six code boxes and the recovery codes (passkey-parts.js), run under node."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "passkey_parts_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_letters_are_dropped_and_the_next_box_is_marked():
    assert _out()["typed"] == ["1", "2", "<", "", "", ""]


def test_a_pasted_code_with_a_space_is_sent_once():
    assert _out()["full"] == ["123456"]


def test_the_boxes_take_nothing_while_the_code_is_checked():
    checked = _out()["whileChecked"]
    assert checked["readOnly"] and checked["sent"] == 1


def test_a_refused_code_empties_the_boxes_until_the_next_digit():
    out = _out()
    refused = out["refused"]
    assert (refused["value"], refused["invalid"], refused["focused"]) == ("", "true", True)
    assert "is-bad" in refused["classes"]
    assert refused["cells"][0] == "<"
    assert "is-bad" not in out["next"]["classes"]
    assert out["next"]["invalid"] is None
    # The same digits again, after a refusal, are sent again.
    assert out["again"] == 2


def test_boxes_switched_off_for_a_wait_come_back():
    out = _out()
    assert out["off"]["disabled"] and "is-off" in out["off"]["classes"]
    assert not out["on"]["disabled"] and "is-off" not in out["on"]["classes"]


def test_only_the_newest_codes_are_listed_copied_and_saved():
    out = _out()
    assert out["listed"] == ["AAAA-BBBB", "CCCC-DDDD"]
    assert out["clipboard"] == ["AAAA-BBBB\nCCCC-DDDD"]
    assert out["files"] == [
        "mediaman recovery codes for amy. Each works once.\nAAAA-BBBB\nCCCC-DDDD\n"
    ]
    assert out["said"] == ["Copied", "Saved"]
    assert out["after"] == ["Copy", "Download"]
