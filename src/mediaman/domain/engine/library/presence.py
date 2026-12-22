"""Whether the disk of a library folder is there.

A disk that is unplugged leaves its mount point behind: gone, or an empty folder on another
disk. In a container even that empty folder is a mount of its own, so the mount table cannot tell
it from a new library, and the download client may make its incoming folder in it. What mediaman
knows can: a folder it has seen holding titles or its marker, or in which titles are recorded,
and that now holds neither, is not the library. One it knows nothing of is new, and may be empty:
the engine marks it at its first look, and adds nothing to it before it is marked.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable, Iterable
from typing import NamedTuple

from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.evicted import not_evicted

#: The file importing.run's ``mark_root`` leaves in a library folder.
MARKER = ".mediaman-root"
#: What a person is told of one, of ``{folder}``.
AWAY = (
    "The library folder {folder} isn’t connected, so nothing is downloaded for it. Check its"
    " disk. It goes on by itself once the disk is back; if you put an empty disk in its place,"
    " make a folder on it."
)
#: The same of one that was never there.
NOT_FOUND = (
    "mediaman can’t find the library folder {folder}, so nothing is downloaded for it. Check the"
    " folder’s path and the mounts of mediaman’s container, or make the folder. It goes on by"
    " itself once the folder is there."
)
#: What a person is told of one that is new and empty and could not be marked.
UNMARKED = (
    "mediaman can’t write to the library folder {folder}, so nothing can be added to it. Check"
    " the folder’s permissions. It goes on by itself once mediaman can write there."
)
# The ``engine_meta`` key, before the path, of a folder seen with something in it or its marker
# (``_WAS_SEEN``), or empty and not to be marked.
_SEEN = "library_seen:"
_WAS_SEEN, _NOT_MARKED = "1", "unmarked"
_TITLES = {"movie": "engine_movies", "tv": "engine_series"}

#: A disk that gives no answer is waking, or slow, until it has given none for this long.
SILENT_S = 60.0

# One for the process: a disk that hangs keeps one thread, and is waited for once. A late answer
# outlasts the wait for the next look, a minute, or a slow disk would never be there.
_looks: DiskReads[Look] = DiskReads(16, late_ttl=150.0)
# Since when each folder has given no answer.
_silent: dict[str, float] = {}
_marks: DiskReads[bool] = DiskReads(16)


class Look(NamedTuple):
    #: The folder with its links resolved, as titles may be recorded.
    real: str
    #: It holds something that is neither mediaman's own nor hidden.
    holds: bool
    marked: bool
    missing: bool = False


def look(folder: str) -> Look:
    """What *folder* holds; a missing one holds nothing. Raises OSError where it cannot be read."""
    real = os.path.realpath(folder)
    marked = False
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.name.startswith("."):
                    return Look(real, True, False)
                marked = marked or entry.name == MARKER
    except (FileNotFoundError, NotADirectoryError):
        return Look(real, False, False, missing=True)
    return Look(real, False, marked)


def has_titles(conn: sqlite3.Connection, *folders: str) -> bool:
    """Whether mediaman records a title still there, not evicted, stored in any of *folders*."""
    for folder in set(folders):
        base = folder.rstrip("/")
        found = conn.execute(
            "SELECT 1 FROM media_items WHERE (file_path = ? OR substr(file_path, 1, ?) = ?) "
            f"AND {not_evicted()} LIMIT 1",
            (folder, len(base) + 1, base + "/"),
        ).fetchone()
        if found:
            return True
    return False


def is_away(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *seen*, what a look at *folder* found, is only what its disk left behind, or
    nothing at all: the client would make a missing folder on another disk. A marker alone does
    not tell where titles are recorded: it may have been left on the mount point."""
    if seen.holds:
        return False
    if seen.missing or has_titles(conn, folder, seen.real):
        return True
    return not seen.marked and _was_used(conn, folder)


def _was_used(conn: sqlite3.Connection, folder: str) -> bool:
    return _noted(conn, folder) == _WAS_SEEN or _has_files(conn, folder)


def _noted(conn: sqlite3.Connection, folder: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_SEEN + folder,)).fetchone()
    return None if row is None else str(row[0])


