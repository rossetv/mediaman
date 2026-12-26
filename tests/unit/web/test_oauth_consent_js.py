"""Allow with a passkey on the consent page (oauth-consent.js), run under node."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "oauth_consent_harness.js"


@cache
def _out() -> Any:
    return run_harness(HARNESS)


def test_the_passkeys_answer_is_put_in_the_form_and_the_form_posted() -> None:
    allowed = _out()["allowed"]
    assert allowed["asked"] == [["/oauth/consent/options", "a b"]]
    assert [json.loads(field) for field in allowed["sent"]] == [
        {"id": "c1", "credential": {"signed": "x"}}
    ]
    # With the Allow button as the one pressed, so that the post says "allow".
    assert allowed["submitter"]


def test_a_press_is_held_back_until_the_answer_is_in_and_takes_no_second() -> None:
    out = _out()
    held = {"prevented": True, "stopped": True}
    assert out["press"] == held and out["pressedAgain"] == held
    assert len(out["allowed"]["asked"]) == 1


def test_a_passkey_put_away_says_so_and_can_be_tried_again() -> None:
    out = _out()
    put_away = out["putAway"]
    assert put_away["cancelled"] and not put_away["down"]
    assert not put_away["busy"] and put_away["sent"] == []
    assert out["tried"] == 2


def test_a_network_that_fails_is_said_as_that() -> None:
    offline = _out()["offline"]
    assert offline["down"] and not offline["cancelled"] and not offline["busy"]


def test_a_request_that_ran_out_or_changed_goes_to_the_page_again() -> None:
    for moved in _out()["moved"].values():
        assert moved["gone"] == ["/oauth/consent?req=a%20b"]
        assert not moved["down"] and not moved["cancelled"]


def test_a_page_restored_from_the_way_back_can_be_used_again() -> None:
    restored = _out()["restored"]
    assert restored["field"] == "" and not restored["busy"]
