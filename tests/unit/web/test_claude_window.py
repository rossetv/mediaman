"""The ten minutes a person starts in Profile to connect a Claude."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware
from mediaman.web.routes.claude_window import router
from tests.helpers.factories import insert_settings

HOST = "https://media.example.com"
ORIGIN = {"origin": HOST}
PASSWORD = "correct-password-99"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50
# The S256 challenge of VERIFIER.
CHALLENGE = "CrlVwe1WSHWuTQYh3iczmx3aS-faRx6C92k9_hNxl4A"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")


@pytest.fixture
def app(app_factory, conn):
    insert_settings(conn, base_url=HOST)
    app = app_factory(router, conn=conn)
    app.add_middleware(ViewerGuardMiddleware)
    app.add_middleware(CSRFOriginMiddleware)
    return app


def _client(app, conn, username: str, role: str) -> TestClient:
    create_user(conn, username, PASSWORD, enforce_policy=False, role=role)
    client = TestClient(app, base_url=HOST)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, username))
    return client


def _start(client):
    return client.post("/api/account/claude", headers=ORIGIN)


def _read(client) -> dict:
    return client.get("/api/account/claude").json()


def test_an_admin_starts_it_only_with_a_touch(app, conn):
    amy = _client(app, conn, "amy", "admin")
    refused = _start(amy)
    assert (refused.status_code, refused.json()["reauth_required"]) == (403, True)
    assert _read(amy)["ends_at"] is None

    # A passkey ticket already given counts, as on any sign-in that has one.
    grant_recent_reauth(conn, amy.cookies[HOST_SESSION_COOKIE], "amy", method="passkey")

    assert _start(amy).json()["open"] is True


def test_a_viewer_is_not_asked_and_has_ten_minutes(app, conn):
    bob = _client(app, conn, "bob", "viewer")
    body = _start(bob).json()
    left = datetime.fromisoformat(body["ends_at"]) - datetime.fromisoformat(body["now"])
    assert 590 < left.total_seconds() <= 600
    assert (body["open"], body["connected"], body["address"]) == (True, None, f"{HOST}/mcp")
    assert conn.execute(
        "SELECT 1 FROM audit_log WHERE action = 'sec:mcp.window_opened' AND actor = 'bob'"
    ).fetchone()


def test_reading_starts_nothing(app, conn):
    bob = _client(app, conn, "bob", "viewer")
    body = _read(bob)
    assert (body["open"], body["ends_at"]) == (False, None)
    assert conn.execute("SELECT COUNT(*) FROM claude_windows").fetchone()[0] == 0


def test_stop_ends_it(app, conn):
    bob = _client(app, conn, "bob", "viewer")
    _start(bob)
    body = bob.delete("/api/account/claude", headers=ORIGIN).json()
    assert (body["open"], body["ends_at"]) == (False, None)


def test_without_a_web_address_nothing_starts(app, conn):
    bob = _client(app, conn, "bob", "viewer")
    conn.execute("UPDATE settings SET value = '' WHERE key = 'base_url'")
    conn.commit()
    assert _start(bob).status_code == 409
    assert _read(bob)["address"] is None


def test_it_names_the_claude_it_connected_and_a_disconnected_one_no_more(app, conn):
    bob = _client(app, conn, "bob", "viewer")
    _start(bob)
    client_id = store.register_client(conn, {"redirect_uris": [CALLBACK]})
    user_id = conn.execute("SELECT id FROM admin_users").fetchone()[0]
    code = store.issue_code(
        conn,
        client_id=client_id,
        user_id=user_id,
        display_name="Claude",
        redirect_uri=CALLBACK,
        code_challenge=CHALLENGE,
    )
    pair = store.exchange_code(
        conn, code=code, client_id=client_id, redirect_uri=CALLBACK, code_verifier=VERIFIER
    )
    body = _read(bob)
    assert (body["open"], body["connected"]) == (False, pair.connection_public_id)

    store.revoke_connection(conn, user_id, pair.connection_public_id)

    assert _read(bob)["connected"] is None