def is_unmarked(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether the library folder is new and empty, and could not be marked."""
    return _noted(conn, folder) == _NOT_MARKED


def unmarked(conn: sqlite3.Connection) -> list[str]:
    """The library folders ``is_unmarked`` is true of."""
    return [folder for folder in _folders(conn) if is_unmarked(conn, folder)]


def _has_files(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether the engine records a file of any title in the library folder."""
    found = conn.execute(
        "SELECT 1 FROM engine_movies t JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE r.path = :folder AND t.file_id IS NOT NULL"
        " UNION ALL SELECT 1 FROM engine_episodes e JOIN engine_series t ON t.id = e.series_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE r.path = :folder AND e.file_id IS NOT NULL LIMIT 1",
        {"folder": folder},
    ).fetchone()
    return found is not None


def _away(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
    looks = _looks.read_all(folders, look)
    for folder, found in looks.items():
        if found is None:
            _silent.setdefault(folder, time.monotonic())
        else:
            _silent.pop(folder, None)
    return [f for f, found in looks.items() if found is None or is_away(conn, f, found)]


def away(conn: sqlite3.Connection) -> list[str]:
    """The library folders whose disk is away, or does not answer now."""
    return _away(conn, _folders(conn))


def titles_away(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The titles, as (``movie`` or ``tv``, id), whose library's disk is away."""
    found = set()
    for folder in away(conn):
        for kind, table in _TITLES.items():
            rows = conn.execute(
                f"SELECT t.id FROM {table} t JOIN engine_root_folders r"  # nosec B608
                " ON r.id = t.root_folder_id WHERE r.path = ?",
                (folder,),
            )
            found |= {(kind, row["id"]) for row in rows}
    return found


def disconnected(conn: sqlite3.Connection) -> list[str]:
    """The library folders to tell a person of as away: not one whose disk may only be waking."""
    now = time.monotonic()
    return [f for f in away(conn) if now - _silent.get(f, -SILENT_S) >= SILENT_S]


def why_away(conn: sqlite3.Connection, folder: str) -> str:
    """What to tell a person of a library folder that is away."""
    found = _looks.read(folder, look)
    never = found is not None and found.missing and not _was_used(conn, folder)
    if never and not has_titles(conn, folder):
        return NOT_FOUND.format(folder=folder)
    return AWAY.format(folder=folder)


def library_away(conn: sqlite3.Connection, kind: str, title_id: int) -> str | None:
    """The library folder of the title (``movie`` or ``tv``) where its disk is away, else None."""
    row = conn.execute(
        f"SELECT r.path FROM {_TITLES[kind]} t JOIN engine_root_folders r"  # nosec B608
        " ON r.id = t.root_folder_id WHERE t.id = ?",
        (title_id,),
    ).fetchone()
    return next(iter(_away(conn, [row["path"]])), None) if row is not None else None


def note_seen(conn: sqlite3.Connection, mark: Callable[[str], bool]) -> None:
    """Have *mark* leave the marker in each library folder that is there, and note it as seen;
    one that is empty and cannot be marked is noted as that. So a new one is taken for the
    library once, at the first look, and never again after its marker went. A folder no longer a
    library is forgotten."""
    folders = _folders(conn)
    looks = _looks.read_all(folders, look)
    there = {f: found for f, found in looks.items() if found and not is_away(conn, f, found)}
    marked = _marks.read_all(there, mark)
    with conn:
        conn.executemany(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value"
            " WHERE value != excluded.value",
            [
                (_SEEN + f, _WAS_SEEN if found.holds or marked[f] else _NOT_MARKED)
                for f, found in there.items()
                if found.holds or marked[f] is not None  # None: too slow to tell yet
            ],
        )
        conn.executemany(
            "DELETE FROM engine_meta WHERE key = ?",
            [
                (key,)
                for (key,) in conn.execute(
                    "SELECT key FROM engine_meta WHERE substr(key, 1, ?) = ?", (len(_SEEN), _SEEN)
                ).fetchall()
                if key.removeprefix(_SEEN) not in folders
            ],
        )


def _folders(conn: sqlite3.Connection) -> list[str]:
    return [r["path"] for r in conn.execute("SELECT path FROM engine_root_folders ORDER BY id")]
