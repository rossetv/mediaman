"""Whether the disk of a library folder is there.

A disk that is unplugged leaves its mount point behind: gone, or an empty folder on another
disk. In a container even that empty folder is a mount of its own, so the mount table cannot tell
it from a new library, and the download client may make its incoming folder in it. What mediaman
knows can: a folder it has seen holding titles or its marker, or in which titles are recorded,
and that now holds neither, is not the library. An empty one it knows nothing of may be a new
library or a bare mount point, and nothing on the machine tells which: it is left unmarked and
nothing goes into it until a person says its disk is connected.

Each yes writes a mark of its own into ``CONNECTED`` in the folder and keeps it in the database.
A folder *matches* where it carries, with ``MARKER``, the mark kept for its own path, or for a
path that is the same directory now (one device, one inode): a copy of it, or what is mounted
over either, is not. A yes is forgotten once something is held in its folder without its mark,
once its folder is seen to match by another path's, or where another path of the directory is
said connected while the mark is not there. Of a folder that is there and can be read (a missing
one is away, and waits to be made):

    holds      the yes's    mediaman's   titles Plex     away      a person
    something  mark         marker       lists there               is asked
    yes        any          any          any             no        no
    no         matches      yes          any             no        no
    no         matches      no           any             yes       yes
    no         another      any          any             yes       yes
    no         none         any          some, or may    yes       yes
    no         none         yes          none            no        no
    no         none         no           none            yes [1]   yes

"May": Plex lists titles at a path that cannot be placed. [1] Once it has been looked at. Where
the engine records files in the folder nothing is asked: the same rows say whether it is away,
and it waits for its disk, or for a folder to be made on it.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from typing import NamedTuple

from mediaman.domain.engine.library import plex_paths
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.evicted import has_titles

#: The file importing.run's ``mark_root`` leaves in a library folder.
MARKER = ".mediaman-root"
#: Holds the mark of the last yes a person gave for the folder.
CONNECTED = ".mediaman-connected"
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
#: What a person is told of one whose disk has not answered yet.
WAKING = (
    "The library folder {folder} isn’t answering yet: its disk may be waking. Try again in a"
    " minute."
)
#: What a person is told of one that is empty, until they say its disk is connected.
EMPTY = (
    "The library folder {folder} is empty, so nothing is downloaded for it. If its disk is"
    " connected, say so in Settings, Quality & Files, in the folder of its library."
)
#: What the question of an empty folder says besides, where Plex still lists titles in it.
LISTED = (
    "Plex still lists {titles} in this folder, so its disk may not be connected. Only say yes if"
    " it really is empty now."
)
#: The same where mediaman cannot place in a folder what Plex lists.
UNPLACED = (
    "Plex still lists {titles} that mediaman can’t place in a folder, so this one’s disk may not"
    " be connected. Only say yes if it really is empty now."
)
#: What a person is told of one an earlier version found empty and could not mark, while
#: mediaman still cannot write there.
UNMARKED = (
    "mediaman can’t write to the library folder {folder}, so nothing can be added to it. Check"
    " the folder’s permissions, then say in Settings that its disk is connected."
)
#: What a yes is answered with where another path of the folder was said of something else.
ELSEWHERE = (
    "{folder} is the same folder as another library’s, and what is in it now is not what was said"
    " to be connected then, so its disk may not be. Check the disk, then say so once more."
)
#: The same of one whose disk a person said is connected, where the marker could not be written.
SAID_UNMARKED = (
    "mediaman can’t write to the library folder {folder}, so nothing can be added to it. Check"
    " the folder’s permissions, then say again in Settings that its disk is connected."
)
# The ``engine_meta`` key, before the path, of a folder seen with something in it or its marker
# (``_WAS_SEEN``), seen empty without one (``_WAS_EMPTY``), or said by a person to be connected,
# with the mark of that yes (``_YES``). The marker could not be written in one an earlier version
# found empty (``_NOT_MARKED``), or the yes's files after a yes (``_SAID_NOT_MARKED``).
_SEEN = "library_seen:"
_WAS_SEEN, _WAS_EMPTY, _NOT_MARKED, _SAID_NOT_MARKED = "1", "empty", "unmarked", "said_unmarked"
_YES = "yes:"
_TITLES = {"movie": "engine_movies", "tv": "engine_series"}

#: A disk that gives no answer is waking, or slow, until it has given none for this long.
SILENT_S = 60.0

# One for the process: a disk that hangs keeps one thread, and is waited for once. A late answer
# outlasts the wait for the next look, a minute, or a slow disk would never be there.
_looks: DiskReads[Look] = DiskReads(16, late_ttl=150.0)
# Since when each folder has given no answer.
_silent: dict[str, float] = {}
_marks: DiskReads[bool] = DiskReads(16)
# Nothing late is kept: an earlier yes's mark would be saved as this one's.
_yeses: DiskReads[Said] = DiskReads(16, keeps=False)


class SaidElsewhere(Exception):
    """Another path of the folder was said connected, and what was there then is not there now."""


class Said(NamedTuple):
    """What writing a yes came to."""

    #: The mark now in the folder, "" where none could be written.
    mark: str
    #: The other paths of the directory whose yes is of something that is not in it.
    elsewhere: tuple[str, ...] = ()


class Look(NamedTuple):
    #: The folder with its links resolved, as titles may be recorded.
    real: str
    #: It holds something that is neither mediaman's own nor hidden.
    holds: bool
    marked: bool
    missing: bool = False
    #: mediaman may write in it; asked only of one that holds nothing.
    writable: bool = True
    #: What ``CONNECTED`` in it says; None where there is none.
    yes: str | None = None
    #: The device and inode of the directory.
    ident: tuple[int, int] | None = None


def look(folder: str) -> Look:
    """What *folder* holds; a missing one holds nothing. Raises OSError where it cannot be read."""
    real = os.path.realpath(folder)
    marked = False
    try:
        info = os.stat(folder)
        ident = (info.st_dev, info.st_ino)
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.name.startswith("."):
                    return Look(real, True, False, yes=_read_yes(folder), ident=ident)
                marked = marked or entry.name == MARKER
    except (FileNotFoundError, NotADirectoryError):
        return Look(real, False, False, missing=True)
    writable = os.access(folder, os.W_OK)
    return Look(real, False, marked, writable=writable, yes=_read_yes(folder), ident=ident)


def _read_yes(folder: str) -> str | None:
    """What ``CONNECTED`` in *folder* says, "" where it cannot be read; None where there is
    none."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with os.fdopen(os.open(os.path.join(folder, CONNECTED), flags), errors="replace") as file:
            return file.read(64).strip()
    except FileNotFoundError:
        return None
    except OSError:
        return ""


