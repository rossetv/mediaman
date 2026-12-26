"""Tests for the OAuth endpoints and discovery documents."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.config import Config
from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.oauth.pending import read_pending
from mediaman.domain.auth.password_hash import create_user
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.routes import oauth as oauth_routes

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
_TEMPLATES = Path(mediaman.web.__file__).parent / "templates"


@pytest.fixture(autouse=True)
def _fresh_limiters():
    for limiter in (
        oauth_routes._register_limiter,
        oauth_routes._token_client_limiter,
        oauth_routes._token_ip_limiter,
        oauth_routes._authorize_limiter,
    ):
        limiter.reset()


@pytest.fixture(autouse=True)
def mails(monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        oauth_routes,
        "mail_claude_connected",
        lambda username, *, name, secret_key: sent.append((username, name)),
    )
    return sent


def _set_base(conn, value):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2030-01-01')",
        (value,),
    )
    conn.commit()


@pytest.fixture
def db(db_path):
    c = init_db(str(db_path))
    create_user(c, "alice", "correct-password-99", enforce_policy=False)
    _set_base(c, BASE)
    set_connection(c)
    yield c
    c.close()


@pytest.fixture
def app(db, secret_key):
    app = FastAPI()
    app.add_middleware(CSRFOriginMiddleware)
    app.include_router(oauth_routes.router)

    @app.post("/oauth/consent")
    def _consent():
        return {"ok": True}

    @app.post("/mcp")
    @app.delete("/mcp")
    def _mcp():
        return {"ok": True}

    app.state.config = Config(secret_key=secret_key)
    app.state.templates = Jinja2Templates(directory=str(_TEMPLATES))
    app.state.templates.env.globals["static_v"] = ""
    return app


@pytest.fixture
def client(app):
    return TestClient(app, follow_redirects=False)


def _register(client):
    resp = client.post("/oauth/register", json=DCR_BODY)
    assert resp.status_code == 201, resp.text
    return resp.json()["client_id"]


def _authorize_query(client_id, **over):
    q = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "st-1",
        "resource": RESOURCE,
    }
    q.update(over)
    return {k: v for k, v in q.items() if v is not None}


def _issue(db, client_id, resource=RESOURCE):
    uid = db.execute("SELECT id FROM admin_users").fetchone()["id"]
    store.open_window(db, uid)
    return store.issue_code(
        db,
        client_id=client_id,
        user_id=uid,
        display_name="Claude",
        redirect_uri=CALLBACK,
        code_challenge=CHALLENGE,
        resource=resource,
    )


def _exchange(client, client_id, code, **over):
    data = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": CALLBACK,
        "code_verifier": VERIFIER,
        "resource": RESOURCE,
    }
    data.update(over)
    return client.post("/oauth/token", data=data)


class TestDiscovery:
    def test_authorization_server_document(self, client):
        doc = client.get("/.well-known/oauth-authorization-server").json()
        assert doc["issuer"] == BASE
        assert doc["authorization_endpoint"] == f"{BASE}/oauth/authorize"
        assert doc["token_endpoint"] == f"{BASE}/oauth/token"
        assert doc["registration_endpoint"] == f"{BASE}/oauth/register"
        assert doc["revocation_endpoint"] == f"{BASE}/oauth/revoke"
        assert doc["code_challenge_methods_supported"] == ["S256"]
        assert doc["token_endpoint_auth_methods_supported"] == ["none"]
        assert "scopes_supported" not in doc

    @pytest.mark.parametrize(
        "path",
        ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"],
    )
    def test_resource_is_base_mcp_exactly(self, client, path):
        doc = client.get(path).json()
        assert doc["resource"] == RESOURCE
        assert doc["authorization_servers"] == [BASE]

    def test_a_trailing_slash_in_the_setting_is_not_doubled(self, client, db):
        _set_base(db, BASE + "/")
        assert client.get("/.well-known/oauth-protected-resource").json()["resource"] == RESOURCE

    def test_the_setting_is_read_on_every_request(self, client, db):
        _set_base(db, "https://other.example.org")
        doc = client.get("/.well-known/oauth-authorization-server").json()
        assert doc["issuer"] == "https://other.example.org"


class TestFeatureSwitch:
    @pytest.mark.parametrize(
        "value",
        [
            "",
            "http://media.example.com",
            "https://media.example.com/?x=1",
            "https://bob@media.example.com",
        ],
    )
    def test_everything_is_404_unless_base_is_https(self, client, db, value):
        _set_base(db, value)
        for method, path in [
            ("get", "/.well-known/oauth-authorization-server"),
            ("get", "/.well-known/oauth-protected-resource"),
            ("get", "/.well-known/oauth-protected-resource/mcp"),
            ("get", "/oauth/authorize"),
            ("post", "/oauth/token"),
            ("post", "/oauth/register"),
            ("post", "/oauth/revoke"),
        ]:
            assert getattr(client, method)(path).status_code == 404, path


class TestRegister:
    def test_claude_body_registers_a_public_client(self, client):
        resp = client.post("/oauth/register", json=DCR_BODY)
        assert resp.status_code == 201
        body = resp.json()
        assert body["client_id"] and "client_secret" not in body
        assert body["token_endpoint_auth_method"] == "none"
        assert body["redirect_uris"] == [CALLBACK]

    def test_foreign_redirect_is_refused(self, client):
        resp = client.post(
            "/oauth/register", json={**DCR_BODY, "redirect_uris": ["https://evil.example/cb"]}
        )
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_redirect_uri"

    def test_secret_clients_are_refused(self, client):
        resp = client.post(
            "/oauth/register", json={**DCR_BODY, "token_endpoint_auth_method": "client_secret_post"}
        )
        assert resp.status_code == 400

    def test_not_json_is_refused(self, client):
        resp = client.post("/oauth/register", content=b"nope")
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_client_metadata"

    def test_thirty_first_in_an_hour_is_limited(self, client):
        for _ in range(30):
            assert client.post("/oauth/register", json=DCR_BODY).status_code == 201
        resp = client.post("/oauth/register", json=DCR_BODY)
        assert resp.status_code == 429
        assert int(resp.headers["retry-after"]) >= 1

    def test_a_full_house_of_clients_mid_sign_in_refuses_with_503(self, client, monkeypatch):
        monkeypatch.setattr(store, "UNAPPROVED_CLIENT_CAP", 1)
        client_id = _register(client)
        assert client.get("/oauth/authorize", params=_authorize_query(client_id)).status_code == 303
        resp = client.post("/oauth/register", json=DCR_BODY)
        assert resp.status_code == 503
        assert resp.json()["error"] == "temporarily_unavailable"


class TestAuthorize:
    def test_redirects_to_consent_with_a_readable_pending(self, client, app):
        client_id = _register(client)
        resp = client.get("/oauth/authorize", params=_authorize_query(client_id))
        assert resp.status_code == 303
        target = urlsplit(resp.headers["location"])
        assert target.path == "/oauth/consent"
        token = parse_qs(target.query)["req"][0]
        pending = read_pending(app.state.config.secret_key, token)
        assert pending is not None
        assert (pending.client_id, pending.redirect_uri) == (client_id, CALLBACK)
        assert (pending.state, pending.code_challenge) == ("st-1", CHALLENGE)
        assert pending.resource == RESOURCE

    def test_unknown_client_gets_the_page_not_a_redirect(self, client):
        resp = client.get("/oauth/authorize", params=_authorize_query("gone"))
        assert resp.status_code == 400
        assert "location" not in resp.headers
        assert "This connection was removed" in resp.text
        assert (
            "Remove mediaman in Claude, then start again in Profile → Connect Claude." in resp.text
        )

    def test_unregistered_redirect_is_never_followed(self, client):
        client_id = _register(client)
        resp = client.get(
            "/oauth/authorize",
            params=_authorize_query(client_id, redirect_uri="https://evil.example/cb"),
        )
        assert resp.status_code == 400
        assert "location" not in resp.headers

    def test_a_request_without_a_redirect_is_never_redirected(self, client):
        client_id = _register(client)
        query = _authorize_query(client_id)
        del query["redirect_uri"]
        resp = client.get("/oauth/authorize", params=query)
        assert resp.status_code == 400
        assert "location" not in resp.headers

    def test_the_61st_authorize_in_a_minute_from_one_address_is_limited(self, client):
        for _ in range(60):
            assert client.get("/oauth/authorize", params={"client_id": "gone"}).status_code == 400
        resp = client.get("/oauth/authorize", params={"client_id": "gone"})
        assert resp.status_code == 429
        assert "Retry-After" in resp.headers

    def test_plain_pkce_is_refused_back_to_the_client(self, client):
        client_id = _register(client)
        resp = client.get(
            "/oauth/authorize", params=_authorize_query(client_id, code_challenge_method="plain")
        )
        assert resp.status_code == 303
        loc = urlsplit(resp.headers["location"])
        assert f"{loc.scheme}://{loc.netloc}{loc.path}" == CALLBACK
        query = parse_qs(loc.query)
        assert query["error"] == ["invalid_request"] and query["state"] == ["st-1"]

    def test_a_wrong_resource_is_refused(self, client):
        client_id = _register(client)
        resp = client.get(
            "/oauth/authorize",
            params=_authorize_query(client_id, resource="https://other.example/mcp"),
        )
        assert parse_qs(urlsplit(resp.headers["location"]).query)["error"] == ["invalid_target"]


class TestTokenFlow:
    def test_register_authorize_code_exchange_refresh_revoke(self, client, db, app):
        client_id = _register(client)
        auth = client.get("/oauth/authorize", params=_authorize_query(client_id))
        token = parse_qs(urlsplit(auth.headers["location"]).query)["req"][0]
        pending = read_pending(app.state.config.secret_key, token)
        code = _issue(db, client_id, resource=pending.resource)

        resp = _exchange(client, client_id, code)
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-store"
        pair = resp.json()
        assert pair["token_type"] == "Bearer" and pair["expires_in"] == 3600
        assert store.connection_for_token(db, pair["access_token"]) is not None

        refreshed = client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": pair["refresh_token"],
                "resource": RESOURCE,
            },
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["refresh_token"] != pair["refresh_token"]

        gone = client.post(
            "/oauth/revoke",
            data={"token": refreshed.json()["refresh_token"], "client_id": client_id},
        )
        assert gone.status_code == 200
        assert store.connection_for_token(db, refreshed.json()["access_token"]) is None

    def test_a_new_connection_is_logged_and_mailed_once(self, client, db, mails):
        client_id = _register(client)
        pair = _exchange(client, client_id, _issue(db, client_id)).json()
        client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": pair["refresh_token"],
            },
        )

        assert mails == [("alice", "Claude")]
        rows = db.execute("SELECT actor FROM audit_log WHERE action = 'sec:mcp.connected'")
        assert [row["actor"] for row in rows] == ["alice"]

    def test_pkce_mismatch_is_invalid_grant(self, client, db, mails):
        client_id = _register(client)
        resp = _exchange(client, client_id, _issue(db, client_id), code_verifier="w" * 50)
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_grant"
        assert mails == []

    def test_a_code_works_once(self, client, db):
        client_id = _register(client)
        code = _issue(db, client_id)
        assert _exchange(client, client_id, code).status_code == 200
        assert _exchange(client, client_id, code).json()["error"] == "invalid_grant"

    def test_unknown_client_is_401_invalid_client(self, client, db):
        client_id = _register(client)
        code = _issue(db, client_id)
        db.execute("DELETE FROM oauth_clients")
        db.commit()
        resp = _exchange(client, client_id, code)
        assert resp.status_code == 401
        assert resp.json()["error"] == "invalid_client"

    def test_must_change_password_is_invalid_grant(self, client, db):
        client_id = _register(client)
        code = _issue(db, client_id)
        db.execute("UPDATE admin_users SET must_change_password = 1")
        db.commit()
        assert _exchange(client, client_id, code).json()["error"] == "invalid_grant"

    def test_wrong_resource_is_invalid_grant(self, client, db):
        client_id = _register(client)
        resp = _exchange(
            client, client_id, _issue(db, client_id), resource="https://other.example/mcp"
        )
        assert resp.json()["error"] == "invalid_grant"

    def test_error_shapes(self, client):
        assert (
            client.post("/oauth/token", data={"grant_type": "password", "client_id": "c"}).json()[
                "error"
            ]
            == "unsupported_grant_type"
        )
        assert client.post("/oauth/token", data={}).json()["error"] == "invalid_request"

    def test_refusals_are_audited_without_the_secret(self, client, db):
        client_id = _register(client)
        _exchange(client, client_id, "SECRET-CODE-VALUE")
        rows = db.execute("SELECT action, detail FROM audit_log WHERE media_item_id='_security'")
        rows = rows.fetchall()
        assert any(r["action"] == "sec:oauth.token_refused" for r in rows)
        assert all("SECRET-CODE-VALUE" not in (r["detail"] or "") for r in rows)

    def test_revoking_an_unknown_token_is_still_200(self, client):
        for data in ({"token": "nope", "client_id": "c"}, {}):
            assert client.post("/oauth/revoke", data=data).status_code == 200


class TestTokenLimits:
    def test_per_client_31st_in_a_minute_is_limited(self, client):
        for _ in range(30):
            assert client.post("/oauth/token", data={"client_id": "c1"}).status_code == 400
        resp = client.post("/oauth/token", data={"client_id": "c1"})
        assert resp.status_code == 429
        assert client.post("/oauth/token", data={"client_id": "c2"}).status_code == 400

    def test_another_address_cannot_spend_a_clients_budget(self, client, monkeypatch):
        address = ["198.51.100.1"]
        monkeypatch.setattr(oauth_routes, "get_client_ip", lambda request: address[0])
        for _ in range(30):
            assert client.post("/oauth/token", data={"client_id": "c1"}).status_code == 400
        assert client.post("/oauth/token", data={"client_id": "c1"}).status_code == 429
        address[0] = "198.51.100.2"
        assert client.post("/oauth/token", data={"client_id": "c1"}).status_code == 400

    def test_successful_exchanges_do_not_count_toward_the_client_budget(self, client, db):
        client_id = _register(client)
        for _ in range(31):
            assert _exchange(client, client_id, _issue(db, client_id)).status_code == 200
        assert _exchange(client, client_id, "wrong").status_code == 400

    def test_per_ip_301st_in_a_minute_is_limited(self, client):
        for i in range(300):
            assert client.post("/oauth/token", data={"client_id": f"c{i}"}).status_code == 400
        assert client.post("/oauth/token", data={"client_id": "fresh"}).status_code == 429


class TestCsrf:
    FOREIGN = {"Origin": "https://evil.example"}

    @pytest.mark.parametrize("path", ["/oauth/token", "/oauth/register", "/oauth/revoke"])
    def test_machine_endpoints_are_not_csrf_blocked(self, client, path):
        client.cookies.set(HOST_SESSION_COOKIE, "some-session")
        assert client.post(path, headers=self.FOREIGN).status_code != 403

    @pytest.mark.parametrize("method", ["post", "delete"])
    def test_mcp_is_not_csrf_blocked(self, client, method):
        client.cookies.set(HOST_SESSION_COOKIE, "some-session")
        assert getattr(client, method)("/mcp", headers=self.FOREIGN).status_code == 200

    def test_consent_post_still_is(self, client):
        client.cookies.set(HOST_SESSION_COOKIE, "some-session")
        assert client.post("/oauth/consent", headers=self.FOREIGN).status_code == 403
