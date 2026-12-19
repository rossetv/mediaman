"""A database that still holds the old guest list loses it at start, and every user keeps
whether they get the weekly email."""

from __future__ import annotations

import sqlite3

from mediaman.domain.mail.choices import user_choices
from mediaman.platform.db import connection
from tests.helpers.opened_dbs import close_opened_dbs  # noqa: F401

_T = "2026-05-10T10:00:00+00:00"
_OLD_GUEST_LIST = """
CREATE TABLE subscribers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT UNIQUE NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_subscribers_email_nocase ON subscribers(email COLLATE NOCASE);
"""
# How an older version decided who gets the weekly email: a user who never chose got it
# unless their address had left the guest list.
_OLD_WEEKLY = (
    "COALESCE(u.notify_weekly, NOT EXISTS (SELECT 1 FROM subscribers s"
    " WHERE u.email IS NOT NULL AND s.email = u.email COLLATE NOCASE AND s.active = 0))"
)
# (username, email, notify_weekly, guest row at the address: None, active 1 or left 0)
_USERS = [
    ("left", "Left@Example.com", None, 0),
    ("listed", "listed@example.com", None, 1),
    ("chose_on", "on@example.com", 1, 0),
    ("chose_off", "off@example.com", 0, 1),
    ("never_listed", "never@example.com", None, None),
    ("no_email", None, None, None),
]


def _old_database(path: str) -> dict[str, int]:
    """Write a database an older version left at *path*; return each user's weekly outcome."""
    connection.init_db(path).close()
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_GUEST_LIST)
    for username, email, weekly, guest in _USERS:
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, email, notify_weekly)"
            " VALUES (?, 'h', ?, ?, ?)",
            (username, _T, email, weekly),
        )
        if guest is not None:
            conn.execute(
                "INSERT INTO subscribers (email, active, created_at) VALUES (?, ?, ?)",
                (email.lower(), guest, _T),
            )
    conn.commit()
    outcomes = dict(conn.execute(f"SELECT u.username, {_OLD_WEEKLY} FROM admin_users u").fetchall())
    conn.close()
    return outcomes


def _users(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT * FROM admin_users ORDER BY id")]


def test_each_user_gets_the_weekly_email_as_before_once_the_guest_list_is_gone(tmp_path):
    path = str(tmp_path / "old.db")
    before = _old_database(path)

    conn = connection.init_db(path)

    after = {name: int(user_choices(conn, name)["weekly"]) for name, *_ in _USERS}
    assert after == before
    assert before == {
        "left": 0,
        "listed": 1,
        "chose_on": 1,
        "chose_off": 0,
        "never_listed": 1,
        "no_email": 1,
    }
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert not tables & {"subscribers", "idx_subscribers_email_nocase"}


def test_a_second_start_changes_nothing(tmp_path):
    path = str(tmp_path / "old.db")
    _old_database(path)
    connection.init_db(path).close()
    first = connection.init_db(path)
    users = _users(first)
    first.close()

    again = connection.init_db(path)

    assert _users(again) == users


def test_dropping_the_list_logs_how_many_without_an_address(tmp_path, caplog):
    path = str(tmp_path / "old.db")
    _old_database(path)

    with caplog.at_level("INFO", logger="mediaman.platform.db.connection"):
        connection.init_db(path)

    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "guests=4 weekly_turned_off=1" in logged
    assert "@" not in logged
