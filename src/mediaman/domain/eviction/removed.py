"""The library files deleted lately, whose space may not be back on their disk yet.

A disk can give a file's space back late: a snapshot or a program that has the file open keeps
it. Whatever deletes a library file, be it the evictor, a person or an import that replaces it,
passes ``note_removal`` to ``delete_tracked_files``, which notes the file just before it goes.
For ``COMES_WITHIN`` the evictor then counts its bytes as on their way.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from typing import NamedTuple

from mediaman.shared.time import now_utc, parse_iso_utc

#: How long the space of a file that went is waited for.
COMES_WITHIN = timedelta(minutes=10)
_KEPT = timedelta(days=1)
# In ``eviction_meta``, before the file's path, and before the disk's key.
_KEY = "removed:"
_WATCH = "space:"


class Removal(NamedTuple):
    path: str
    bytes: int
    at: datetime

    def is_recent(self, now: datetime) -> bool:
        """Whether its space may still be on its way; not once the clock has been set back
        past it, as nothing then says when it went."""
        return abs(now - self.at) < COMES_WITHIN


def note_removal(
    conn: sqlite3.Connection, path: str, size: int, *, at: datetime | None = None
) -> None:
    """Note that the file at *path*, of *size* bytes, is about to go. Commits, so that a crash
    after it went does not lose it. Raises ``OSError`` where it cannot be noted."""
    try:
        conn.execute(
            "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
            (_KEY + path, json.dumps({"bytes": size, "at": (at or now_utc()).isoformat()})),
        )
        conn.commit()
    except sqlite3.Error as exc:
        raise OSError(f"its removal could not be noted: {exc}") from exc


def _read(key: str, value: str) -> Removal | None:
    """The removal a row holds; None for one an earlier version wrote of a whole disk."""
    try:
        held = json.loads(value)
        at = parse_iso_utc(held["at"])
        return None if at is None else Removal(key.removeprefix(_KEY), int(held["bytes"]), at)
    except (KeyError, TypeError, ValueError):
        return None


def _rows(conn: sqlite3.Connection) -> list[tuple[str, Removal | None]]:
    rows = conn.execute(
        "SELECT key, value FROM eviction_meta WHERE substr(key, 1, ?) = ?", (len(_KEY), _KEY)
    ).fetchall()
    return [(key, _read(key, value)) for key, value in rows]


def removals(conn: sqlite3.Connection) -> list[Removal]:
    """Every removal noted and not yet forgotten."""
    return [found for _, found in _rows(conn) if found is not None]


def went(noted: Removal) -> bool:
    """Whether the file did go: one a crash or a failure left in place frees nothing."""
    return not os.path.lexists(noted.path)


def forget_old(conn: sqlite3.Connection, now: datetime) -> None:
    """Drop the notes over a day old, and those that cannot be read; none while a disk's space is
    still waited for. Commits."""
    if conn.execute(
        "SELECT 1 FROM eviction_meta WHERE substr(key, 1, ?) = ? LIMIT 1", (len(_WATCH), _WATCH)
    ).fetchone():
        return
    old = [(key,) for key, found in _rows(conn) if found is None or abs(now - found.at) > _KEPT]
    with conn:
        conn.executemany("DELETE FROM eviction_meta WHERE key = ?", old)


class Watch(NamedTuple):
    """Whether the space of what the evictor removed from a disk comes back at all."""

    since: datetime
    #: What was free there when last looked at, with what goes by itself.
    free: int
    #: What each download had still to write there then, by its id.
    to_come: dict[str, int]
    #: How much came back since the watch began.
    back: int = 0
    #: The title removed last.
    title: str = ""

    def seen(self, free: int, to_come: dict[str, int], written: dict[str, int]) -> Watch:
        """The watch once the disk is looked at again: what downloads wrote there meanwhile is no
        space that failed to come. One that is gone is taken to have written all it had left."""
        wrote = sum(self.to_come.values()) - sum(to_come.values())
        wrote += sum(to_come[one] + written[one] for one in to_come.keys() - self.to_come.keys())
        came = max(free - self.free + wrote, 0)
        return self._replace(free=free, to_come=to_come, back=self.back + came)


def read_watch(conn: sqlite3.Connection, disk_key: str) -> Watch | None:
    row = conn.execute(
        "SELECT value FROM eviction_meta WHERE key = ?", (_WATCH + disk_key,)
    ).fetchone()
    if row is None:
        return None
    held = json.loads(row[0])
    return Watch(datetime.fromisoformat(held.pop("since")), **held)


def save_watch(conn: sqlite3.Connection, disk_key: str, watch: Watch | None) -> None:
    """Keep the disk's watch, None to end it. Commits."""
    with conn:
        if watch is None:
            conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_WATCH + disk_key,))
            return
        held = {**watch._asdict(), "since": watch.since.isoformat()}
        conn.execute(
            "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
            (_WATCH + disk_key, json.dumps(held)),
        )


def begin_watch() -> Watch:
    return Watch(now_utc(), 0, {})
