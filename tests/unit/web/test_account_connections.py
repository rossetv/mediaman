"""A person's own Claude connections: listed, and revoked one at a time."""

from __future__ import annotations

import base64
import hashlib
import json

import pytest

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import create_user
from mediaman.web.routes.account_connections import router

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
_ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def app(app_factory, conn):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, 'x')",
        (json.dumps("https://media.example.test"),),
    )
    conn.commit()
    return app_factory(router, conn=conn)


def _connect(conn, username: str, name: str) -> store.TokenPair:
    row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    client_id = store.register_client(conn, {"redirect_uris": [CALLBACK], "client_name": "Claude"})
    store.open_window(conn, row["id"])
    code = store.issue_code(
        conn,
        client_id=client_id,
        user_id=row["id"],
        display_name=name,
        redirect_uri=CALLBACK,
        code_challenge=CHALLENGE,
    )
    return store.exchange_code(
        conn,
        code=code,
        client_id=client_id,
        redirect_uri=CALLBACK,
        code_verifier=VERIFIER,
    )


def _public_id(conn, name: str) -> str:
    return conn.execute(
        "SELECT public_id FROM mcp_connections WHERE display_name = ?", (name,)
    ).fetchone()["public_id"]


@pytest.fixture
def mine(app, authed_client, conn):
    client = authed_client(app, conn, username="amy")
    return client


def test_the_list_holds_only_the_signed_in_persons_connections(mine, conn):
    _connect(conn, "amy", "Claude on iPhone")
    create_user(conn, "bob", "correct-password-99", enforce_policy=False)
    _connect(conn, "bob", "Claude on the web")

    body = mine.get("/api/account/connections").json()

    assert [c["display_name"] for c in body["connections"]] == ["Claude on iPhone"]


def test_the_newest_connection_is_listed_first(mine, conn):
    for name, day in (("Claude on the web", "2026-12-02"), ("Claude on iPhone", "2026-12-08")):
        _connect(conn, "amy", name)
        with conn:
            conn.execute(
                "UPDATE mcp_connections SET created_at = ? WHERE display_name = ?",
                (f"{day}T09:00:00+00:00", name),
            )

    names = [c["display_name"] for c in mine.get("/api/account/connections").json()["connections"]]

    assert names == ["Claude on iPhone", "Claude on the web"]


def test_the_list_never_shows_ids_or_tokens(mine, conn):
    pair = _connect(conn, "amy", "Claude on iPhone")

    (connection,) = mine.get("/api/account/connections").json()["connections"]

    assert set(connection) == {"public_id", "display_name", "created_at", "last_used_at"}
    assert pair.access_token not in str(connection)


def test_a_viewer_sees_their_own_list_too(app, viewer_client, conn):
    client = viewer_client(app, conn, username="vee")
    _connect(conn, "vee", "Claude on the web")

    names = [
        c["display_name"] for c in client.get("/api/account/connections").json()["connections"]
    ]

    assert names == ["Claude on the web"]


def test_revoking_ends_the_connection_and_its_tokens(mine, conn):
    pair = _connect(conn, "amy", "Claude on iPhone")
    assert store.connection_for_token(conn, pair.access_token) is not None

    resp = mine.delete(
        f"/api/account/connections/{_public_id(conn, 'Claude on iPhone')}", headers=_ORIGIN
    )

    assert resp.status_code == 200
    assert store.connection_for_token(conn, pair.access_token) is None
    assert mine.get("/api/account/connections").json() == {"connections": []}


def test_another_persons_connection_cannot_be_revoked(mine, conn):
    create_user(conn, "bob", "correct-password-99", enforce_policy=False)
    pair = _connect(conn, "bob", "Claude on the web")

    resp = mine.delete(
        f"/api/account/connections/{_public_id(conn, 'Claude on the web')}", headers=_ORIGIN
    )

    assert resp.status_code == 404
    assert store.connection_for_token(conn, pair.access_token) is not None


def test_signed_out_there_is_no_list_and_no_revoking(app, conn):
    from fastapi.testclient import TestClient

    client = TestClient(app)

    assert client.get("/api/account/connections").status_code == 401
    assert client.delete("/api/account/connections/x", headers=_ORIGIN).status_code == 401


@pytest.mark.parametrize(
    "base", ["", "http://media.example.test", "https://media.example.test/?x=1"]
)
def test_both_endpoints_answer_404_while_the_feature_is_off(mine, conn, base):
    _connect(conn, "amy", "Claude on iPhone")
    public_id = _public_id(conn, "Claude on iPhone")
    conn.execute("UPDATE settings SET value = ? WHERE key = 'base_url'", (json.dumps(base),))
    conn.commit()
    assert mine.get("/api/account/connections").status_code == 404
    assert mine.delete(f"/api/account/connections/{public_id}", headers=_ORIGIN).status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM mcp_connections").fetchone()[0] == 1