def _is_said(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *seen*, of *folder*, matches: see the head of the module."""
    if not (seen.marked and seen.yes):
        return False
    wanted = f"{_YES}{seen.yes}"
    if _noted(conn, folder) == wanted:
        return True
    others = [
        key.removeprefix(_SEEN)
        for (key,) in conn.execute(
            "SELECT key FROM engine_meta WHERE value = ? AND substr(key, 1, ?) = ?",
            (wanted, len(_SEEN), _SEEN),
        )
    ]
    looks = _looks.read_all(others, look).values()
    return any(found is not None and found.ident == seen.ident for found in looks)


def is_away(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *seen*, what a look at *folder* found, may be only what its disk left behind, or
    nothing at all: the client would make a missing folder on another disk. See the table at the
    head of the module."""
    if seen.holds:
        return False
    if seen.missing:
        return True
    if _is_said(conn, folder, seen):
        return False
    if seen.yes is not None or plex_paths.may_hold(conn, folder, seen.real):
        return True
    return not seen.marked and (_noted(conn, folder) is not None or _has_files(conn, folder))


def _was_used(conn: sqlite3.Connection, folder: str) -> bool:
    unused = (None, _WAS_EMPTY, _NOT_MARKED, _SAID_NOT_MARKED)
    return _noted(conn, folder) not in unused or _has_files(conn, folder)


def _noted(conn: sqlite3.Connection, folder: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_SEEN + folder,)).fetchone()
    return None if row is None else str(row[0])


