"""Whether the disk of a library folder is there.

A disk that is unplugged leaves its mount point behind: gone, or an empty folder on another
disk. In a container even that empty folder is a mount of its own, so the mount table cannot tell
it from a new library, and the download client may make its incoming folder in it. So a folder is
marked, with ``MARKER``, as a person chooses it, empty or not, and whenever it is seen holding
something. Nobody is asked, and an empty folder is never marked at a later look.

A folder that holds something is there, and a missing one is away. An empty one is there only with
the marker, and with no title recorded in it: a disk that came back over a marked mount point
leaves that marker behind when it goes again. Each marker written has a word of its own in it, so
once a folder was seen holding something, or was chosen again, another marker than the one it had
then counts for nothing. One a person really emptied is there once they choose it again, until it
next holds something.

On a shared disk, a folder for each library, the disk tells by itself: where another of its folders
is there with its marker, an empty one was emptied, and is marked and used as it is.

A shared disk, or any that counts as gone, is itself where one of its folders has the word last
noted for it, or a few files recorded on it are there. Another disk in its place is away, whatever
it holds.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import sqlite3
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import TYPE_CHECKING, NamedTuple

from mediaman.domain.engine.library import plex_paths
from mediaman.platform.storage.disk_reads import DiskReads

if TYPE_CHECKING:
    from mediaman.domain.engine.library import places

#: The file importing.run's ``mark_root`` leaves in a library folder.
MARKER = ".mediaman-root"
#: What a person is told of one on a shared disk, of ``{folder}``.
AWAY_SHARED = (
    "The library folder {folder} isn’t connected, so nothing is downloaded for it. Check its"
    " disk. It goes on by itself once the disk is back."
)
#: What a person is told of any other, which only they can say was emptied.
AWAY = (
    AWAY_SHARED.removesuffix(".") + "; if you emptied the folder yourself, or put an empty disk in"
    " its place, say so in Settings, Libraries."
)
#: What a person is told of one whose disk has not answered yet.
WAKING = (
    "The library folder {folder} isn’t answering yet: its disk may be waking. Try again in a"
    " minute."
)
#: What a person is told of one that could not be marked when it was chosen.
UNMARKED = (
    "mediaman can’t write to the library folder {folder}, so nothing can be added to it. Check"
    " the folder’s permissions, then try again in Settings, Libraries."
)
#: What a person is told of one mediaman may not look into.
CLOSED = (
    "mediaman may not open the library folder {folder}, so nothing is downloaded for it. Check the"
    " folder’s permissions. It goes on by itself after that."
)
#: What a person is told of one that holds something and takes no writing.
READ_ONLY = (
    "mediaman can’t write to the library folder {folder}, so nothing new can be added to it."
    " What is in it still plays."
)
#: Said as folders are chosen that hold nothing, of ``{which}``: no path, as nothing is wrong.
EMPTY = "{which} empty now. New titles go there."
# The ``engine_meta`` key, before the path, of what is known of a folder: one of these words, with
# ``:`` and what its marker said then, where that is known.
_SEEN = "library_seen:"
#: Seen with something in it; seen empty; chosen empty, and chosen so once more.
_WAS_SEEN, _WAS_EMPTY, _CHOSEN, _CHOSEN_AGAIN = "1", "empty", "chosen", "again"
#: Chosen while it took no writing.
_NOT_MARKED = "unmarked"
#: What a first choice may still follow.
_NEW = ("", _WAS_EMPTY, _NOT_MARKED)
# How many of a folder's files are looked for, to tell its disk by them.
_LOOKED_FOR = 5
#: The ``engine_meta`` key, before it, of each word a marker of this mediaman's folders had.
_WORD = "library_word:"
_TITLES = {"movie": "engine_movies", "tv": "engine_series"}

#: A disk that gives no answer is waking, or slow, until it has given none for this long.
SILENT_S = 60.0

# One for the process: a disk that hangs keeps one thread, and is waited for once. A late answer
# outlasts the wait for the next look, a minute, or a slow disk would never be there.
_looks: DiskReads[Look] = DiskReads(16, late_ttl=150.0)
# Since when each folder has given no answer.
_silent: dict[str, float] = {}
# Of a disk that lost its words, by the first of the files looked for.
_file_reads: DiskReads[bool] = DiskReads(16, late_ttl=150.0)
_written: DiskReads[tuple[bool, str]] = DiskReads(16, keeps=False)
# Whether a look asks the disk itself, past the page cache, which keeps a disk from sleeping: not
# once it is known that no disks share the libraries.
_past_cache = True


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
    #: mediaman may not look into it, so nothing of the rest is known.
    closed: bool = False


def look(folder: str) -> Look:
    """What *folder* holds; one that is missing, or whose disk fails, is missing and holds
    nothing. Raises PermissionError where mediaman may not look into it."""
    real = os.path.realpath(folder)
    try:
        with os.scandir(folder) as entries:
            holds = any(not entry.name.startswith(".") for entry in entries)
        mark = _read_mark(folder)
    except PermissionError:
        raise
    except OSError:
        return Look(real, False, False, missing=True)
    writable = os.access(folder, os.W_OK | os.X_OK)
    return Look(real, holds, mark is not None, mark=mark or "", writable=writable)


def _look(folder: str) -> Look:
    """``look``, where a folder mediaman may not open is not one whose disk is silent."""
    try:
        return look(folder)
    except PermissionError:
        return Look(folder, False, False, writable=False, closed=True)


def _read_mark(folder: str) -> str | None:
    """What the marker in *folder* says, "" where it cannot be read; None where there is none."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with os.fdopen(os.open(os.path.join(folder, MARKER), flags), errors="replace") as file:
            # A pulled disk on Linux still lists its folders from memory: ask the disk itself.
            fadvise = getattr(os, "posix_fadvise", None)
            if _past_cache and fadvise is not None:
                fadvise(file.fileno(), 0, 0, getattr(os, "POSIX_FADV_DONTNEED", 4))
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
    if seen.missing or seen.closed or _is_anothers(conn, folder, seen):
        return True
    if seen.holds:
        return False
    noted, mark = _noted(conn, folder)
    if noted and not seen.marked:
        return True
    if noted in (_WAS_SEEN, _CHOSEN_AGAIN) and mark is not None and seen.mark not in ("", mark):
        return True
    if noted == _CHOSEN_AGAIN and mark in (None, seen.mark):
        return False
    here, maybe = plex_paths.recorded(conn, folder, seen.real)
    # A folder new to mediaman is not away for titles that only might be in it.
    might = maybe and noted in ("", _WAS_SEEN)
    return bool(here or might) or _has_files(conn, folder)


