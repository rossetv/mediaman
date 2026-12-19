"""When each person last used mediaman itself: signed in, played here or on a TV paired to
them, asked for a download or opened one of their picks. Plays in Plex's own apps are not use
of mediaman. The AI makes nothing for a person who has not used it within ACTIVE_WITHIN.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from mediaman.platform.db import write_transaction

logger = logging.getLogger(__name__)

ACTIVE_WITHIN = timedelta(days=14)
# A person's time is written at most this often, so a burst of requests costs one write.
_STAMP_EVERY = timedelta(minutes=5)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat()


def mark_active(conn: sqlite3.Connection, username: str, now: datetime) -> None:
    """Note that *username* used mediaman at *now*. Their first use after being idle has picks
    made soon for whoever is due, theirs among them. A note that cannot be written is logged
    and let go: what they did has been done."""
    try:
        row = conn.execute(
            "SELECT last_active_at FROM admin_users WHERE username = ?", (username,)
        ).fetchone()
        if row is None:
            return
        last: str | None = row[0]
        if last is not None and last > _iso(now - _STAMP_EVERY):
            return
        stamp = _iso(now)
        with write_transaction(conn):
            conn.execute(
                "UPDATE admin_users SET last_active_at = ? WHERE username = ?"
                " AND (last_active_at IS NULL OR last_active_at < ?)",
                (stamp, username, stamp),
            )
    except sqlite3.Error:
        logger.warning("Failed to note that %s used mediaman", username, exc_info=True)
        return
    if last is None or last < _iso(now - ACTIVE_WITHIN):
        # Lazy: the scheduler imports the picks, which import this.
        from mediaman.domain.library.scanner.scheduler import make_picks_soon

        make_picks_soon()


def last_active(conn: sqlite3.Connection, username: str) -> str:
    """When *username* last used mediaman, as stored; "" when never."""
    row = conn.execute(
        "SELECT last_active_at FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    return (row[0] or "") if row else ""


def active_people(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """The people who used mediaman within ACTIVE_WITHIN of *now*."""
    rows = conn.execute(
        "SELECT username FROM admin_users WHERE last_active_at >= ? ORDER BY id",
        (_iso(now - ACTIVE_WITHIN),),
    ).fetchall()
    return [row[0] for row in rows]
