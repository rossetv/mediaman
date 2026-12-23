"""Whether the disk of a library folder is there.

A disk that is unplugged leaves its mount point behind: gone, or an empty folder on another
disk. In a container even that empty folder is a mount of its own, so the mount table cannot tell
it from a new library, and the download client may make its incoming folder in it. So a folder is
marked, with ``MARKER``, as a person chooses it, empty or not, and whenever it is seen holding
something. Nobody is asked, and an empty folder is never marked at a later look.

A folder that holds something is there, and a missing one is away. An empty one is there only with
the marker, and with no title recorded in it: a disk that came back over a marked mount point
leaves that marker behind when it goes again. Where the disk was seen to come back so, the marker
counts for nothing. One a person really emptied is there once they choose it again, until it next
holds something.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable, Iterable
from typing import NamedTuple

from mediaman.domain.engine.library import plex_paths
from mediaman.platform.storage.disk_reads import DiskReads

#: The file importing.run's ``mark_root`` leaves in a library folder.
MARKER = ".mediaman-root"
#: What a person is told of one, of ``{folder}``.
AWAY = (
    "The library folder {folder} isn’t connected, so nothing is downloaded for it. Check its"
    " disk. It goes on by itself once the disk is back; if you emptied the folder yourself, or"
    " put an empty disk in its place, choose the folder again in Settings, Quality & Files."
)
#: What a person is told of one whose disk has not answered yet.
WAKING = (
    "The library folder {folder} isn’t answering yet: its disk may be waking. Try again in a"
    " minute."
)
#: What a person is told of one that could not be marked when it was chosen.
UNMARKED = (
    "mediaman can’t write to the library folder {folder}, so nothing can be added to it. Check"
    " the folder’s permissions, then choose it again in Settings, Quality & Files."
)
#: Said as folders are chosen that are on the disk of the system or of mediaman's database.
SHARED = "{folders} {verb} on the same disk as mediaman itself. That works: they share the space."
#: Said as folders are chosen that hold nothing.
EMPTY = "{folders} {verb} empty now. New titles go there."
# The ``engine_meta`` key, before the path, of what is known of a folder.
_SEEN = "library_seen:"
#: Seen with something in it; seen empty; chosen empty, and chosen so once more.
_WAS_SEEN, _WAS_EMPTY, _CHOSEN, _CHOSEN_AGAIN = "1", "empty", "chosen", "again"
#: Chosen while it took no writing; chosen on a mount point its disk then came back over.
_NOT_MARKED, _WAS_BARE = "unmarked", "bare"
_TITLES = {"movie": "engine_movies", "tv": "engine_series"}

#: A disk that gives no answer is waking, or slow, until it has given none for this long.
SILENT_S = 60.0

# One for the process: a disk that hangs keeps one thread, and is waited for once. A late answer
# outlasts the wait for the next look, a minute, or a slow disk would never be there.
_looks: DiskReads[Look] = DiskReads(16, late_ttl=150.0)
# Since when each folder has given no answer.
_silent: dict[str, float] = {}
_marks: DiskReads[bool] = DiskReads(16)
_devices: DiskReads[int] = DiskReads(16)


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
                    return Look(real, True, os.path.lexists(os.path.join(folder, MARKER)))
                marked = marked or entry.name == MARKER
    except (FileNotFoundError, NotADirectoryError):
        return Look(real, False, False, missing=True)
    return Look(real, False, marked)


def is_away(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *seen*, what a look at *folder* found, may be only what its disk left behind, or
    nothing at all: the client would make a missing folder on another disk. See the head of the
    module."""
    if seen.holds:
        return False
    if seen.missing:
        return True
    noted = _noted(conn, folder)
    if seen.marked and noted == _CHOSEN_AGAIN:
        return False
    if noted == _WAS_BARE or (noted is not None and not seen.marked):
        return True
    here, maybe = plex_paths.recorded(conn, folder, seen.real)
    # A folder new to mediaman is not away for titles that only might be in it.
    return bool(here or (maybe and noted in (None, _WAS_SEEN))) or _has_files(conn, folder)


def _noted(conn: sqlite3.Connection, folder: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_SEEN + folder,)).fetchone()
    return None if row is None else str(row[0])


