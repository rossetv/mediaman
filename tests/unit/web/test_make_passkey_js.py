"""The page that makes a passkey: what it draws, and make-passkey.js run under node."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import security
from tests.helpers.factories import insert_settings
from tests.helpers.node_batch import run_node

_WEB = Path(mediaman.web.__file__).parent
HARNESS = Path(__file__).parent / "js" / "make_passkey_harness.js"
_MADE = "No passkey was made. Try again when you’re ready."
_UNREACHED = "Couldn’t reach mediaman. Check your connection and try again."


@cache
def _out() -> Any:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def page(app_factory: Callable[..., Any], conn: sqlite3.Connection) -> Callable[[str], str]:
    """The page as an admin still to make a passkey gets it, asked for at *address*."""
    insert_settings(conn, base_url="https://media.example.com", setup_finished="true")
    create_user(conn, "amy", "password1234", enforce_policy=False)
    templates = Jinja2Templates(directory=str(_WEB / "templates"))
    app = app_factory(security.router, conn=conn, state_extras={"templates": templates})

    def get(address: str) -> str:
        client = TestClient(app, base_url=address)
        token = create_session(conn, "amy", stage="enrol", ttl_seconds=3600)
        cookie = HOST_SESSION_COOKIE if address.startswith("https") else "session_token"
        client.cookies.set(cookie, token)
        return client.get("/make-passkey?next=/history").text

    return get


def test_at_another_address_the_page_points_to_the_right_one(page: Callable[[str], str]) -> None:
    elsewhere = page("https://10.0.0.5")
    assert 'href="https://media.example.com/history" data-next-link' in elsewhere
    assert 'id="mkp-make"' not in elsewhere and "data-signout" in elsewhere
    there = page("https://media.example.com")
    assert 'id="mkp-make"' in there and "data-next-link" not in there


def test_a_new_passkey_leads_to_the_codes_and_they_to_a_second_one() -> None:
    out = _out()
    assert out["codes"] == {
        "visible": ["codes"],
        "shown": [["AAAA-BBBB"]],
        "name": "iPhone",
        "continueOff": True,
    }
    assert out["ticked"] is False
    assert out["second"] == {"visible": ["second"], "went": []}
    assert out["added"] == {"went": ["/pair#4Q"], "next": ["second"]}
    assert out["notNow"] == {"went": ["/pair#4Q"], "next": []}


def test_a_passkey_that_did_not_go_through_can_be_tried_again() -> None:
    out = _out()
    assert out["cancelled"] == {"said": _MADE, "busy": False}
    assert out["retried"] == ["codes"]
    assert out["down"] == _UNREACHED


def test_a_page_the_server_has_moved_past_goes_where_the_server_is() -> None:
    out = _out()
    assert out["alreadyMade"] == ["reload"]
    assert out["sessionOver"] == ["/login"]


def test_after_a_recovery_code_the_new_passkey_opens_mediaman_with_a_reminder() -> None:
    assert _out()["again"] == {"went": ["/pair#4Q"], "next": ["again"]}


def test_an_admin_back_at_the_codes_with_one_passkey_is_advised_a_second() -> None:
    assert _out()["onlyOne"] == {"visible": ["second"], "went": []}


def test_a_device_that_has_a_passkey_already_is_told_so() -> None:
    said = _out()["exists"]
    assert said.startswith("There is already a passkey here for this account.")
    assert "another device" in said and "security key" in said


def test_codes_replaced_meanwhile_give_way_to_the_ones_there_are_now() -> None:
    out = _out()
    assert out["replaced"] == {
        "said": "These codes were replaced. Save the ones shown now.",
        "shown": ["CCCC-DDDD"],
        "ticked": False,
        "off": True,
        "went": [],
    }
    assert out["savedIds"] == ["one", "two"]


def test_an_admin_who_has_two_passkeys_saves_the_codes_and_is_asked_for_no_more() -> None:
    at = _out()["atCodes"]
    assert at["went"] == ["/pair#4Q"]
    assert "/api/account/passkeys/options" not in at["calls"]


def test_codes_that_did_not_arrive_are_asked_for_again() -> None:
    out = _out()
    assert out["lost"] == {"said": _UNREACHED, "label": "Try again", "off": False}
    assert out["found"] == {"said": "", "shown": [["AAAA-BBBB"]], "off": True}


def test_signing_out_ends_the_session_and_goes_to_sign_in() -> None:
    out = _out()["signOut"]
    assert out == {"calls": ["/api/auth/logout"], "went": ["/login"]}
