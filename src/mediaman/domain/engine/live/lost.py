"""Files the engine holds that are gone from a disk that is connected.

Only a person's press has one let go: the disk is looked at afresh, and whatever it cannot say
for certain leaves the record as it is.
"""

from __future__ import annotations

import contextlib
import os
import posixpath
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime
from enum import Enum, StrEnum, auto
from typing import NamedTuple

from mediaman.domain.engine.api import EpisodeRef, MediaFile, TitleKey
from mediaman.domain.engine.importing.select import VIDEO_EXTENSIONS
from mediaman.domain.engine.library import on_disk, presence, store, wanted
from mediaman.domain.engine.live import reads
from mediaman.domain.library.scanner.repository import fetch_unbooked_media_ids


class Kept(StrEnum):
    """Why nothing was let go."""

    #: The disk of its library folder is not connected.
    AWAY = "away"
    #: Its disk gave no answer in time, or cannot be read.
    SILENT = "silent"
    #: Something of it is being put in place, replaced or deleted.
    BUSY = "busy"
    #: It was forbidden while the disk was looked at.
    FORBIDDEN = "forbidden"


#: Episodes; None stands for a film.
_Refs = frozenset[EpisodeRef | None]


class Looked(NamedTuple):
    """What a look at the files found. With nothing in any, the engine holds none of them any
    more."""

    #: Let go of: nobody wants them until they are asked for.
    gone: _Refs = frozenset()
    #: Their files are there, or play already.
    back: _Refs = frozenset()
    #: A video that may be theirs is there under another name.
    renamed: _Refs = frozenset()


#: How long a page waits for a disk.
_PAGE_SECONDS = 2.0


class _At(Enum):
    THERE = auto()
    GONE = auto()
    RENAMED = auto()
    UNKNOWN = auto()


def let_go(
    conn: sqlite3.Connection,
    key: TitleKey,
    episodes: Collection[EpisodeRef] = (),
    playable: Collection[EpisodeRef] = (),
    forbidden: Callable[[], bool] = lambda: False,
) -> Looked | Kept:
    """Hold no longer the film's file, or those of *episodes*, that are truly gone. A file with
    any of the *playable* episodes stays. *forbidden* is asked once nothing is waited for any
    more, as the look may take seconds."""
    files = _files(conn, key, episodes)
    stay = {i for i, f in files.items() if set(f.episodes) & set(playable)}
    back = _refs(files.pop(i) for i in stay)
    title = _title(conn, key)
    if not files or title is None:
        return Looked(back=back)
    found = _find(conn, key, title, files.values(), on_disk.SAVE_SECONDS)
    if isinstance(found, Kept):
        return found
    if _At.UNKNOWN in found.values():
        return Kept.SILENT
    # What moved while the disk was read is not what was looked for.
    files = {i: f for i, f in _files(conn, key, episodes).items() if i not in stay}
    lost = {i: f for i, f in files.items() if found.get(f.path) is _At.GONE}
    back |= _refs(f for f in files.values() if found.get(f.path) is _At.THERE)
    renamed = _refs(f for f in files.values() if found.get(f.path) is _At.RENAMED)
    if lost and _is_busy(conn, key, title["id"], lost):
        return Kept.BUSY
    if lost and forbidden():
        return Kept.FORBIDDEN
    kind = "movie" if key.kind == "movie" else "episode"
    freed: _Refs = frozenset()
    for file_id, file in lost.items():
        if kind == "episode":
            store.note_deleted(conn, file_id)
        # Of two presses at once, one lets go of it.
        if wanted.file_vanished(conn, kind, file_id):
            freed |= _refs([file])
        with contextlib.suppress(ValueError):  # an import still names it
            store.remove_file(conn, kind, file_id)
    return Looked(freed, back, renamed)


def gone(conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef] = ()) -> _Refs:
    """The film (None), or those of *episodes*, whose file is seen to be gone from a disk that
    can be read, as ``let_go`` would find it. Nothing is changed, and a disk that is away or
    silent says that none is."""
    files, title = _files(conn, key, episodes), _title(conn, key)
    if not files or title is None:
        return frozenset()
    found = _find(conn, key, title, files.values(), _PAGE_SECONDS)
    if isinstance(found, Kept):
        return frozenset()
    return _refs(f for f in files.values() if found[f.path] is _At.GONE)


