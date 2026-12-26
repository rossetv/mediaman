"""The consent page, over HTTP with real sessions and the real templates."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.domain.auth import passkeys
from mediaman.domain.auth.oauth import pending, store
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth, has_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.middleware.security_headers import SecurityHeadersMiddleware
from mediaman.web.routes.oauth_consent import router
from mediaman.web.routes.users.rate_limits import _REAUTH_LIMITER
from tests.helpers.factories import insert_settings
from tests.helpers.passkey import Authenticator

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


def _client(app, conn, username: str, role: str, *, window: bool = True) -> TestClient:
    create_user(conn, username, PASSWORD, enforce_policy=False, role=role)
    client = TestClient(app, base_url=HOST, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, username))
    client.username = username
    client.device = None
    if window:
        store.open_window(conn, _user_id(conn, username))
    return client


def _user_id(conn, username: str) -> int:
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]


def _make_passkey(conn, client) -> None:
    token = client.cookies[HOST_SESSION_COOKIE]
    device = Authenticator(HOST)
    challenge_id, options = passkeys.register_options(conn, client.username, session_token=token)
    passkeys.register(
        conn,
        client.username,
        challenge_id=challenge_id,
        credential=device.register(options),
        session_token=token,
        name="Phone",
    )
    client.device = device


@pytest.fixture
def admin(app, conn):
    client = _client(app, conn, "amy", "admin")
    _make_passkey(conn, client)
    return client


@pytest.fixture
def viewer(app, conn):
    return _client(app, conn, "bob", "viewer")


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


def _passkey_answer(client, req: str) -> str:
    """The passkey field of the form, as the page's script fills it for *req*."""
    asked = client.post("/oauth/consent/options", json={"req": req}, headers={"origin": HOST})
    assert asked.status_code == 200, asked.text
    body = asked.json()
    return json.dumps({"id": body["id"], "credential": client.device.use(body["publicKey"])})


def _submit(client, req, decision, *, headers=None, **fields):
    return client.post(
        "/oauth/consent",
        data={"req": req, "decision": decision, **fields},
        headers={"origin": HOST, **(headers or {})},
    )


def _post(client, req, decision, **headers):
    """Press a button, with the proof the account asks for behind Allow."""
    fields = {}
    if decision == "allow":
        if client.device is None:
            fields["password"] = PASSWORD
        elif pending.read_pending(client.app.state.config.secret_key, req) is not None:
            fields["passkey"] = _passkey_answer(client, req)
    return _submit(client, req, decision, headers=headers, **fields)


def _codes(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0]


def _refusals(conn) -> list[str]:
    rows = conn.execute("SELECT detail FROM audit_log WHERE action = 'sec:mcp.refused'")
    return [row["detail"] for row in rows]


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
        assert (page.context["username"], page.context["role"]) == ("amy", "admin")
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
        assert (page.context["username"], page.context["role"]) == ("bob", "viewer")
        assert "Viewers never can" in page.text
        assert "Delete or cancel</b>" not in page.text

    def test_an_expired_or_forged_request_says_to_start_again(self, admin, secret_key, client_id):
        forged = _req(secret_key, client_id)[:-3] + "AAA"
        for token in ("", "junk", forged):
            page = admin.get("/oauth/consent", params={"req": token})
            assert "This link has expired. Start again in Profile → Connect Claude." in page.text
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
            ("post", "/oauth/consent/options"),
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


class TestAskedToStop:
    def test_without_the_ten_minutes_the_page_is_stopped_and_nothing_goes_back(
        self, app, conn, client_id, secret_key
    ):
        bob = _client(app, conn, "bob", "viewer", window=False)
        page = bob.get("/oauth/consent", params={"req": _req(secret_key, client_id)})
        assert page.status_code == 403
        assert page.template.name == "oauth_stopped.html"
        assert page.context["why"] == "not_started"
        assert "location" not in page.headers
        assert _codes(conn) == 0
        assert len(_refusals(conn)) == 1

    @pytest.mark.parametrize(
        ("started", "then", "why"),
        [
            (15, None, "over"),
            (5, "used", "over"),
            (5, "stopped", "over"),
            (130, None, "not_started"),
        ],
        ids=["ended-5m-ago", "used-5m-ago", "stopped-5m-ago", "ended-2h-ago"],
    )
    def test_the_page_says_over_only_soon_after_the_persons_own_ten_minutes(
        self, app, conn, client_id, secret_key, monkeypatch, started, then, why
    ):
        bob = _client(app, conn, "bob", "viewer", window=False)
        user_id = _user_id(conn, "bob")
        with monkeypatch.context() as earlier:
            then_now = now_utc() - timedelta(minutes=started)
            earlier.setattr(store, "_now", lambda: then_now)
            store.open_window(conn, user_id)
            if then == "used":
                store.issue_code(
                    conn,
                    client_id=client_id,
                    user_id=user_id,
                    display_name="Claude",
                    redirect_uri=CALLBACK,
                    code_challenge=CHALLENGE,
                )
            elif then == "stopped":
                store.stop_window(conn, user_id)
        page = bob.get("/oauth/consent", params={"req": _req(secret_key, client_id)})
        assert (page.status_code, page.context["why"]) == (403, why)
        # Somebody else's link reads either way, so both warn of it.
        assert "If somebody sent it to you, close it" in page.text
        if then == "stopped":
            assert "you stopped them" in page.text

    def test_another_persons_ten_minutes_keep_the_warning(
        self, app, conn, viewer, client_id, secret_key
    ):
        assert _post(viewer, _req(secret_key, client_id), "allow").status_code == 303
        eve = _client(app, conn, "eve", "viewer", window=False)
        page = eve.get("/oauth/consent", params={"req": _req(secret_key, client_id)})
        assert page.context["why"] == "not_started"

    def test_ten_minutes_over_by_the_time_of_allow_connects_nothing(
        self, admin, conn, client_id, secret_key
    ):
        req = _req(secret_key, client_id)
        conn.execute("UPDATE claude_windows SET expires_at = '2000-01-01T00:00:00+00:00'")
        conn.commit()
        resp = _post(admin, req, "allow")
        assert (resp.status_code, resp.context["why"]) == (403, "over")
        assert _codes(conn) == 0
        assert len(_refusals(conn)) == 1

    def test_one_start_connects_one_claude(self, viewer, conn, client_id, secret_key):
        assert _post(viewer, _req(secret_key, client_id), "allow").status_code == 303
        second = _post(viewer, _req(secret_key, client_id), "allow")
        assert (second.status_code, second.context["why"]) == (403, "over")
        assert _codes(conn) == 1

    def test_deny_leaves_the_ten_minutes_open(self, viewer, conn, client_id, secret_key):
        assert _post(viewer, _req(secret_key, client_id), "deny").status_code == 303
        assert store.window_state(conn, _user_id(conn, "bob")).open


