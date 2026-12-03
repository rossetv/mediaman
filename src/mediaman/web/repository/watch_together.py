"""Repository functions for the titles people watch together.

Two people are tied for one title, a show or a movie, and only while both are paired with one TV
does the tie do anything: a play of the title on that TV saves its place for each of them. Nothing
here reads one person's progress for another, except `copy_seen`, which gives a person's own
progress away.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime

from mediaman.db import write_transaction
from mediaman.web.repository.watch_progress import (
    MarkTarget,
    _utc_iso,
    mark_watched,
    show_progress,
)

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
) -> None:
    """Have the person *person_id* watch the title with *username*, whose play it is, and with
    everyone on the TV who watches it with them already."""
    with write_transaction(conn):
        me = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if me is None or me[0] == person_id:
            return
        group = [me[0], *(found for found, _ in partners_on_tv(conn, tv_id, username, title_key))]
        conn.executemany(
            "INSERT OR IGNORE INTO watch_together (title_key, user_id, with_id, created_at)"
            " VALUES (?, ?, ?, ?)",
            [
                (title_key, *_pair(person_id, member), _utc_iso(now))
                for member in group
                if member != person_id
            ],
        )


def remove(
    conn: sqlite3.Connection, tv_id: int, username: str, person_id: int, title_key: str
) -> None:
    """Have the person *person_id* no longer watch the title with *username*, whose play it is,
    nor with anyone on the TV who watches it with them."""
    with write_transaction(conn):
        me = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if me is None:
            return
        group = [me[0], *(found for found, _ in partners_on_tv(conn, tv_id, username, title_key))]
        # One who does not watch it with them has nothing to end here: their ties to the others
        # are their own.
        if person_id not in group:
            return
        conn.executemany(
            "DELETE FROM watch_together WHERE title_key = ? AND user_id = ? AND with_id = ?",
            [(title_key, *_pair(person_id, member)) for member in group if member != person_id],
        )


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


def _seen_before(
    conn: sqlite3.Connection, username: str, show_key: str, but: str
) -> list[MarkTarget]:
    """The episodes of the show *username* has seen, but for the one *but*, as marks of them."""
    return [
        MarkTarget(p.rating_key, p.media_item_id or "", show_key, p.duration_s)
        for p in show_progress(conn, username, show_key).values()
        if p.seen and p.rating_key != but and p.media_item_id
    ]


def has_seen_before(conn: sqlite3.Connection, username: str, show_key: str, but: str) -> bool:
    """Whether *username* has seen an episode of the show other than *but*.

    It asks nothing of whoever they would give them to: what that person has seen is not the
    giver's to learn.
    """
    return bool(_seen_before(conn, username, show_key, but))


def copy_seen(
    conn: sqlite3.Connection,
    giver: str,
    taker: str,
    show_key: str,
    but: str,
    now: datetime,
) -> int:
    """Mark for *taker* the episodes of the show *giver* has seen, but for the one *but*; how many
    the giver gave, whatever the taker had seen of them.

    They are marks and not plays, so nothing counts as the taker's watch, and an episode the taker
    has seen, or is part way through, keeps its place.
    """
    targets: Sequence[MarkTarget] = _seen_before(conn, giver, show_key, but)
    if targets:
        mark_watched(conn, taker, targets, now)
    return len(targets)
