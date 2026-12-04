"""Repository functions for the titles people watch together.

Two people are tied for one title, a show or a movie, and only while both are paired with one TV
does the tie do anything: a play of the title on that TV saves its place for each of them, from
then on. Nothing here reads or writes anyone's progress: what either saw before stays their own.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from mediaman.db import write_transaction
from mediaman.web.repository.watch_progress import _utc_iso

_PAIRED = "tvs.kind = 'page'"

# Those tied to a person for a title, with that person's name and the title bound first.
_PARTNERS = (
    "SELECT u.id, u.username FROM admin_users me"
    " JOIN watch_together w ON me.id IN (w.user_id, w.with_id)"
    " JOIN admin_users u ON u.id = CASE WHEN w.user_id = me.id THEN w.with_id ELSE w.user_id END"
    " WHERE me.username = ? AND w.title_key = ?"
)


def _pair(one: int, other: int) -> tuple[int, int]:
    return (one, other) if one < other else (other, one)


def partners_on_tv(
    conn: sqlite3.Connection, tv_id: int, username: str, title_key: str
) -> list[tuple[int, str]]:
    """The id and name of everyone *username* watches the title with, of those paired with the TV
    as they are; nobody where they are not paired with it themselves."""
    rows = conn.execute(
        f"{_PARTNERS}"  # nosec B608 - fixed strings; every value is bound
        " AND EXISTS (SELECT 1 FROM tv_people p JOIN tvs ON tvs.id = p.tv_id"
        f" WHERE p.tv_id = ? AND p.user_id = me.id AND {_PAIRED})"
        " AND EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = ? AND p.user_id = u.id)"
        " ORDER BY u.username COLLATE NOCASE, u.id",
        (username, title_key, tv_id, tv_id),
    )
    return [(row[0], row[1]) for row in rows]


def add(
    conn: sqlite3.Connection,
    tv_id: int,
    username: str,
    person_id: int,
    title_key: str,
    now: datetime,
) -> bool:
    """Have the person *person_id* watch the title with *username*, whose play it is, and with
    everyone on the TV who watches it with them already. Whether that changed anything."""
    with write_transaction(conn):
        me = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if me is None or me[0] == person_id:
            return False
        group = [me[0], *(found for found, _ in partners_on_tv(conn, tv_id, username, title_key))]
        done = conn.executemany(
            "INSERT OR IGNORE INTO watch_together (title_key, user_id, with_id, created_at)"
            " VALUES (?, ?, ?, ?)",
            [
                (title_key, *_pair(person_id, member), _utc_iso(now))
                for member in group
                if member != person_id
            ],
        )
        return done.rowcount > 0


def remove(
    conn: sqlite3.Connection, tv_id: int, username: str, person_id: int, title_key: str
) -> bool:
    """Have the person *person_id* no longer watch the title with *username*, whose play it is,
    nor with anyone who watches it with them. Whether that changed anything."""
    with write_transaction(conn):
        me = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if me is None:
            return False
        group = [me[0], *(found for found, _ in partners_on_tv(conn, tv_id, username, title_key))]
        # One who does not watch it with them has nothing to end here: their ties to the others
        # are their own.
        if person_id not in group:
            return False
        # Those of them who are away from this TV as well: else one who comes back to it would
        # find the person who left watching with them still.
        away = [row[0] for row in conn.execute(_PARTNERS, (username, title_key))]
        done = conn.executemany(
            "DELETE FROM watch_together WHERE title_key = ? AND user_id = ? AND with_id = ?",
            [
                (title_key, *_pair(person_id, member))
                for member in {*group, *away}
                if member != person_id
            ],
        )
        return done.rowcount > 0


def shared_titles(conn: sqlite3.Connection, username: str) -> dict[str, list[tuple[int, str]]]:
    """Who *username* watches each title with, by the title's key: only those they share a TV
    with as things stand, each by id and name."""
    rows = conn.execute(
        "SELECT w.title_key, u.id, u.username FROM admin_users me"
        " JOIN watch_together w ON me.id IN (w.user_id, w.with_id)"
        " JOIN admin_users u ON u.id = CASE WHEN w.user_id = me.id THEN w.with_id ELSE w.user_id END"
        " WHERE me.username = ? AND EXISTS ("
        "SELECT 1 FROM tv_people mine JOIN tv_people theirs ON theirs.tv_id = mine.tv_id"
        f" JOIN tvs ON tvs.id = mine.tv_id AND {_PAIRED}"  # nosec B608 - a fixed string
        " WHERE mine.user_id = me.id AND theirs.user_id = u.id)"
        " ORDER BY u.username COLLATE NOCASE, u.id",
        (username,),
    )
    found: dict[str, list[tuple[int, str]]] = {}
    for row in rows:
        found.setdefault(row[0], []).append((row[1], row[2]))
    return found
