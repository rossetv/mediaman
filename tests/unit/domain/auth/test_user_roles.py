"""Roles on users: validation, the last-admin guard and the CLI default."""

from __future__ import annotations

import base64
import hashlib
import sqlite3
import sys

import pytest

from mediaman.domain.auth import cli as cli_mod
from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import (
    LastAdminError,
    create_user,
    delete_user,
    get_user_role,
    list_users,
    set_user_role,
    user_must_change_password,
)
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_admin_user

_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
_VERIFIER = "v" * 50
_CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(_VERIFIER.encode()).digest()).rstrip(b"=").decode()
)


def _id(conn, username):
    return conn.execute("SELECT id FROM admin_users WHERE username=?", (username,)).fetchone()["id"]


def test_create_user_defaults_to_admin_and_accepts_viewer(conn):
    create_user(conn, "amy", "password1234", enforce_policy=False)
    create_user(conn, "vic", "password1234", enforce_policy=False, role="viewer")

    assert get_user_role(conn, "amy") == "admin"
    assert get_user_role(conn, "vic") == "viewer"
    assert {u["username"]: u["role"] for u in list_users(conn)} == {"amy": "admin", "vic": "viewer"}
    assert get_user_role(conn, "ghost") is None


def test_create_user_rejects_an_unknown_role_and_writes_nothing(conn):
    with pytest.raises(ValueError):
        create_user(conn, "amy", "password1234", enforce_policy=False, role="owner")

    assert list_users(conn) == []


def test_create_user_can_flag_the_account_for_a_password_change(conn):
    create_user(conn, "amy", "password1234", enforce_policy=False, must_change_password=True)
    create_user(conn, "bo", "password1234", enforce_policy=False)

    assert user_must_change_password(conn, "amy") is True
    assert user_must_change_password(conn, "bo") is False


def test_the_last_admin_cannot_be_demoted(conn):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="vic", role="viewer")

    with pytest.raises(LastAdminError):
        set_user_role(conn, "amy", "viewer")

    assert get_user_role(conn, "amy") == "admin"


def test_an_admin_can_be_demoted_while_another_admin_remains(conn):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="bo")

    assert set_user_role(conn, "amy", "viewer") is True

    assert get_user_role(conn, "amy") == "viewer"
    with pytest.raises(LastAdminError):
        set_user_role(conn, "bo", "viewer")


def test_a_viewer_can_be_promoted_and_an_unknown_user_is_reported(conn):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="vic", role="viewer")

    assert set_user_role(conn, "vic", "admin") is True
    assert set_user_role(conn, "ghost", "admin") is False
    with pytest.raises(ValueError):
        set_user_role(conn, "vic", "root")


def _claude(conn, username):
    """One connected Claude, one approval not yet collected, and the ten minutes running."""
    user_id = _id(conn, username)
    client_id = store.register_client(conn, {"redirect_uris": [_CALLBACK]})

    def approve():
        store.open_window(conn, user_id)
        return store.issue_code(
            conn,
            client_id=client_id,
            user_id=user_id,
            display_name="Claude",
            redirect_uri=_CALLBACK,
            code_challenge=_CHALLENGE,
        )

    store.exchange_code(
        conn,
        code=approve(),
        client_id=client_id,
        redirect_uri=_CALLBACK,
        code_verifier=_VERIFIER,
    )
    approve()


def _claude_rows(conn, username):
    """How many connections, uncollected approvals and windows *username* has."""
    return tuple(
        conn.execute(f"SELECT COUNT(*) FROM {table}", (_id(conn, username),)).fetchone()[0]
        for table in (
            "mcp_connections WHERE user_id = ?",
            "oauth_codes WHERE user_id = ? AND used = 0",
            "claude_windows WHERE user_id = ?",
        )
    )


def test_a_viewer_made_an_admin_loses_their_claude_and_nobody_else_does(conn):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="vic", role="viewer")
    insert_admin_user(conn, username="bob", role="viewer")
    _claude(conn, "vic")
    _claude(conn, "bob")

    set_user_role(conn, "vic", "admin")

    assert _claude_rows(conn, "vic") == (0, 0, 0)
    assert _claude_rows(conn, "bob") == (1, 1, 1)


@pytest.mark.parametrize(("was", "becomes"), [("admin", "admin"), ("admin", "viewer")])
def test_a_role_change_other_than_up_keeps_the_claude(conn, was, becomes):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="vic", role=was)
    _claude(conn, "vic")

    set_user_role(conn, "vic", becomes)

    assert _claude_rows(conn, "vic") == (1, 1, 1)


def test_a_promotion_that_rolls_back_keeps_the_claude(conn, monkeypatch):
    insert_admin_user(conn, username="vic", role="viewer")
    _claude(conn, "vic")

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr("mediaman.shared.audit.security_event_or_raise", fail)
    with pytest.raises(sqlite3.OperationalError):
        set_user_role(conn, "vic", "admin", audit_actor="amy")

    assert get_user_role(conn, "vic") == "viewer"
    assert _claude_rows(conn, "vic") == (1, 1, 1)


def test_the_last_admin_cannot_be_deleted_even_when_viewers_remain(conn):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="vic", role="viewer")
    insert_admin_user(conn, username="cal", role="viewer")

    assert delete_user(conn, _id(conn, "amy"), "cal") is False

    assert get_user_role(conn, "amy") == "admin"


def test_a_viewer_can_be_deleted_and_so_can_an_admin_when_another_remains(conn):
    insert_admin_user(conn, username="amy")
    insert_admin_user(conn, username="bo")
    insert_admin_user(conn, username="vic", role="viewer")

    assert delete_user(conn, _id(conn, "vic"), "amy") is True
    assert delete_user(conn, _id(conn, "bo"), "amy") is True
    assert [u["username"] for u in list_users(conn)] == ["amy"]


class TestCreateUserCli:
    def _run(self, monkeypatch, tmp_path, *extra):
        monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "0123456789abcdef" * 4)
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "mediaman-create-user",
                "--username",
                "newbie",
                "--password",
                "Correct-Horse-9!x",
                *extra,
            ],
        )
        cli_mod.create_user_cli()
        conn = init_db(str(tmp_path / "mediaman.db"))
        try:
            return get_user_role(conn, "newbie")
        finally:
            conn.close()

    def test_role_defaults_to_admin(self, monkeypatch, tmp_path):
        assert self._run(monkeypatch, tmp_path) == "admin"

    def test_role_viewer_creates_a_viewer(self, monkeypatch, tmp_path):
        assert self._run(monkeypatch, tmp_path, "--role", "viewer") == "viewer"

    def test_an_unknown_role_is_refused(self, monkeypatch, tmp_path):
        with pytest.raises(SystemExit) as excinfo:
            self._run(monkeypatch, tmp_path, "--role", "owner")

        assert excinfo.value.code == 2
