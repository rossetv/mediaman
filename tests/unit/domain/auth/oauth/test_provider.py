"""Tests for the OAuth rules between the routes and the store."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.auth.oauth import provider, store
from mediaman.domain.auth.oauth.store import OAuthError
from mediaman.domain.auth.password_hash import create_user
from mediaman.platform.db import init_db

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
BASE = "https://media.example.com"
RESOURCE = f"{BASE}/mcp"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
DCR_BODY = {
    "client_name": "Claude",
    "redirect_uris": [CALLBACK],
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "token_endpoint_auth_method": "none",
}


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "alice", "correct-password-99", enforce_policy=False)
    yield c
    c.close()


@pytest.fixture
def uid(conn):
    return conn.execute("SELECT id FROM admin_users WHERE username='alice'").fetchone()["id"]


@pytest.fixture
def client_id(conn):
    return provider.register(conn, dict(DCR_BODY))["client_id"]


def _params(client_id, **over):
    base = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "st",
        "resource": RESOURCE,
    }
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def _setting(conn, value):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2030-01-01')",
        (value,),
    )
    conn.commit()


class TestBaseUrl:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (BASE, BASE),
            (f"{BASE}/", BASE),
            ("http://media.example.com", None),
            ("", None),
            ("media.example.com", None),
            (f"{BASE}?x=1", None),
            (f"{BASE}/mcp", None),
            (f"{BASE}/a/b/", None),
        ],
    )
    def test_only_https_turns_it_on(self, conn, value, expected):
        _setting(conn, value)
        assert provider.oauth_base_url(conn) == expected

    def test_unset_is_off(self, conn):
        assert provider.oauth_base_url(conn) is None


class TestRegister:
    def test_claude_body_gets_a_public_client(self, conn):
        out = provider.register(conn, dict(DCR_BODY))
        assert out["token_endpoint_auth_method"] == "none"
        assert "client_secret" not in out
        assert store.get_client(conn, out["client_id"]) is not None

    def test_defaults_are_public_code_flow(self, conn):
        out = provider.register(conn, {"redirect_uris": [CALLBACK]})
        assert out["grant_types"] == ["authorization_code"]
        assert out["response_types"] == ["code"]
        assert out["token_endpoint_auth_method"] == "none"

    @pytest.mark.parametrize(
        ("over", "error"),
        [
            ({"redirect_uris": ["https://evil.example/cb"]}, "invalid_redirect_uri"),
            ({"token_endpoint_auth_method": "client_secret_post"}, "invalid_client_metadata"),
            ({"grant_types": ["refresh_token"]}, "invalid_client_metadata"),
            (
                {"grant_types": ["authorization_code", "client_credentials"]},
                "invalid_client_metadata",
            ),
            ({"response_types": ["token"]}, "invalid_client_metadata"),
            ({"client_name": "x" * 500}, "invalid_client_metadata"),
        ],
    )
    def test_refuses(self, conn, over, error):
        with pytest.raises(OAuthError) as exc:
            provider.register(conn, {**DCR_BODY, **over})
        assert exc.value.error == error

    def test_body_must_be_an_object(self, conn):
        with pytest.raises(OAuthError):
            provider.register(conn, ["x"])

    def test_unknown_keys_are_not_stored(self, conn):
        out = provider.register(conn, {**DCR_BODY, "evil": "x" * 1000})
        assert "evil" not in out
        assert "evil" not in store.get_client(conn, out["client_id"])


class TestValidateAuthorize:
    def test_good_request(self, conn, client_id):
        req = provider.validate_authorize(conn, _params(client_id), resource=RESOURCE)
        assert (req.client_id, req.redirect_uri, req.state) == (client_id, CALLBACK, "st")
        assert req.code_challenge == CHALLENGE and req.resource == RESOURCE

    def test_resource_defaults_to_ours(self, conn, client_id):
        req = provider.validate_authorize(
            conn, _params(client_id, resource=None), resource=RESOURCE
        )
        assert req.resource == RESOURCE

    def test_unknown_client_is_removed(self, conn):
        with pytest.raises(provider.UnknownClient) as exc:
            provider.validate_authorize(conn, _params("nope"), resource=RESOURCE)
        assert exc.value.removed

    def test_unregistered_redirect_is_never_redirected_to(self, conn, client_id):
        with pytest.raises(provider.UnknownClient) as exc:
            provider.validate_authorize(
                conn,
                _params(client_id, redirect_uri="https://claude.com/api/mcp/auth_callback"),
                resource=RESOURCE,
            )
        assert not exc.value.removed

    def test_a_missing_redirect_is_refused_even_with_one_registered(self, conn, client_id):
        with pytest.raises(provider.UnknownClient) as exc:
            provider.validate_authorize(
                conn, _params(client_id, redirect_uri=None), resource=RESOURCE
            )
        assert not exc.value.removed

    def test_an_authorize_touches_the_client_at_most_once_a_minute(
        self, conn, client_id, monkeypatch
    ):
        now = [datetime(2030, 1, 1, 12, 0, tzinfo=UTC)]
        monkeypatch.setattr(store, "_now", lambda: now[0])

        def seen():
            return conn.execute("SELECT last_seen_at FROM oauth_clients").fetchone()[0]

        provider.validate_authorize(conn, _params(client_id), resource=RESOURCE)
        first = seen()
        now[0] += timedelta(seconds=30)
        provider.validate_authorize(conn, _params(client_id), resource=RESOURCE)
        assert seen() == first
        now[0] += timedelta(minutes=2)
        provider.validate_authorize(conn, _params(client_id), resource=RESOURCE)
        assert seen() != first

    @pytest.mark.parametrize(
        ("over", "error"),
        [
            ({"code_challenge_method": "plain"}, "invalid_request"),
            ({"code_challenge_method": None}, "invalid_request"),
            ({"code_challenge": None}, "invalid_request"),
            ({"code_challenge": "short"}, "invalid_request"),
            ({"response_type": "token"}, "unsupported_response_type"),
            ({"resource": "https://other.example/mcp"}, "invalid_target"),
            ({"state": "s" * 2000}, "invalid_request"),
        ],
    )
    def test_refusals_redirect_back(self, conn, client_id, over, error):
        with pytest.raises(provider.RedirectError) as exc:
            provider.validate_authorize(conn, _params(client_id, **over), resource=RESOURCE)
        assert exc.value.error == error and exc.value.redirect_uri == CALLBACK

    def test_touches_the_client(self, conn, client_id):
        conn.execute("UPDATE oauth_clients SET last_seen_at = '2000-01-01T00:00:00+00:00'")
        provider.validate_authorize(conn, _params(client_id), resource=RESOURCE)
        seen = conn.execute("SELECT last_seen_at FROM oauth_clients").fetchone()[0]
        assert seen > "2000-01-01T00:00:00+00:00"


def _issue(conn, uid, client_id, resource=RESOURCE):
    store.open_window(conn, uid)
    return store.issue_code(
        conn,
        client_id=client_id,
        user_id=uid,
        display_name="Claude",
        redirect_uri=CALLBACK,
        code_challenge=CHALLENGE,
        resource=resource,
    )


def _form(client_id, code, over=None):
    base = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": CALLBACK,
        "code_verifier": VERIFIER,
    }
    base.update(over or {})
    return {k: v for k, v in base.items() if v is not None}


class TestTokenRequest:
    def test_code_then_refresh_then_revoke(self, conn, uid, client_id):
        pair = provider.token_request(conn, _form(client_id, _issue(conn, uid, client_id)))
        assert store.connection_for_token(conn, pair.access_token) is not None
        again = provider.token_request(
            conn,
            {
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": pair.refresh_token,
                "resource": RESOURCE,
            },
        )
        assert again.refresh_token != pair.refresh_token
        store.revoke_token(conn, again.refresh_token, client_id)
        assert store.connection_for_token(conn, again.access_token) is None

    @pytest.mark.parametrize(
        ("over", "error"),
        [
            ({"code_verifier": "w" * 50}, "invalid_grant"),
            ({"redirect_uri": "https://claude.com/api/mcp/auth_callback"}, "invalid_grant"),
            ({"resource": "https://other.example/mcp"}, "invalid_grant"),
            ({"code": "bogus"}, "invalid_grant"),
            ({"code_verifier": None}, "invalid_request"),
            ({"client_id": None}, "invalid_request"),
            ({"grant_type": "password"}, "unsupported_grant_type"),
            ({"grant_type": None}, "invalid_request"),
        ],
    )
    def test_refusals(self, conn, uid, client_id, over, error):
        code = _issue(conn, uid, client_id)
        with pytest.raises(OAuthError) as exc:
            provider.token_request(conn, _form(client_id, code, over))
        assert exc.value.error == error

    def test_unknown_client_refresh_is_invalid_client(self, conn):
        with pytest.raises(OAuthError) as exc:
            provider.token_request(
                conn, {"grant_type": "refresh_token", "client_id": "nope", "refresh_token": "x"}
            )
        assert exc.value.error == "invalid_client"

    def test_must_change_password_is_invalid_grant(self, conn, uid, client_id):
        code = _issue(conn, uid, client_id)
        conn.execute("UPDATE admin_users SET must_change_password = 1")
        conn.commit()
        with pytest.raises(OAuthError) as exc:
            provider.token_request(conn, _form(client_id, code))
        assert exc.value.error == "invalid_grant"


class TestRevokeToken:
    def test_access_token_ends_the_connection(self, conn, uid, client_id):
        pair = provider.token_request(conn, _form(client_id, _issue(conn, uid, client_id)))
        store.revoke_token(conn, pair.access_token, client_id)
        assert store.list_connections(conn, uid) == []

    def test_another_clients_token_changes_nothing(self, conn, uid, client_id):
        pair = provider.token_request(conn, _form(client_id, _issue(conn, uid, client_id)))
        store.revoke_token(conn, pair.refresh_token, "someone-else")
        store.revoke_token(conn, "unknown", client_id)
        assert len(store.list_connections(conn, uid)) == 1
