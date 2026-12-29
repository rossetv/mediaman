"""The Downloads pane as the server draws it: what an admin and a viewer get, with downloads on and
switched off."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.factories import insert_admin_user

OFF = "Downloads are switched off on this server."


@pytest.fixture
def pane(conn, monkeypatch, secret_key):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    insert_admin_user(conn, username="alex", role="admin")
    insert_admin_user(conn, username="amy", role="viewer")

    def get(name: str) -> str:
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        answer = client.get("/pane/downloads")
        assert answer.status_code == 200
        return answer.text

    return get


@pytest.mark.parametrize(
    ("name", "engine", "settings", "copies", "off"),
    [
        ("alex", "on", True, True, False),
        ("alex", "off", False, False, True),
        ("amy", "on", False, False, False),
        ("amy", "off", False, False, True),
    ],
)
def test_the_pane_holds_only_what_this_person_may_have(
    pane, monkeypatch, name, engine, settings, copies, off
) -> None:
    monkeypatch.setenv("MEDIAMAN_ENGINE", engine)

    html = pane(name)

    assert "data-dl-list" in html
    assert ("data-dl-settings" in html) is settings
    assert ("data-dl-copies" in html) is copies
    assert ('data-view="downloads/indexer-*"' in html) is copies
    assert (OFF in html) is off
