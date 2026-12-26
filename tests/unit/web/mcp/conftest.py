from __future__ import annotations

import base64
import hashlib
import json

import pytest

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import create_user
from mediaman.platform.db import init_db, set_connection
from mediaman.web.mcp import registry
from mediaman.web.mcp.tools import load_all

BASE = "https://media.example.test"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    """Each test starts with no tools and leaves none behind.

    The real tools are registered first: a tool module registers only on its first import, so
    one first imported while the registry is swapped out would never reach the real one.
    """
    load_all()
    monkeypatch.setattr(registry, "TOOLS", {})


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    set_connection(c)
    create_user(c, "alice", "correct-password-99", enforce_policy=False, role="admin")
    create_user(c, "bob", "correct-password-99", enforce_policy=False, role="viewer")
    c.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES ('base_url', ?, 0, 'x')",
        (json.dumps(BASE),),
    )
    c.commit()
    yield c
    c.close()


def user_id(conn, name):
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()["id"]


def connect(conn, name, client_name="Claude on iPhone"):
    """A live access token for *name*, as the approval flow would have issued it."""
    client_id = store.register_client(conn, {"redirect_uris": [CALLBACK], "client_name": "Claude"})
    store.open_window(conn, user_id(conn, name))
    code = store.issue_code(
        conn,
        client_id=client_id,
        user_id=user_id(conn, name),
        display_name=client_name,
        redirect_uri=CALLBACK,
        code_challenge=CHALLENGE,
    )
    pair = store.exchange_code(
        conn,
        code=code,
        client_id=client_id,
        redirect_uri=CALLBACK,
        code_verifier=VERIFIER,
    )
    return pair.access_token
