"""The setup routes: who reaches which step, the setup code, and the first account."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth.password_hash import create_user, get_user_role
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.setup import code, guard
from mediaman.platform.db import init_db
from mediaman.web.cookies import HOST_SESSION_COOKIE, _secure_cookie_override
from mediaman.web.routes import setup as setup_routes

_PASSWORD = "correct horse battery 1"
_HOME = ("10.0.0.5", 50000)
_AWAY = ("203.0.113.9", 50000)
#: Setup opens at an address, not a name, while nobody has an account.
_BASE = "http://10.0.0.2:8282"


@pytest.fixture(autouse=True)
def _fresh_setup(monkeypatch):
    monkeypatch.setattr(guard, "_opened_at", None)
    monkeypatch.setattr(code, "_code", None)
    monkeypatch.setattr(code, "_wrong", 0)
    monkeypatch.setattr(code, "_spent_at", None)
    monkeypatch.delenv("MEDIAMAN_ALLOWED_HOSTS", raising=False)
    monkeypatch.setattr(setup_routes, "BCRYPT_ROUNDS", 4)


@pytest.fixture
def app(app_factory, conn):
    templates = Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    return app_factory(setup_routes.router, conn=conn, state_extras={"templates": templates})


@pytest.fixture
def client(app):
    return TestClient(app, base_url=_BASE, follow_redirects=False, client=_HOME)


@pytest.fixture
def setup_code():
    guard.open_window(8282)
    assert code._code is not None
    return code._code


def _signed_in(app, conn, username, role):
    create_user(conn, username, "x", enforce_policy=False, role=role)
    client = TestClient(app, base_url=_BASE, follow_redirects=False, client=_HOME)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, username))
    return client


def _account(client, typed_code, **extra):
    body = {"code": typed_code, "username": "amy", "password": _PASSWORD, **extra}
    return client.post("/api/setup/account", json=body)


def _users(conn):
    return conn.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0]


# The page


def test_with_no_users_the_welcome_step_is_served(client):
    resp = client.get("/setup")
    assert resp.status_code == 200
    assert 'data-step="welcome"' in resp.text


def test_with_no_users_a_later_step_goes_back_to_the_start(client):
    resp = client.get("/setup/plex")
    assert (resp.status_code, resp.headers["location"]) == (302, "/setup")


def test_an_unknown_step_is_not_found(client):
    assert client.get("/setup/nowhere").status_code == 404


def test_once_someone_has_an_account_nobody_signed_in_is_sent_to_sign_in(client, conn):
    create_user(conn, "amy", "x", enforce_policy=False)
    resp = client.get("/setup/plex")
    assert resp.status_code == 302
    assert resp.headers["location"].startswith("/login")


@pytest.mark.parametrize("step", ["plex", "libraries", "apps", "email", "address", "done"])
def test_a_viewer_cannot_reach_an_admin_step(app, conn, step):
    resp = _signed_in(app, conn, "bob", "viewer").get(f"/setup/{step}")
    assert (resp.status_code, resp.headers["location"]) == (303, "/")


def test_an_admin_reaches_a_step_on_its_own(app, conn):
    resp = _signed_in(app, conn, "amy", "admin").get("/setup/email?single=1")
    assert resp.status_code == 200
    assert 'data-step="email"' in resp.text
    assert "data-single" in resp.text


@pytest.mark.parametrize(
    ("query", "back"), [("single=1", "/settings/overview"), ("single=1&back=watch", "/")]
)
def test_a_step_on_its_own_goes_back_where_it_was_opened_from(app, conn, query, back):
    resp = _signed_in(app, conn, "amy", "admin").get(f"/setup/plex?{query}")
    assert f'data-return="{back}"' in resp.text
    assert f'class="su-link su-single-back" href="{back}"' in resp.text


def test_an_admin_is_sent_to_the_first_step_not_done(app, conn):
    resp = _signed_in(app, conn, "amy", "admin").get("/setup")
    assert resp.headers["location"] == "/setup/plex"


def test_once_setup_is_finished_an_admin_goes_to_watch(app, conn):
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('setup_finished', 'true', 0, '2026-01-01T00:00:00+00:00')"
        )
    resp = _signed_in(app, conn, "amy", "admin").get("/setup")
    assert resp.headers["location"] == "/"


# What the page may offer


def test_state_says_an_account_can_be_made_from_home(client, setup_code):
    data = client.get("/api/setup/state").json()
    assert data["refused"] is None
    assert data["has_users"] is False
    assert "progress" not in data


def test_state_says_why_not_from_away(app, setup_code):
    away = TestClient(app, base_url=_BASE, client=_AWAY)
    assert away.get("/api/setup/state").json()["refused"] == "away"


def test_state_gives_progress_to_an_admin_and_not_to_a_viewer(app, conn):
    create_user(conn, "amy", "x", enforce_policy=False)
    viewer = _signed_in(app, conn, "bob", "viewer").get("/api/setup/state").json()
    assert viewer["admin"] is False
    assert "progress" not in viewer
    admin = TestClient(app, base_url=_BASE, client=_HOME)
    admin.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))
    data = admin.get("/api/setup/state").json()
    assert data["refused"] == "taken"
    assert data["progress"]["next"] == "plex"


def test_state_says_when_the_session_cookie_would_be_dropped(client, setup_code, monkeypatch):
    assert client.get("/api/setup/state").json()["cookie_kept"] is False
    local = TestClient(client.app, base_url="http://localhost", client=_HOME)
    assert local.get("/api/setup/state").json()["cookie_kept"] is True
    monkeypatch.setenv("MEDIAMAN_FORCE_SECURE_COOKIES", "false")
    _secure_cookie_override.cache_clear()
    assert client.get("/api/setup/state").json()["cookie_kept"] is True


# The setup code


def test_a_wrong_code_says_how_many_tries_are_left(client, setup_code):
    resp = client.post("/api/setup/code", json={"code": "NOTTHEONE"})
    assert resp.status_code == 400
    assert resp.json()["tries_left"] == code.MAX_WRONG_PER_ADDRESS - 1


def test_the_right_code_is_accepted_however_it_is_typed(client, setup_code):
    typed = f"{setup_code[:4].lower()}-{setup_code[4:]}"
    assert client.post("/api/setup/code", json={"code": typed}).status_code == 200


def test_enough_wrong_codes_from_everyone_spend_it(app, setup_code):
    for n in range(code.MAX_WRONG):
        address = f"10.0.{n // 250 + 1}.{n % 250 + 1}"
        other = TestClient(app, base_url=_BASE, client=(address, 50000))
        other.post("/api/setup/code", json={"code": "NOTTHEONE"})
    resp = TestClient(app, base_url=_BASE, client=_HOME).post(
        "/api/setup/code", json={"code": setup_code}
    )
    assert (resp.status_code, resp.json()["error"]) == (403, "spent")


def test_too_many_wrong_codes_from_one_address_are_slowed(client, setup_code):
    for _ in range(code.MAX_WRONG_PER_ADDRESS):
        client.post("/api/setup/code", json={"code": "NOTTHEONE"})
    resp = client.post("/api/setup/code", json={"code": setup_code})
    assert (resp.status_code, resp.json()["error"]) == (429, "too_many_tries")
    assert code.is_live()


# The address setup is opened at


@pytest.mark.parametrize("path", ["/setup", "/setup/account"])
def test_a_setup_page_opened_by_name_is_refused(app, setup_code, path):
    resp = TestClient(app, base_url="http://media.example.com", client=_HOME).get(path)
    assert resp.status_code == 403


def test_the_setup_api_opened_by_name_says_how_to_open_it(app, setup_code):
    named = TestClient(app, base_url="http://media.example.com:8282", client=_HOME)
    state = named.get("/api/setup/state")
    assert (state.status_code, state.json()["error"]) == (403, "host")
    assert "MEDIAMAN_ALLOWED_HOSTS" in state.json()["message"]
    resp = named.post("/api/setup/code", json={"code": setup_code})
    assert (resp.status_code, resp.json()["error"]) == (403, "host")


def test_a_name_in_the_allowed_hosts_opens_setup(app, setup_code, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "media.example.com")
    named = TestClient(app, base_url="http://media.example.com", client=_HOME)
    assert named.get("/setup").status_code == 200
    assert named.post("/api/setup/code", json={"code": setup_code}).status_code == 200


def test_once_someone_has_an_account_a_name_is_not_refused(app, conn):
    create_user(conn, "amy", "x", enforce_policy=False)
    named = TestClient(app, base_url="http://media.example.com", follow_redirects=False)
    assert named.get("/setup").headers["location"].startswith("/login")


def test_the_code_is_not_checked_from_away(app, setup_code):
    resp = TestClient(app, base_url=_BASE, client=_AWAY).post(
        "/api/setup/code", json={"code": setup_code}
    )
    assert (resp.status_code, resp.json()["error"]) == (403, "away")


# The first account


def test_the_first_account_is_an_admin_signed_in_with_a_long_reauth(client, conn, setup_code):
    resp = _account(client, setup_code)
    assert resp.status_code == 200
    assert get_user_role(conn, "amy") == "admin"
    assert any(h.startswith(HOST_SESSION_COOKIE) for h in resp.headers.get_list("set-cookie"))
    ticket = conn.execute("SELECT granted_at, expires_at FROM reauth_tickets").fetchone()
    granted = datetime.fromisoformat(ticket["granted_at"])
    assert datetime.fromisoformat(ticket["expires_at"]) - granted == timedelta(seconds=1800)
    audit = conn.execute(
        "SELECT actor, detail FROM audit_log WHERE action = 'sec:user.created'"
    ).fetchone()
    assert audit["actor"] == "amy"
    assert _HOME[0] in audit["detail"]


def test_the_account_kills_the_code_and_a_second_one_is_refused(client, conn, setup_code):
    _account(client, setup_code)
    assert not code.is_live()
    resp = _account(client, setup_code, username="mallory")
    assert (resp.status_code, resp.json()["error"]) == (409, "taken")
    assert _users(conn) == 1


def test_the_account_needs_the_code(client, conn, setup_code):
    resp = _account(client, "NOTTHEONE")
    assert (resp.status_code, resp.json()["error"]) == (400, "wrong_code")
    assert _users(conn) == 0


@pytest.mark.parametrize("header", ["x-forwarded-for", "forwarded", "cf-connecting-ip"])
def test_the_account_is_refused_through_an_unknown_proxy(client, conn, setup_code, header):
    resp = client.post(
        "/api/setup/account",
        json={"code": setup_code, "username": "amy", "password": _PASSWORD},
        headers={header: "10.0.0.8"},
    )
    assert (resp.status_code, resp.json()["error"]) == (403, "away")
    assert _users(conn) == 0


def test_the_account_is_refused_from_away(app, conn, setup_code):
    resp = _account(TestClient(app, base_url=_BASE, client=_AWAY), setup_code)
    assert resp.status_code == 403
    assert _users(conn) == 0


def test_the_account_is_refused_once_the_window_closes(client, conn, setup_code, monkeypatch):
    later = guard.time.monotonic() + guard.WINDOW_SECONDS + 1
    monkeypatch.setattr(guard.time, "monotonic", lambda: later)
    resp = _account(client, setup_code)
    assert (resp.status_code, resp.json()["error"]) == (403, "closed")
    assert _users(conn) == 0


def test_the_account_is_refused_when_no_start_opened_the_window(client, conn):
    resp = _account(client, "ANYTHING")
    assert (resp.status_code, resp.json()["error"]) == (403, "closed")


def test_a_weak_password_names_its_rule_and_keeps_the_code(client, conn, setup_code):
    resp = _account(client, setup_code, password="password")
    assert resp.status_code == 400
    assert resp.json()["field"] == "password"
    assert resp.json()["rules"]
    assert code.tries_left() == code.MAX_WRONG
    assert _account(client, setup_code).status_code == 200


def test_of_two_accounts_made_at_once_only_the_first_wins(db_path, conn):
    barrier = threading.Barrier(2)
    results: list[bool] = []

    def make(name: str) -> None:
        own = init_db(str(db_path))
        barrier.wait()
        results.append(setup_routes._create_first_admin(own, name, _PASSWORD, "10.0.0.5"))
        own.close()

    threads = [threading.Thread(target=make, args=(n,)) for n in ("amy", "mallory")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [False, True]
    assert _users(conn) == 1


# The start


def _start(monkeypatch, data_dir):
    import asyncio

    from fastapi import FastAPI

    from mediaman import app as app_factory

    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", "0123456789abcdef" * 4)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(data_dir))

    def stop_here(app, config):
        app.state.db.close()
        raise RuntimeError("stop after the database")

    # Everything after the database is left out: it is not what decides the setup window.
    monkeypatch.setattr(app_factory, "bootstrap_crypto", stop_here)

    async def start():
        async with app_factory.lifespan(FastAPI()):
            pass

    with pytest.raises(SystemExit):
        asyncio.run(start())


def test_a_start_with_no_users_opens_the_window_with_a_code(monkeypatch, tmp_path):
    _start(monkeypatch, tmp_path)
    assert guard.window_open()
    assert code.is_live()


def test_a_start_with_users_opens_nothing(monkeypatch, tmp_path):
    own = init_db(str(tmp_path / "mediaman.db"))
    create_user(own, "amy", "x", enforce_policy=False)
    own.close()
    _start(monkeypatch, tmp_path)
    assert not guard.window_open()


# The two settings


def test_skips_and_finishing_are_saved_and_read_as_progress(app_factory, authed_client, conn):
    from mediaman.web.routes.settings import router as settings_router

    app = app_factory(settings_router, setup_routes.router, conn=conn)
    admin = authed_client(app, conn, with_reauth=True)
    resp = admin.put("/api/settings", json={"setup_skipped": ["apps"], "setup_finished": True})
    assert resp.status_code == 200
    progress = admin.get("/api/setup/state").json()["progress"]
    assert {s["name"]: s["state"] for s in progress["steps"]}["apps"] == "skipped"
    assert progress["finished"] is True


@pytest.mark.parametrize(("value", "status"), [(False, 422), (True, 403)])
def test_setup_cannot_be_reopened_or_ended_without_a_password(
    app_factory, authed_client, conn, value, status
):
    from mediaman.web.routes.settings import router as settings_router

    admin = authed_client(app_factory(settings_router, conn=conn), conn)
    assert admin.put("/api/settings", json={"setup_finished": value}).status_code == status
    saved = conn.execute("SELECT 1 FROM settings WHERE key = 'setup_finished'").fetchone()
    assert saved is None


def test_a_required_step_cannot_be_saved_as_skipped(app_factory, authed_client, conn):
    from mediaman.web.routes.settings import router as settings_router

    admin = authed_client(app_factory(settings_router, conn=conn), conn)
    assert admin.put("/api/settings", json={"setup_skipped": ["plex"]}).status_code == 422