def _title(conn: sqlite3.Connection, key: TitleKey) -> sqlite3.Row | None:
    """The title's id, library folder and own folder."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT t.id, r.path AS root, t.path FROM "
        f"{'engine_movies' if key.kind == 'movie' else 'engine_series'} t"  # nosec B608
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.tmdb_id = ? AND t.path IS NOT NULL",
        (key.tmdb_id,),
    ).fetchone()
    return row


def _find(
    conn: sqlite3.Connection,
    key: TitleKey,
    title: sqlite3.Row,
    files: Iterable[MediaFile],
    seconds: float,
) -> dict[str, _At] | Kept:
    """Where each of *files* is, by path, or why its disk says nothing of any."""
    root = title["root"]
    folder = posixpath.join(root, title["path"])
    by_path = {f.path: f for f in files}
    known = {f.path for f in reads.files_by_id(conn, key).values()}
    seen = on_disk.look_at_all([root], lambda _: _look(root, folder, by_path, known), seconds).get(
        root
    )
    if seen is None:
        return Kept.SILENT
    library, found = seen
    return Kept.AWAY if presence.is_away(conn, root, library) else found


def is_stopped(
    conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef] = ()
) -> bool:
    """Whether a person stopped other copies of the film, or of any of *episodes*, or switched
    it off, and nobody has wanted it again since."""
    title = _title_id(conn, key)
    return title is not None and wanted.copies_stopped(
        conn, key.kind, title, _episode_ids(conn, title, episodes)
    )


def is_evicted(conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]) -> bool:
    """Whether the season of any of *episodes* was evicted."""
    title = _title_id(conn, key)
    return title is not None and store.is_evicted(
        conn, episode_ids=_episode_ids(conn, title, episodes)
    )


def has_any(conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]) -> bool:
    """Whether the show has any of *episodes*."""
    title = _title_id(conn, key)
    return title is not None and bool(_episode_ids(conn, title, episodes))


def _title_id(conn: sqlite3.Connection, key: TitleKey) -> int | None:
    table = "engine_movies" if key.kind == "movie" else "engine_series"
    row = conn.execute(
        f"SELECT id FROM {table} WHERE tmdb_id = ?",  # nosec B608
        (key.tmdb_id,),
    ).fetchone()
    return None if row is None else int(row[0])


def _episode_ids(
    conn: sqlite3.Connection, series_id: int, episodes: Collection[EpisodeRef]
) -> list[int]:
    if not episodes:
        return []
    return [
        row["id"]
        for row in store.list_episodes(conn, series_id)
        if EpisodeRef(row["season_number"], row["episode_number"]) in episodes
    ]


def _refs(files: Iterable[MediaFile]) -> _Refs:
    return frozenset(e for f in files for e in (f.episodes or (None,)))


def _files(
    conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]
) -> dict[int, MediaFile]:
    found = reads.files_by_id(conn, key)
    if key.kind == "movie":
        return found
    return {i: f for i, f in found.items() if set(f.episodes) & set(episodes)}


# --- On the disk, where every read may hang or fail ---


def _look(
    root: str, folder: str, files: Mapping[str, MediaFile], known: Collection[str]
) -> tuple[presence.Look, dict[str, _At]]:
    """Where *files*, by path, of the title in *folder* are, which records those *known*. Raises
    OSError for a disk that fails."""
    found = {path: _at(file, root, folder) for path, file in files.items()}
    if _At.GONE in found.values():
        strays = _unrecorded(folder, known)
        for path, file in files.items():
            if found[path] is _At.GONE and any(_may_be(file, *stray) for stray in strays):
                found[path] = _At.RENAMED
    # Last, so that a disk that went away meanwhile is seen to have.
    return presence.look(root), found


def _may_be(file: MediaFile, path: str, size: int) -> bool:
    """Whether the video at *path* may be the lost *file*: renamed, it has its size, of which 0 is
    one nobody knows, and converted to another container its place and name."""
    converted = os.path.splitext(path)[0] == os.path.splitext(file.path)[0]
    return converted or file.size_bytes in (size, 0)


def _at(file: MediaFile, root: str, folder: str) -> _At:
    try:
        os.stat(file.path)
        return _At.THERE
    except FileNotFoundError:
        return _At.GONE if _can_tell(file, root, folder) else _At.UNKNOWN
    except OSError:
        return _At.UNKNOWN


def _can_tell(file: MediaFile, root: str, folder: str) -> bool:
    """Whether the way to a file not found says that it is gone, and not that a disk is away."""
    path = file.path
    # A link leads to another disk, whose mount point stays when it is gone.
    if not os.path.realpath(path).startswith(os.path.realpath(root).rstrip("/") + "/"):
        return False
    # So may a folder between the library and the title be such a mount point.
    between = os.path.dirname(folder)
    while len(between) > len(root):
        if not presence.look(between).holds and not _was_emptied(between, file.imported_at):
            return False
        between = os.path.dirname(between)
    near = path
    while not os.path.lexists(near):
        near = os.path.dirname(near)
    try:
        os.listdir(near)
    except OSError:
        return False
    return True


def _was_emptied(folder: str, since: datetime) -> bool:
    """Whether the empty *folder* had something taken out of it after *since*, when a file below
    it was recorded. What a disk leaves behind was there before the disk was, and is not changed
    by its going; a mount that is empty now may be a disk's that is away elsewhere."""
    try:
        changed = os.stat(folder).st_mtime
    except FileNotFoundError:
        return False
    return changed > since.timestamp() and not os.path.ismount(folder)


def _unrecorded(folder: str, known: Collection[str]) -> list[tuple[str, int]]:
    """The videos in the title's folder that the engine has no record of, with their sizes."""

    def failed(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):
            raise exc

    found = []
    for at, _below, names in os.walk(folder, onerror=failed):
        for name in names:
            path = os.path.join(at, name)
            if os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS and path not in known:
                with contextlib.suppress(FileNotFoundError):  # a link that leads nowhere
                    found.append((path, os.stat(path).st_size))
    return found


def _is_busy(
    conn: sqlite3.Connection, key: TitleKey, title_id: int, files: Mapping[int, MediaFile]
) -> bool:
    """Whether a download of the title is being put in place, one is under way for any of
    *files*, or mediaman deletes one of them or may put it back."""
    grabs = conn.execute(
        "SELECT g.state, e.file_id FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id AND i.active = 1"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id WHERE g.kind = ? AND g.title_id = ?",
        (key.kind, title_id),
    ).fetchall()
    if any(
        key.kind == "movie" or g["state"] in ("completed", "importing") or g["file_id"] in files
        for g in grabs
    ):
        return True
    going = {path for (path,) in conn.execute("SELECT original FROM title_swap_links")}
    for media_id in fetch_unbooked_media_ids(conn):
        for (path,) in conn.execute("SELECT file_path FROM media_items WHERE id = ?", (media_id,)):
            going.add(path or "")
    return any(
        f.path == path or f.path.startswith(path.rstrip("/") + "/")
        for f in files.values()
        for path in going
        if path
    )