class TestProof:
    def _page(self, client, secret_key, client_id):
        return client.get("/oauth/consent", params={"req": _req(secret_key, client_id)})

    def test_what_allow_takes_goes_with_the_passkey_a_person_has(
        self, app, admin, viewer, conn, client_id, secret_key
    ):
        kim = _client(app, conn, "kim", "admin")
        pat = _client(app, conn, "pat", "viewer")
        _make_passkey(conn, pat)
        needs = [
            self._page(person, secret_key, client_id).context["needs"]
            for person in (admin, viewer, kim, pat)
        ]
        assert needs == ["passkey", "password", "make", "passkey"]

    def test_a_confirmation_from_before_does_not_stand_in_for_the_passkey(
        self, admin, conn, client_id, secret_key
    ):
        token = admin.cookies[HOST_SESSION_COOKIE]
        grant_recent_reauth(conn, token, "amy", method="passkey")
        assert has_recent_reauth(conn, token, "amy")
        req = _req(secret_key, client_id)
        for fields in ({}, {"password": PASSWORD}, {"passkey": "junk"}, {"passkey": "[1]"}):
            resp = _submit(admin, req, "allow", **fields)
            assert (resp.status_code, resp.context["error"]) == (403, "cancelled")
        assert _codes(conn) == 0
        # none of those used the request up
        assert _post(admin, req, "allow").status_code == 303

    def test_an_admin_without_a_passkey_cannot_allow(self, app, conn, client_id, secret_key):
        kim = _client(app, conn, "kim", "admin")
        resp = _submit(kim, _req(secret_key, client_id), "allow", password=PASSWORD)
        assert (resp.status_code, resp.context["needs"]) == (403, "make")
        assert _codes(conn) == 0

    def test_a_passkey_answer_for_another_request_is_refused(
        self, admin, conn, client_id, secret_key
    ):
        answer = _passkey_answer(admin, _req(secret_key, client_id))
        resp = _submit(admin, _req(secret_key, client_id), "allow", passkey=answer)
        assert resp.context["error"] == "cancelled"
        assert _codes(conn) == 0

    def test_after_a_wrong_password_the_same_page_takes_the_right_one(
        self, viewer, conn, client_id, secret_key
    ):
        req = _req(secret_key, client_id)
        wrong = _submit(viewer, req, "allow", password="wrong-password-1")
        assert (wrong.status_code, wrong.context["error"]) == (403, "wrong")
        assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:reauth.failed'").fetchone()
        assert _submit(viewer, req, "allow", password=PASSWORD).status_code == 303

    def test_too_many_wrong_passwords_lock_the_page_and_say_for_how_long(
        self, viewer, conn, client_id, secret_key
    ):
        req = _req(secret_key, client_id)
        for _ in range(5):
            resp = _submit(viewer, req, "allow", password="wrong-password-1")
        assert (resp.status_code, resp.context["error"]) == (429, "locked")
        assert resp.context["minutes"] >= 1
        assert _submit(viewer, req, "allow", password=PASSWORD).status_code == 429
        assert _codes(conn) == 0

    def test_allowing_leaves_no_confirmation_behind(self, viewer, conn, client_id, secret_key):
        assert _post(viewer, _req(secret_key, client_id), "allow").status_code == 303
        assert not has_recent_reauth(conn, viewer.cookies[HOST_SESSION_COOKIE], "bob")

    def test_the_passkey_question_is_only_for_who_allows_with_a_passkey(
        self, viewer, client_id, secret_key
    ):
        resp = viewer.post(
            "/oauth/consent/options",
            json={"req": _req(secret_key, client_id)},
            headers={"origin": HOST},
        )
        assert resp.status_code == 409
