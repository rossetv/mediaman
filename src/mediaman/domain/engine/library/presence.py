"""Whether the disk of a library folder is there.

A disk that is unplugged leaves its mount point behind: gone, or an empty folder on another
disk. In a container even that empty folder is a mount of its own, so the mount table cannot tell
it from a new library, and the download client may make its incoming folder in it. So a folder is
marked, with ``MARKER``, as a person chooses it, empty or not, and whenever it is seen holding
something. Nobody is asked, and an empty folder is never marked at a later look.

A folder that holds something is there, and a missing one is away. An empty one is there only with
the marker, and with no title recorded in it: a disk that came back over a marked mount point
leaves that marker behind when it goes again. Each marker written has a word of its own in it, so
where a disk was seen to come back so, the mount point's marker is known and counts for nothing.
One a person really emptied is there once they choose it again, until it next holds something.
"""

from __future__ import annotations

import errno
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
#: What a person is told of one that holds something and takes no writing.
READ_ONLY = (
    "mediaman can’t write to the library folder {folder}, so nothing new can be added to it."
    " What is in it still plays."
)
#: Said as folders are chosen that are on the disk of the system or of mediaman's database.
SHARED = "{folders} {verb} on the same disk as mediaman itself. That works: they share the space."
#: Said as folders are chosen that hold nothing.
EMPTY = "{folders} {verb} empty now. New titles go there."
# The ``engine_meta`` key, before the path, of what is known of a folder: one of these words, with
# ``:`` and what its marker said where it was chosen.
_SEEN = "library_seen:"
#: Seen with something in it; seen empty; chosen empty, and chosen so once more.
_WAS_SEEN, _WAS_EMPTY, _CHOSEN, _CHOSEN_AGAIN = "1", "empty", "chosen", "again"
#: Chosen while it took no writing, the second by an earlier version; chosen on a mount point its
#: disk then came back over.
_NOT_MARKED, _SAID_NOT_MARKED, _WAS_BARE = "unmarked", "said_unmarked", "bare"
#: What a first choice may still follow.
_NEW = ("", _WAS_EMPTY, _NOT_MARKED, _SAID_NOT_MARKED)
_TITLES = {"movie": "engine_movies", "tv": "engine_series"}

#: A disk that gives no answer is waking, or slow, until it has given none for this long.
SILENT_S = 60.0

# One for the process: a disk that hangs keeps one thread, and is waited for once. A late answer
# outlasts the wait for the next look, a minute, or a slow disk would never be there.
_looks: DiskReads[Look] = DiskReads(16, late_ttl=150.0)
# Since when each folder has given no answer.
_silent: dict[str, float] = {}
_marks: DiskReads[bool] = DiskReads(16)
_choices: DiskReads[tuple[bool, str]] = DiskReads(16, keeps=False)
_devices: DiskReads[int] = DiskReads(16)


class Look(NamedTuple):
    #: The folder with its links resolved, as titles may be recorded.
    real: str
    #: It holds something that is neither mediaman's own nor hidden.
    holds: bool
    marked: bool
    missing: bool = False
    #: What its marker says; "" for one an earlier version wrote.
    mark: str = ""
    writable: bool = True


def look(folder: str) -> Look:
    """What *folder* holds; a missing one holds nothing. Raises OSError where it cannot be read."""
    real = os.path.realpath(folder)
    try:
        with os.scandir(folder) as entries:
            holds = any(not entry.name.startswith(".") for entry in entries)
    except (FileNotFoundError, NotADirectoryError):
        return Look(real, False, False, missing=True)
    mark = _read_mark(folder)
    writable = os.access(folder, os.W_OK)
    return Look(real, holds, mark is not None, mark=mark or "", writable=writable)


def _read_mark(folder: str) -> str | None:
    """What the marker in *folder* says, "" where it cannot be read; None where there is none."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with os.fdopen(os.open(os.path.join(folder, MARKER), flags), errors="replace") as file:
            return file.read(64).strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        # Any other error is the disk's, and says nothing of the folder.
        if exc.errno in (errno.EACCES, errno.EPERM, errno.EISDIR, errno.ELOOP):
            return ""
        raise


def is_away(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *seen*, what a look at *folder* found, may be only what its disk left behind, or
    nothing at all: the client would make a missing folder on another disk. See the head of the
    module."""
    if seen.holds:
        return False
    if seen.missing:
        return True
    noted, mark = _noted(conn, folder)
    same = seen.marked and seen.mark == mark
    if same and noted == _CHOSEN_AGAIN:
        return False
    if (same and mark and noted == _WAS_BARE) or (noted and not seen.marked):
        return True
    here, maybe = plex_paths.recorded(conn, folder, seen.real)
    # A folder new to mediaman is not away for titles that only might be in it.
    might = maybe and noted in ("", _WAS_SEEN, _WAS_BARE)
    return bool(here or might) or _has_files(conn, folder)


