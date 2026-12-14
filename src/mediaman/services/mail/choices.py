"""Which emails each person gets, and who gets the weekly email.

A person chooses three kinds: the weekly email, a note when something they asked for is
ready, and updates while it is searched for. A person who never chose the weekly email gets
it unless their address left the newsletter before (an inactive ``subscribers`` row).
"""

from __future__ import annotations

import sqlite3
from typing import NamedTuple, TypedDict


class Choices(TypedDict):
    weekly: bool
    ready: bool
    updates: bool


class Recipient(NamedTuple):
    """One address the weekly email goes to; *username* is None for a guest subscriber."""

    address: str
    username: str | None
    is_admin: bool


#: Whether the ``admin_users`` row aliased ``u`` gets the weekly email.
WEEKLY_SQL = (
    "COALESCE(u.notify_weekly, NOT EXISTS (SELECT 1 FROM subscribers s"
    " WHERE u.email IS NOT NULL AND s.email = u.email COLLATE NOCASE AND s.active = 0))"
)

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

    Turning the weekly email off also takes the user's address off the guest list. False when
    there is no such user.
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
    if weekly is False:
        # Else the address's subscriber row would mail it again once no user holds it.
        conn.execute(
            "UPDATE subscribers SET active = 0 WHERE active = 1 AND email = ("
            "SELECT email FROM admin_users WHERE username = ?) COLLATE NOCASE"
            # Another user with the same address keeps their own choice.
            " AND NOT EXISTS (SELECT 1 FROM admin_users o WHERE o.username != ?"
            " AND o.email = subscribers.email COLLATE NOCASE)",
            (username, username),
        )
    return cursor.rowcount > 0


def set_choices(conn: sqlite3.Connection, username: str, **choices: bool | None) -> bool:
    """Store the choices given and commit them; False when there is no such user."""
    with conn:
        return apply_choices(conn, username, **choices)


def weekly_recipients(conn: sqlite3.Connection) -> list[Recipient]:
    """Users with an email who get the weekly email, then active guest subscribers whose
    address is no user's; each address once, capitals aside."""
    users = conn.execute(
        f"SELECT u.username, u.email, u.role, {WEEKLY_SQL} AS weekly FROM admin_users u"
        " WHERE u.email IS NOT NULL AND u.email != '' ORDER BY u.id"
    ).fetchall()
    # A user who turned the weekly email off must not get it again through a subscriber row.
    users_addresses = {row["email"].lower() for row in users}
    sent: set[str] = set()
    recipients: list[Recipient] = []
    for row in users:
        if row["weekly"] and row["email"].lower() not in sent:
            sent.add(row["email"].lower())
            recipients.append(Recipient(row["email"], row["username"], row["role"] == "admin"))
    for row in conn.execute("SELECT email FROM subscribers WHERE active = 1 ORDER BY id"):
        key = row["email"].lower()
        if key not in users_addresses and key not in sent:
            sent.add(key)
            recipients.append(Recipient(row["email"], None, False))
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
