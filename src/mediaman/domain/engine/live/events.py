"""The read side of the engine's events, and the prune that keeps the table small.

The rows are written by ``state``, in the transaction of the change they record. A row's
``id`` is the ``seq`` readers resume from; it is never reused, so a cursor that outlives a
prune still works.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection
from datetime import UTC, datetime, timedelta

from mediaman.domain.engine import api, state
from mediaman.domain.engine.reasons import plain_reason
from mediaman.shared.time import parse_iso_utc

#: Events older than this are pruned. Longer than ``api.EVENTS_KEPT``, which readers may rely on.
RETENTION = timedelta(days=90)
PAGE = 50
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)  # a row's time is always written by the engine


def _event(row: sqlite3.Row) -> api.Event:
    return api.Event(
        seq=row["id"],
        at=parse_iso_utc(row["at"]) or _EPOCH,
        kind=api.EventKind(row["kind"]),
        ref=row["ref"],
        key=api.TitleKey(row["title_kind"], row["tmdb_id"]),
        title=row["title"],
        episodes=tuple(api.EpisodeRef(s, n) for s, n in json.loads(row["episodes"])),
        release_name=row["release_name"],
        quality=row["quality"],
        replaced=bool(row["replaced"]),
        retrying=bool(row["retrying"]),
        reason=plain_reason(row["reason"]),
    )


def read_events(
    conn: sqlite3.Connection,
    after: int = 0,
    *,
    limit: int | None = None,
    since: datetime | None = None,
    kinds: Collection[api.EventKind] | None = None,
) -> tuple[api.Event, ...]:
    """Events with a ``seq`` above *after*, from *since* on and of *kinds* alone when given,
    oldest first; at most *limit* of them."""
    where: list[str] = []
    params: list[object] = []
    if since is not None:
        # Written as the engine writes ``at``, so the text compares as the time does.
        cutoff = since.astimezone(UTC).isoformat()
        # The first row from then on, found on the time index, so the rows are read on by id
        # from there rather than from the start of the table. ``+id``: a bare MIN(id) has
        # SQLite walk the table by id from its first row instead.
        first = conn.execute(
            "SELECT MIN(+id) FROM engine_events WHERE at >= ?", (cutoff,)
        ).fetchone()[0]
        if first is None:
            return ()
        after = max(after, first - 1)
        where.append("at >= ?")
        params.append(cutoff)
    if kinds is not None:
        where.append(f"kind IN ({', '.join('?' for _ in kinds)})")
        params += [str(k) for k in kinds]
    rows = conn.execute(
        f"SELECT * FROM engine_events WHERE {' AND '.join(['id > ?', *where])} ORDER BY id LIMIT ?",
        (after, *params, -1 if limit is None else limit),
    ).fetchall()
    return tuple(_event(r) for r in rows)


def title_events(
    conn: sqlite3.Connection, key: api.TitleKey, *, before: int | None = None, limit: int = PAGE
) -> tuple[api.Event, ...]:
    """A title's events, newest first, *limit* at a time: hand the last ``seq`` of a page as
    *before* to get the next, older one."""
    rows = conn.execute(
        "SELECT * FROM engine_events WHERE title_kind = ? AND tmdb_id = ? AND id < ?"
        " ORDER BY id DESC LIMIT ?",
        (key.kind, key.tmdb_id, before if before is not None else 1 << 62, limit),
    ).fetchall()
    return tuple(_event(r) for r in rows)


def prune(conn: sqlite3.Connection, now: datetime | str) -> int:
    """Delete events older than ``RETENTION``; returns how many went."""
    moment = parse_iso_utc(now) if isinstance(now, str) else now
    if moment is None:
        raise ValueError(f"not a time: {now!r}")
    with state.own_transaction(conn):
        cur = conn.execute(
            "DELETE FROM engine_events WHERE at < ?",
            ((moment.astimezone(UTC) - RETENTION).isoformat(),),
        )
    return cur.rowcount
