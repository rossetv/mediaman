"""Reauth-gate and password-change throttling tests for
`mediaman.web.routes.users`.

Covers the high-impact paths:
- POST /api/users without recent reauth must be rejected.
- POST /api/auth/reauth establishes a recent-reauth ticket.
- Password-change attempts feed the reauth-namespace lockout.
- Audit-in-transaction: a failing audit insert rolls back the mutation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth import session_store
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.login_lockout import is_locked_out
from mediaman.domain.auth.password_hash import create_user, set_user_role, verify_password
from mediaman.domain.auth.reauth import (
    REAUTH_LOCKOUT_PREFIX,
    grant_recent_reauth,
    has_recent_reauth,
)
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import force_password_change
from mediaman.web.routes.force_password_change import (
    _FORCE_CHANGE_IP_LIMITER,
    _FORCE_CHANGE_LIMITER,
)
from mediaman.web.routes.force_password_change import router as force_router
from mediaman.web.routes.users import passwords, sessions
from mediaman.web.routes.users import router as users_router
from mediaman.web.routes.users.rate_limits import (
    _PASSWORD_CHANGE_LIMITER,
    _REAUTH_LIMITER,
    _SESSIONS_REVOKE_LIMITER,
    _USER_CREATE_LIMITER,
    _USER_MGMT_LIMITER,
)


def _build(app_factory, authed_client, conn, *, with_reauth: bool = False):
    """Return ``(client, token)``. Reauth NOT granted by default — opt in."""
    app = app_factory(users_router, conn=conn)
    client = authed_client(app, conn, with_reauth=with_reauth)
    token = client.cookies.get(HOST_SESSION_COOKIE)
    return client, token


@pytest.fixture(autouse=True)
def _clear_rate_limiters():
    for lim in (
        _USER_CREATE_LIMITER,
        _USER_MGMT_LIMITER,
        _REAUTH_LIMITER,
        _PASSWORD_CHANGE_LIMITER,
    ):
        lim.reset()
    yield
    for lim in (
        _USER_CREATE_LIMITER,
        _USER_MGMT_LIMITER,
        _REAUTH_LIMITER,
        _PASSWORD_CHANGE_LIMITER,
    ):
        lim.reset()


class TestCreateUserRequiresReauth:
    def test_create_user_without_reauth_returns_403(self, app_factory, authed_client, conn):
        """A valid session alone must NOT be enough to mint a new admin."""
        client, _ = _build(app_factory, authed_client, conn, with_reauth=False)

        resp = client.post(
            "/api/users",
            json={"username": "newadmin", "password": "ValidPass!99", "role": "admin"},
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["reauth_required"] is True
        # And critically — the user must NOT have been created.
        row = conn.execute("SELECT id FROM admin_users WHERE username='newadmin'").fetchone()
        assert row is None

    def test_create_user_with_reauth_succeeds(self, app_factory, authed_client, conn):
        client, _ = _build(app_factory, authed_client, conn, with_reauth=True)

        resp = client.post(
            "/api/users",
            json={"username": "newadmin", "password": "ValidPass!99", "role": "admin"},
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is True


class TestReauthEndpoint:
    def test_reauth_correct_password_grants_ticket(self, app_factory, authed_client, conn):
        client, token = _build(app_factory, authed_client, conn)

        resp = client.post("/api/auth/reauth", json={"password": "password1234"})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert "expires_in_seconds" in resp.json()
        # The ticket is now persisted for this session.
        assert has_recent_reauth(conn, token, "admin") is True

    def test_a_password_in_any_script_is_accepted(self, app_factory, conn):
        password = "пароль-\U0001f3ac-café-longer"
        create_user(conn, "zoë", password, enforce_policy=True)
        client = TestClient(app_factory(users_router, conn=conn))
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "zoë"))

        assert client.post("/api/auth/reauth", json={"password": password}).status_code == 200

    def test_reauth_wrong_password_returns_403(self, app_factory, authed_client, conn):
        client, token = _build(app_factory, authed_client, conn)

        resp = client.post("/api/auth/reauth", json={"password": "WRONG"})
        assert resp.status_code == 403
        # No ticket was minted.
        assert has_recent_reauth(conn, token, "admin") is False

    def test_five_wrong_reauth_attempts_lock_namespace(self, app_factory, authed_client, conn):
        """The reauth endpoint must throttle wrong-password attempts.

        After five failures, the reauth namespace is locked and even the
        correct password is refused for the lock duration.
        """
        client, _ = _build(app_factory, authed_client, conn)

        # Fire five wrong attempts. The 5th trips the lock.
        for _ in range(5):
            resp = client.post("/api/auth/reauth", json={"password": "WRONG"})
            assert resp.status_code == 403

        # The reauth-namespace lockout is now active.
        assert is_locked_out(conn, f"{REAUTH_LOCKOUT_PREFIX}admin") is True

        # Even the correct password is refused while the lock is in place.
        resp = client.post("/api/auth/reauth", json={"password": "password1234"})
        assert resp.status_code == 403

    def test_reauth_failures_do_not_bump_plain_login_counter(
        self, app_factory, authed_client, conn
    ):
        """A stolen-session attacker pounding /api/auth/reauth must not
        DoS the legitimate user out of /login."""
        client, _ = _build(app_factory, authed_client, conn)

        for _ in range(5):
            client.post("/api/auth/reauth", json={"password": "WRONG"})

        # The plain-login counter for "admin" is untouched.
        plain = conn.execute(
            "SELECT failure_count FROM login_failures WHERE username = 'admin'"
        ).fetchone()
        assert plain is None

    def test_reauth_endpoint_is_burst_throttled(self, app_factory, authed_client, conn):
        """The per-actor ``_REAUTH_LIMITER`` caps burst attempts.

        Set high enough that the namespace lockout is the dominant
        brute-force defence, but low enough to slow down obvious abuse.
        """
        client, _ = _build(app_factory, authed_client, conn)

        # Burn the burst cap directly via the limiter so we don't have
        # to fire 30 HTTP requests per test.
        for _ in range(_REAUTH_LIMITER._max_attempts):
            _REAUTH_LIMITER.check("admin")

        resp = client.post("/api/auth/reauth", json={"password": "password1234"})
        assert resp.status_code == 429


class TestChangePasswordThrottling:
    def test_five_wrong_old_passwords_lock_namespace(self, app_factory, authed_client, conn):
        """A stolen session pounding /api/users/change-password must
        trip the reauth-namespace lockout."""
        client, _ = _build(app_factory, authed_client, conn)

        for _ in range(5):
            resp = client.post(
                "/api/users/change-password",
                json={"old_password": "WRONG", "new_password": "NewPass!9912"},
            )
            assert resp.status_code == 403

        # Reauth-namespace lock is now active.
        assert is_locked_out(conn, f"{REAUTH_LOCKOUT_PREFIX}admin") is True

        # Even the correct old password is refused now.
        resp = client.post(
            "/api/users/change-password",
            json={"old_password": "password1234", "new_password": "NewPass!9912"},
        )
        assert resp.status_code == 403

    def test_change_password_burst_throttled(self, app_factory, authed_client, conn):
        """Per-actor cap: ``_PASSWORD_CHANGE_LIMITER._max_attempts``
        attempts in 60 s."""
        client, _ = _build(app_factory, authed_client, conn)

        # Burn the burst cap directly so we don't have to fire 30 HTTP
        # requests per test.
        for _ in range(_PASSWORD_CHANGE_LIMITER._max_attempts):
            _PASSWORD_CHANGE_LIMITER.check("admin")

        resp = client.post(
            "/api/users/change-password",
            json={"old_password": "password1234", "new_password": "NewPass!9912"},
        )
        assert resp.status_code == 429

    def test_change_password_does_not_bump_plain_login_counter(
        self, app_factory, authed_client, conn
    ):
        client, _ = _build(app_factory, authed_client, conn)

        for _ in range(3):
            client.post(
                "/api/users/change-password",
                json={"old_password": "WRONG", "new_password": "NewPass!9912"},
            )

        plain = conn.execute(
            "SELECT failure_count FROM login_failures WHERE username = 'admin'"
        ).fetchone()
        assert plain is None


class TestCreateUserAuditInTransaction:
    def test_audit_failure_rolls_back_user_create(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        """If the audit insert blows up, the user-creation must roll back.

        A "user created but no audit trail" outcome IS the security
        incident the audit system is supposed to surface — so the only
        safe behaviour is to fail closed.
        """
        client, _ = _build(app_factory, authed_client, conn, with_reauth=True)

        # The audit insert lives inside create_user (in mediaman.shared.audit).
        # Patch it there so the in-transaction insert blows up.
        import sqlite3 as _sqlite3

        import mediaman.shared.audit as audit_module

        def boom(*_args, **_kwargs):
            raise _sqlite3.OperationalError("simulated audit failure")

        monkeypatch.setattr(audit_module, "security_event_or_raise", boom)

        resp = client.post(
            "/api/users",
            json={"username": "ghostadmin", "password": "ValidPass!99", "role": "admin"},
        )
        assert resp.status_code == 500
        # And the user MUST NOT exist — the create rolled back with the
        # audit row.
        row = conn.execute("SELECT id FROM admin_users WHERE username = 'ghostadmin'").fetchone()
        assert row is None


_NEW = "Harbour-glass-27"


def _change_password(client):
    return client.post(
        "/api/users/change-password",
        json={"old_password": "password1234", "new_password": _NEW},
    )


def _force_change(client):
    return client.post(
        "/force-password-change",
        data={"old_password": "password1234", "new_password": _NEW, "confirm_password": _NEW},
        follow_redirects=False,
    )


def _revoke_others(client):
    return client.post("/api/users/sessions/revoke-others")


class TestReplacedSession:
    """A session that replaces another takes over its passkey ticket, never a longer one."""

    @pytest.fixture
    def client(self, app_factory, authed_client, conn):
        for limiter in (_SESSIONS_REVOKE_LIMITER, _FORCE_CHANGE_LIMITER, _FORCE_CHANGE_IP_LIMITER):
            limiter.reset()
        app = app_factory(users_router, force_router, conn=conn)
        client = authed_client(app, conn)
        client.headers.update({"origin": "http://testserver"})
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('base_url', 'https://media.example.com', 0, '2026-01-01')"
        )
        conn.execute(
            "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
            " created_at) SELECT 'p', id, x'01', x'00', 'media.example.com', 'iPhone',"
            " '2026-01-01' FROM admin_users"
        )
        conn.commit()
        return client

    def _ticket(self, conn, client, method: str) -> tuple[str, str]:
        """A ticket given four minutes ago, on the client's session."""
        grant_recent_reauth(conn, client.cookies.get(HOST_SESSION_COOKIE), "admin", method=method)
        now = datetime.now(UTC)
        times = (
            (now - timedelta(minutes=4)).isoformat(),
            (now + timedelta(hours=4)).isoformat(),
        )
        conn.execute("UPDATE reauth_tickets SET granted_at = ?, expires_at = ?", times)
        conn.commit()
        return times

    @pytest.mark.parametrize("replace", [_change_password, _force_change, _revoke_others])
    def test_a_passkey_ticket_goes_over_with_the_time_it_had(self, client, conn, replace):
        times = self._ticket(conn, client, "passkey")
        old = client.cookies.get(HOST_SESSION_COOKIE)

        resp = replace(client)

        assert resp.status_code in (200, 302)
        new = resp.cookies[HOST_SESSION_COOKIE]
        assert new != old
        rows = conn.execute(
            "SELECT session_token_hash, method, granted_at, expires_at FROM reauth_tickets"
        ).fetchall()
        assert [tuple(r) for r in rows] == [(hash_token(new), "passkey", *times)]

    @pytest.mark.parametrize("ends", ["before it is read", "after it is read"])
    @pytest.mark.parametrize(
        ("replace", "route", "answer"),
        [
            (_change_password, passwords, (401, None)),
            (_force_change, force_password_change, (302, "/login?out=expired")),
            (_revoke_others, sessions, (401, None)),
        ],
    )
    def test_a_sign_in_that_has_ended_is_not_carried_on(
        self, client, conn, monkeypatch, replace, route, answer, ends
    ):
        self._ticket(conn, client, "passkey")
        create_session(conn, "admin")
        other = conn.execute(
            "SELECT token_hash FROM admin_sessions WHERE token_hash != ?",
            (hash_token(client.cookies.get(HOST_SESSION_COOKIE)),),
        ).fetchone()[0]
        real = route.carried

        def end(served, token):
            # On the connection of the thread that serves the request.
            served.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (hash_token(token),))
            served.commit()

        def carried(served, token):
            if ends == "before it is read":
                end(served, token)
            kept = real(served, token)
            if ends == "after it is read":
                end(served, token)
            return kept

        monkeypatch.setattr(route, "carried", carried)

        resp = replace(client)

        assert (resp.status_code, resp.headers.get("location")) == answer
        assert HOST_SESSION_COOKIE not in resp.cookies
        rows = conn.execute("SELECT token_hash FROM admin_sessions").fetchall()
        assert [r[0] for r in rows] == [other]
        assert verify_password(conn, "admin", "password1234")

    @pytest.mark.parametrize("replace", [_change_password, _force_change])
    def test_a_password_ticket_does_not_go_over(self, client, conn, replace):
        self._ticket(conn, client, "password")

        assert replace(client).status_code in (200, 302)
        assert conn.execute("SELECT COUNT(*) FROM reauth_tickets").fetchone()[0] == 0

    @pytest.mark.parametrize("replace", [_change_password, _revoke_others])
    def test_a_sign_in_still_making_its_passkey_stays_one(self, client, conn, replace):
        self._ticket(conn, client, "passkey")
        conn.execute(
            "UPDATE admin_sessions SET stage = 'enrol', passkey_id = (SELECT id FROM passkeys)"
        )
        conn.commit()
        [made] = conn.execute("SELECT id FROM passkeys").fetchone()

        resp = replace(client)

        rows = conn.execute("SELECT stage, passkey_id FROM admin_sessions").fetchall()
        assert [tuple(r) for r in rows] == [("enrol", made)]
        assert "max-age=86400" in resp.headers["set-cookie"].lower()

    @pytest.mark.parametrize("moment", ["promoted", "passkey removed"])
    @pytest.mark.parametrize(
        ("replace", "answer"),
        [
            (_change_password, (200, None)),
            (_force_change, (302, "/login?out=expired")),
        ],
    )
    def test_a_password_change_carries_on_no_sign_in_that_no_longer_holds(
        self, client, conn, monkeypatch, replace, answer, moment
    ):
        if moment == "promoted":
            conn.execute("UPDATE admin_users SET role = 'viewer'")
        else:
            conn.execute("UPDATE admin_sessions SET passkey_id = (SELECT id FROM passkeys)")
        conn.commit()
        real = session_store.create_session

        def meanwhile(served, *args, **kwargs):
            if moment == "promoted":
                assert set_user_role(served, "admin", "admin")
            else:
                served.execute("DELETE FROM passkeys")
                served.commit()
            return real(served, *args, **kwargs)

        monkeypatch.setattr(passwords, "create_session", meanwhile)
        monkeypatch.setattr(session_store, "create_session", meanwhile)

        resp = replace(client)

        assert (resp.status_code, resp.headers.get("location")) == answer
        assert HOST_SESSION_COOKIE not in resp.cookies
        assert conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0] == 0
        assert verify_password(conn, "admin", _NEW)
        if replace is _change_password:
            assert (
                resp.json()["message"] == "Password changed. Sign in again with your new password."
            )
