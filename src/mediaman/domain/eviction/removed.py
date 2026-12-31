"""The library files deleted lately, whose space may not be back on their disk yet.

A disk can give a file's space back late: a snapshot or a program that has the file open keeps
it. Whatever deletes a library file, be it the evictor, a person or an import that replaces it,
passes ``note_removal`` to ``delete_tracked_files``, which notes the file just before it goes.
For ``COMES_WITHIN`` the evictor then counts its bytes as on their way. So it does for what a
download that is over, stopped, failed or imported, has on a disk and leaves to the download
client to remove, from when that is done, and until then.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from mediaman.shared.time import now_utc, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.api import TakenOut

#: How long the space of a file that went is waited for.
COMES_WITHIN = timedelta(minutes=10)
#: How long late space must stay before it counts as back: other files come and go.
_STAYS_FOR = timedelta(minutes=5)
_KEPT = timedelta(days=1)
# In ``eviction_meta``, before the file's path, and before the disk's key.
_KEY = "removed:"
_WATCH = "space:"
# The key of what each download has on each disk.
_THERE = "there"

#: What making room may wait for the download client to do, as the detail of a notice, and how an
#: admin is told, the one that holds up the most first.
CLIENT_SILENT, FILES_STAY = "waits:answer", "waits:files"
WAITS_FOR = {
    CLIENT_SILENT: "Making room waits for NZBGet to answer.",
    FILES_STAY: "Making room waits for NZBGet to remove the files of a download that is over.",
}
# In the detail of a notice, after whom it waits for: how many more folders than the first there are
# in which mediaman may not write, and that one.
_SHUT = "\nshut:"

#: By download, what of it is on each disk, by the disk's key: what goes by itself, and what stays.
There = dict[str, dict[str, tuple[int, int]]]


def with_shut(detail: str | None, folders: Sequence[str]) -> str | None:
    """The *detail* of a notice that waits beside titles in *folders*, where mediaman may not
    write."""
    return f"{detail}{_SHUT}{len(folders) - 1}:{folders[0]}" if folders else detail


def without_shut(detail: str | None) -> str | None:
    return detail and detail.partition(_SHUT)[0]


def shut_words(detail: str | None) -> str:
    """What an admin is told of the folders in the *detail* of a notice, "" where it has none."""
    more, _, folder = (detail or "").partition(_SHUT)[2].partition(":")
    if not folder:
        return ""
    others = {"0": "", "1": " and one other folder"}.get(more, f" and {more} other folders")
    whose = "their" if others else "its"
    return (
        f"mediaman can’t write to {folder}{others}, so nothing there can be evicted."
        f" Check {whose} permissions."
    )


class Removal(NamedTuple):
    path: str
    bytes: int
    at: datetime
    #: The stopped download whose files these are, while the download client has yet to remove them.
    held_for: str = ""

    def is_recent(self, now: datetime) -> bool:
        """Whether its space may still be on its way; not once the clock has been set back
        past it, as nothing then says when it went."""
        return bool(self.held_for) or abs(now - self.at) < COMES_WITHIN


def note_removal(
    conn: sqlite3.Connection,
    path: str,
    size: int,
    *,
    at: datetime | None = None,
) -> None:
    """Note that the file at *path*, of *size* bytes, is about to go. Commits, so that a crash
    after it went does not lose it. One that frees nothing needs no note. Raises ``OSError`` where
    it cannot be noted."""
    if not size:
        return
    try:
        _note(conn, path, size, at or now_utc())
        conn.commit()
    except sqlite3.Error as exc:
        raise OSError(f"its removal could not be noted: {exc}") from exc


def _note(conn: sqlite3.Connection, path: str, size: int, at: datetime, held_for: str = "") -> None:
    note = {"bytes": size, "at": at.isoformat()}
    if held_for:
        note["held_for"] = held_for
    conn.execute(
        "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
        (_KEY + path, json.dumps(note)),
    )


def read_there(conn: sqlite3.Connection) -> There | None:
    """What each download had on each disk when last measured: once it is stopped, or while the
    client is down, nothing else tells what comes back. None where that was never kept, or cannot
    be read."""
    row = conn.execute("SELECT value FROM eviction_meta WHERE key = ?", (_THERE,)).fetchone()
    try:
        return {
            ref: {key: (int(goes), int(stays)) for key, (goes, stays) in held.items()}
            for ref, held in json.loads(row[0]).items()
        }
    except (AttributeError, OverflowError, TypeError, ValueError):
        return None


def save_there(conn: sqlite3.Connection, there: There | None) -> None:
    """Keep *there*, None to forget it. It does not commit."""
    if there is None:
        conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_THERE,))
        return
    conn.execute(
        "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
        (_THERE, json.dumps(there)),
    )


def await_stopped(conn: sqlite3.Connection, ref: str) -> None:
    """Count what the download *ref*, now over, has on each disk as on its way, until the
    download client has removed it. It does not commit: it goes with what ends the download."""
    there = read_there(conn) or {}
    if ref not in there:
        return
    imported = conn.execute(
        "SELECT 1 FROM engine_grabs WHERE tracking_id = ? AND state = 'imported'", (ref,)
    ).fetchone()
    for key, (goes, stays) in there.pop(ref).items():
        # What an import put in the library is there for good.
        if comes := goes if imported else goes + stays:
            _note(conn, os.path.join(key, f".stopped-{ref}"), comes, now_utc(), held_for=ref)
    save_there(conn, there)


def _read(key: str, value: str) -> Removal | None:
    """The removal a row holds; None for one an earlier version wrote of a whole disk."""
    try:
        held = json.loads(value)
        at = parse_iso_utc(held["at"])
        if at is None:
            return None
        path, ref = key.removeprefix(_KEY), str(held.get("held_for", ""))
        return Removal(path, int(held["bytes"]), at, ref)
    except (KeyError, OverflowError, TypeError, ValueError):
        return None


def _rows(conn: sqlite3.Connection) -> list[tuple[str, Removal | None]]:
    rows = conn.execute(
        "SELECT key, value FROM eviction_meta WHERE substr(key, 1, ?) = ?", (len(_KEY), _KEY)
    ).fetchall()
    return [(key, _read(key, value)) for key, value in rows]


def removals(conn: sqlite3.Connection) -> list[Removal]:
    """Every removal noted and not yet forgotten."""
    return [found for _, found in _rows(conn) if found is not None]


def follow_stopped(conn: sqlite3.Connection, taken_out: Callable[[str], TakenOut]) -> None:
    """Ask *taken_out* of each stopped download whose files are waited for: once they are removed
    their space may still be late, and what the download client refuses to remove never comes."""
    for one in removals(conn):
        said = taken_out(one.held_for) if one.held_for else "not yet"
        if said == "gone":
            note_removal(conn, one.path, one.bytes)
        elif said == "refused":
            with conn:
                conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_KEY + one.path,))


def forget_old(conn: sqlite3.Connection, now: datetime) -> None:
    """Drop the notes over a day old, and those that cannot be read, but keep those of a removal
    cut off, whose outcome is still to be told. Commits."""
    cut_off = {
        path
        for (watch,) in conn.execute(
            "SELECT value FROM eviction_meta WHERE substr(key, 1, ?) = ?", (len(_WATCH), _WATCH)
        ).fetchall()
        for path in json.loads(watch).get("going", ())
    }
    old = [
        (key,)
        for key, found in _rows(conn)
        if found is None
        or not (found.held_for or abs(now - found.at) <= _KEPT or found.path in cut_off)
    ]
    with conn:
        conn.executemany("DELETE FROM eviction_meta WHERE key = ?", old)


#: Whether late space is there: "unsure" once it is, but not for long enough to tell it from
#: another program's files that come and go.
Space = Literal["in time", "unsure", "back", "missing"]


class Watch(NamedTuple):
    """Whether the space of what the evictor removed from a disk, which was not there at once,
    comes back at all."""

    since: datetime
    #: What was free there when last looked at, with what goes by itself.
    free: int
    #: What each download had still to write there then, by its id.
    to_come: dict[str, int]
    #: The bytes removed, and how much more is free since, but for what downloads wrote.
    gone: int = 0
    back: int = 0
    #: Since when half of it has been back, None while it is not.
    held: datetime | None = None
    #: The title removed last.
    title: str = ""
    #: The files of the title being removed: found again in a later pass, that removal was cut off.
    going: Sequence[str] = ()
    #: Whether the disk hung as they went, so that when they did is not known.
    hung: bool = False
    #: Whether what went of them counts against the day's limit already.
    counted: bool = False

    def went(self, noted: Iterable[Removal]) -> list[Removal]:
        """Which of the files being removed are gone, by those *noted*."""
        going = {os.path.normpath(path) for path in self.going}
        return [
            one
            for one in noted
            if os.path.normpath(one.path) in going and not os.path.lexists(one.path)
        ]

    def after_a_crash(self, noted: Iterable[Removal]) -> Watch:
        """The watch with what went of the files being removed, by those *noted*."""
        went = sum(one.bytes for one in self.went(noted))
        return self._replace(gone=self.gone + went, going=())

    def seen(self, free: int, to_come: dict[str, int], written: dict[str, int]) -> Watch:
        """The watch once the disk is looked at again: what downloads wrote there meanwhile is no
        space that failed to come. One that is gone is taken to have written all it had left."""
        wrote = sum(self.to_come.values()) - sum(to_come.values())
        wrote += sum(to_come[one] + written[one] for one in to_come.keys() - self.to_come.keys())
        return self._replace(free=free, to_come=to_come, back=self.back + free - self.free + wrote)

    @property
    def half_back(self) -> bool:
        return 2 * self.back >= self.gone

    def judged(self, now: datetime) -> tuple[Watch, Space]:
        """The watch at *now*, and what it says of the space. The clock may have been moved."""
        watch = self._replace(held=(self.held or now) if self.half_back else None)
        if watch.held is not None and abs(now - watch.held) >= _STAYS_FOR:
            return watch, "back"
        if abs(now - self.since) < COMES_WITHIN:
            return watch, "in time"
        return watch, "unsure" if self.half_back else "missing"


def read_watch(conn: sqlite3.Connection, disk_key: str) -> Watch | None:
    """The disk's watch; None where there is none, or it cannot be read."""
    row = conn.execute(
        "SELECT value FROM eviction_meta WHERE key = ?", (_WATCH + disk_key,)
    ).fetchone()
    if row is None:
        return None
    try:
        kept: dict[str, Any] = json.loads(row[0])
        for name in ("since", "held"):
            kept[name] = parse_iso_utc(kept[name])
        for name in ("free", "gone", "back"):
            kept[name] = int(kept[name])
        kept["to_come"] = {ref: int(left) for ref, left in kept["to_come"].items()}
        return Watch(**kept) if kept["since"] else None
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None


def save_watch(conn: sqlite3.Connection, disk_key: str, watch: Watch | None) -> None:
    """Keep the disk's watch, None to end it. Commits."""
    with conn:
        if watch is None:
            conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_WATCH + disk_key,))
            return
        conn.execute(
            "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
            (_WATCH + disk_key, json.dumps(watch._asdict(), default=datetime.isoformat)),
        )


def begin_watch() -> Watch:
    return Watch(now_utc(), 0, {})
