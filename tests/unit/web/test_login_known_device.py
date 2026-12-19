"""A browser that signed in to an account is not slowed with the strangers guessing at it."""

from __future__ import annotations

import base64
import itertools
import json
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient
from starlette.responses import Response

import mediaman.web
from mediaman.domain.auth import login_lockout
from mediaman.domain.auth.login_lockout import admin_unlock, login_device_key
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import (
    _authenticate,
    authenticate,
    change_password,
    create_user,
    delete_user,
    reset_password,
)
from mediaman.domain.auth.reauth import verify_reauth_password
from mediaman.domain.auth.session_store import create_session, destroy_session
from mediaman.platform.crypto import tokens
from mediaman.platform.db import init_db
from mediaman.web import register_security_middleware
from mediaman.web.cookies import (
    HOST_DEVICE_COOKIE,
    HOST_SESSION_COOKIE,
    PLAIN_DEVICE_COOKIE,
    PLAIN_SESSION_COOKIE,
    _secure_cookie_override,
)
from mediaman.web.middleware import known_device as device_middleware
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router

_PASSWORD = "correct horse battery 1"
_SLOW_AFTER = 3
_HOME = "203.0.113.7"
_SIGNED_IN, _REFUSED, _LIMITED = 302, 200, 429
_DAYS = 180

pages = APIRouter()


@pages.get("/page")
def _page(user: str = Depends(get_current_user)) -> dict[str, str]:
    return {"user": user}


@pages.get("/picture")
def _picture(user: str = Depends(get_current_user)) -> Response:
    return Response(b"", headers={"Cache-Control": "public, max-age=60"})


@pages.post("/form")
def _form(user: str = Depends(get_current_user)) -> dict[str, str]:
    return {"user": user}


def _set_cookies(resp) -> dict[str, dict[str, str]]:
    """Every Set-Cookie on *resp* by cookie name: its value under ``""``, then its attributes."""
    found = {}
    for header in resp.headers.get_list("set-cookie"):
        first, *rest = [part.strip() for part in header.split(";")]
        name, _, value = first.partition("=")
        found[name] = {"": value} | {
            key.lower(): val for key, _, val in (part.partition("=") for part in rest)
        }
    return found


def _device(resp) -> str | None:
    """The known-device cookie *resp* sets, or None."""
    return _set_cookies(resp).get(HOST_DEVICE_COOKIE, {}).get("")


