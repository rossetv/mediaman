"""Which emails each person gets, and who gets the weekly email.

A person chooses three kinds: the weekly email, a note when something they asked for is
ready, and updates while it is searched for. A person who never chose the weekly email gets
it.
"""

from __future__ import annotations

import sqlite3
from typing import Literal, NamedTuple, TypedDict

ChoiceName = Literal["weekly", "ready", "updates"]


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


def _choices(conn: sqlite3.Connection, where: str, value: str) -> dict[str, Choices]:
    rows = conn.execute(
        f"SELECT u.username, {WEEKLY_SQL} AS weekly, u.notify_ready, u.notify_updates"
        f" FROM admin_users u WHERE {where} ORDER BY u.id",
        (value,),
    ).fetchall()
    return {
        row["username"]: {
            "weekly": bool(row["weekly"]),
            "ready": bool(row["notify_ready"]),
            "updates": bool(row["notify_updates"]),
        }
        for row in rows
    }


def user_choices(conn: sqlite3.Connection, username: str) -> Choices | None:
    """The emails *username* gets, or None when there is no such user."""
    return _choices(conn, "u.username = ?", username).get(username)


def choices_at(conn: sqlite3.Connection, email: str) -> dict[str, Choices]:
    """The emails each user with the address *email* gets, by username, capitals aside: an
    address may be several users'."""
    return _choices(conn, "u.email = ? COLLATE NOCASE", email)


def goes_to(conn: sqlite3.Connection, email: str, name: ChoiceName) -> bool:
    """Whether a mail of *name* that names no account goes to *email*: not to one whose every
    holder turned it off. An address no user has never could."""
    held = choices_at(conn, email)
    return not held or any(choices[name] for choices in held.values())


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
