"""Keep me signed in: how long a remembered session lasts, what it is bound to and what ends it."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.db import init_db
from mediaman.web.auth import session_store
from mediaman.web.auth._token_hashing import hash_token
from mediaman.web.auth.password_hash import change_password, create_user
from mediaman.web.auth.session_store import (
    create_session,
    destroy_all_sessions_for,
    list_sessions_for,
    validate_session,
)
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
_FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
_HOME = "198.51.100.20"
_MOBILE = "203.0.113.80"
_START = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
_PASSWORD = "correct horse battery 1"


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "alice", _PASSWORD, enforce_policy=False)
    yield c
    c.close()


@pytest.fixture
def clock(monkeypatch):
    """The session store's clock, stepped by the test."""
    now = [_START]
    monkeypatch.setattr(session_store, "now_utc", lambda: now[0])
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "loose")

    def step(**delta):
        now[0] += timedelta(**delta)

    return step


def _use(conn, token, *, ip=_HOME, ua=_SAFARI):
    return validate_session(conn, token, user_agent=ua, client_ip=ip)


def _remembered(conn, **kw):
    return create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME, remember=True, **kw)


def test_a_remembered_session_outlives_a_day_of_use(conn, clock):
    token = _remembered(conn)
    for _ in range(8):
        clock(hours=6)
        assert _use(conn, token) == "alice"


def test_a_session_not_remembered_ends_at_a_day_however_used(conn, clock):
    token = create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME)
    for _ in range(3):
        clock(hours=7)
        assert _use(conn, token) == "alice"
    clock(hours=3, seconds=1)
    assert _use(conn, token) is None


def test_a_remembered_session_lasts_thirty_days_from_its_last_use(conn, clock):
    token = _remembered(conn)
    clock(days=29)
    assert _use(conn, token) == "alice"
    clock(days=30, seconds=1)
    assert _use(conn, token) is None


def test_a_remembered_session_ends_ninety_days_after_sign_in_even_in_use(conn, clock):
    token = _remembered(conn)
    for _ in range(9):
        clock(days=10)
        assert _use(conn, token) == "alice"
    clock(seconds=1)
    assert _use(conn, token) is None


def test_a_remembered_session_keeps_on_another_network(conn, clock):
    token = _remembered(conn)
    clock(minutes=5)
    assert _use(conn, token, ip=_MOBILE) == "alice"
    assert _use(conn, token, ip=_HOME) == "alice"


def test_a_session_not_remembered_still_ends_on_another_network(conn, clock):
    token = create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME)
    assert _use(conn, token, ip=_MOBILE) is None


def test_a_remembered_session_is_still_bound_to_its_browser(conn, clock):
    token = _remembered(conn)
    assert _use(conn, token, ua=_FIREFOX) is None
    assert _use(conn, token) is None


def test_a_remembered_session_keeps_its_network_in_strict_mode(conn, clock, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "strict")
    token = _remembered(conn)
    assert _use(conn, token, ip=_MOBILE) is None


def test_a_password_change_ends_a_remembered_session(conn, clock):
    token = _remembered(conn)
    assert change_password(conn, "alice", _PASSWORD, "another long passphrase 2")
    assert _use(conn, token) is None


def test_signing_out_everywhere_ends_a_remembered_session(conn, clock):
    token = _remembered(conn)
    destroy_all_sessions_for(conn, "alice")
    assert _use(conn, token) is None


def test_the_devices_list_says_which_sessions_are_remembered(conn, clock):
    _remembered(conn)
    clock(minutes=1)
    create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME)
    assert [s["remembered"] for s in list_sessions_for(conn, "alice")] == [False, True]


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    templates = Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
    return TestClient(app)


def _sign_in(client, **extra):
    with patch("mediaman.web.routes.auth.is_request_secure", return_value=False):
        return client.post(
            "/login",
            data={"username": "alice", "password": _PASSWORD, **extra},
            headers={"user-agent": _SAFARI},
            follow_redirects=False,
        )


def _max_age(resp) -> int:
    header = resp.headers["set-cookie"].lower()
    return int(header.split("max-age=")[1].split(";")[0])


def test_signing_in_ticked_keeps_the_cookie_until_the_session_cap(client, conn):
    resp = _sign_in(client, remember="1")
    assert resp.status_code == 302
    assert 90 * 86400 - 60 < _max_age(resp) <= 90 * 86400
    assert [s["remembered"] for s in list_sessions_for(conn, "alice")] == [True]


def test_signing_in_unticked_is_a_one_day_session(client, conn):
    resp = _sign_in(client)
    assert _max_age(resp) == 86400
    assert [s["remembered"] for s in list_sessions_for(conn, "alice")] == [False]


def test_the_box_comes_ticked_and_keeps_an_untick_through_a_refusal(client):
    box = '<input id="remember" type="checkbox" name="remember" value="1"'
    assert box + " checked" in client.get("/login").text
    refused = client.post("/login", data={"username": "alice", "password": "wrong"}).text
    assert box in refused and box + " checked" not in refused
    ticked = client.post(
        "/login", data={"username": "alice", "password": "wrong", "remember": "1"}
    ).text
    assert box + " checked" in ticked


def _remembered_client(app_factory, authed_client, conn, router, **extras):
    """A client of a remembered session ten days short of its cap, and the end of that cap."""
    client = authed_client(
        app_factory(router, conn=conn, **extras), conn, username="bob", with_reauth=True
    )
    ends = (datetime.now(UTC) + timedelta(days=10)).isoformat()
    conn.execute(
        "UPDATE admin_sessions SET remembered = 1, expires_at = ? WHERE username = 'bob'", (ends,)
    )
    conn.commit()
    return client, ends


