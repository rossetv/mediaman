"""The passkey on the sign-in page and the second step, run under node against a fake DOM."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "login_step_harness.js"
_SIGN_IN = "/api/auth/passkey"


def _run(**opts) -> dict:
    return run_harness(HARNESS, json.dumps(opts))


def _sent(out: dict) -> list[dict]:
    return [c["body"] for c in out["calls"] if c["url"] == _SIGN_IN]


def test_a_passkey_signs_in_to_the_page_asked_for_with_its_hash():
    out = _run(press=True, href="https://mm.test/login?next=%2Fpair#4821")
    assert _sent(out) == [
        {"id": "c1", "credential": {"id": "cred"}, "remember": True, "next": "/pair"}
    ]
    assert out["assigned"] == ["/pair#4821"]


@pytest.mark.parametrize("how", [{"press": True}, {"offered": True}])
def test_an_unticked_keep_me_signed_in_holds_for_a_passkey_too(how):
    assert [body["remember"] for body in _sent(_run(unticked=True, **how))] == [False]


def test_a_browser_without_passkeys_has_the_page_as_it_was():
    out = _run(noPasskeys=True)
    assert (out["parts"], out["quiet"], out["calls"]) == ([False], False, [])
    drawn = _run()
    assert (drawn["parts"], drawn["quiet"]) == ([True], True)


def test_a_passkey_the_browser_turns_down_is_said_and_nothing_is_sent():
    out = _run(press=True, refuse=True)
    assert (out["lines"], _sent(out), out["assigned"]) == (["login-passkey"], [], [])


@pytest.mark.parametrize(
    ("reply", "line", "where"),
    [
        ([400, {"error": "passkey_failed"}], ["login-passkey"], []),
        ([429, {"error": "too_many_requests"}, {"Retry-After": "120"}], ["login-limit"], []),
        ([502, {}], ["login-down"], []),
        ([409, {"error": "step_over"}], [], ["/login?again=1"]),
    ],
)
def test_a_sign_in_the_server_turns_down_says_what_happened(reply, line, where):
    out = _run(press=True, replies={_SIGN_IN: reply})
    assert (out["lines"], out["assigned"]) == (line, where)
    if reply[0] == 429:
        assert "2 minutes" in out["words"]


def test_offline_the_passkey_asks_the_server_nothing_and_says_so():
    out = _run(press=True, offline=True)
    assert (out["lines"], _sent(out)) == (["login-down"], [])


def test_the_admins_step_takes_its_options_from_the_step():
    out = _run(page="passkey", press=True)
    assert [c["url"] for c in out["calls"]] == ["/login/step/passkey", _SIGN_IN]
    assert out["parts"] == [True, True] and out["none"] == [False]


def test_the_admins_step_in_a_browser_without_passkeys_keeps_the_line_that_says_so():
    out = _run(page="passkey", noPasskeys=True)
    assert (out["parts"], out["calls"], out["lines"][-1:]) == ([False, False], [], ["none"])


def test_the_second_step_keeps_the_hash_and_the_page_asked_for():
    out = _run(
        page="passkey",
        href="https://mm.test/login/step#4821",
        stored={"mm.signin.next": "/pair"},
    )
    assert out["actions"] == ["/login/step#4821", "/login#4821"]
    assert out["next"] == "/pair"


@pytest.mark.parametrize(("digits", "posted"), [("12345", False), ("123456", True)])
def test_a_code_is_sent_only_once_it_is_whole(digits, posted):
    assert _run(page="code", digits=digits)["posted"] is posted


def test_the_link_to_the_web_address_keeps_the_hash():
    out = _run(page="passkey", href="https://192.0.2.1/login/step#4821")
    assert out["links"] == ["https://mm.test/login#4821"]
