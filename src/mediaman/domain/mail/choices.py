"""Which emails each person gets, and who gets the weekly email.

A person chooses three kinds: the weekly email, a note when something they asked for is
ready, and updates while it is searched for. A person who never chose the weekly email gets
it.
"""

from __future__ import annotations

import sqlite3
from typing import NamedTuple, TypedDict


class Choices(TypedDict):
    weekly: bool
    ready: bool
    updates: bool


class Recipient(NamedTuple):
    """One address the weekly email goes to, and the user it is."""

    address: str
    username: str
    is_admin: bool


#: Whether the ``admin_users`` row aliased ``u`` gets the weekly email.
WEEKLY_SQL = "COALESCE(u.notify_weekly, 1)"

_COLUMNS = {"weekly": "notify_weekly", "ready": "notify_ready", "updates": "notify_updates"}


def user_choices(conn: sqlite3.Connection, username: str) -> Choices | None:
    """The emails *username* gets, or None when there is no such user."""
    row = conn.execute(
        f"SELECT {WEEKLY_SQL} AS weekly, u.notify_ready, u.notify_updates"
        " FROM admin_users u WHERE u.username = ?",
        (username,),
    ).fetchone()
    if row is None:
        return None
    return {
        "weekly": bool(row["weekly"]),
        "ready": bool(row["notify_ready"]),
        "updates": bool(row["notify_updates"]),
    }


def apply_choices(
    conn: sqlite3.Connection,
    username: str,
    *,
    weekly: bool | None = None,
    ready: bool | None = None,
    updates: bool | None = None,
) -> bool:
    """Write the choices given (None leaves one as it is) inside the caller's transaction.

    False when there is no such user.
    """
    given = {"weekly": weekly, "ready": ready, "updates": updates}
    changes = {_COLUMNS[name]: int(value) for name, value in given.items() if value is not None}
    if not changes:
        row = conn.execute("SELECT 1 FROM admin_users WHERE username = ?", (username,))
        return row.fetchone() is not None
    assignments = ", ".join(f"{column} = ?" for column in changes)
    cursor = conn.execute(
        f"UPDATE admin_users SET {assignments} WHERE username = ?",
        (*changes.values(), username),
    )
    return cursor.rowcount > 0


def set_choices(conn: sqlite3.Connection, username: str, **choices: bool | None) -> bool:
    """Store the choices given and commit them; False when there is no such user."""
    with conn:
        return apply_choices(conn, username, **choices)


def weekly_recipients(conn: sqlite3.Connection) -> list[Recipient]:
    """Users with an email who get the weekly email; each address once, capitals aside."""
    users = conn.execute(
        f"SELECT u.username, u.email, u.role FROM admin_users u"
        f" WHERE u.email IS NOT NULL AND u.email != '' AND {WEEKLY_SQL} ORDER BY u.id"
    ).fetchall()
    sent: set[str] = set()
    recipients: list[Recipient] = []
    for row in users:
        if row["email"].lower() not in sent:
            sent.add(row["email"].lower())
            recipients.append(Recipient(row["email"], row["username"], row["role"] == "admin"))
    return recipients


def email_prompt_done(conn: sqlite3.Connection, token_hash: str) -> bool:
    """Whether the add-your-email prompt was answered in the session of *token_hash*."""
    row = conn.execute(
        "SELECT email_prompt_done FROM admin_sessions WHERE token_hash = ?", (token_hash,)
    ).fetchone()
    return bool(row and row["email_prompt_done"])


def mark_email_prompt_done(conn: sqlite3.Connection, token_hash: str) -> bool:
    """Mark the add-your-email prompt answered for the session of *token_hash*."""
    with conn:
        cursor = conn.execute(
            "UPDATE admin_sessions SET email_prompt_done = 1 WHERE token_hash = ?", (token_hash,)
        )
    return cursor.rowcount > 0


def admin_addresses(conn: sqlite3.Connection) -> list[str]:
    """The addresses of the admins that have one."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT email FROM admin_users WHERE role = 'admin' AND TRIM(COALESCE(email, '')) != ''"
        )
    ]
