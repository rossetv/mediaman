"""The consent and reauth pages, over HTTP with real sessions and the real templates."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.domain.auth.oauth import pending, store
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.middleware.security_headers import SecurityHeadersMiddleware
from mediaman.web.routes.oauth_consent import router
from mediaman.web.routes.users.rate_limits import _REAUTH_LIMITER
from tests.helpers.factories import insert_settings

TEMPLATES = Path(__file__).parents[3] / "src" / "mediaman" / "web" / "templates"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
PASSWORD = "correct-password-99"
HOST = "https://mm.example.test"
LOOPBACK = "http://127.0.0.1:8123/callback"
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"
MAC = "Mozilla/5.0 (Macintosh)"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    _REAUTH_LIMITER.reset()


@pytest.fixture
def app(app_factory, conn):
    insert_settings(conn, base_url=HOST)
    app = app_factory(router, conn=conn)
    app.state.templates = Jinja2Templates(directory=str(TEMPLATES))
    app.add_middleware(CSRFOriginMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    return app


def _client(app, conn, username: str, role: str) -> TestClient:
    create_user(conn, username, PASSWORD, enforce_policy=False, role=role)
    client = TestClient(app, base_url=HOST, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, username))
    return client


@pytest.fixture
def admin(app, conn):
    return _client(app, conn, "sam", "admin")


@pytest.fixture
def viewer(app, conn):
    return _client(app, conn, "jo", "viewer")


@pytest.fixture
def client_id(conn):
    return store.register_client(
        conn, {"redirect_uris": [CALLBACK], "client_name": "Claude Desktop"}
    )


def _req(secret_key, client_id, *, redirect_uri=CALLBACK, state="st 1&x", resource=None):
    return pending.make_pending(
        secret_key,
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=CHALLENGE,
        resource=resource,
    )


def _post(client, req, decision, **headers):
    return client.post(
        "/oauth/consent",
        data={"req": req, "decision": decision},
        headers={"origin": HOST, **headers},
    )


def _location(resp):
    parts = urlsplit(resp.headers["location"])
    return parts, parse_qs(parts.query)


class TestConsentPage:
    def test_an_admin_is_told_what_claude_may_do_including_deleting(
        self, admin, client_id, secret_key
    ):
        page = admin.get("/oauth/consent", params={"req": _req(secret_key, client_id)})
        assert page.status_code == 200
        assert "Allow Claude to use your library?" in page.text
        assert "Signed in as <b>sam</b> · Admin" in page.text
        assert "Delete or cancel" in page.text
        assert "Viewers never can" not in page.text
        assert 'name="decision" value="allow"' in page.text
        assert 'name="decision" value="deny"' in page.text

    def test_the_decision_form_stops_a_second_submit(self, admin, client_id, secret_key):
        page = admin.get("/oauth/consent", params={"req": _req(secret_key, client_id)})
        assert re.search(r'<form[^>]*action="/oauth/consent"[^>]*\bdata-submit-guard\b', page.text)
        assert "/static/js/submit-guard.js" in page.text

    def test_a_viewer_is_told_claude_cannot_delete(self, viewer, client_id, secret_key):
        page = viewer.get("/oauth/consent", params={"req": _req(secret_key, client_id)})
        assert "Signed in as <b>jo</b> · Viewer" in page.text
        assert "Can't delete or cancel — Viewers never can" in page.text
        assert "Delete or cancel</b>" not in page.text

    def test_an_expired_or_forged_request_says_to_start_again(self, admin, secret_key, client_id):
        forged = _req(secret_key, client_id)[:-3] + "AAA"
        for token in ("", "junk", forged):
            page = admin.get("/oauth/consent", params={"req": token})
            assert "This link has expired. Start again from Claude." in page.text
            assert "Allow" not in page.text

    def test_without_a_session_it_leads_to_sign_in_and_back(self, app, client_id, secret_key):
        token = _req(secret_key, client_id)
        anon = TestClient(app, base_url=HOST, follow_redirects=False)
        resp = anon.get("/oauth/consent", params={"req": token})
        assert resp.status_code == 302
        parts, query = _location(resp)
        assert parts.path == "/login"
        assert query["next"] == [f"/oauth/consent?req={token}"]

    def test_the_csp_lets_the_form_go_to_the_clients_origin_and_nowhere_else_changes(
        self, admin, client_id, secret_key
    ):
        token = _req(secret_key, client_id)
        policy = admin.get("/oauth/consent", params={"req": token}).headers[
            "content-security-policy"
        ]
        assert "form-action 'self' https://claude.ai" in policy
        assert "frame-ancestors 'none'" in policy

    def test_a_loopback_client_gets_its_http_origin_in_the_csp(self, admin, conn, secret_key):
        cid = store.register_client(
            conn, {"redirect_uris": ["http://127.0.0.1:5123/callback"], "client_name": "Tool"}
        )
        token = _req(secret_key, cid, redirect_uri="http://127.0.0.1:5123/callback")
        policy = admin.get("/oauth/consent", params={"req": token}).headers[
            "content-security-policy"
        ]
        assert "form-action 'self' http://127.0.0.1:5123;" in policy + ";"

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/oauth/consent"),
            ("post", "/oauth/consent"),
            ("get", "/oauth/reauth"),
            ("post", "/oauth/reauth"),
        ],
    )
    def test_the_whole_feature_is_off_without_an_https_public_address(
        self, app, admin, conn, method, path
    ):
        conn.execute("UPDATE settings SET value = 'http://mm.example.test' WHERE key='base_url'")
        conn.commit()
        anon = TestClient(app, base_url=HOST, follow_redirects=False)
        for client in (admin, anon):
            resp = client.request(method, path, headers={"origin": HOST})
            assert resp.status_code == 404


class TestDecision:
    def test_allow_sends_a_code_and_the_state_back_keeping_the_query_it_had(
        self, admin, conn, client_id, secret_key
    ):
        uri = CALLBACK + "?tenant=a"
        resp = _post(admin, _req(secret_key, client_id, redirect_uri=uri), "allow")
        assert resp.status_code == 303
        parts, query = _location(resp)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == CALLBACK
        assert query["tenant"] == ["a"]
        assert query["state"] == ["st 1&x"]
        assert "st%201%26x" in resp.headers["location"]
        # the code is good for the signed-in user
        tokens = store.exchange_code(
            conn,
            code=query["code"][0],
            client_id=client_id,
            redirect_uri=uri,
            code_verifier=VERIFIER,
        )
        assert tokens

    def test_the_code_is_issued_for_the_resource_asked_for(
        self, admin, conn, client_id, secret_key
    ):
        resp = _post(admin, _req(secret_key, client_id, resource=f"{HOST}/mcp"), "allow")
        code = _location(resp)[1]["code"][0]
        assert store.exchange_code(
            conn,
            code=code,
            client_id=client_id,
            redirect_uri=CALLBACK,
            code_verifier=VERIFIER,
            resource=f"{HOST}/mcp",
        )

    def test_deny_sends_access_denied_and_no_code(self, admin, conn, client_id, secret_key):
        resp = _post(admin, _req(secret_key, client_id), "deny")
        assert resp.status_code == 303
        _, query = _location(resp)
        assert query == {"error": ["access_denied"], "state": ["st 1&x"]}
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    def test_no_state_means_no_state_in_the_answer(self, admin, client_id, secret_key):
        resp = _post(admin, _req(secret_key, client_id, state=None), "deny")
        assert _location(resp)[1] == {"error": ["access_denied"]}

    def test_an_expired_request_issues_nothing_and_shows_the_expired_page(
        self, admin, conn, client_id
    ):
        resp = _post(admin, "junk", "allow")
        assert "This link has expired" in resp.text
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    def test_an_unknown_decision_issues_nothing(self, admin, conn, client_id, secret_key):
        resp = _post(admin, _req(secret_key, client_id), "maybe")
        assert resp.status_code == 400
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    def test_a_post_from_another_site_is_refused_and_issues_nothing(
        self, admin, conn, client_id, secret_key
    ):
        resp = admin.post(
            "/oauth/consent",
            data={"req": _req(secret_key, client_id), "decision": "allow"},
            headers={"origin": "https://evil.example.test"},
        )
        assert resp.status_code == 403
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    @pytest.mark.parametrize(
        ("agent", "client_name", "redirect", "expected"),
        [
            (IPHONE, "Claude", CALLBACK, "Claude on iPhone"),
            (MAC, "Claude Desktop", CALLBACK, "Claude on the web"),
            (MAC, "Some Tool", CALLBACK, "Claude on the web"),
            (IPHONE, "Claude", LOOPBACK, "App on this computer (Claude)"),
            (MAC, "Claude Code", LOOPBACK, "App on this computer (Claude Code)"),
            (
                MAC,
                "Tool\x00 \n  X " + "y" * 80,
                LOOPBACK,
                "App on this computer (Tool X " + "y" * 53 + ")",
            ),
            (MAC, None, LOOPBACK, "App on this computer"),
        ],
    )
    def test_the_connection_is_named_from_the_registered_redirect(
        self, admin, conn, secret_key, agent, client_name, redirect, expected
    ):
        meta = {"redirect_uris": [redirect]}
        if client_name is not None:
            meta["client_name"] = client_name
        cid = store.register_client(conn, meta)
        resp = _post(
            admin, _req(secret_key, cid, redirect_uri=redirect), "allow", **{"user-agent": agent}
        )
        store.exchange_code(
            conn,
            code=_location(resp)[1]["code"][0],
            client_id=cid,
            redirect_uri=redirect,
            code_verifier=VERIFIER,
        )
        (row,) = conn.execute("SELECT display_name FROM mcp_connections").fetchall()
        assert row["display_name"] == expected

    def test_a_request_can_be_decided_only_once(self, admin, conn, client_id, secret_key):
        req = _req(secret_key, client_id)
        assert _post(admin, req, "allow").status_code == 303
        replay = _post(admin, req, "allow")
        assert replay.status_code == 410
        assert "This link has expired" in replay.text
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 1

    def test_a_denied_request_cannot_then_be_allowed(self, admin, conn, client_id, secret_key):
        req = _req(secret_key, client_id)
        assert _post(admin, req, "deny").status_code == 303
        assert _post(admin, req, "allow").status_code == 410
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    def test_allow_for_a_client_removed_meanwhile_issues_nothing(
        self, admin, conn, client_id, secret_key
    ):
        req = _req(secret_key, client_id)
        conn.execute("DELETE FROM oauth_clients")
        conn.commit()
        resp = _post(admin, req, "allow")
        assert resp.status_code == 400
        assert "This connection was removed" in resp.text
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0


@pytest.fixture
def connection(admin, conn, client_id, secret_key):
    """The admin's connection, as its public id."""
    resp = _post(admin, _req(secret_key, client_id), "allow")
    store.exchange_code(
        conn,
        code=_location(resp)[1]["code"][0],
        client_id=client_id,
        redirect_uri=CALLBACK,
        code_verifier=VERIFIER,
    )
    return conn.execute("SELECT public_id, user_id FROM mcp_connections").fetchone()


