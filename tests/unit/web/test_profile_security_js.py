"""Security in the Profile pane: profile-security.js run under node."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "profile_security_harness.js"


@cache
def _out() -> dict[str, Any]:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    out: dict[str, Any] = json.loads(result.stdout)
    return out


def test_the_passkey_of_this_sign_in_comes_first_and_the_server_says_which_can_go() -> None:
    admin = _out()["admin"]
    used, other = admin["rows"]
    assert used["name"] == "<b>Amy</b> Used for this sign-in"
    assert used["remove"] is False and other["remove"] is True
    assert used["sub"].endswith("never used") and other["sub"].endswith("used yesterday")
    assert admin["hub"] == "2 passkeys" and admin["devices"] == "3 sign-ins"
    assert admin["left"] == "8 codes left" and admin["two"] is True


def test_the_question_before_remove_says_what_still_signs_you_in() -> None:
    out = _out()
    assert out["removed"]["asked"] == [
        [
            "Remove the passkey on Mac?",
            "It will no longer sign you in; your other passkeys still will. "
            "Other browsers signed in with it are signed out.",
        ]
    ]
    assert out["viewerLast"] == (
        "It will no longer sign you in; your password still will. "
        "Other browsers signed in with it are signed out."
    )
    assert out["removed"]["calls"] == ["DELETE /api/account/passkeys/mac"]
    assert out["removed"]["what"] == ["remove a passkey"]


def test_a_viewer_with_nothing_is_offered_a_passkey_and_two_step() -> None:
    viewer = _out()["viewer"]
    assert viewer == {
        "hub": "Password only",
        "list": True,
        "add": "Add a passkey",
        "addHidden": False,
        "two": False,
        "codes": True,
    }


def test_without_an_https_address_or_a_capable_browser_no_passkey_is_offered() -> None:
    out = _out()
    assert out["noSite"] == {
        "list": True,
        "add": True,
        "note": "Passkeys need mediaman to have an https address.",
        "two": False,
        "hub": "Password only",
    }
    assert out["noPasskeys"]["add"] is True and out["noPasskeys"]["rows"] == 2
    assert out["noPasskeys"]["note"].startswith("This browser can’t make a passkey.")


def test_a_new_passkeys_name_is_sent_only_when_saved() -> None:
    out = _out()
    assert out["cancelled"] == {"calls": [], "toasts": [], "open": False}
    assert out["saved"] == {
        "calls": ['PUT /api/account/passkeys/mac/name {"name":"Kitchen"}'],
        "toasts": ["Saved as Kitchen."],
        "open": False,
    }


def test_the_first_passkeys_name_field_has_the_keyboard() -> None:
    # Without it, Escape closes the pane and not the name.
    assert _out()["firstFocused"] is True


def test_two_step_can_be_turned_on_again_in_the_same_page() -> None:
    assert _out()["typable"] is True


def test_a_refused_code_is_said_in_words_with_the_real_minutes() -> None:
    refused = _out()["refused"]
    assert refused["wrong_code"]["said"].startswith("That code isn’t right")
    assert refused["locked10"] == {
        "said": "Too many wrong codes. Try again in 10 minutes.",
        "off": True,
    }
    assert refused["locked1"]["said"].endswith("in 1 minute.")
    assert refused["codes_needed"]["said"] == "server words"
    assert refused["not_now"]["said"].startswith("That can’t be done")


def test_codes_left_unsaved_are_not_counted_as_the_persons() -> None:
    out = _out()
    assert out["left"]["left"] == "Codes not saved" and out["left"]["list"] == ""
    assert any("weren’t saved" in text for text in out["left"]["toasts"])
    assert out["kept"] == {
        "left": "8 codes left",
        "toasts": [],
        "backs": 1,
        "calls": ['POST /api/account/recovery-codes/saved {"id":"one"}'],
    }


def test_codes_replaced_meanwhile_are_closed_and_said_to_be_dead() -> None:
    replaced = _out()["replaced"]
    assert (replaced["backs"], replaced["list"]) == (1, "")
    assert len(replaced["toasts"]) == 1 and "no longer work" in replaced["toasts"][0]


def test_the_codes_row_goes_by_what_the_server_says_was_saved() -> None:
    assert _out()["codesRow"] == [
        "Codes not saved",
        "8 codes left",
        "No codes left",
        "No codes left",
    ]
    assert _out()["unread"] == ["Codes not saved", "8 codes left"]


def test_the_two_views_opened_by_their_address_alone_give_way_to_security() -> None:
    assert _out()["byAddress"] == ["profile/security", "profile/security"]


def test_away_from_the_web_address_security_links_there_instead_of_offering_add() -> None:
    elsewhere = _out()["elsewhere"]
    assert elsewhere == {
        "add": True,
        "note": "Passkeys for mediaman are made at media.example.com. Open it there.",
        "link": "https://media.example.com/?you=profile/security",
        "rows": 2,
    }
