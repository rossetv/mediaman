"""The admin Downloads actions stop answering an admin who sends too many."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_act


@pytest.fixture
def client(db_path, secret_key, monkeypatch):
    conn = init_db(str(db_path))
    app = FastAPI()
    app.include_router(downloads_act.router)
    app.state.config = Config(secret_key=secret_key)
    app.state.db = conn
    set_connection(conn)
    monkeypatch.setattr(downloads_act, "_lookup_dl_item", lambda *a, **k: None)
    create_user(conn, "admin", "password1234", enforce_policy=False)
    test_client = TestClient(app)
    test_client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "admin"))
    return test_client


@pytest.mark.parametrize(
    ("action", "body"),
    [("abandon", {"seasons": []}), ("resume", {}), ("try-again", {})],
)
def test_an_action_sent_too_often_is_refused(client, action, body) -> None:
    url = f"/api/downloads/radarr:Dune/{action}"
    allowed = downloads_act._ITEM_ACTION_LIMITER._max_attempts

    statuses = {client.post(url, json=body).status_code for _ in range(allowed)}
    assert statuses == {404}
    assert client.post(url, json=body).status_code == 429
