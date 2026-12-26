"""The browser's side of passkeys (core/passkey.js, passkey-here.js), run under node."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "passkey_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_browser_is_asked_within_the_press_with_the_server_s_text_as_bytes():
    out = _out()
    assert out["askedAtOnce"]
    assert out["askedFor"]["challenge"] == [251, 255]
    assert out["askedFor"]["user"] == {"id": [1, 2], "name": "amy"}
    assert out["askedFor"]["excludeCredentials"][0]["id"] == [4, 5]
    assert out["usedFor"]["allowCredentials"][0]["id"] == [4, 5]


def test_what_the_browser_hands_back_goes_to_the_server_as_text():
    made = _out()["made"]
    assert (made["id"], made["rawId"], made["authenticatorAttachment"]) == (
        "AQID",
        "AQID",
        "platform",
    )
    assert made["response"] == {
        "clientDataJSON": "-_8",
        "attestationObject": "CQ",
        "transports": ["internal"],
    }
    assert _out()["used"]["response"] == {"signature": "Bw"}


def test_every_refusal_is_failed_and_a_passkey_already_held_is_told_apart():
    out = _out()
    assert out["refused"] == {"message": "failed", "exists": False, "timed": True}
    assert out["held"] == {"message": "failed", "exists": True, "timed": True}
    assert out["noBrowser"] == {"message": "failed", "exists": False, "timed": True}


def test_the_offer_in_the_field_ends_before_another_request_and_says_nothing():
    out = _out()
    assert out["offerEndedBeforeUse"]
    assert out["offerEnded"] is None
    assert out["startedAfterStop"] == 0
    assert out["noOffer"] is None


def test_a_browser_that_cannot_use_a_passkey_is_marked_before_the_page_is_drawn():
    assert _out()["marked"] == [["", True], ["no-passkeys", False], ["no-passkeys", False]]


def test_this_device_is_named_as_the_sign_ins_list_would():
    assert _out()["devices"] == ["iPhone", "phone", "Mac", "computer", "computer"]


def test_an_ipad_that_says_it_is_a_mac_is_named_an_ipad():
    assert _out()["touchMac"] == "iPad"


def test_a_note_is_said_once_and_only_on_a_signed_in_page():
    out = _out()
    assert out["noted"] == "second"
    assert out["keptOnTheWayIn"] == "again"
    assert out["again"] == [
        [
            "Your old passkeys still work. If you lost a device, remove its passkey.",
            True,
            "function",
        ]
    ]
    assert out["opened"] == ["/?you=profile/security"]
    assert out["left"] == 0
    assert out["second"] == ["Second passkey added. You’re all set."]