class _Site:
    def __init__(self, app) -> None:
        self._app = app
        self._networks = itertools.count(1)
        self.secret_key = app.state.config.secret_key

    def client(self, address, **cookies):
        client = TestClient(self._app, client=(address, 50000), follow_redirects=False)
        # Said outright: the client keeps no Secure cookie for its plain-http address.
        client.headers["cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
        return client

    def sign_in(
        self, address, username="admin", password=_PASSWORD, device=None, named=HOST_DEVICE_COOKIE
    ):
        cookies = {named: device} if device else {}
        return self.client(address, **cookies).post(
            "/login", data={"username": username, "password": password}
        )

    def stranger(self, username="admin", password="wrong", device=None, named=HOST_DEVICE_COOKIE):
        """A sign-in from an address, on a network, that nothing came from before."""
        address = f"198.51.{next(self._networks)}.9"
        return self.sign_in(address, username, password, device, named)

    def slow(self, name="admin"):
        """Wrong passwords up to the threshold, then the one attempt that takes the turn."""
        for _ in range(_SLOW_AFTER + 1):
            self.stranger(name)

    def known(self, name="admin"):
        """The cookie of a browser that signed in to *name* at home, which is then slowed."""
        cookie = _device(self.sign_in(_HOME, name))
        self.slow(name)
        return cookie

    def page(self, session, path="/page", method="GET", device=None):
        """A request of the browser at home that holds *session*."""
        cookies = {HOST_SESSION_COOKIE: session} | ({HOST_DEVICE_COOKIE: device} if device else {})
        return self.client(_HOME, **cookies).request(
            method, path, headers={"origin": "http://testserver"}
        )


@pytest.fixture
def site(app_factory, conn, monkeypatch):
    monkeypatch.setattr(login_lockout, "_ACCOUNT_SLOW_AFTER", _SLOW_AFTER)
    templates = Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    app = app_factory(auth_router, pages, conn=conn, state_extras={"templates": templates})
    register_security_middleware(app)
    create_user(conn, "admin", _PASSWORD, enforce_policy=False)
    return _Site(app)


@pytest.fixture
def hashes(monkeypatch):
    """The passwords checked against a hash, in order."""
    checked = []
    real = _authenticate.verify_password

    def recorded(conn, username, password):
        checked.append(password)
        return real(conn, username, password)

    monkeypatch.setattr(_authenticate, "verify_password", recorded)
    return checked


def _device_counters(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM login_failures WHERE instr(username, 'login-device:')"
    ).fetchone()[0]


def test_a_browser_that_signed_in_is_not_slowed_wherever_it_is(site):
    cookie = site.known()

    assert site.stranger(password=_PASSWORD).status_code == _REFUSED
    assert site.stranger(password=_PASSWORD, device=cookie).status_code == _SIGNED_IN


@pytest.mark.parametrize("held", [None, "nonsense", "its own"], ids=str)
def test_a_refused_sign_in_neither_gives_the_cookie_nor_takes_it_away(site, held):
    cookie = _device(site.sign_in(_HOME))

    refused = site.sign_in(_HOME, password="wrong", device=cookie if held == "its own" else held)

    assert refused.status_code == _REFUSED
    assert _set_cookies(refused) == {}


def test_a_sign_in_that_must_still_change_its_password_gives_no_cookie(site, conn):
    create_user(conn, "maren", _PASSWORD, enforce_policy=False, must_change_password=True)

    signed_in = site.sign_in(_HOME, "maren")

    assert signed_in.status_code == _SIGNED_IN
    assert HOST_SESSION_COOKIE in _set_cookies(signed_in)
    assert _device(signed_in) is None


def _nonsense(site, conn):
    return "admin", "nonsense"


def _forged(site, conn):
    """The account's own cookie given another browser's id and signed with a key of the forger's."""
    payload, _, _ = _device(site.sign_in(_HOME)).partition(".")
    fields = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return "admin", tokens._encode_signed(
        fields | {"dev": "0" * 32}, "f" * 64, tokens._TOKEN_PURPOSE_DEVICE
    )


def _signed_for_another_purpose(site, conn):
    """The account's own cookie, signed with the site's key as a keep link is."""
    payload, _, _ = _device(site.sign_in(_HOME)).partition(".")
    fields = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return "admin", tokens._encode_signed(fields, site.secret_key, tokens._TOKEN_PURPOSE_KEEP)


def _of_another_account(site, conn):
    create_user(conn, "other", _PASSWORD, enforce_policy=False)
    return "admin", _device(site.sign_in(_HOME, "other"))


def _of_another_account_with_the_same_password_hash(site, conn):
    create_user(conn, "other", _PASSWORD, enforce_policy=False)
    cookie = _device(site.sign_in(_HOME, "other"))
    conn.execute(
        "UPDATE admin_users SET password_hash ="
        " (SELECT password_hash FROM admin_users WHERE username = 'other')"
        " WHERE username = 'admin'"
    )
    conn.commit()
    return "admin", cookie


def _of_an_account_for_a_name_without_one(site, conn):
    return "nobody", _device(site.sign_in(_HOME))


def _from_before_a_password_change(site, conn):
    cookie = _device(site.sign_in(_HOME))
    assert change_password(conn, "admin", _PASSWORD, "another horse battery 2")
    assert change_password(
        conn, "admin", "another horse battery 2", _PASSWORD, enforce_policy=False
    )
    return "admin", cookie


def _from_before_a_reset(site, conn):
    cookie = _device(site.sign_in(_HOME))
    assert reset_password(conn, "admin", _PASSWORD, audit_actor="root")
    return "admin", cookie


def _of_an_account_made_again(site, conn):
    create_user(conn, "maren", _PASSWORD, enforce_policy=False)
    cookie = _device(site.sign_in(_HOME, "maren"))
    old_id = conn.execute("SELECT id FROM admin_users WHERE username = 'maren'").fetchone()["id"]
    assert delete_user(conn, old_id, "admin")
    create_user(conn, "maren", _PASSWORD, enforce_policy=False)
    return "maren", cookie


@pytest.mark.parametrize(
    "held",
    [
        _nonsense,
        _forged,
        _signed_for_another_purpose,
        _of_another_account,
        _of_another_account_with_the_same_password_hash,
        _of_an_account_for_a_name_without_one,
        _from_before_a_password_change,
        _from_before_a_reset,
        _of_an_account_made_again,
    ],
    ids=lambda held: held.__name__.strip("_").replace("_", " "),
)
def test_a_cookie_that_does_not_hold_is_the_same_as_none(site, conn, hashes, held):
    name, cookie = held(site, conn)
    # Not slowed yet, so this wrong password is read: it is counted against no browser.
    site.stranger(name, device=cookie)
    assert _device_counters(conn) == 0
    site.slow(name)
    none = site.stranger(name, _PASSWORD)
    checked = len(hashes)

    refused = site.stranger(name, _PASSWORD, device=cookie)

    assert none.status_code == _REFUSED
    assert (refused.status_code, refused.text) == (none.status_code, none.text)
    assert _set_cookies(refused) == {}
    assert len(hashes) == checked


@pytest.mark.parametrize(("days", "status"), [(_DAYS - 1, _SIGNED_IN), (_DAYS + 1, _REFUSED)])
def test_a_browser_stays_known_for_180_days_long_after_its_session_ended(
    site, freezer, days, status
):
    cookie = _device(site.sign_in(_HOME))
    freezer.tick(timedelta(days=days))
    site.slow()

    assert site.stranger(password=_PASSWORD, device=cookie).status_code == status


def test_each_sign_in_gives_the_browser_180_days_more(site, freezer):
    first = _device(site.sign_in(_HOME))
    freezer.tick(timedelta(days=100))
    second = _device(site.sign_in(_HOME, device=first))
    freezer.tick(timedelta(days=100))
    site.slow()

    assert site.stranger(password=_PASSWORD, device=second).status_code == _SIGNED_IN


def test_signing_out_leaves_the_browser_known(site):
    signed_in = site.sign_in(_HOME)
    cookie = _device(signed_in)
    session = _set_cookies(signed_in)[HOST_SESSION_COOKIE][""]

    signed_out = site.page(session, "/api/auth/logout", "POST", device=cookie)

    assert signed_out.status_code == 302
    assert HOST_SESSION_COOKIE in _set_cookies(signed_out)
    assert HOST_DEVICE_COOKIE not in _set_cookies(signed_out)
    site.slow()
    assert site.stranger(password=_PASSWORD, device=cookie).status_code == _SIGNED_IN


def test_a_known_browser_is_still_limited_and_locked_at_an_address(site, freezer, monkeypatch):
    # Not slowed, so that all five wrong passwords are read and lock the address.
    monkeypatch.setattr(login_lockout, "_ACCOUNT_SLOW_AFTER", 50)
    cookie = _device(site.sign_in(_HOME))
    guesser = "192.0.2.44"
    for _ in range(5):
        site.sign_in(guesser, password="wrong")

    assert site.sign_in(guesser, device=cookie).status_code == _LIMITED
    _limiter.reset()
    assert site.sign_in(guesser, device=cookie).status_code == _REFUSED
    freezer.tick(timedelta(minutes=15, seconds=1))
    assert site.sign_in(guesser, device=cookie).status_code == _SIGNED_IN


def test_a_browser_gets_five_wrong_passwords_then_waits_its_turn_like_anyone(site, hashes, freezer):
    cookie = site.known()
    checked = len(hashes)

    for _ in range(5):
        site.stranger(device=cookie)

    assert len(hashes) == checked + 5
    assert site.stranger(password=_PASSWORD, device=cookie).status_code == _REFUSED
    assert len(hashes) == checked + 5
    freezer.tick(30)
    assert site.stranger(password=_PASSWORD, device=cookie).status_code == _SIGNED_IN


def test_one_cookie_sent_at_once_from_two_addresses_gets_its_guesses_once(
    conn, db_path, monkeypatch
):
    create_user(conn, "admin", _PASSWORD, enforce_policy=False)
    device = "d" * 32
    for _ in range(login_lockout._ACCOUNT_SLOW_AFTER):
        login_lockout.record_account_failure(conn, "admin")
    assert login_lockout.take_login_turn(conn, "admin", "198.51.100.1")
    for _ in range(4):
        login_lockout.record_failure(conn, login_device_key("admin", device))
    first_in, let_go, checked = threading.Event(), threading.Event(), []
    real = _authenticate.verify_password

    def held(*args):
        checked.append(args)
        if not first_in.is_set():
            first_in.set()
            let_go.wait(5)
        return real(*args)

    monkeypatch.setattr(_authenticate, "verify_password", held)

    def guess(address):
        own = init_db(str(db_path))
        authenticate(own, "admin", "wrong", client_ip=address, device=device)
        own.close()

    first = threading.Thread(target=guess, args=("198.51.100.2",))
    second = threading.Thread(target=guess, args=("198.51.100.3",))
    first.start()
    assert first_in.wait(5)
    second.start()
    second.join(0.2)
    let_go.set()
    first.join()
    second.join()

    assert len(checked) == 1


def test_an_admin_unlock_gives_a_locked_browser_its_place_back(site, conn):
    cookie = site.known()
    for _ in range(5):
        site.stranger(device=cookie)

    admin_unlock(conn, "admin")
    conn.commit()

    site.slow()
    assert site.stranger(password=_PASSWORD, device=cookie).status_code == _SIGNED_IN


def test_a_re_auth_does_not_give_a_browser_its_guesses_back(site, conn):
    cookie = site.known()
    for _ in range(4):
        site.stranger(device=cookie)

    assert verify_reauth_password(conn, "admin", _PASSWORD)

    site.stranger(device=cookie)
    assert site.stranger(password=_PASSWORD, device=cookie).status_code == _REFUSED


@pytest.mark.parametrize(
    ("override", "name", "other_name", "session_name"),
    [
        (None, HOST_DEVICE_COOKIE, PLAIN_DEVICE_COOKIE, HOST_SESSION_COOKIE),
        ("false", PLAIN_DEVICE_COOKIE, HOST_DEVICE_COOKIE, PLAIN_SESSION_COOKIE),
    ],
    ids=["secure", "plain http"],
)
def test_the_cookie_is_named_and_set_as_the_session_cookie_is(
    site, monkeypatch, override, name, other_name, session_name
):
    if override:
        monkeypatch.setenv("MEDIAMAN_FORCE_SECURE_COOKIES", override)
        _secure_cookie_override.cache_clear()

    cookies = _set_cookies(site.sign_in(_HOME))

    device, session = cookies[name], cookies[session_name]
    assert other_name not in cookies
    assert {key: value for key, value in device.items() if key not in ("", "max-age")} == {
        "httponly": "",
        "path": "/",
        "samesite": "strict",
        **({"secure": ""} if override is None else {}),
    }
    assert set(device) == set(session)
    assert int(device["max-age"]) == _DAYS * 86400
    site.slow()
    known = {"password": _PASSWORD, "device": device[""]}
    assert site.stranger(**known, named=other_name).status_code == _REFUSED
    assert site.stranger(**known, named=name).status_code == _SIGNED_IN


def test_a_browser_already_signed_in_is_given_the_cookie_with_its_next_page(site, conn):
    session = create_session(conn, "admin")

    page = site.page(session)

    assert page.status_code == 200
    cookie = _set_cookies(page)[HOST_DEVICE_COOKIE]
    assert int(cookie["max-age"]) == _DAYS * 86400
    assert "httponly" in cookie
    site.slow()
    assert site.stranger(password=_PASSWORD, device=cookie[""]).status_code == _SIGNED_IN
    assert _set_cookies(site.page(session, device=cookie[""])) == {}


def test_a_browser_whose_cookie_ended_with_its_own_password_change_is_given_another(site, conn):
    old = _device(site.sign_in(_HOME))
    assert change_password(conn, "admin", _PASSWORD, "another horse battery 2")
    session = create_session(conn, "admin")

    new = _device(site.page(session, device=old))

    site.slow()
    assert site.stranger(password="another horse battery 2", device=new).status_code == _SIGNED_IN


def test_a_page_is_answered_though_the_cookie_could_not_be_made(site, conn, monkeypatch):
    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(device_middleware, "get_db", locked)

    page = site.page(create_session(conn, "admin"))

    assert page.status_code == 200
    assert _set_cookies(page) == {}


def _no_cookie_due(request, token):
    raise ValueError("no cookie")


def _no_cookie_made(*args):
    raise ValueError("no cookie")


async def _no_thread(func, *args):
    raise OSError("no thread")


@pytest.mark.parametrize(
    ("broken", "by"),
    [
        ("device_cookie_due", _no_cookie_due),
        ("set_known_device", _no_cookie_made),
        ("run_session_check", _no_thread),
    ],
    ids=["telling whether one is due", "making it", "leaving the event loop to make it"],
)
def test_a_page_is_answered_whatever_fails_while_its_cookie_is_made(
    site, conn, monkeypatch, caplog, broken, by
):
    session = create_session(conn, "admin")
    monkeypatch.setattr(device_middleware, broken, by)

    page = site.page(session)

    assert (page.status_code, page.json()) == (200, {"user": "admin"})
    assert _set_cookies(page) == {}
    assert "auth.known_device_not_set" in caplog.text


def _ended(conn):
    session = create_session(conn, "admin")
    destroy_session(conn, session)
    return session


def _owing_a_password_change(conn):
    create_user(conn, "maren", _PASSWORD, enforce_policy=False, must_change_password=True)
    return create_session(conn, "maren")


def _signed_in(conn):
    return create_session(conn, "admin")


@pytest.mark.parametrize(
    ("session_of", "method", "path", "status"),
    [
        (_ended, "GET", "/page", 401),
        (_owing_a_password_change, "GET", "/page", 302),
        (_signed_in, "GET", "/picture", 200),
        (_signed_in, "POST", "/form", 200),
    ],
    ids=["session ended", "password change owed", "answer a cache may keep", "form posted"],
)
def test_a_browser_is_given_no_cookie_without_a_finished_sign_in_or_where_it_could_leak(
    site, conn, session_of, method, path, status
):
    answer = site.page(session_of(conn), path, method)

    assert answer.status_code == status
    assert HOST_DEVICE_COOKIE not in _set_cookies(answer)