def _reauth(client, public_id, password):
    return client.post(
        "/oauth/reauth",
        data={"c": public_id, "password": password},
        headers={"origin": HOST},
    )


class TestReauth:
    def test_the_page_names_the_connection(self, admin, connection):
        page = admin.get("/oauth/reauth", params={"c": connection["public_id"]})
        assert page.status_code == 200
        assert "Re-enter your password to let Claude on the web delete more today" in page.text

    def test_the_right_password_opens_the_window_and_says_claude_can_carry_on(
        self, admin, conn, connection
    ):
        assert not store.reauth_open(conn, connection["user_id"], connection["public_id"])
        resp = _reauth(admin, connection["public_id"], PASSWORD)
        assert resp.status_code == 200
        assert "Claude can carry on." in resp.text
        assert "For the next 5 minutes, it can delete past the daily limit." in resp.text
        assert store.reauth_open(conn, connection["user_id"], connection["public_id"])

    def test_a_wrong_password_opens_nothing_and_is_a_security_event(self, admin, conn, connection):
        resp = _reauth(admin, connection["public_id"], "wrong-password-1")
        assert resp.status_code == 403
        assert "Password is incorrect." in resp.text
        assert not store.reauth_open(conn, connection["user_id"], connection["public_id"])
        assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:reauth.failed'").fetchone()

    def test_too_many_tries_are_slowed_even_for_the_right_password(self, admin, conn, connection):
        for _ in range(30):
            _reauth(admin, connection["public_id"], "wrong-password-1")
        resp = _reauth(admin, connection["public_id"], PASSWORD)
        assert resp.status_code == 429
        assert not store.reauth_open(conn, connection["user_id"], connection["public_id"])

    def test_someone_elses_connection_is_not_found_and_stays_shut(self, app, conn, connection):
        other = _client(app, conn, "kim", "admin")
        assert other.get("/oauth/reauth", params={"c": connection["public_id"]}).status_code == 404
        assert _reauth(other, connection["public_id"], PASSWORD).status_code == 404
        assert not store.reauth_open(conn, connection["user_id"], connection["public_id"])

    def test_an_unknown_connection_is_not_found(self, admin):
        assert admin.get("/oauth/reauth", params={"c": "nope"}).status_code == 404

    def test_a_viewer_reaches_the_page_for_their_own_connection(
        self, viewer, conn, client_id, secret_key
    ):
        resp = _post(viewer, _req(secret_key, client_id), "allow")
        store.exchange_code(
            conn,
            code=_location(resp)[1]["code"][0],
            client_id=client_id,
            redirect_uri=CALLBACK,
            code_verifier=VERIFIER,
        )
        public_id = conn.execute("SELECT public_id FROM mcp_connections").fetchone()[0]
        assert viewer.get("/oauth/reauth", params={"c": public_id}).status_code == 200

    def test_without_a_session_it_leads_to_sign_in(self, app, connection):
        anon = TestClient(app, base_url=HOST, follow_redirects=False)
        resp = anon.get("/oauth/reauth", params={"c": connection["public_id"]})
        assert resp.status_code == 302
        assert urlsplit(resp.headers["location"]).path == "/login"