def _words(conn: sqlite3.Connection, where: str, value: str | int) -> dict[str, str]:
    """The library folders of a disk, each with the word last noted for it, "" for none. None of
    one being added, nor of one that keeps its own library, which may be put back from a backup,
    unless it counts as gone."""
    rows = conn.execute(
        "SELECT r.path FROM engine_root_folders r JOIN engine_disks d ON d.id = r.disk_id"
        " WHERE (d.state = 'gone' OR (d.shared = 1 AND d.state != 'adding'))"
        f" AND d.id = {where}",  # nosec B608
        (value,),
    ).fetchall()
    return {row["path"]: mark_of(conn, row["path"]) for row in rows}


def _is_anothers(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *seen*, what a look at *folder* found, is of another disk than the one noted there,
    or may be: one of its folders, or its files, may not have answered."""
    words = _words(conn, "(SELECT disk_id FROM engine_root_folders WHERE path = ?)", folder)
    if not words or _is_marked(seen, words[folder]):
        return False
    others = _looks.read_all([f for f in words if f != folder], _look)
    found = _differs(conn, words, {**others, folder: seen})
    if found is None:
        # Not to be noted as away while its files are waited for.
        _silent.setdefault(folder, time.monotonic())
    return found is not False


def is_replaced(conn: sqlite3.Connection, disk_id: int) -> bool:
    """Whether another disk, with something in its library folders, is surely mounted where the
    disk was."""
    words = _words(conn, "?", disk_id)
    looks = _looks.read_all(words, _look)
    holds = any(seen is not None and seen.holds for seen in looks.values())
    return holds and None not in looks.values() and _differs(conn, words, looks) is True


def _is_marked(seen: Look | None, word: str) -> bool:
    """Whether the folder has its *word*, or a marker that cannot be read and so tells nothing."""
    return seen is not None and (seen.closed or (seen.marked and seen.mark in ("", word)))


def _differs(
    conn: sqlite3.Connection, words: Mapping[str, str], looks: Mapping[str, Look | None]
) -> bool | None:
    """Whether *looks*, at every folder of a disk, are of another disk: none has its word, and
    none of the files recorded on it is there. None where that cannot be told yet."""
    if any(_is_marked(seen, words[folder]) for folder, seen in looks.items()):
        return False
    files = [file for folder in looks for file in _newest_files(conn, folder)]
    if not files:
        return any(words.values())
    found = _file_reads.read(files[0][0], lambda _: any(_is_whole(*file) for file in files))
    return None if found is None else not found


def _newest_files(conn: sqlite3.Connection, folder: str) -> list[tuple[str, int]]:
    """The path and size of a few files recorded in the library folder, the last that came."""
    rows = conn.execute(
        "SELECT p.path, COALESCE(m.size_bytes, e.size_bytes) AS size FROM engine_file_places p"
        " LEFT JOIN engine_movie_files m ON p.kind = 'movie' AND m.id = p.file_id"
        " LEFT JOIN engine_episode_files e ON p.kind = 'episode' AND e.id = p.file_id"
        " WHERE p.root = ? AND p.path IS NOT NULL AND size > 0 ORDER BY p.file_id DESC LIMIT ?",
        (folder, _LOOKED_FOR),
    )
    return [(row["path"], row["size"]) for row in rows]


def _is_whole(path: str, size: int) -> bool:
    try:
        return os.stat(path).st_size == size
    except (FileNotFoundError, NotADirectoryError):
        return False


def _noted(conn: sqlite3.Connection, folder: str) -> tuple[str, str | None]:
    """What is known of *folder*, "" for nothing, and what its marker said then, None where that
    is not known."""
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_SEEN + folder,)).fetchone()
    noted, known, mark = ("" if row is None else str(row[0])).partition(":")
    return noted, mark if known else None


def mark_of(conn: sqlite3.Connection, folder: str) -> str:
    """What the marker of *folder* said when it was last seen; "" where that is not known."""
    return _noted(conn, folder)[1] or ""


def renamed(conn: sqlite3.Connection, folder: str, to: str) -> None:
    """Have what is known of *folder* be known of *to*, the same folder at its new path. Joins
    the caller's transaction."""
    conn.execute("DELETE FROM engine_meta WHERE key = ?", (_SEEN + to,))
    conn.execute("UPDATE engine_meta SET key = ? WHERE key = ?", (_SEEN + to, _SEEN + folder))


def is_unmarked(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether mediaman could not write its marker into the folder when it was chosen."""
    return _noted(conn, folder)[0] == _NOT_MARKED


def may_try_again(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether writing the marker may be tried once more without a new choice: not where files
    are recorded, as they are on a disk that may be away."""
    return is_unmarked(conn, folder) and not _has_files(conn, folder)


def _still_unmarked(conn: sqlite3.Connection, folder: str, seen: Look | None) -> bool:
    """Whether a folder that could not be marked is still to be called one that takes no writing.
    One with files, there or recorded, is not once it can be written: it is there or away."""
    if not is_unmarked(conn, folder):
        return False
    if seen is None or not seen.writable:
        return True
    return not (seen.holds or _has_files(conn, folder))


def unwritable(conn: sqlite3.Connection) -> list[str]:
    """The library folders that mediaman cannot write to now, or could not when they were
    chosen; not one that is away."""
    looks = _look_at_all(conn, _folders(conn))
    return [
        f
        for f, found in looks.items()
        if _still_unmarked(conn, f, found)
        or (found and not found.writable and (found.closed or not is_away(conn, f, found)))
    ]


def unmarked(conn: sqlite3.Connection) -> list[str]:
    """The library folders ``is_unmarked`` is true of."""
    return [folder for folder in _folders(conn) if is_unmarked(conn, folder)]


# The films and episodes with their present files, where each of those lies.
_PRESENT = (
    "SELECT 'movie' AS kind, t.id AS slot, t.id AS title, p.root FROM engine_movies t"
    " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = t.file_id"
    " UNION ALL SELECT 'episode', e.id, e.series_id, p.root FROM engine_episodes e"
    " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = e.file_id"
)


def _has_files(conn: sqlite3.Connection, folder: str) -> bool:
    """Whether the engine records a file of any title in the library folder."""
    found = conn.execute(
        f"SELECT 1 FROM ({_PRESENT}) WHERE root = ? LIMIT 1",  # nosec B608
        (folder,),
    ).fetchone()
    return found is not None


def _present_in(conn: sqlite3.Connection, folders: Collection[str]) -> list[sqlite3.Row]:
    marks = ", ".join("?" * len(folders))
    return conn.execute(
        f"SELECT * FROM ({_PRESENT}) WHERE root IN ({marks})",  # nosec B608
        list(folders),
    ).fetchall()


def _look_at_all(conn: sqlite3.Connection, folders: Iterable[str]) -> dict[str, Look | None]:
    # Imported here: it reaches this module.
    from mediaman.domain.engine.library import places

    global _past_cache
    _past_cache = places.is_shared(conn)
    return _looks.read_all(folders, _look)


def _away(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
    looks = _look_at_all(conn, folders)
    for folder, found in looks.items():
        if found is None:
            _silent.setdefault(folder, time.monotonic())
        else:
            _silent.pop(folder, None)
    return [f for f, found in looks.items() if found is None or is_away(conn, f, found)]


def away(conn: sqlite3.Connection) -> list[str]:
    """The library folders whose disk is away, or does not answer now."""
    return _away(conn, _folders(conn))


def root_away(conn: sqlite3.Connection, root: places.Root) -> bool:
    """Whether the disk of *root*, where something is to go, is away."""
    return bool(_away(conn, [root.path]))


def files_away(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The films and episodes, as (``movie`` or ``episode``, id), whose file is on a disk that
    is away."""
    return {(row["kind"], row["slot"]) for row in _present_in(conn, away(conn))}


def titles_away(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The titles, as (``movie`` or ``tv``, id), whose own folder's disk is away, or that have a
    file on one that is."""
    folders = away(conn)
    found = {
        ("movie" if row["kind"] == "movie" else "tv", row["title"])
        for row in _present_in(conn, folders)
    }
    for folder in folders:
        for kind, table in _TITLES.items():
            rows = conn.execute(
                f"SELECT t.id FROM {table} t JOIN engine_root_folders r"  # nosec B608
                " ON r.id = t.root_folder_id WHERE r.path = ?",
                (folder,),
            )
            found |= {(kind, row["id"]) for row in rows}
    return found


def disconnected(conn: sqlite3.Connection, folders: Collection[str] | None = None) -> list[str]:
    """The library folders, all or those of *folders*, to tell a person of as away: not one whose
    disk may only be waking."""
    asked = [f for f in _folders(conn) if folders is None or f in folders]
    return [f for f in _away(conn, asked) if not waking(f)]


def waking(folder: str) -> bool:
    """Whether the folder, one found away, has been silent for too short a time to call it so."""
    since = _silent.get(folder)
    return since is not None and time.monotonic() - since < SILENT_S


def why_away(conn: sqlite3.Connection, folder: str) -> str:
    """What to tell a person of a library folder that is away."""
    found = _looks.read(folder, _look)
    if found and found.closed:
        words = CLOSED
    elif _still_unmarked(conn, folder, found):
        words = UNMARKED
    else:
        words = AWAY_SHARED if folder in _shared_folders(conn) else AWAY
    return words.format(folder=folder)


def library_away(conn: sqlite3.Connection, kind: str, title_id: int) -> str | None:
    """The library folder of the title (``movie`` or ``tv``) where its disk is away, else None."""
    row = conn.execute(
        f"SELECT r.path FROM {_TITLES[kind]} t JOIN engine_root_folders r"  # nosec B608
        " ON r.id = t.root_folder_id WHERE t.id = ?",
        (title_id,),
    ).fetchone()
    return next(iter(_away(conn, [row["path"]])), None) if row is not None else None


def _writes(mark: Callable[[str], bool]) -> Callable[[str], tuple[bool, str]]:
    """Has *mark* leave the marker in a folder: whether it is there, and what it says."""
    return lambda folder: (mark(folder), _read_mark(folder) or "")


def _is_empty(seen: Look | None) -> bool:
    return seen is not None and not (seen.holds or seen.missing or seen.closed)


def choose(
    conn: sqlite3.Connection,
    mark: Callable[[str], bool],
    named: Iterable[str],
    again: Iterable[str] = (),
) -> None:
    """Take the library folders *named*, which a person has just chosen, as right: have *mark*
    leave the marker in each empty one that was not used yet. *again* are those of them taken as
    they are, whatever was in them. One that is missing or closed, or whose disk is silent, is
    not taken."""
    again = set(again)
    asked = [f for f in dict.fromkeys(named) if f in again or _noted(conn, f)[0] in _NEW]
    empty = [
        f
        for f, found in _looks.read_all(asked, _look).items()
        if found is not None
        and _is_empty(found)
        and (f in again or not _is_anothers(conn, f, found))
    ]
    written = _written.read_all(empty, _writes(mark))
    with conn:
        for folder, done in written.items():
            _looks.forget(folder)
            if done is None:
                continue
            # One that took no writing, named once more, was chosen before.
            first = _noted(conn, folder)[0] in _NEW and not (
                folder in again and is_unmarked(conn, folder)
            )
            taken = _CHOSEN if first else _CHOSEN_AGAIN
            _note(conn, folder, f"{taken}:{done[1]}" if done[0] else _NOT_MARKED)


def said_of_choice(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
    """What to tell a person of the library *folders* they have just chosen: a sentence for each
    that cannot be used, and one more where some of the others are empty."""
    said, empty = [], 0
    looks = _looks.read_all(folders, _look)
    for folder, found in looks.items():
        if found is None or _is_unanswered(conn, folder, found):
            said.append(WAKING.format(folder=folder))
        elif is_away(conn, folder, found):
            said.append(why_away(conn, folder))
        elif not found.writable:
            said.append((READ_ONLY if found.holds else UNMARKED).format(folder=folder))
        elif not found.holds:
            empty += 1
    if empty:
        if empty == len(looks):
            which = "Your library folder is" if empty == 1 else "Your library folders are"
        else:
            which = f"{'One' if empty == 1 else 'Some'} of your library folders {'is' if empty == 1 else 'are'}"
        said.append(EMPTY.format(which=which))
    return said


def _is_unanswered(conn: sqlite3.Connection, folder: str, seen: Look) -> bool:
    """Whether *folder*, just chosen, is still without its marker as its disk is slow to write."""
    noted = _noted(conn, folder)[0]
    return noted in ("", _WAS_EMPTY) and _is_empty(seen) and not seen.marked


def _note(conn: sqlite3.Connection, folder: str, value: str) -> None:
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value WHERE value != excluded.value",
        (_SEEN + folder, value),
    )
    if word := value.partition(":")[2]:
        conn.execute(
            "INSERT OR IGNORE INTO engine_meta (key, value) VALUES (?, '')", (_WORD + word,)
        )


def is_known(conn: sqlite3.Connection, word: str) -> bool:
    """Whether a marker in one of the library folders, now or before, said *word*."""
    row = conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (_WORD + word,)).fetchone()
    return row is not None


def forget(conn: sqlite3.Connection, folders: Iterable[str]) -> None:
    """Forget *folders*, no library's any more, and the words of their markers, but for one that
    another folder's marker has too: the disk was never used."""
    with conn:
        for folder in folders:
            word = mark_of(conn, folder)
            conn.execute("DELETE FROM engine_meta WHERE key = ?", (_SEEN + folder,))
            conn.execute(
                "DELETE FROM engine_meta WHERE key = ? AND NOT EXISTS (SELECT 1 FROM engine_meta"
                " WHERE substr(key, 1, ?) = ? AND substr(value, instr(value, ':') + 1) = ?)",
                (_WORD + word, len(_SEEN), _SEEN, word),
            )


def _write_word(folder: str) -> str:
    """Write a word of its own into the empty marker of *folder*; what was written."""
    word = secrets.token_hex(8)
    fd = os.open(os.path.join(folder, MARKER), os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "w") as file:
        file.write(word)
    return word


def fill_marks(conn: sqlite3.Connection, looks: Mapping[str, Look]) -> None:
    """Fill the marker an earlier version left empty in each of the folders in *looks*, which
    reads from no disk, and note its word. A folder that takes no writing keeps it empty."""
    written = _written.read_all(looks, lambda folder: (True, _write_word(folder)))
    with contextlib.suppress(sqlite3.Error), conn:
        for folder, done in written.items():
            _looks.forget(folder)
            if done is not None:
                _note(conn, folder, f"{_WAS_SEEN}:{done[1]}")


def _shared_folders(conn: sqlite3.Connection) -> dict[str, int]:
    """The library folders on shared disks, each with its disk."""
    rows = conn.execute(
        "SELECT r.path, r.disk_id FROM engine_root_folders r"
        " JOIN engine_disks d ON d.id = r.disk_id WHERE d.shared = 1"
    )
    return {row["path"]: row["disk_id"] for row in rows}


def _has_its_marker(conn: sqlite3.Connection, folder: str, seen: Look | None) -> bool:
    """Whether *folder* holds the marker it was last seen with, not one a mount point kept."""
    if seen is None or not seen.marked:
        return False
    return seen.mark in ("", _noted(conn, folder)[1] or seen.mark)


def _emptied(conn: sqlite3.Connection, looks: Mapping[str, Look | None]) -> list[str]:
    """The empty folders of *looks* taken for away although their disk is plugged in: a shared
    one with another folder there."""
    shared = _shared_folders(conn)
    # Each look read the marker past the page cache, so a pulled disk does not answer from it.
    plugged = [f for f in shared if _has_its_marker(conn, f, looks.get(f))]
    return [
        folder
        for folder, found in looks.items()
        if found is not None
        and _is_empty(found)
        and any(other != folder and shared[other] == shared.get(folder) for other in plugged)
        and is_away(conn, folder, found)
    ]


def note_seen(conn: sqlite3.Connection, mark: Callable[[str], bool]) -> None:
    """Have *mark* leave the marker in each library folder that holds something, and note it as
    seen. An empty one is noted and not marked here: it may be what a disk left behind, see
    ``choose``. One emptied on a shared disk that is plugged in is marked and taken as it is. A
    folder no longer a library is forgotten. Another disk than the one noted is left as it is."""
    folders = _folders(conn)
    looks = _look_at_all(conn, folders)
    for folder, found in looks.items():
        if found is not None:
            _silent.pop(folder, None)
    looks = {f: at for f, at in looks.items() if at and not _is_anothers(conn, f, at)}
    there = [f for f, found in looks.items() if found and found.holds]
    empty = [f for f, found in looks.items() if _is_empty(found)]
    emptied = _emptied(conn, looks)
    taken = [*there, *emptied]
    new = [f for f in taken if (found := looks[f]) and found.writable and not found.marked]
    written = _written.read_all(new, _writes(mark))
    with conn:
        for folder in taken:
            found, (done, says) = looks[folder], written.get(folder) or (False, "")
            if folder in written:
                _looks.forget(folder)
            if found and found.marked:
                done, says = True, found.mark
            if folder in there:
                _note(conn, folder, f"{_WAS_SEEN}:{says}" if done else _WAS_SEEN)
            elif done:
                _note(conn, folder, f"{_CHOSEN_AGAIN}:{says}")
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
