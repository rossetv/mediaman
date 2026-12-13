"""Wrong passwords for one username from many addresses slow its sign-in attempts down."""

from __future__ import annotations

import itertools
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.web.auth import login_lockout
from mediaman.web.auth.login_lockout import admin_unlock
from mediaman.web.auth.password_hash import (
    _authenticate,
    change_password,
    create_user,
    delete_user,
)
from mediaman.web.auth.reauth import verify_reauth_password
from mediaman.web.routes.auth import router as auth_router

_PASSWORD = "correct horse battery 1"
_SLOW_AFTER = 3
_HOME = "203.0.113.7"
_SIGNED_IN, _REFUSED = 302, 200


class _Site:
    def __init__(self, app) -> None:
        self._app = app
        self._networks = itertools.count(1)

    def sign_in(self, address, username="admin", password=_PASSWORD):
        client = TestClient(self._app, client=(address, 50000), follow_redirects=False)
        return client.post("/login", data={"username": username, "password": password})

    def stranger(self, username="admin", password="wrong"):
        """A sign-in from an address, on a network, that nothing came from before."""
        return self.sign_in(f"198.51.{next(self._networks)}.9", username, password)

    def slow(self, *names):
        """Wrong passwords up to the threshold, then the one attempt that takes the turn."""
        names = names or ("admin",)
        for name in itertools.islice(itertools.cycle(names), _SLOW_AFTER):
            self.stranger(name)
        return self.stranger(names[0])


@pytest.fixture
def site(app_factory, conn, monkeypatch):
    monkeypatch.setattr(login_lockout, "_ACCOUNT_SLOW_AFTER", _SLOW_AFTER)
    templates = Jinja2Templates(directory=str(Path(mediaman.web.__file__).parent / "templates"))
    app = app_factory(auth_router, conn=conn, state_extras={"templates": templates})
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


def test_wrong_passwords_from_many_addresses_leave_one_attempt_in_thirty_seconds(site, freezer):
    for _ in range(_SLOW_AFTER):
        site.stranger()

    assert site.stranger().status_code == _REFUSED  # wrong, and takes the turn
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED
    freezer.tick(29)
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED
    freezer.tick(1)
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN


def test_under_the_threshold_nobody_is_slowed(site):
    for _ in range(_SLOW_AFTER - 1):
        site.stranger()

    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN


@pytest.mark.parametrize(
    "names",
    [("admin",), ("nobody",), ("Nobody", "NOBODY", "nobody")],
    ids=["account", "no account", "no account, capitals varied"],
)
def test_a_slowed_attempt_gets_the_wrong_password_page_and_no_hash_is_computed(site, hashes, names):
    turn = site.slow(*names)
    checked = len(hashes)

    refused = site.stranger(names[0])

    assert len(hashes) == checked == _SLOW_AFTER + 1
    assert (refused.status_code, refused.text) == (turn.status_code, turn.text)


@pytest.mark.parametrize(
    ("name", "signed_in_from", "tries_from"),
    [
        ("admin", _HOME, _HOME),
        ("admin", "2001:db8:1:2::5", "2001:db8:1:2:aaaa::9"),
        ("maren ip=198.51.100.1 x", _HOME, _HOME),
    ],
    ids=["same address", "same IPv6 /64", "name that holds an address"],
)
def test_an_address_the_account_signed_in_from_is_not_slowed(
    site, conn, name, signed_in_from, tries_from
):
    if name != "admin":
        create_user(conn, name, _PASSWORD, enforce_policy=False)
    assert site.sign_in(signed_in_from, name).status_code == _SIGNED_IN
    site.slow(name)
    assert site.stranger(name, _PASSWORD).status_code == _REFUSED

    assert site.sign_in(tries_from, name).status_code == _SIGNED_IN


@pytest.mark.parametrize(
    ("other", "tries_from"),
    [("other", _HOME), ("admin ip=192.0.2.44 x", "192.0.2.44")],
    ids=["from its address", "from an address in its name"],
)
def test_a_sign_in_to_another_account_does_not_make_an_address_known(site, conn, other, tries_from):
    create_user(conn, other, _PASSWORD, enforce_policy=False)
    assert site.sign_in(_HOME, other).status_code == _SIGNED_IN
    site.slow()

    assert site.sign_in(tries_from).status_code == _REFUSED


def test_a_wrong_password_does_not_make_its_address_known(site):
    guesser = "192.0.2.44"
    site.sign_in(guesser, password="wrong")
    site.slow()

    assert site.sign_in(guesser).status_code == _REFUSED


def test_an_account_made_again_under_a_name_does_not_know_the_old_ones_addresses(site, conn):
    create_user(conn, "maren", _PASSWORD, enforce_policy=False)
    site.sign_in(_HOME, "maren")
    old_id = conn.execute("SELECT id FROM admin_users WHERE username = 'maren'").fetchone()["id"]
    assert delete_user(conn, old_id, "admin")
    create_user(conn, "maren", _PASSWORD, enforce_policy=False)
    site.slow("maren")

    assert site.sign_in(_HOME, "maren").status_code == _REFUSED


@pytest.mark.parametrize(("days", "status"), [(179, _SIGNED_IN), (181, _REFUSED)])
def test_an_address_stays_known_for_180_days_after_a_sign_in(site, freezer, days, status):
    site.sign_in(_HOME)
    freezer.tick(timedelta(days=days))
    site.slow()

    assert site.sign_in(_HOME).status_code == status


def test_the_slowing_ends_a_day_after_the_first_wrong_password(site, freezer):
    site.slow()
    freezer.tick(timedelta(hours=23, minutes=59))
    site.stranger()
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED

    freezer.tick(timedelta(minutes=1, seconds=1))

    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN


def test_a_later_day_counts_from_one_even_while_the_old_count_is_not_yet_pruned(
    site, freezer, monkeypatch
):
    monkeypatch.setattr(login_lockout, "prune_stale_failures", lambda _conn: 0)
    site.slow()
    freezer.tick(timedelta(hours=24, seconds=1))

    for _ in range(_SLOW_AFTER - 1):
        site.stranger()
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
    site.slow()
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED


def test_a_sign_in_does_not_end_the_slowing_for_other_addresses(site):
    site.sign_in(_HOME)
    site.slow()

    assert site.sign_in(_HOME).status_code == _SIGNED_IN
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED


def test_a_stranger_who_signs_in_at_their_turn_is_known_from_then_on(site, freezer):
    site.slow()
    freezer.tick(30)
    newcomer = "192.0.2.44"
    assert site.sign_in(newcomer).status_code == _SIGNED_IN

    assert site.sign_in(newcomer).status_code == _SIGNED_IN


def test_an_admin_unlock_ends_the_slowing(site, conn):
    site.slow()

    admin_unlock(conn, "admin")
    conn.commit()

    site.stranger()
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN


def test_a_slowed_username_still_re_authenticates_and_changes_its_password(site, conn):
    site.slow()

    assert verify_reauth_password(conn, "admin", _PASSWORD)
    assert change_password(conn, "admin", _PASSWORD, "another horse battery 2")


def test_wrong_passwords_at_re_auth_do_not_slow_sign_in(site, conn):
    for _ in range(_SLOW_AFTER):
        verify_reauth_password(conn, "admin", "wrong")

    site.stranger()
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
