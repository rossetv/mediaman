"""Wrong passwords for one username from many addresses slow its sign-in attempts down."""

from __future__ import annotations

import itertools
import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman.web
from mediaman.domain.auth import login_lockout
from mediaman.domain.auth.login_lockout import admin_unlock, login_account_key, take_login_turn
from mediaman.domain.auth.password_hash import (
    _authenticate,
    change_password,
    create_user,
    delete_user,
)
from mediaman.domain.auth.reauth import verify_reauth_password
from mediaman.platform.db import init_db
from mediaman.shared.time import now_utc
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


def _slowed_by_hand(conn, name="admin"):
    """The name slowed, with its turn free, and no sign-in page between."""
    for _ in range(login_lockout._ACCOUNT_SLOW_AFTER):
        login_lockout.record_account_failure(conn, name)


def test_of_two_attempts_at_once_only_one_takes_the_turn(conn, db_path):
    _slowed_by_hand(conn)
    ready, go, taken = threading.Barrier(3), threading.Event(), []

    def attempt(address):
        own = init_db(str(db_path))
        ready.wait(5)
        go.wait(5)
        taken.append(take_login_turn(own, "admin", address))
        own.close()

    attempts = [
        threading.Thread(target=attempt, args=(address,))
        for address in ("198.51.100.1", "198.51.101.1")
    ]
    for thread in attempts:
        thread.start()
    ready.wait(5)
    # No write is let through until both have found the turn free.
    conn.execute("BEGIN IMMEDIATE")
    go.set()
    attempts[0].join(0.5)
    conn.rollback()
    for thread in attempts:
        thread.join()

    assert sorted(taken) == [False, True]


def test_a_wrong_password_counted_just_after_another_began_the_count_adds_to_it(conn, db_path):
    ready, go = threading.Event(), threading.Event()

    def count():
        own = init_db(str(db_path))
        ready.set()
        go.wait(5)
        login_lockout.record_account_failure(own, "admin")
        own.close()

    late = threading.Thread(target=count)
    late.start()
    assert ready.wait(5)
    conn.execute("BEGIN IMMEDIATE")
    go.set()
    late.join(0.3)
    # Begun after the other attempt set out, and written before it.
    conn.execute(
        "INSERT INTO login_failures (username, failure_count, first_failure_at) VALUES (?, 5, ?)",
        (login_account_key("admin"), now_utc().isoformat()),
    )
    conn.commit()
    late.join()

    row = conn.execute("SELECT failure_count FROM login_failures").fetchone()
    assert row["failure_count"] == 6


def test_a_refused_attempt_does_not_wait_for_a_write_under_way(conn, db_path):
    _slowed_by_hand(conn)
    assert take_login_turn(conn, "admin", "198.51.100.1")
    other = init_db(str(db_path))
    other.execute("PRAGMA busy_timeout=0")

    conn.execute("BEGIN IMMEDIATE")
    try:
        assert take_login_turn(other, "admin", "198.51.101.1") is False
    finally:
        conn.rollback()
        other.close()


def _next_turn(conn, name="admin"):
    return conn.execute(
        "SELECT locked_until FROM login_failures WHERE username = ?", (login_account_key(name),)
    ).fetchone()["locked_until"]


@pytest.mark.parametrize(
    "stored",
    ["not a time", lambda: (now_utc() + timedelta(seconds=31)).isoformat()],
    ids=["unreadable", "further off than a turn"],
)
def test_a_next_turn_that_cannot_be_right_holds_nobody_back_and_is_set_again(
    site, conn, freezer, stored
):
    site.slow()
    conn.execute(
        "UPDATE login_failures SET locked_until = ? WHERE username = ?",
        (stored if isinstance(stored, str) else stored(), login_account_key("admin")),
    )
    conn.commit()

    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
    assert _next_turn(conn) == (now_utc() + timedelta(seconds=30)).isoformat()
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED


def test_a_count_that_began_before_the_clock_was_set_back_slows_nobody(site, freezer):
    site.slow()
    freezer.tick(timedelta(days=-2))

    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
    # The next wrong password is the first of a new day's count.
    for _ in range(_SLOW_AFTER - 1):
        site.stranger()
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
    site.stranger()
    site.stranger()
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED


def test_a_turn_taken_before_the_clock_was_set_back_is_given_again(site, freezer):
    for _ in range(_SLOW_AFTER):
        site.stranger()
    freezer.tick(timedelta(minutes=10))
    site.stranger()  # takes the turn
    freezer.tick(timedelta(minutes=-5))

    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN
    assert site.stranger(password=_PASSWORD).status_code == _REFUSED
    freezer.tick(30)
    assert site.stranger(password=_PASSWORD).status_code == _SIGNED_IN


def _failed_sign_ins(conn) -> list[str]:
    """Why each failed sign-in in the history failed, oldest first."""
    rows = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:login.failed' ORDER BY id"
    ).fetchall()
    return [json.loads("{" + row["detail"].partition(" {")[2])["reason"] for row in rows]


def test_the_history_says_a_slowed_attempt_was_refused_unread_and_not_that_it_was_wrong(site, conn):
    site.slow()
    read = _failed_sign_ins(conn)

    site.stranger(password=_PASSWORD)

    assert read == ["bad_credentials"] * (_SLOW_AFTER + 1)
    assert _failed_sign_ins(conn) == [*read, "slowed_password_not_read"]
