"""The Keep me signed in setting: from any network, on the same network only, or off."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import jinja2
import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.db import init_db
from mediaman.web.auth import session_store
from mediaman.web.auth.password_hash import create_user
from mediaman.web.auth.session_store import (
    create_session,
    list_sessions_for,
    remembered_until,
    validate_session,
)
from mediaman.web.auth.session_store._writes import _cleanup_expired_with_commit
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
_HOME = "198.51.100.20"
_MOBILE = "203.0.113.80"
_START = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
_PASSWORD = "correct horse battery 1"
_TEMPLATES = Path(mediaman.web.__file__).parent / "templates"


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "alice", _PASSWORD, enforce_policy=False)
    yield c
    c.close()


@pytest.fixture
def clock(monkeypatch):
    now = [_START]
    monkeypatch.setattr(session_store, "now_utc", lambda: now[0])
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "loose")

    def step(**delta):
        now[0] += timedelta(**delta)

    return step


def _choose(conn, keep: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
        ("keep_signed_in", keep, _START.isoformat()),
    )
    conn.commit()


def _use(conn, token, *, ip=_HOME):
    return validate_session(conn, token, user_agent=_SAFARI, client_ip=ip)


def _kept(conn):
    return create_session(conn, "alice", user_agent=_SAFARI, client_ip=_HOME, remember=True)


# On the same network only


def test_a_sign_in_kept_on_the_same_network_only_ends_on_another(conn, clock):
    _choose(conn, "same_network")
    token = _kept(conn)
    clock(minutes=5)
    assert _use(conn, token, ip=_MOBILE) is None


def test_a_sign_in_kept_on_the_same_network_only_still_lasts_thirty_days(conn, clock):
    _choose(conn, "same_network")
    token = _kept(conn)
    clock(days=29)
    assert _use(conn, token) == "alice"


def test_choosing_the_same_network_refuses_a_kept_sign_in_first_used_from_another(conn, clock):
    token = _kept(conn)
    _choose(conn, "same_network")
    clock(minutes=5)
    assert _use(conn, token, ip=_MOBILE) is None


def test_choosing_the_same_network_keeps_a_kept_sign_in_on_the_network_it_began_on(conn, clock):
    token = _kept(conn)
    _choose(conn, "same_network")
    clock(minutes=5)
    assert _use(conn, token, ip="198.51.100.99") == "alice"
    assert _use(conn, token, ip=_MOBILE) is None


def test_choosing_the_same_network_ends_a_kept_sign_in_whose_network_is_unknown(conn, clock):
    token = _kept(conn)
    conn.execute("UPDATE admin_sessions SET issued_ip = ''")
    conn.commit()
    _choose(conn, "same_network")
    assert _use(conn, token) is None


def test_choosing_any_network_again_lets_a_bound_kept_sign_in_roam(conn, clock):
    _choose(conn, "same_network")
    token = _kept(conn)
    _choose(conn, "anywhere")
    clock(minutes=5)
    assert _use(conn, token) == "alice"
    assert _use(conn, token, ip=_MOBILE) == "alice"


def test_choosing_any_network_again_lets_a_bound_kept_sign_in_roam_from_its_first_use(conn, clock):
    token = _kept(conn)
    _choose(conn, "same_network")
    assert _use(conn, token) == "alice"
    _choose(conn, "anywhere")
    clock(minutes=5)
    assert _use(conn, token, ip=_MOBILE) == "alice"
    assert _use(conn, token) == "alice"


def test_strict_mode_binds_a_kept_sign_in_whatever_the_choice(conn, clock, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "strict")
    token = _kept(conn)
    _choose(conn, "same_network")
    assert _use(conn, token, ip=_MOBILE) is None


# Off


def test_turning_it_off_ends_an_unused_kept_sign_in_a_day_after_it_began(conn, clock):
    token = _kept(conn)
    _choose(conn, "off")
    clock(hours=24, seconds=1)
    assert _use(conn, token) is None


def test_turning_it_off_ends_a_kept_sign_in_a_day_after_it_began_however_used(conn, clock):
    token = _kept(conn)
    clock(hours=20)
    assert _use(conn, token, ip=_MOBILE) == "alice"
    _choose(conn, "off")
    assert _use(conn, token) == "alice"
    clock(hours=4, seconds=1)
    assert _use(conn, token) is None


def test_turning_it_off_takes_a_day_old_kept_sign_in_off_the_devices_list_and_sweeps_it(
    conn, clock, monkeypatch
):
    # The sweep in validation is held off, so the row is left for the list and the sweep.
    monkeypatch.setattr(session_store._validate, "_last_cleanup_at", float("inf"))
    token = _kept(conn)
    _choose(conn, "off")
    assert [s["remembered"] for s in list_sessions_for(conn, "alice")] == [False]
    clock(hours=20)
    assert _use(conn, token) == "alice"
    clock(hours=4, seconds=1)
    assert len(list_sessions_for(conn, "alice")) == 0
    _cleanup_expired_with_commit(conn, session_store.now_utc().isoformat())
    assert conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0] == 0


def test_a_session_replacing_a_kept_one_is_not_kept_once_it_is_off(conn, clock):
    token = _kept(conn)
    assert remembered_until(conn, token) is not None
    _choose(conn, "off")
    assert remembered_until(conn, token) is None


# The sign-in page


@pytest.fixture
def client(app_factory, conn):
    _limiter.reset()
    templates = Jinja2Templates(directory=str(_TEMPLATES))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
    return TestClient(app)


_BOX = 'name="remember"'


def test_the_sign_in_page_has_no_box_when_it_is_off(client, conn):
    assert _BOX in client.get("/login").text
    _choose(conn, "off")
    assert _BOX not in client.get("/login").text
    assert _BOX not in client.post("/login", data={"username": "alice", "password": "x"}).text


def test_a_ticked_box_from_a_page_left_open_counts_for_nothing_once_it_is_off(client, conn):
    _choose(conn, "off")
    with patch("mediaman.web.routes.auth.is_request_secure", return_value=False):
        resp = client.post(
            "/login",
            data={"username": "alice", "password": _PASSWORD, "remember": "1"},
            headers={"user-agent": _SAFARI},
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert "max-age=86400" in resp.headers["set-cookie"].lower()
    assert conn.execute("SELECT remembered FROM admin_sessions").fetchone()[0] == 0


def test_the_sign_in_page_shows_the_box_when_the_setting_cannot_be_read(client, caplog):
    with patch(
        "mediaman.web.routes.auth.keep_signed_in",
        side_effect=sqlite3.OperationalError("database is locked"),
    ):
        resp = client.get("/login")
    assert resp.status_code == 200
    assert _BOX in resp.text
    assert "login.keep_setting_unreadable" in caplog.text


# The setting


def test_the_setting_saves_each_choice_and_refuses_any_other(app_factory, authed_client, conn):
    from mediaman.web.routes.settings import router

    client = authed_client(app_factory(router, conn=conn), conn, with_reauth=True)
    for keep in ("same_network", "off", "anywhere"):
        assert client.put("/api/settings", json={"keep_signed_in": keep}).status_code == 200
        assert session_store.keep_signed_in(conn) == keep
    assert client.put("/api/settings", json={"keep_signed_in": "always"}).status_code == 422


def test_changing_the_setting_asks_for_the_password_again(app_factory, authed_client, conn):
    from mediaman.web.routes.settings import router

    client = authed_client(app_factory(router, conn=conn), conn)
    resp = client.put("/api/settings", json={"keep_signed_in": "anywhere"})
    assert resp.status_code == 403 and resp.json()["reauth_required"] is True


@pytest.mark.parametrize("keep", ["anywhere", "same_network", "off"])
def test_the_settings_page_shows_the_choice_stored(keep):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(_TEMPLATES)))
    html = env.get_template("settings/_sec_users.html").render(settings={"keep_signed_in": keep})
    picked = html.split('id="keep_signed_in"')[1].split("</select>")[0]
    assert f'value="{keep}" selected' in picked
    assert picked.count("selected") == 1