def _noted(conn: sqlite3.Connection, folder: str) -> tuple[str, str]:
    """What is known of *folder*, "" for nothing, and the marker it was chosen with."""
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_SEEN + folder,)).fetchone()
    noted, _, mark = ("" if row is None else str(row[0])).partition(":")
    return noted, mark


def is_unmarked(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether mediaman could not write its marker into the folder when it was chosen."""
    return _noted(conn, folder)[0] in (_NOT_MARKED, _SAID_NOT_MARKED)


def may_try_again(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether writing the marker may be tried once more without a new choice: not where files
    are recorded, as they are on a disk that may be away."""
    return is_unmarked(conn, folder) and not _has_files(conn, folder)


def unwritable(conn: sqlite3.Connection) -> list[str]:
    """The library folders that are there and that mediaman cannot write to now, or could not
    when they were chosen."""
    looks = _looks.read_all(_folders(conn), look)
    return [
        f
        for f, found in looks.items()
        if is_unmarked(conn, f) or (found and not found.writable and not is_away(conn, f, found))
    ]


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
    conn: sqlite3.Connection,
    mark: Callable[[str], bool],
    named: Iterable[str] = (),
    again: Iterable[str] = (),
) -> None:
    """Take library folders as right: have *mark* leave the marker in each empty one mediaman has
    never looked at, and in those of *named*, which a person has just chosen, that were not used
    yet. *again* are those of *named* taken as they are, whatever was in them. One that is
    missing, or whose disk is silent, is not taken."""
    named, again = set(named), set(again)

    def is_chosen(folder: str) -> bool:
        noted = _noted(conn, folder)[0]
        return not noted or folder in again or (folder in named and noted in _NEW)

    def write(folder: str) -> tuple[bool, str]:
        return mark(folder), _read_mark(folder) or ""

    looks = _looks.read_all([f for f in _folders(conn) if is_chosen(f)], look)
    empty = [f for f, found in looks.items() if found and not (found.holds or found.missing)]
    written = _choices.read_all(empty, write)
    with conn:
        for folder, done in written.items():
            _looks.forget(folder)
            if done is None:
                continue
            taken = _CHOSEN if _noted(conn, folder)[0] in _NEW else _CHOSEN_AGAIN
            _note(conn, folder, f"{taken}:{done[1]}" if done[0] else _NOT_MARKED)


def said_of_choice(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
    """What to tell a person of the library *folders* they have just chosen: a sentence for each
    that cannot be used, and at most one for all the others."""
    said, shared, empty = [], [], []
    for folder, found in _looks.read_all(folders, look).items():
        if found is None or _is_unanswered(conn, folder, found):
            said.append(WAKING.format(folder=folder))
        elif is_away(conn, folder, found):
            said.append(why_away(conn, folder))
        elif not found.writable:
            said.append((READ_ONLY if found.holds else UNMARKED).format(folder=folder))
        elif _is_on_our_disk(conn, folder):
            shared.append(folder)
        elif not found.holds:
            empty.append(folder)
    if these := shared or empty:
        words = SHARED if shared else EMPTY
        verb = "is" if len(these) == 1 else "are"
        said.append(words.format(folders=" and ".join(these), verb=verb))
    return said


def _is_unanswered(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *folder*, just chosen, is still without its marker as its disk is slow to write."""
    noted = _noted(conn, folder)[0]
    return noted in ("", _WAS_EMPTY) and not (seen.holds or seen.marked or seen.missing)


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
    new = [f for f in there if (found := looks[f]) and found.writable and not found.marked]
    _marks.read_all(new, mark)
    with conn:
        for folder in there:
            (noted, chosen), found = _noted(conn, folder), looks[folder]
            # Chosen with another marker than the one here: that was on the bare mount point.
            if noted in (_CHOSEN, _CHOSEN_AGAIN) and chosen and found and found.mark != chosen:
                _note(conn, folder, f"{_WAS_BARE}:{chosen}")
            elif noted != _WAS_BARE:
                _note(conn, folder, _WAS_SEEN)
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