def is_unmarked(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether mediaman cannot write its marker into the empty library folder: after a person's
    yes, or where an earlier version could not and the folder still takes no writing."""
    noted = _noted(conn, folder)
    if noted != _NOT_MARKED:
        return noted == _SAID_NOT_MARKED
    found = _looks.read(folder, look)
    return found is not None and not found.writable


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
    found = _looks.read(folder, look)
    if found is not None and _asks(conn, folder, found):
        if is_unmarked(conn, folder):
            told = SAID_UNMARKED if _noted(conn, folder) == _SAID_NOT_MARKED else UNMARKED
            return told.format(folder=folder)
        # Where Plex lists titles there the disk is most likely away, and that is told; the
        # question stays in Settings all the same.
        if not has_titles(conn, folder, found.real):
            return EMPTY.format(folder=folder)
    never = found is not None and found.missing and not _was_used(conn, folder)
    if never and not plex_paths.may_hold(conn, folder):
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


def _asks(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether a person is asked if the disk of *folder* is connected: of every folder that is
    there, empty and not known to be the library, but one the engine records files in."""
    if seen.holds or seen.missing or _is_said(conn, folder, seen) or _has_files(conn, folder):
        return False
    return not seen.marked or is_away(conn, folder, seen)


def waiting(conn: sqlite3.Connection) -> list[str]:
    """The library folders that wait for a person to say their disk is connected. Any other
    that ``away`` lists waits for its disk."""
    looks = _looks.read_all(_folders(conn), look)
    return [f for f, found in looks.items() if found is not None and _asks(conn, f, found)]


def warning(
    conn: sqlite3.Connection, folder: str, listed: Iterable[tuple[Sequence[str], int]] = ()
) -> str:
    """What a person is to know before a yes for *folder*; "" where Plex lists nothing in it.
    *listed* is each Plex library's folders and how many titles Plex says it holds, for those
    mediaman has not read yet."""
    found = _looks.read(folder, look)
    bases = (folder, found.real if found else folder)
    inside = tuple(base.rstrip("/") + "/" for base in bases)
    mapper = plex_paths.path_mapper(conn)
    said = sum(
        count
        for folders, count in listed
        # One with a folder elsewhere too does not say how many are in this one.
        if folders
        and all(f"{plex_paths.as_mediaman_sees(mapper, f)}/".startswith(inside) for f in folders)
    )
    here, maybe = plex_paths.recorded(conn, *bases)
    count = max(said, here) or maybe
    if not count:
        return ""
    titles = f"{count} title{'' if count == 1 else 's'}"
    return (LISTED if max(said, here) else UNPLACED).format(titles=titles)


def say_connected(
    conn: sqlite3.Connection, folder: str, mark: Callable[[str], bool]
) -> bool | None:
    """Take a person's word that the disk of the empty library *folder* is connected: have *mark*
    leave the marker in it, and leave this yes's own mark there. Returns whether both are written,
    None where the disk is too slow to tell: a write that ends late still counts. Raises
    SaidElsewhere, and forgets those yeses, where another path of the folder was said of something
    that is not in it."""
    others = [other for other in _folders(conn) if other != folder]
    # Looked at before the yes's own wait: a path that does not answer is not the same directory.
    looks = _looks.read_all(others, look)
    theirs = [
        (other, _noted(conn, other) or "", found.ident)
        for other, found in looks.items()
        if found is not None
    ]
    said = secrets.token_hex(16)
    began = threading.Event()

    def write(root: str) -> Said:
        began.set()
        done = _write_yes(root, mark, said, theirs)
        if done.mark:
            # What was read of these before the mark was written tells nothing of this yes.
            for path in (root, *(other for other, _, _ in theirs)):
                _looks.forget(path)
        return done

    done = _yeses.read(folder, write)
    if done is None:
        # The write may still land, and a disk always slow to write would else take no yes.
        # Nothing matches a mark that never does.
        if began.is_set():
            with conn:
                _note(conn, folder, f"{_YES}{said}")
        return None
    # Another press's read, still in flight as this one came, wrote another mark.
    if done.mark not in ("", said):
        return None
    if done.elsewhere:
        with conn:
            for path in (folder, *done.elsewhere):
                _note(conn, path, _WAS_SEEN)
        raise SaidElsewhere
    with conn:
        _note(conn, folder, f"{_YES}{said}" if done.mark else _SAID_NOT_MARKED)
    return bool(done.mark)


def _write_yes(
    folder: str,
    mark: Callable[[str], bool],
    said: str,
    others: Sequence[tuple[str, str, tuple[int, int] | None]],
) -> Said:
    """Write the mark *said* into *folder*, unless one of *others*, ``(path, note, ident)``, that
    is the same directory keeps a yes whose mark is not in it."""
    held = f"{_YES}{_read_yes(folder)}"
    try:
        info = os.stat(folder)
    except OSError:
        return Said("")
    here = (info.st_dev, info.st_ino)
    elsewhere = tuple(
        other
        for other, noted, ident in others
        if noted.startswith(_YES) and noted != held and ident == here
    )
    if elsewhere or not mark(folder):
        return Said("", elsewhere)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(os.path.join(folder, CONNECTED), flags, 0o644), "w") as file:
            file.write(said)
    except OSError:
        return Said("")
    return Said(said if _read_yes(folder) == said else "")


def _note(conn: sqlite3.Connection, folder: str, value: str) -> None:
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value WHERE value != excluded.value",
        (_SEEN + folder, value),
    )


def note_seen(conn: sqlite3.Connection, mark: Callable[[str], bool]) -> None:
    """Have *mark* leave the marker in each library folder that holds something, and note it as
    seen. An empty one without the marker is never marked here, only noted as asked about: see
    ``say_connected``. A folder no longer a library is forgotten."""
    folders = _folders(conn)
    looks = _looks.read_all(folders, look)
    for folder, found in looks.items():
        if found is not None:
            _silent.pop(folder, None)
    there = {
        f: found
        for f, found in looks.items()
        if found and (found.holds or (found.marked and not is_away(conn, f, found)))
    }
    asked = [f for f, found in looks.items() if found and _asks(conn, f, found)]
    _marks.read_all([f for f, found in there.items() if found.holds], mark)
    with conn:
        for folder, found in there.items():
            noted = _noted(conn, folder) or ""
            own = f"{_YES}{found.yes}"
            # Another path's mark matches: that yes is the one of what is here.
            if not found.holds and noted != own and _is_said(conn, folder, found):
                _note(conn, folder, own)
            # A yes is for the folder its mark is in: what is held in another shows the yes was
            # given on a bare mount point.
            elif not noted.startswith(_YES) or (found.holds and noted != own):
                _note(conn, folder, _WAS_SEEN)
        # What is noted already stands: a yes is not forgotten while its disk is away.
        conn.executemany(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            [(_SEEN + f, _WAS_EMPTY) for f in asked],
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