def _kept_to_its_cap(resp, conn, ends):
    """The new session is remembered to the old one's end, and so is its cookie."""
    rows = conn.execute("SELECT remembered, expires_at FROM admin_sessions").fetchall()
    assert [(r["remembered"], r["expires_at"]) for r in rows] == [(1, ends)]
    assert 10 * 86400 - 60 < _max_age(resp) <= 10 * 86400


def test_signing_out_everywhere_keeps_this_device_remembered_to_its_cap(
    app_factory, authed_client, conn
):
    from mediaman.web.routes.users import router as users_router

    client, ends = _remembered_client(app_factory, authed_client, conn, users_router)
    with patch("mediaman.web.routes.users.sessions.is_request_secure", return_value=False):
        resp = client.post("/api/users/sessions/revoke-others")
    assert resp.status_code == 200
    _kept_to_its_cap(resp, conn, ends)


def test_signing_out_everywhere_counts_only_sessions_still_signed_in(
    app_factory, authed_client, conn, monkeypatch
):
    # The request's own sweep is held off, so the idle session is still a row to count.
    monkeypatch.setattr(session_store._validate, "_last_cleanup_at", time.monotonic())
    from mediaman.web.routes.users import router as users_router

    client, _ = _remembered_client(app_factory, authed_client, conn, users_router)
    idle = create_session(conn, "bob", user_agent=_SAFARI, client_ip=_HOME)
    create_session(conn, "bob", user_agent=_SAFARI, client_ip=_HOME)
    conn.execute(
        "UPDATE admin_sessions SET last_used_at = ? WHERE token_hash = ?",
        ((datetime.now(UTC) - timedelta(hours=25)).isoformat(), hash_token(idle)),
    )
    conn.commit()
    with patch("mediaman.web.routes.users.sessions.is_request_secure", return_value=False):
        resp = client.post("/api/users/sessions/revoke-others")
    assert resp.json()["revoked"] == 1


def test_changing_the_password_keeps_this_device_remembered_to_its_cap(
    app_factory, authed_client, conn
):
    from mediaman.web.routes.users import router as users_router

    client, ends = _remembered_client(app_factory, authed_client, conn, users_router)
    with patch("mediaman.web.routes.users.passwords.is_request_secure", return_value=False):
        resp = client.post(
            "/api/users/change-password",
            json={"old_password": "password1234", "new_password": "Harbour-glass-27-quay"},
        )
    assert resp.status_code == 200
    _kept_to_its_cap(resp, conn, ends)


def test_a_forced_password_change_keeps_this_device_remembered_to_its_cap(
    app_factory, authed_client, conn, templates_stub
):
    from mediaman.web.routes.force_password_change import (
        _FORCE_CHANGE_IP_LIMITER,
        _FORCE_CHANGE_LIMITER,
    )
    from mediaman.web.routes.force_password_change import router as force_router

    _FORCE_CHANGE_LIMITER.reset()
    _FORCE_CHANGE_IP_LIMITER.reset()
    client, ends = _remembered_client(
        app_factory, authed_client, conn, force_router, state_extras={"templates": templates_stub}
    )
    new = "Harbour-glass-27-quay"
    with patch("mediaman.web.routes.force_password_change.is_request_secure", return_value=False):
        resp = client.post(
            "/force-password-change",
            data={"old_password": "password1234", "new_password": new, "confirm_password": new},
            follow_redirects=False,
        )
    assert resp.status_code == 302
    _kept_to_its_cap(resp, conn, ends)


def test_the_sweep_takes_sessions_idle_past_their_window(conn, clock):
    from mediaman.web.auth.session_store._writes import _cleanup_expired_with_commit

    def sweep():
        _cleanup_expired_with_commit(conn, session_store.now_utc().isoformat())
        return [r["remembered"] for r in conn.execute("SELECT remembered FROM admin_sessions")]

    _remembered(conn)
    create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME)
    clock(hours=24)
    assert sweep() == [1, 0]
    clock(seconds=1)
    assert sweep() == [1]
    clock(days=29)
    assert sweep() == []


def test_the_devices_list_leaves_out_sessions_idle_past_their_window(conn, clock):
    _remembered(conn)
    create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME)
    clock(hours=24, seconds=1)
    assert [s["remembered"] for s in list_sessions_for(conn, "alice")] == [True]
    clock(days=29)
    assert list_sessions_for(conn, "alice") == []


def _left_idle(conn, *, remember: bool, idle: timedelta) -> str:
    """The hash of a session last used *idle* ago, not yet swept."""
    from mediaman.web.auth._token_hashing import hash_token

    token = create_session(conn, "alice", remember=remember)
    conn.execute(
        "UPDATE admin_sessions SET last_used_at = ?",
        ((datetime.now(UTC) - idle).isoformat(),),
    )
    conn.commit()
    return hash_token(token)


def test_a_stream_counts_a_session_idle_past_its_window_as_ended(conn):
    from mediaman.web.routes.watch.stream_api import session_lasts

    assert session_lasts(conn, _left_idle(conn, remember=True, idle=timedelta(days=29)))
    conn.execute("DELETE FROM admin_sessions")
    assert not session_lasts(conn, _left_idle(conn, remember=False, idle=timedelta(hours=25)))


def test_a_cast_counts_a_session_idle_past_its_window_as_ended(conn):
    from mediaman.services.cast.tickets import Ticket
    from mediaman.web.routes.cast import _session_holds

    def holds(session_hash):
        return _session_holds(conn, Ticket("s", "alice", session_hash, expires=0.0))

    assert holds(_left_idle(conn, remember=True, idle=timedelta(days=29)))
    conn.execute("DELETE FROM admin_sessions")
    assert not holds(_left_idle(conn, remember=True, idle=timedelta(days=31)))
