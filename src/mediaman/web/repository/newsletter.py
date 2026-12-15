"""Reads behind the newsletter's recipient list and its unsubscribe link."""

from __future__ import annotations

import sqlite3

from mediaman.services.mail.choices import WEEKLY_SQL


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
