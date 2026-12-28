"""The People pane as the server answers it, and what none of its words may say."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import _STATIC_DIR, create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE

# Words that would tell whether an admin can or cannot see what people watch.
_WHO_SEES = re.compile(
    r"only you|(admins?|others|nobody|no one) (can|can’t|cannot|sees?)\b|can see|private", re.I
)


@pytest.fixture
def pane(conn, monkeypatch, secret_key) -> str:
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    create_user(conn, "amy", "Correct-Horse-9-battery", enforce_policy=False, role="admin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))
    return client.get("/pane/people").text


def test_adding_and_keeping_signed_in_are_marked_as_changing(pane) -> None:
    assert re.search(r"<button[^>]*data-pp-add data-changes>.*Add a person</button>", pane)
    select = re.search(r"<select[^>]*data-changes>(.*?)</select>", pane, re.S)
    assert select
    assert re.findall(r'value="(\w+)"', select.group(1)) == ["anywhere", "same_network", "off"]


def test_nothing_says_who_sees_what(pane) -> None:
    scripts = "".join(
        (_STATIC_DIR / "js" / "panel" / name).read_text() for name in ("people.js", "person.js")
    )
    assert _WHO_SEES.findall(pane + scripts) == []