def is_unmarked(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether mediaman could not write its marker into the folder when it was chosen."""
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
    return [f for f in away(conn) if not waking(f)]


def waking(folder: str) -> bool:
    """Whether the folder, one found away, has been silent for too short a time to call it so."""
    since = _silent.get(folder)
    return since is not None and time.monotonic() - since < SILENT_S


def why_away(conn: sqlite3.Connection, folder: str) -> str:
    """What to tell a person of a library folder that is away."""
    return (UNMARKED if is_unmarked(conn, folder) else AWAY).format(folder=folder)


def library_away(conn: sqlite3.Connection, kind: str, title_id: int) -> str | None:
    """The library folder of the title (``movie`` or ``tv``) where its disk is away, else None."""
    row = conn.execute(
        f"SELECT r.path FROM {_TITLES[kind]} t JOIN engine_root_folders r"  # nosec B608
        " ON r.id = t.root_folder_id WHERE t.id = ?",
        (title_id,),
    ).fetchone()
    return next(iter(_away(conn, [row["path"]])), None) if row is not None else None


def choose(
    conn: sqlite3.Connection, mark: Callable[[str], bool], again: Iterable[str] = ()
) -> None:
    """Take the library folders a person has just chosen as right: have *mark* leave the marker in
    each empty one mediaman has never looked at or could not write to, and in those of *again*,
    which were chosen once more. One that is missing, or whose disk is silent, is not taken."""
    again = set(again)
    new = (None, _NOT_MARKED)
    folders = [f for f in _folders(conn) if f in again or _noted(conn, f) in new]
    looks = _looks.read_all(folders, look)
    empty = [f for f, found in looks.items() if found and not (found.holds or found.missing)]
    marked = _marks.read_all(empty, mark)
    with conn:
        for folder, done in marked.items():
            _looks.forget(folder)
            if done is None:
                continue
            known = folder in again and _noted(conn, folder) is not None
            taken = _CHOSEN_AGAIN if known else _CHOSEN
            _note(conn, folder, taken if done else _NOT_MARKED)


def said_of_choice(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
    """What to tell a person of the library *folders* they have just chosen: a sentence for each
    that cannot be used, and at most one for all the others."""
    said, shared, empty = [], [], []
    for folder, found in _looks.read_all(folders, look).items():
        if found is None:
            continue
        if is_away(conn, folder, found):
            said.append(why_away(conn, folder))
        elif _is_on_our_disk(conn, folder):
            shared.append(folder)
        elif not found.holds:
            empty.append(folder)
    if these := shared or empty:
        words = SHARED if shared else EMPTY
        verb = "is" if len(these) == 1 else "are"
        said.append(words.format(folders=" and ".join(these), verb=verb))
    return said


def _is_on_our_disk(conn: sqlite3.Connection, folder: str) -> bool:
    database = next(
        (row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), ""
    )
    found = _devices.read(folder, lambda path: os.stat(path).st_dev)
    try:
        return found in [os.stat(path).st_dev for path in ("/", database or "/")]
    except OSError:
        return False


def _note(conn: sqlite3.Connection, folder: str, value: str) -> None:
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value WHERE value != excluded.value",
        (_SEEN + folder, value),
    )


def note_seen(conn: sqlite3.Connection, mark: Callable[[str], bool]) -> None:
    """Have *mark* leave the marker in each library folder that holds something, and note it as
    seen. An empty one is noted and never marked here: it may be what a disk left behind, see
    ``choose``. A folder no longer a library is forgotten."""
    folders = _folders(conn)
    looks = _looks.read_all(folders, look)
    for folder, found in looks.items():
        if found is not None:
            _silent.pop(folder, None)
    there = [f for f, found in looks.items() if found and found.holds]
    empty = [f for f, found in looks.items() if found and not (found.holds or found.missing)]
    _marks.read_all(there, mark)
    with conn:
        for folder in there:
            noted, found = _noted(conn, folder), looks[folder]
            bare = noted == _CHOSEN and found is not None and not found.marked
            if noted != _WAS_BARE:
                _note(conn, folder, _WAS_BARE if bare else _WAS_SEEN)
        # What is noted already stands: what was seen is not forgotten while its disk is away.
        conn.executemany(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            [(_SEEN + f, _WAS_EMPTY) for f in empty],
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
