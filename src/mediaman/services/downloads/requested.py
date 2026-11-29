"""Which downloads a person asked for, so the top bar shows each person only their own.

A request stays open while its title downloads or is looked for. Once the strip no longer lists
the title as on its way, the request is done: what downloads of it after that, such as an upgrade
Radarr makes by itself, is nobody's. What only mediaman's own care searches for is never asked
for by anybody, so it is nobody's either.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta

from mediaman.core.time import parse_iso_utc
from mediaman.services.downloads.strip import READY_S, StripItem

# Radarr and Sonarr take a while to list what was just asked for: a request is not done before.
LISTED_WITHIN = timedelta(minutes=15)


def _type_of(item: StripItem) -> str:
    return "movie" if item.kind == "movie" else "tv"


def record(
    conn: sqlite3.Connection, username: str, media_type: str, tmdb_id: int, now: datetime
) -> None:
    """Note that *username* asked for the title ("movie" or "tv"); a second ask while the first
    is open changes nothing."""
    with conn:
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " SELECT u.id, ?2, ?3, ?4 FROM admin_users u WHERE u.username = ?1"
            " AND NOT EXISTS (SELECT 1 FROM user_download_requests r WHERE r.user_id = u.id"
            " AND r.media_type = ?2 AND r.tmdb_id = ?3 AND r.done_at IS NULL)",
            (username, media_type, tmdb_id, now.isoformat()),
        )


def settle(conn: sqlite3.Connection, items: Iterable[StripItem], now: datetime) -> None:
    """Mark done each open request whose title *items*, everything the services list, no longer
    has on its way; and forget those done longer ago than a finished download is shown."""
    coming = {(_type_of(i), i.tmdb_id) for i in items if i.state != "ready" and i.tmdb_id}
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
            ((now - timedelta(seconds=READY_S)).isoformat(),),
        )


def mine(conn: sqlite3.Connection, username: str, items: Iterable[StripItem]) -> set[str]:
    """The keys of *items* that *username* asked for: one on its way while their request is
    open; one that is done, when it finished after they asked and before the request was done."""
    asked: dict[tuple[str, int], list[tuple[datetime, datetime | None]]] = {}
    for media_type, tmdb_id, at, done in conn.execute(
        "SELECT r.media_type, r.tmdb_id, r.requested_at, r.done_at FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id WHERE u.username = ?",
        (username,),
    ):
        requested = parse_iso_utc(at)
        if requested is not None:
            asked.setdefault((media_type, tmdb_id), []).append((requested, parse_iso_utc(done)))

    def theirs(item: StripItem) -> bool:
        spans = asked.get((_type_of(item), item.tmdb_id or 0), [])
        if item.state != "ready":
            return any(done is None for _, done in spans)
        if item.finished_at is None:
            return False
        finished = item.finished_at
        return any(
            at.timestamp() <= finished and (done is None or finished <= done.timestamp())
            for at, done in spans
        )

    return {item.key for item in items if item.tmdb_id and theirs(item)}
