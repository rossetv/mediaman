"""Which downloads a person asked for, so the top bar shows each person only their own.

A request stays open while its title downloads or is looked for. Once the strip no longer lists
the title as on its way, the request is done: what downloads of it after that, such as an upgrade
the engine makes by itself, is nobody's. What only mediaman's own care searches for is never asked
for by anybody, so it is nobody's either.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

from mediaman.domain.downloads.strip import StripItem
from mediaman.domain.library.activity.last_active import mark_active
from mediaman.platform.db.connection import write_transaction
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

# The engine takes a while to list what was just asked for: a request is not done before.
LISTED_WITHIN = timedelta(minutes=15)
# How long a finished request is kept, so what is ready can still be told as the asker's.
DONE_KEPT = timedelta(hours=24)


def _type_of(item: StripItem) -> str:
    return "movie" if item.kind == "movie" else "tv"


def record(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    now: datetime,
    *,
    started: bool = False,
) -> None:
    """Note that *username* asked for the title ("movie" or "tv"); a second ask while the first
    is open changes nothing. *started* says this ask is what made the title wanted. A note that
    cannot be written is logged and let go: the ask it follows has been made."""
    try:
        _record(conn, username, media_type, tmdb_id, now, started)
    except sqlite3.Error:
        logger.warning("Failed to note a download request as %s's", username, exc_info=True)


def record_ask(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    now: datetime,
    via: str = "web",
    *,
    started: bool = False,
) -> None:
    """As record, for an ask *username* made themselves, which is their use of mediaman; not
    for one made for them, such as a swap mediaman carries on by itself. *via* says which door
    the ask came through; it is logged, as the request row has no place for it."""
    if via != "web":
        logger.info("download ask recorded user=%s type=%s via=%s", username, media_type, via)
    record(conn, username, media_type, tmdb_id, now, started=started)
    mark_active(conn, username, now)


def _record(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    now: datetime,
    started: bool,
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " SELECT u.id, ?2, ?3, ?4 FROM admin_users u WHERE u.username = ?1"
            " AND NOT EXISTS (SELECT 1 FROM user_download_requests r WHERE r.user_id = u.id"
            " AND r.media_type = ?2 AND r.tmdb_id = ?3 AND r.done_at IS NULL)",
            (username, media_type, tmdb_id, now.isoformat()),
        )
        if started:
            conn.execute(
                "UPDATE user_download_requests SET started = 1 WHERE media_type = ?"
                " AND tmdb_id = ? AND done_at IS NULL"
                " AND user_id = (SELECT id FROM admin_users WHERE username = ?)",
                (media_type, tmdb_id, username),
            )


def forget(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    tvdb_id: int | None,
    now: datetime,
) -> bool:
    """Take back *username*'s request of the title: it is no longer theirs, and no mail of it
    follows. True when the title should stop being fetched: a request of theirs started it and
    nobody else waits for it. Where somebody does, the start passes to them."""
    # Imported here: what that module reads imports this one.
    from mediaman.web.repository import asked

    title = (media_type, tmdb_id)
    with write_transaction(conn):
        user = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if user is None:
            return False
        theirs = (
            " FROM user_download_requests WHERE user_id = ? AND media_type = ? AND tmdb_id = ?"
            " AND done_at IS NULL"
        )
        started = conn.execute(f"SELECT MAX(started){theirs}", (user[0], *title)).fetchone()[0]
        conn.execute(f"DELETE{theirs}", (user[0], *title))
        asked.close_notices(conn, username, media_type, tmdb_id, tvdb_id, now)
        conn.execute(
            "INSERT INTO cancelled_requests (user_id, media_type, tmdb_id, cancelled_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (user_id, media_type, tmdb_id)"
            " DO UPDATE SET cancelled_at = excluded.cancelled_at",
            (user[0], *title, now.isoformat()),
        )
        heir = conn.execute(
            "SELECT id FROM user_download_requests WHERE media_type = ? AND tmdb_id = ?"
            " AND done_at IS NULL ORDER BY requested_at, id LIMIT 1",
            title,
        ).fetchone()
        if heir is not None:
            if started:
                conn.execute(
                    "UPDATE user_download_requests SET started = 1 WHERE id = ?", (heir[0],)
                )
            return False
        return bool(started) and not asked.mail_owed(conn, media_type, tmdb_id, tvdb_id)


def owner_of(conn: sqlite3.Connection, email: str | None) -> str | None:
    """The one person whose email is *email*; None when nobody's, more than one person's, or it
    cannot be read."""
    if not email:
        return None
    try:
        rows = conn.execute(
            "SELECT username FROM admin_users WHERE email = ? COLLATE NOCASE", (email.strip(),)
        ).fetchall()
    except sqlite3.Error:
        logger.warning("Failed to read whose email a download link was sent to", exc_info=True)
        return None
    return rows[0][0] if len(rows) == 1 else None


def settle(
    conn: sqlite3.Connection,
    items: Iterable[StripItem],
    now: datetime,
    upcoming: Iterable[Mapping[str, object]] = (),
) -> None:
    """Mark done each open request whose title *items*, everything the services list, no longer
    has on its way, nor *upcoming*, what waits until it comes out; and
    forget those done longer ago than DONE_KEPT."""
    coming = {(_type_of(i), i.tmdb_id) for i in items if i.state != "ready" and i.tmdb_id}
    for title in upcoming:
        tmdb_id = title.get("tmdb_id")
        if isinstance(tmdb_id, int) and tmdb_id:
            coming.add(("movie" if title.get("media_type") == "movie" else "tv", tmdb_id))
    with conn:
        rows = conn.execute(
            "SELECT id, media_type, tmdb_id FROM user_download_requests"
            " WHERE done_at IS NULL AND requested_at <= ?",
            ((now - LISTED_WITHIN).isoformat(),),
        ).fetchall()
        done = [(now.isoformat(), r[0]) for r in rows if (r[1], r[2]) not in coming]
        conn.executemany("UPDATE user_download_requests SET done_at = ? WHERE id = ?", done)
        conn.execute(
            "DELETE FROM user_download_requests WHERE done_at < ?",
            ((now - DONE_KEPT).isoformat(),),
        )


def askers(conn: sqlite3.Connection) -> dict[tuple[str, int], list[str]]:
    """Who has a request open of each title, by its kind ("movie" or "tv") and TMDB id, in the
    order they asked."""
    found: dict[tuple[str, int], list[str]] = {}
    for media_type, tmdb_id, username in conn.execute(
        "SELECT r.media_type, r.tmdb_id, u.username FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id WHERE r.done_at IS NULL"
        " ORDER BY r.requested_at, r.id"
    ):
        names = found.setdefault((media_type, tmdb_id), [])
        if username not in names:
            names.append(username)
    return found


def coming_mine(conn: sqlite3.Connection, username: str, coming: Iterable[tuple[str, int]]) -> int:
    """How many of the titles *coming*, by kind and TMDB id, *username* has a request open of."""
    names = askers(conn)
    return sum(username in names.get(key, ()) for key in coming)


def mine(
    conn: sqlite3.Connection, username: str, items: Iterable[StripItem]
) -> dict[str, datetime]:
    """The keys of *items* that *username* asked for, each with when they asked: one on its way
    while their request is open; one that is done, when it finished after they asked and before
    the request was done."""
    asked: dict[tuple[str, int], list[tuple[datetime, datetime | None]]] = {}
    for media_type, tmdb_id, at, done in conn.execute(
        "SELECT r.media_type, r.tmdb_id, r.requested_at, r.done_at FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id WHERE u.username = ?",
        (username,),
    ):
        requested = parse_iso_utc(at)
        if requested is not None:
            asked.setdefault((media_type, tmdb_id), []).append((requested, parse_iso_utc(done)))

    def asked_at(item: StripItem) -> datetime | None:
        spans = asked.get((_type_of(item), item.tmdb_id or 0), [])
        if item.state != "ready":
            return max((at for at, done in spans if done is None), default=None)
        if item.finished_at is None:
            return None
        finished = item.finished_at
        return max(
            (
                at
                for at, done in spans
                if at.timestamp() <= finished and (done is None or finished <= done.timestamp())
            ),
            default=None,
        )

    found = {item.key: asked_at(item) for item in items if item.tmdb_id}
    return {key: at for key, at in found.items() if at is not None}
