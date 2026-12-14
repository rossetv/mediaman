"""Repository functions for subscriber CRUD operations.

All reads and writes against the ``subscribers`` table live here.
The concurrent-insert race window is closed inside the repository
(``try_add_subscriber`` opens a ``BEGIN IMMEDIATE`` block); the route
layer issues no raw transaction commands.
"""

from __future__ import annotations

import contextlib
import sqlite3
from dataclasses import dataclass
from enum import Enum

from mediaman.services.mail.choices import WEEKLY_SQL


@dataclass(frozen=True)
class SubscriberRow:
    id: int
    email: str
    active: bool
    created_at: str


class AddSubscriberOutcome(Enum):
    ADDED = "added"
    ALREADY_SUBSCRIBED = "already_subscribed"
    OPTED_OUT = "opted_out"


def list_subscribers(conn: sqlite3.Connection) -> list[SubscriberRow]:
    """The guest subscribers: addresses on the list that no user has."""
    rows = conn.execute(
        "SELECT id, email, active, created_at FROM subscribers"
        " WHERE NOT EXISTS (SELECT 1 FROM admin_users u WHERE u.email = subscribers.email"
        " COLLATE NOCASE) ORDER BY created_at ASC"
    ).fetchall()
    return [
        SubscriberRow(
            id=r["id"],
            email=r["email"],
            active=bool(r["active"]),
            created_at=r["created_at"],
        )
        for r in rows
    ]


def find_user_by_email(conn: sqlite3.Connection, email: str) -> str | None:
    """The username of the user whose address is *email*, capitals aside."""
    row = conn.execute(
        "SELECT username FROM admin_users WHERE email = ? COLLATE NOCASE ORDER BY id LIMIT 1",
        (email,),
    ).fetchone()
    return row["username"] if row is not None else None


def list_turned_off_users(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """(username, email) of users with an address whose weekly email is off."""
    rows = conn.execute(
        "SELECT u.username, u.email FROM admin_users u WHERE u.email IS NOT NULL"
        f" AND u.email != '' AND NOT {WEEKLY_SQL} ORDER BY u.id"
    ).fetchall()
    return [(r["username"], r["email"]) for r in rows]


def find_subscriber_by_id(conn: sqlite3.Connection, subscriber_id: int) -> str | None:
    row = conn.execute("SELECT email FROM subscribers WHERE id = ?", (subscriber_id,)).fetchone()
    return row["email"] if row is not None else None


def find_subscriber_status_by_email(
    conn: sqlite3.Connection, email: str
) -> tuple[int, bool] | None:
    row = conn.execute(
        "SELECT id, active FROM subscribers WHERE email = ? COLLATE NOCASE", (email,)
    ).fetchone()
    if row is None:
        return None
    return row["id"], bool(row["active"])


def try_add_subscriber(conn: sqlite3.Connection, *, email: str, now: str) -> AddSubscriberOutcome:
    """Insert a subscriber, returning the outcome.

    Wraps the SELECT-then-INSERT in a ``BEGIN IMMEDIATE`` block so two
    concurrent admin sessions adding the same email cannot both pass the
    duplicate-check and then race on the INSERT.  ``BEGIN IMMEDIATE``
    serialises writers at the SQLite level; the unique index on
    ``subscribers.email`` is the second line of defence
    (``IntegrityError`` translates to ``ALREADY_SUBSCRIBED``).

    On any database error the transaction is rolled back and the
    exception re-raises so the route layer can map it to a 500.
    """
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = find_subscriber_status_by_email(conn, email)
        if existing is not None:
            conn.execute("ROLLBACK")
            _id, active = existing
            if not active:
                return AddSubscriberOutcome.OPTED_OUT
            return AddSubscriberOutcome.ALREADY_SUBSCRIBED
        try:
            conn.execute(
                "INSERT INTO subscribers (email, active, created_at) VALUES (?, 1, ?)",
                (email, now),
            )
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return AddSubscriberOutcome.ALREADY_SUBSCRIBED
        conn.execute("COMMIT")
    # rationale: rollback handler — must catch every exception so the
    # transaction is unwound; the original error is re-raised so the
    # route layer can map it to a 500.
    except Exception:
        with contextlib.suppress(Exception):
            conn.execute("ROLLBACK")
        raise
    return AddSubscriberOutcome.ADDED


def delete_subscriber(conn: sqlite3.Connection, subscriber_id: int) -> None:
    conn.execute("DELETE FROM subscribers WHERE id = ?", (subscriber_id,))


def deactivate_subscriber(conn: sqlite3.Connection, subscriber_id: int) -> None:
    conn.execute("UPDATE subscribers SET active = 0 WHERE id = ?", (subscriber_id,))
