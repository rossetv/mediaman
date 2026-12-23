"""Files the engine holds that somebody else deleted from their disk.

Once a day each recorded file is looked for by its path, and an hour later once more where one is
missing. One missing both times is held no longer, and is not wanted again: whoever deleted it
may have meant to. All that an absent disk, a rename or work under way could look like leaves
the record as it is.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import posixpath
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import NamedTuple

from mediaman.domain.engine.importing import select
from mediaman.domain.engine.library import on_disk, presence, store, wanted
from mediaman.domain.engine.library.namesakes import FILMS_NOT_THERE_SQL, NOT_THERE_SQL
from mediaman.domain.engine.state import own_transaction
from mediaman.domain.library.scanner.repository import fetch_unbooked_media_ids

logger = logging.getLogger(__name__)

# A little under a day and an hour: the caller asks every hour, and not to the second.
_LOOK_EVERY = timedelta(hours=23, minutes=30)
_LOOK_AGAIN_AFTER = timedelta(minutes=50)
#: With files of more titles of one library folder missing at once, a disk behind it is likelier
#: to be out than so many to be deleted: several disks may stand behind one folder, and a tenth
#: of a large library's files, the other bound, may be all that one of them holds.
MOST_TITLES = 5

#: In engine_meta: when the files were last looked for, the missing ones, and whether any of them
#: was missing for the first time.
_KEY = "files_missing"


class _File(NamedTuple):
    kind: str  # "episode" or "movie"
    id: int
    title_id: int
    title: str
    root: str
    folder: str
    path: str

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}:{self.path}"


class _Found(NamedTuple):
    #: The library folder, once the files had been looked for.
    seen: presence.Look
    #: The title folders whose missing files may be somewhere else.
    kept: set[str]


def look_over(
    conn: sqlite3.Connection, now: datetime, *, should_stop: Callable[[], bool] = lambda: False
) -> None:
    """Look for the recorded files where that is due, and forget those gone for good."""
    at, before, again = _noted(conn)
    if at is not None and now >= at:
        if now - at < (_LOOK_AGAIN_AFTER if again else _LOOK_EVERY):
            return
    else:
        before = frozenset()
    libraries: dict[str, list[_File]] = defaultdict(list)
    for file in _files(conn):
        libraries[file.root].append(file)
    missing: list[_File] = []
    gone: list[_File] = []
    for root, files in libraries.items():
        there: dict[str, bool | None] = {}
        try:
            found = on_disk.look(root, partial(_read, files, there), there.__len__)
        except on_disk.DiskSilent:
            continue
        if should_stop():
            return
        if found is None or presence.is_away(conn, root, found.seen):
            continue
        lost = [f for f in files if there[f.path] is False]
        if _too_many(lost, len(files)):
            continue
        missing += lost
        gone += [f for f in lost if f.key in before and f.folder not in found.kept]
    if gone:
        _forget(conn, gone)
    keys = [f.key for f in missing]
    _note(conn, now, keys, again=not before.issuperset(keys))


def _too_many(lost: Sequence[_File], recorded: int) -> bool:
    return (
        on_disk.too_many_missing(len(lost), recorded - len(lost))
        or len({f.title_id for f in lost}) > MOST_TITLES
    )


def _files(conn: sqlite3.Connection) -> list[_File]:
    """The files held. One that counts as not there is no such file: its title is still wanted."""
    rows = conn.execute(
        "SELECT 'movie' AS kind, f.id, t.id, t.title, r.path, t.path, f.relative_path"
        " FROM engine_movies t JOIN engine_movie_files f ON f.id = t.file_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        f" WHERE t.path IS NOT NULL AND f.id NOT IN ({FILMS_NOT_THERE_SQL})"
        " UNION SELECT 'episode', f.id, t.id, t.title, r.path, t.path, f.relative_path"
        " FROM engine_series t JOIN engine_episodes e ON e.series_id = t.id"
        " JOIN engine_episode_files f ON f.id = e.file_id"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        f" WHERE t.path IS NOT NULL AND f.id NOT IN ({NOT_THERE_SQL})"
    )
    found = []
    for kind, file_id, title_id, title, root, own, relative in rows:
        folder = posixpath.join(root, own)
        path = posixpath.join(folder, relative)
        found.append(_File(kind, file_id, title_id, title, root, folder, path))
    return found


# --- On the disk, where every read may hang or fail ---


def _read(files: Sequence[_File], there: dict[str, bool | None], root: str) -> _Found:
    for file in files:
        there[file.path] = _is_there(file.path, root)
    lost = [f for f in files if there[f.path] is False]
    kept = set()
    if not _too_many(lost, len(files)):
        for folder in {f.folder for f in lost}:
            own = {f.path for f in files if f.folder == folder}
            paths = [f.path for f in lost if f.folder == folder]
            if _may_be_elsewhere(root, folder, own, paths):
                kept.add(folder)
    return _Found(presence.look(root), kept)


def _is_there(path: str, root: str) -> bool | None:
    """Whether the file is there; None where that cannot be told. Raises OSError for a disk that
    fails."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        # A link below the library folder may lead to another disk, which may be away.
        folder = os.path.dirname(path)
        plain = os.path.join(os.path.realpath(root), os.path.relpath(folder, root))
        return False if os.path.realpath(folder) == plain else None
    except (PermissionError, NotADirectoryError):
        return None
    return True


