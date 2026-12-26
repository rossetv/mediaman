"""Role management over the users API: create, list, change, and the last-admin refusals."""

from __future__ import annotations

import pytest

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import (
    LastAdminError,
    get_user_role,
    user_must_change_password,
)
from mediaman.domain.auth.session_store import create_session
from mediaman.web.routes.users import router as users_router
from mediaman.web.routes.users.rate_limits import (
    _REAUTH_LIMITER,
    _USER_CREATE_LIMITER,
    _USER_MGMT_LIMITER,
)
from tests.helpers.factories import insert_admin_user

_STRONG = "Correct-Horse-Battery-9!"
_CALLBACK = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture(autouse=True)
def _reset_limiters():
    for lim in (_USER_MGMT_LIMITER, _USER_CREATE_LIMITER, _REAUTH_LIMITER):
        lim.reset()
    yield
    for lim in (_USER_MGMT_LIMITER, _USER_CREATE_LIMITER, _REAUTH_LIMITER):
        lim.reset()


@pytest.fixture
def client(app_factory, authed_client, conn):
    return authed_client(app_factory(users_router, conn=conn), conn, with_reauth=True)


def _id(conn, username):
    return conn.execute("SELECT id FROM admin_users WHERE username=?", (username,)).fetchone()["id"]


def test_a_user_created_as_viewer_is_a_viewer_who_must_change_their_password(client, conn):
    resp = client.post(
        "/api/users", json={"username": "vic", "password": _STRONG, "role": "viewer"}
    )

    assert resp.status_code == 200
    assert get_user_role(conn, "vic") == "viewer"
    assert user_must_change_password(conn, "vic") is True


def test_a_user_created_as_admin_must_change_their_password_too(client, conn):
    resp = client.post(
        "/api/users", json={"username": "newadmin", "password": _STRONG, "role": "admin"}
    )

    assert resp.status_code == 200
    assert get_user_role(conn, "newadmin") == "admin"
    assert user_must_change_password(conn, "newadmin") is True


def test_an_unknown_role_is_rejected_and_creates_nobody(client, conn):
    resp = client.post("/api/users", json={"username": "vic", "password": _STRONG, "role": "root"})

    assert resp.status_code == 422
    assert get_user_role(conn, "vic") is None


def test_the_listing_carries_each_users_role(client, conn):
    insert_admin_user(conn, username="vic", role="viewer")

    users = {u["username"]: u["role"] for u in client.get("/api/users").json()["users"]}

    assert users == {"admin": "admin", "vic": "viewer"}


def test_the_listing_counts_each_persons_claudes(client, conn):
    insert_admin_user(conn, username="vic", role="viewer")
    insert_admin_user(conn, username="bob", role="viewer")
    client_id = store.register_client(conn, {"redirect_uris": [_CALLBACK]})
    conn.executemany(
        "INSERT INTO mcp_connections (public_id, user_id, client_id, display_name, created_at,"
        " refresh_hash, refresh_expires) VALUES (?, ?, ?, 'Claude', 'x', ?, 'x')",
        [(f"c{n}", _id(conn, "vic"), client_id, f"h{n}") for n in (1, 2)],
    )
    conn.commit()

    users = {u["username"]: u["claudes"] for u in client.get("/api/users").json()["users"]}

    assert users == {"admin": 0, "vic": 2, "bob": 0}


def test_an_admin_can_change_another_users_role(client, conn):
    insert_admin_user(conn, username="vic", role="viewer")
    create_session(conn, "vic")

    resp = client.patch(f"/api/users/{_id(conn, 'vic')}/role", json={"role": "admin"})

    assert resp.status_code == 200
    assert get_user_role(conn, "vic") == "admin"
    # The new admin signs in again; the one who promoted them stays in.
    signed_in = [row["username"] for row in conn.execute("SELECT username FROM admin_sessions")]
    assert signed_in == ["admin"]


def test_changing_a_role_needs_a_recent_reauth(app_factory, authed_client, conn):
    client = authed_client(app_factory(users_router, conn=conn), conn)
    insert_admin_user(conn, username="vic", role="viewer")
    store.open_window(conn, _id(conn, "vic"))

    resp = client.patch(f"/api/users/{_id(conn, 'vic')}/role", json={"role": "admin"})

    assert resp.status_code == 403
    assert resp.json()["reauth_required"] is True
    assert get_user_role(conn, "vic") == "viewer"
    assert store.window_state(conn, _id(conn, "vic")).open


def test_you_cannot_change_your_own_role(client, conn):
    insert_admin_user(conn, username="other")

    resp = client.patch(f"/api/users/{_id(conn, 'admin')}/role", json={"role": "viewer"})

    assert resp.status_code == 400
    assert get_user_role(conn, "admin") == "admin"


def test_a_session_demoted_since_it_signed_in_is_refused(client, conn):
    insert_admin_user(conn, username="other")
    conn.execute("UPDATE admin_users SET role='viewer' WHERE username='admin'")
    conn.commit()

    resp = client.patch(f"/api/users/{_id(conn, 'other')}/role", json={"role": "viewer"})

    assert resp.status_code == 403
    assert get_user_role(conn, "other") == "admin"


def test_the_only_admin_deleting_themselves_is_told_they_are_the_last_admin(client, conn):
    insert_admin_user(conn, username="vic", role="viewer")

    resp = client.delete(f"/api/users/{_id(conn, 'admin')}")

    assert resp.status_code == 400
    assert resp.json()["error"] == "last_admin"
    assert get_user_role(conn, "admin") == "admin"


def test_a_role_change_that_would_drop_the_last_admin_is_refused_with_400(
    client, conn, monkeypatch
):
    insert_admin_user(conn, username="vic")

    def _refuse(*_a, **_k):
        raise LastAdminError("vic")

    monkeypatch.setattr("mediaman.web.routes.users.crud.set_user_role", _refuse)

    resp = client.patch(f"/api/users/{_id(conn, 'vic')}/role", json={"role": "viewer"})

    assert resp.status_code == 400
    assert resp.json()["error"] == "last_admin"
    assert "at least one admin" in resp.json()["message"]
