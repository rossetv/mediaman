"""The read behind the newsletter's recipient list."""

from __future__ import annotations

import sqlite3

from mediaman.domain.mail.choices import WEEKLY_SQL


def list_turned_off_users(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """(username, email) of users with an address whose weekly email is off."""
    rows = conn.execute(
        "SELECT u.username, u.email FROM admin_users u WHERE u.email IS NOT NULL"
        f" AND u.email != '' AND NOT {WEEKLY_SQL} ORDER BY u.id"
    ).fetchall()
    return [(r["username"], r["email"]) for r in rows]