def _may_be_elsewhere(root: str, folder: str, own: Collection[str], lost: Iterable[str]) -> bool:
    """Whether the *lost* files of the title in *folder*, which records *own*, may have been
    renamed or moved: a video nobody recorded is in it, or the folder itself has another name."""
    parent = os.path.dirname(folder)
    # A folder between the two that holds nothing may be the mount point of a disk that is away.
    if parent != root and not presence.look(parent).holds:
        return True
    try:
        videos = [*select.video_files(Path(folder)), *select.unplaceable_files(Path(folder))]
    except FileNotFoundError:
        names = [os.path.relpath(path, folder) for path in lost]
        with os.scandir(parent) as entries:
            return any(
                os.path.lexists(os.path.join(e.path, name)) for e in entries for name in names
            )
    except (PermissionError, select.UnsafeJobPath, select.JobTooLarge):
        return True
    return any(str(v.path) not in own and select._named_aside(v) is None for v in videos)


# --- In the database ---


def _forget(conn: sqlite3.Connection, gone: Iterable[_File]) -> None:
    current = {f.key for f in _files(conn)}
    downloading = {
        ("movie" if kind == "movie" else "episode", title_id)
        for kind, title_id in conn.execute(
            "SELECT g.kind, g.title_id FROM engine_grabs g JOIN engine_grab_items i"
            " ON i.grab_id = g.id AND i.active = 1"
        )
    }
    going = _going(conn)
    forgotten = []
    for file in gone:
        if (
            file.key not in current
            or (file.kind, file.title_id) in downloading
            or any(_overlap(path, file.path) for path in going)
        ):
            continue
        if file.kind == "episode":
            store.note_deleted(conn, file.id)
        wanted.file_vanished(conn, file.kind, file.id)
        with contextlib.suppress(ValueError):  # an import still names it
            store.remove_file(conn, file.kind, file.id)
        forgotten.append(file)
    if forgotten:
        titles = ", ".join(sorted({f.title for f in forgotten}))
        logger.info(
            "%d deleted from the disk by someone else, no longer held: %s", len(forgotten), titles
        )


def _going(conn: sqlite3.Connection) -> set[str]:
    """The files and folders mediaman itself is deleting, or may put back."""
    media = fetch_unbooked_media_ids(conn)
    paths = {
        path
        for media_id in media
        for (path,) in conn.execute("SELECT file_path FROM media_items WHERE id = ?", (media_id,))
        if path
    }
    return paths | {path for (path,) in conn.execute("SELECT original FROM title_swap_links")}


def _overlap(one: str, other: str) -> bool:
    return one == other or other.startswith(one.rstrip("/") + "/")


def _noted(conn: sqlite3.Connection) -> tuple[datetime | None, frozenset[str], bool]:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_KEY,)).fetchone()
    if row is None:
        return None, frozenset(), False
    noted = json.loads(row[0])
    return datetime.fromisoformat(noted["at"]), frozenset(noted["missing"]), noted["again"]


def _note(conn: sqlite3.Connection, now: datetime, missing: Sequence[str], *, again: bool) -> None:
    value = json.dumps({"at": now.isoformat(), "missing": missing, "again": again})
    with own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (_KEY, value),
        )
