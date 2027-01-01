"""Moving a film, or a season, from one disk to another.

A move goes ``queued`` → ``copying`` → ``copied`` → ``switched`` → ``done``, each stored before
the next begins, so a restart goes on from where it stood. Until ``switched`` the original is the
title and the copy is worth nothing; from then on the copy is the title and only the deletion of
the original is owed.

Each file is judged by itself. A copy is deleted only while its own original is there and whole,
and an original only while its copy is. A file whose original is lost, or on a disk that counts as
gone, is the title's in its copy. One that cannot go on is given back to its original as a move of
its own, so that the others end.

With a title goes all that lies in a folder that is the title's alone, and elsewhere what carries
the name of its video. What lies in a show's own folder goes with the last of its seasons there.

A video that cannot be read stays where it is and holds no other back, nor does a side file, one
that is no film or episode, that cannot be moved for whatever reason: it is noted on a move of its
own that failed as ``unread``. So is, on a disk that is being emptied, an original that cannot be
deleted, whose title is its copy all the same.

``files`` holds, by full path, each video and side file: ``from``, ``to``, ``size``, ``made`` (this
move wrote the copy), ``done`` (the copy was compared) and ``part`` (a copy that was cut off may
have left something); what was left for a reason of its own, ``why``; a title's video also ``file_id``, None for
a side file, the folder it goes to (``root``, ``folder``) and Plex's ``keys`` for it. ``error``
says why a move waits, or why it failed.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timedelta
from functools import cache, partial
from typing import Any, NamedTuple, Protocol, cast

from mediaman.config import auto_move_enabled
from mediaman.domain.disks import claims, faults, rules
from mediaman.domain.engine import placing
from mediaman.domain.engine import state as engine_state
from mediaman.domain.engine.api import Kind
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing import plex_credits
from mediaman.domain.engine.importing.cleanup import MIN_TEMP_AGE, sweep_temp
from mediaman.domain.engine.importing.plex_scan import PLEX_ERRORS
from mediaman.domain.engine.importing.select import VIDEO_EXTENSIONS
from mediaman.domain.engine.importing.transfer import (
    Failed,
    Failure,
    Outcome,
    Side,
    copy_whole,
)
from mediaman.domain.engine.library import parted, places, plex_paths, presence, store
from mediaman.domain.engine.search.space import Rooms
from mediaman.domain.eviction import ready
from mediaman.domain.eviction.config import free_enough, read_eviction_config
from mediaman.domain.eviction.playing import playing_now
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_others_paths
from mediaman.domain.tv.cast.tracks import LANGUAGES, NATIVE_NAMES
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import (
    DeletionRefused,
    configured_delete_roots,
    delete_tracked_files,
    file_stamp,
    path_within_delete_roots,
    same_file,
)
from mediaman.platform.storage.deletion import _ARTWORK, _is_sidecar_tag
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

#: Plex has this long to list a copy, and an original to be deleted, before the move is given up.
LISTED_WITHIN = timedelta(hours=24)
# What holds up the deletion of an original and may never pass by itself.
_MAY_STAY = ("waiting_for_plex", "copy_failed", "delete_failed", "no_leave")
#: What no move can go on for; any other wait is of one title, and the others pass it by.
HOLDS_ALL = ("plex_silent", "plex_empties_trash", "importing")
_NO_ROOM = "there is not enough room on that disk"
# A move that failed so would only be made in vain again, a whole copy each time.
_IN_VAIN = "('other_item', 'delete_failed', 'unlisted', 'target_exists', 'unread')"
_AGAIN_AFTER = timedelta(hours=24)
_TRIES = 3
_DROPPED_AFTER = timedelta(days=90)
_GB = 1024**3
# How much is copied between two notes of how far a move is.
_NOTE_EVERY = 64 << 20
_ACTIVE = ("queued", "copying", "copied", "switched")
_FILES = {"movie": "engine_movie_files", "tv": "engine_episode_files"}
_FILE_KIND = {"movie": "movie", "tv": "episode"}
_STORE_KIND = {"movie": "movie", "tv": "series"}
_WHY_FAILED = {
    Failure.NO_ROOM: "no_room",
    Failure.PERMISSION_DENIED: "permission",
    Failure.TARGET_EXISTS: "target_exists",
    Failure.NOT_A_FILE: "not_a_file",
}
# What a system leaves in any folder, and is nobody's.
_OF_SYSTEM = re.compile(
    r"\.ds_store|\._.*|\.appledouble|\.apdisk|\.localized|\.directory|\.trash.*|\.spotlight-v100"
    r"|\.fseventsd|\.temporaryitems|\.documentrevisions-v100|\.nfs[0-9a-f]+|\.fuse_hidden.*"
    r"|\.smbdelete.*|thumbs\.db|ehthumbs(?:_vista)?\.db|desktop\.ini|\$recycle\.bin"
    r"|system volume information|@eadir|@tmp|#recycle",
    re.IGNORECASE,
)
_LANGUAGE_WORDS = frozenset(
    word
    for name in (*LANGUAGES.values(), *NATIVE_NAMES.values())
    for word in re.findall(r"\w+", name.casefold())
)

#: A film or a season: ``movie`` or ``tv``, the engine's id, and the season (None for all).
Title = tuple[str, int, int | None]
ReadSessions = Callable[[], Sequence[PlexSession]]
Entry = dict[str, Any]


class _Reader(Protocol):
    """How a disk is read: by a look, whose answer it returns."""

    def __call__[T](self, look: Callable[[], T]) -> T: ...


def _straight[T](look: Callable[[], T]) -> T:
    return look()


# For the minute's job, which a mount that hangs without an error must not stop: a disk that does
# is waited for once, whatever the number of its titles.
_looks: DiskReads[Any] = DiskReads(1, lambda key: key.partition(":")[0], keeps=False)


class _Silent(Exception):
    """The disk does not answer."""


def _in_time(disk_id: int, title: Title) -> _Reader:
    def read[T](look: Callable[[], T]) -> T:
        found: T | None = _looks.read(f"{disk_id}:{title}", lambda _: look())
        if found is None:
            raise _Silent
        return found

    return read


class _Wait(Exception):
    """The move cannot go on now."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class _End(Exception):
    """What is not switched yet, or not deleted, is given up: ``failed`` or ``cancelled``."""

    def __init__(self, state: str, error: str) -> None:
        super().__init__(error)
        self.state = state
        self.error = error


class _Move(NamedTuple):
    id: int
    kind: str
    title_id: int
    season: int | None
    from_disk: int
    to_disk: int
    why: str
    state: str
    files: list[Entry]
    updated_at: str | None
    asked_at: str

    @property
    def title(self) -> Title:
        return (self.kind, self.title_id, self.season)


def _move(row: sqlite3.Row) -> _Move:
    return _Move(
        row["id"],
        row["kind"],
        row["title_id"],
        row["season"],
        row["from_disk"],
        row["to_disk"],
        row["why"],
        row["state"],
        json.loads(row["files"]),
        row["updated_at"],
        row["asked_at"],
    )


def _load(conn: sqlite3.Connection, move_id: int) -> _Move | None:
    row = conn.execute("SELECT * FROM engine_moves WHERE id = ?", (move_id,)).fetchone()
    return None if row is None else _move(row)


def _videos(files: Sequence[Entry]) -> list[Entry]:
    return [f for f in files if f["file_id"] is not None]


def _with_theirs(files: Sequence[Entry], videos: Sequence[Entry]) -> list[Entry]:
    """The *videos* of *files*, each with its subtitles and what else carries its name."""
    owners = owners_of([f["from"] for f in files])
    chosen = {video["from"] for video in videos}
    return [f for f in files if f in videos or owners.get(f["from"]) in chosen]


def _loose(files: Sequence[Entry]) -> list[Entry]:
    """The side files of *files* that carry the name of none of its videos."""
    owners = owners_of([f["from"] for f in files])
    return [f for f in files if f["file_id"] is None and f["from"] not in owners]


def _set(conn: sqlite3.Connection, move_id: int, **values: Any) -> None:
    if "files" in values:
        values["files"] = json.dumps(values["files"])
    columns = ", ".join(f"{name} = ?" for name in values)
    with write_transaction(conn):
        conn.execute(
            f"UPDATE engine_moves SET {columns} WHERE id = ?",  # nosec B608
            (*values.values(), move_id),
        )


def _step(conn: sqlite3.Connection, move_id: int, was: str, state: str) -> bool:
    """Take the move from *was* to *state*; False where somebody else changed it first."""
    with write_transaction(conn):
        done = conn.execute(
            "UPDATE engine_moves SET state = ?, error = NULL, updated_at = ?"
            " WHERE id = ? AND state = ?",
            (state, now_iso(), move_id, was),
        )
    return done.rowcount == 1


def cancel(conn: sqlite3.Connection, move_id: int) -> bool:
    """End a move that has not switched yet; its copies are cleared away by ``run_one``."""
    with write_transaction(conn):
        done = conn.execute(
            "UPDATE engine_moves SET state = 'cancelled', updated_at = ?"
            " WHERE id = ? AND state IN ('queued', 'copying', 'copied')",
            (now_iso(), move_id),
        )
    return done.rowcount == 1


# What a move is made of.


def _current(conn: sqlite3.Connection, title: Title, disk_id: int) -> list[sqlite3.Row]:
    """The present files of the title that are on the disk."""
    kind, title_id, season = title
    if kind == "movie":
        slots = "SELECT file_id FROM engine_movies WHERE id = :title"
    else:
        slots = (
            "SELECT file_id FROM engine_episodes WHERE series_id = :title"
            " AND (:season IS NULL OR season_number = :season)"
        )
    return conn.execute(
        "SELECT p.file_id, p.folder, p.relative_path, p.path, p.root_folder_id AS root"
        " FROM engine_file_places p"  # nosec B608
        " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE p.kind = :kind"
        f" AND r.disk_id = :disk AND p.file_id IN ({slots}) ORDER BY p.path",
        {"kind": _FILE_KIND[kind], "disk": disk_id, "title": title_id, "season": season},
    ).fetchall()


def _target_root(conn: sqlite3.Connection, title: Title, disk_id: int) -> places.Root | None:
    """The folder of the disk the title may go to now; None where the disk takes none of it."""
    roots = placing.shared_roots(conn, Unit(cast(Kind, title[0]), title[1], title[2])) or []
    return next((r for r in roots if r.disk_id == disk_id), None)


def _entry(source: str, target: str, size: int, file_id: int | None = None) -> Entry:
    return {
        "file_id": file_id,
        "from": source,
        "to": target,
        "size": size,
        "made": False,
        "done": False,
    }


def is_video(path: str) -> bool:
    name = os.path.basename(path)
    return not name.startswith(".") and os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS


def owners_of(paths: Sequence[str]) -> dict[str, str]:
    """For each of *paths* that carries the name of a video among them, that video. Behind the
    name may only be a language, a number, a flag as "forced", or the kind of a picture. Of two
    names that fit the longer counts, and what carries that of two videos is neither's."""
    videos: dict[str, str | None] = {}
    others = []
    for path in paths:
        if is_video(path):
            stem = os.path.splitext(path)[0]
            videos[stem] = None if stem in videos else path
        else:
            others.append(path)
    found = {}
    for path in others:
        for at in range(len(path) - 1, 0, -1):
            if path[at] == os.sep:
                break
            if path[at] in ".-_ " and path[:at] in videos:
                video = videos[path[:at]]
                if video is not None and _adds_no_name(path[at:]):
                    found[path] = video
                break
    return found


def _adds_no_name(rest: str) -> bool:
    if _ARTWORK.fullmatch(rest[1:]):
        return True
    return all(
        _is_sidecar_tag(tag)
        or all(
            word.isdigit() or _is_sidecar_tag(word) or word.casefold() in _LANGUAGE_WORDS
            for word in re.findall(r"[^\W_]+", tag)
        )
        for tag in (rest.rpartition(".")[0] if "." in rest else rest).split(".")
    )


def _size(path: str) -> int | None:
    """The size of the file; None where there is none. One the disk cannot tell of counts as
    empty: it is still to be tried, and to be named."""
    try:
        return os.lstat(path).st_size
    except FileNotFoundError:
        return None
    except OSError:
        return 0


def files_in(
    top: str, onerror: Callable[[OSError], None] = lambda _: None
) -> Iterator[tuple[str, list[str]]]:
    """Each folder in *top*, itself first, with the names of its files. What is the system's or
    mediaman's own is left out; a link to a folder counts as a file."""
    folders = [top]
    while folders:
        at = folders.pop()
        try:
            names, inside = _listed(at)
        except OSError as error:
            error.filename = at
            onerror(error)
            continue
        folders += inside
        yield at, names


def _listed(folder: str) -> tuple[list[str], list[str]]:
    """The names of the files in *folder*, and the folders in it."""
    names, folders = [], []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith(".mediaman") or _OF_SYSTEM.fullmatch(entry.name):
                continue
            if entry.is_dir(follow_symlinks=False):
                folders.append(entry.path)
            else:
                names.append(entry.name)
    return names, folders


def _under(path: str, folder: str) -> bool:
    return path.startswith(folder + os.sep)


class Owners:
    """Whose each folder is, from one reading of all that is on record; for one question, of what
    is on record *within* that folder."""

    def __init__(self, conn: sqlite3.Connection, within: str = "") -> None:
        #: Each file of the engine, a title's present one or not.
        self.paths: set[str] = set()
        self._files: dict[str, set[Title]] = {}
        self._items: dict[str, set[Title]] = {}
        prefix = {"prefix": within and within + os.sep}
        for row in conn.execute(
            "SELECT p.kind, p.title_id, e.season_number, p.path FROM engine_file_places p"
            " LEFT JOIN engine_episodes e ON p.kind = 'episode' AND e.file_id = p.file_id"
            " WHERE substr(p.path, 1, length(:prefix)) = :prefix",
            prefix,
        ):
            self.paths.add(row["path"])
            kind = "movie" if row["kind"] == "movie" else "tv"
            for folder in above(row["path"]):
                self._files.setdefault(folder, set()).add(
                    (kind, row["title_id"], row["season_number"])
                )
        self._tmdb = {
            (kind, row["id"]): row["tmdb_id"]
            for kind, table in (("movie", "engine_movies"), ("tv", "engine_series"))
            for row in conn.execute(f"SELECT id, tmdb_id FROM {table}")  # nosec B608
        }
        for row in conn.execute(
            "SELECT media_type, tmdb_id, season_number, file_path, tracked_files FROM media_items"
            " WHERE :prefix = '' OR substr(file_path, 1, length(:prefix)) = :prefix"
            " OR EXISTS (SELECT 1 FROM json_each(COALESCE(tracked_files, '[]'))"
            " WHERE substr(json_extract(value, '$.path'), 1, length(:prefix)) = :prefix)",
            prefix,
        ):
            kind = "movie" if row["media_type"] == "movie" else "tv"
            item = (kind, row["tmdb_id"], row["season_number"])
            tracked = json.loads(row["tracked_files"] or "[]")
            for path in {row["file_path"], *(f.get("path") for f in tracked)}:
                for folder in above(path) if path else ():
                    self._items.setdefault(folder, set()).add(item)

    def alone(self, title: Title, folder: str) -> bool:
        """Whether nothing of another film, show or season lies in *folder*."""
        kind, title_id, season = title
        tmdb = self._tmdb.get((kind, title_id))
        return all(
            (of, owner) == (kind, title_id) and (season is None or theirs in (None, season))
            for of, owner, theirs in self._files.get(folder, ())
        ) and all(
            tmdb is not None
            and (of, owner) == (kind, tmdb)
            and (season is None or theirs == season)
            for of, owner, theirs in self._items.get(folder, ())
        )


def above(path: str) -> Iterator[str]:
    """Every folder *path* lies in."""
    while (folder := os.path.dirname(path)) != path:
        yield folder
        path = folder


def own_folders(kind: str, root: str, folder: str, path: str) -> list[str]:
    """The folders in the library folder *root* that may be the title's alone, by one file of it,
    the outermost first: the film's or the show's, and the season's."""
    top = os.path.normpath(root)
    own = [os.path.normpath(os.path.join(top, folder))]
    if kind != "movie":
        own.append(os.path.normpath(os.path.dirname(path)))
    return [f for f in dict.fromkeys(own) if _under(f, top)]


def _sides(
    conn: sqlite3.Connection,
    title: Title,
    videos: Sequence[Entry],
    dest: str,
    listed: set[str],
    read: _Reader = _straight,
) -> list[Entry]:
    """The side files that are to go with the *videos* of the title and are not *listed*, for the
    library folder *dest*."""
    roots = {video["src"]: _root(conn, video["src"]) for video in videos}
    taken = listed | _of_other_moves(conn, title)
    # The videos on record that do not go, as one given back: what carries their name stays too.
    stay: set[str] = set()
    asked: dict[str, bool] = {}
    # By folder: the library folder each of the title's own is in, and the videos elsewhere.
    own: dict[str, str] = {}
    shared: dict[str, dict[str, Entry]] = {}

    def alone(folder: str) -> bool:
        if folder not in asked:
            owners = Owners(conn, folder)
            asked[folder] = owners.alone(title, folder)
            taken.update(owners.paths)
            stay.update(owners.paths - {video["from"] for video in videos})
        return asked[folder]

    for video in videos:
        root = roots[video["src"]]
        if root is None:
            continue
        folders = own_folders(title[0], root.path, video["folder"], video["from"])
        if mine := next(filter(alone, folders), None):
            own[mine] = os.path.normpath(root.path)
        else:
            at, name = os.path.split(video["from"])
            shared.setdefault(at, {})[name] = video

    def look() -> list[Entry]:
        found: dict[str, str] = {}
        for folder, top in own.items():
            for at, names in files_in(folder):
                target = os.path.join(dest, os.path.relpath(at, top))
                found |= {os.path.join(at, name): os.path.join(target, name) for name in names}
        owned = owners_of(list(found))
        found = {path: to for path, to in found.items() if owned.get(path) not in stay}
        for at, ours in shared.items():
            with contextlib.suppress(OSError):
                for name, video in owners_of(_listed(at)[0]).items():
                    if video in ours:
                        target = os.path.dirname(ours[video]["to"])
                        found[os.path.join(at, name)] = os.path.join(target, name)
        return [
            _entry(path, target, size)
            for path, target in found.items()
            if path not in taken and (size := _size(path)) is not None
        ]

    return read(look) if own or shared else []


def _of_other_moves(conn: sqlite3.Connection, title: Title) -> set[str]:
    """What moves of other titles still have to do with: the originals of one that is switched
    are on record on its new disk only."""
    rows = conn.execute(
        f"SELECT files FROM engine_moves WHERE state IN {_ACTIVE}"  # nosec B608
        " AND NOT (kind = ? AND title_id = ? AND season IS ?)",
        title,
    )
    return {f["from"] for row in rows for f in json.loads(row["files"])}


def waits_to_go(path: str, since: str) -> bool:
    """Whether an old file that its title no longer needs since *since* is still to be deleted;
    one that could be for a day, and was not, never will."""
    at = parse_iso_utc(since)
    return at is not None and now_utc() - at < LISTED_WITHIN and parted.may_delete(path)


def unread_of(
    conn: sqlite3.Connection, disk_id: int, since: str
) -> list[tuple[Title, dict[str, str]]]:
    """For each title with files that were left on the disk since *since*, as they could not be
    read, moved or deleted: which, and why. A side file that only stayed with its video is an
    ``old_copy``, and what is still to be deleted ``waits``."""
    rows = conn.execute(
        "SELECT kind, title_id, season, files, updated_at FROM engine_moves WHERE from_disk = ?"
        " AND state = 'failed' AND error = 'unread' AND updated_at >= ?",
        (disk_id, since),
    ).fetchall()
    found: dict[Title, dict[str, str]] = {}
    for row in rows:
        title = (row["kind"], row["title_id"], row["season"])
        whys = found.setdefault(title, {})
        for f in json.loads(row["files"]):
            why = f.get("why") or ("old_copy" if f["file_id"] is None else "unread")
            if why == "delete_failed" and waits_to_go(f["from"], row["updated_at"]):
                why = "waits"
            whys[f["from"]] = why
    return list(found.items())


def _left_behind(conn: sqlite3.Connection, move: _Move) -> set[str]:
    """The files this move has left where they are."""
    found = dict(unread_of(conn, move.from_disk, move.asked_at))
    return set(found.get(move.title, ()))


def _files_of(
    conn: sqlite3.Connection,
    title: Title,
    from_disk: int,
    dest: places.Root,
    read: _Reader = _straight,
) -> list[Entry]:
    rows = _current(conn, title, from_disk)

    def look() -> list[Entry]:
        files: list[Entry] = []
        for row in rows:
            source, folder, relative = row["path"], row["folder"], row["relative_path"]
            size = _size(source)
            if size is None:
                continue
            target = os.path.join(dest.path, folder, relative)
            video = _entry(source, target, size, row["file_id"])
            video.update(root=dest.id, src=row["root"], folder=folder, keys=[])
            files.append(video)
        return files

    videos = read(look)
    listed = {f["from"] for f in videos}
    return videos + _sides(conn, title, videos, dest.path, listed, read)


# Queueing.


def _spare(conn: sqlite3.Connection, folder: str, why: str = "asked") -> int | None:
    """What the disk of *folder* has free beyond what is promised and its keep-free amount. For a
    move that only makes room on a fast disk, what waits for its room to be made is promised it:
    more would be evicted for it otherwise."""
    rooms = Rooms(conn, upgrade=why == "room")
    spare = rooms.left_on(folder)
    return None if spare is None else spare - read_eviction_config(conn).keep_free_gb * _GB


def _total(folder: str) -> int:
    return shutil.disk_usage(folder).total


def ready_on(disk: places.Disk) -> int:
    """What the disk keeps free for new titles, beyond its keep-free amount, where it does."""
    return rules.ready_room(_total(disk.path))


def why_not(conn: sqlite3.Connection, title: Title, from_disk: int, to_disk: int) -> str | None:
    """Why no move of the title can be queued now; None where one can."""
    return _looked_at(conn, title, from_disk, to_disk, "asked")[0]


def _looked_at(
    conn: sqlite3.Connection, title: Title, from_disk: int, to_disk: int, why: str
) -> tuple[str | None, list[Entry]]:
    """``why_not`` for a move made for *why*, and the files of the title."""
    kind, title_id, season = title
    if conn.execute(
        f"SELECT 1 FROM engine_moves WHERE kind = ? AND title_id = ? AND state IN {_ACTIVE}"  # nosec B608
        " AND (season IS NULL OR ? IS NULL OR season = ?)",
        (kind, title_id, season, season),
    ).fetchone():
        return "a move of it is queued already", []
    if claims.two_copies(conn, *title):
        return "it has two copies; try again once one is gone", []
    dest = _target_root(conn, title, to_disk)
    if dest is None or from_disk == to_disk:
        return "that disk does not take titles of its library", []
    try:
        files = _files_of(conn, title, from_disk, dest, _in_time(from_disk, title))
    except _Silent:
        return "the disk it is on does not answer; try again later", []
    if not files:
        return "nothing of it is on the disk it was to leave", []
    spare = _spare(conn, dest.path, why)
    if spare is None or spare < sum(f["size"] for f in files):
        return _NO_ROOM, files
    return None, files


def queue(
    conn: sqlite3.Connection, title: Title, from_disk: int, to_disk: int, why: str
) -> int | None:
    """Queue the move and return its id; None where ``why_not`` says no, or where, unless a
    person asks, the title could not be joined in Plex before. Where an emptying finds too little
    room, that is noted as a failed move, which tells the size of all that belongs to the title."""
    if why != "asked" and _not_joined(conn, title):
        return None
    refused, files = _looked_at(conn, title, from_disk, to_disk, why)
    if refused == _NO_ROOM and why == "emptying":
        _insert(conn, (title, from_disk, to_disk, why), files, "failed", "no_room")
    if refused is not None:
        return None
    return _insert(conn, (title, from_disk, to_disk, why), files, "queued", None)


def _insert(
    conn: sqlite3.Connection,
    of: tuple[Title, int, int, str],
    files: list[Entry],
    state: str,
    error: str | None,
) -> int | None:
    """Add a move *of* a title, from a disk to a disk, for a reason; its id."""
    title, from_disk, to_disk, why = of
    now = now_iso()
    with write_transaction(conn):
        made = conn.execute(
            "INSERT INTO engine_moves (kind, title_id, season, from_disk, to_disk, why, state,"
            " error, files, bytes_total, asked_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *title,
                from_disk,
                to_disk,
                why,
                state,
                error,
                json.dumps(files),
                sum(f["size"] for f in files),
                now,
                now,
            ),
        )
    return made.lastrowid


def _not_joined(conn: sqlite3.Connection, title: Title) -> bool:
    found = conn.execute(
        "SELECT 1 FROM engine_moves WHERE kind = ? AND title_id = ? AND season IS ?"
        " AND error = 'other_item' AND state = 'failed'",
        title,
    )
    return found.fetchone() is not None


# Moving older titles off the fastest disk.

#: In place of a move's id: none can be made until a title goes, for they lack only room.
_WAITS = -1


def plan_for_speed(conn: sqlite3.Connection) -> int | None:
    """Queue the one move that would make room on the fastest disks; None where none is wanted.
    A title goes to the next fastest disks. Where those would have to give up the room they keep
    ready, whichever is untouched longest, it or one of theirs, goes further down, so that the
    slowest disks get the oldest. Where nothing can make that room, the room they keep ready is
    used too, in the same order."""
    return _next_move(conn)


def waits_for_room(conn: sqlite3.Connection) -> bool:
    """Whether ``plan_for_speed`` finds no title that can move, and one that lacks only room, as
    the slower disks are full."""
    return _next_move(conn, only_ask=True) == _WAITS


def room_kept(conn: sqlite3.Connection) -> ready.Room | None:
    """The room the fast disks together keep ready for new titles; None where one does not
    answer."""
    kept, lacks = 0, {}
    fast = placing.fast_disks(conn)
    for disk in fast:
        spare = _spare(conn, disk.roots[0].path)
        if spare is None:
            return None
        gap = ready_on(disk)
        kept += gap
        lacks[disk.id] = gap - spare if spare < free_enough(gap) else 0
    wanted = bool(fast) and all(lacks[disk.id] for disk in rules.by_speed(fast)[0])
    return ready.Room(kept, sum(lacks.values()), wanted)


def held_back(conn: sqlite3.Connection) -> dict[int, int]:
    """What each disk, by its id, is to have free beyond its keep-free amount for an upgrade to
    cost no title, as one would go for the room it takes from what is new. The slower disks hold
    back what the fast ones lack, which moves down to them; and the fast ones the room they keep
    for new titles, but for what those below have beyond that."""
    kept, fast = room_kept(conn), placing.fast_disks(conn)
    if kept is None:
        return {}
    spare = {
        disk.id: max(_spare(conn, disk.roots[0].path, "room") or 0, 0)
        for disk in places.disks(conn, "in_use")
        if disk.shared and disk.roots
    }
    slower = sorted(spare.keys() - {disk.id for disk in fast}, key=spare.__getitem__, reverse=True)
    beyond, lacking = max(sum(spare[d] for d in slower) - kept.short, 0), kept.short
    held = {d.id: max(ready_on(d) - beyond, 0) for d in fast}
    for disk_id in slower:
        held[disk_id] = min(lacking, spare[disk_id])
        lacking -= held[disk_id]
    return held


def _all_there(conn: sqlite3.Connection) -> bool:
    """Whether every disk is in use, there and sound; one taken out is none any more."""
    amiss = conn.execute(
        "SELECT 1 FROM engine_disks WHERE state NOT IN ('gone', 'empty') AND"
        " (state != 'in_use' OR away_since IS NOT NULL OR bad_since IS NOT NULL)"
    ).fetchone()
    return amiss is None and not presence.away(conn)


def tiers(conn: sqlite3.Connection) -> list[list[places.Disk]]:
    """The disks titles move down by themselves, fastest first, those of much the same speed
    together; none where mediaman moves none."""
    if not auto_move_enabled():
        return []
    away = presence.away(conn)
    return rules.by_speed(
        d
        for d in places.disks(conn, "in_use")
        if d.shared
        and not d.bad
        and d.roots
        and _disk_state(conn, d.id) == "there"
        and d.roots[0].path not in away
    )


def _next_move(conn: sqlite3.Connection, *, only_ask: bool = False) -> int | None:
    """Queue the move and return its id. With *only_ask* none is queued: 0 stands for its id, and
    ``_WAITS`` says that a title is to go first."""
    groups = tiers(conn)
    if len(groups) < 2 or _a_move_is_going(conn):
        return None
    closed = presence.unwritable(conn)
    fastest, slower = groups[0], groups[1:]
    for disk in fastest:
        spare = _spare(conn, disk.roots[0].path)
        if spare is None or spare >= ready_on(disk):
            return None
    # Each title would fail anew every day on a disk mediaman may not write to.
    slower = [[d for d in g if not any(r.path in closed for r in d.roots)] for g in slower]
    spare_on = {d.id: _spare(conn, d.roots[0].path, "room") or 0 for group in slower for d in group}
    fast = {disk.id for disk in placing.fast_disks(conn)}
    last = [disk for group in slower for disk in group if disk.id not in fast]
    full = bool(fast and last) and all(spare_on[disk.id] < ready_on(disk) for disk in last)
    if full:
        # Which of them a title then goes to matters less than that it moves once.
        slower = [[disk for disk in group if disk.id in fast] for group in slower]
        slower = [*filter(None, slower), last]
    slower = [sorted(group, key=lambda d: spare_on[d.id], reverse=True) for group in slower]
    # Beyond the room each is to keep ready: none on the slowest, where no new title goes first.
    beyond = {
        d.id: spare_on[d.id] - (ready_on(d) if group is not slower[-1] else 0)
        for group in slower
        for d in group
    }
    slower = [group for group in slower if group]
    playing = playing_now(conn, lambda: ())
    titles = _untouched(conn, [d.id for group in groups for d in group])
    on = {
        group[0].id: [one for one in titles if one.disk_id in {d.id for d in group}]
        for group in (fastest, *slower)
    }

    @cache
    def may_move(one: _Untouched) -> bool:
        return (
            not playing.media_ids & one.items
            and not claims.held(conn, *one.title)
            and not claims.two_copies(conn, *one.title)
            and not _failed_lately(conn, one.title)
        )

    def older(one: _Untouched, group: list[places.Disk], stuck: set[Title]) -> Iterator[_Untouched]:
        """The titles on the disks of *group* that go before *one*, but for the *stuck* ones."""
        for other in on[group[0].id]:
            if other.touched >= one.touched:
                return
            if other.title not in stuck:
                yield other

    def finds_room(
        one: _Untouched, groups: list[list[places.Disk]], room: dict[int, int], stuck: set[Title]
    ) -> bool:
        """Whether a disk of *groups* has room for *one*, or would once the older titles there
        have moved on. Sizes come first: to ask whether a title may move takes far longer."""
        for number, group in enumerate(groups):
            below = sum(max(room[d.id], 0) for lower in groups[number + 1 :] for d in lower)
            for disk in group:
                short = one.size - room[disk.id]
                if short <= 0:
                    return True
                if short > below:
                    continue
                for other in older(one, group, stuck):
                    if other.disk_id == disk.id and other.size <= below and may_move(other):
                        short -= other.size
                        if short <= 0:
                            return True
        return False

    def move(one: _Untouched, disk: places.Disk) -> int | None:
        if not only_ask:
            return queue(conn, one.title, one.disk_id, disk.id, "room")
        refused, _ = _looked_at(conn, one.title, one.disk_id, disk.id, "room")
        return None if refused or _not_joined(conn, one.title) else 0

    def send(
        one: _Untouched, groups: list[list[places.Disk]], room: dict[int, int], stuck: set[Title]
    ) -> int | None:
        """Queue the move of *one* to the first of *groups* with *room* for it, or of an older
        title there that makes the room. *stuck* are the titles found to go nowhere."""
        if not finds_room(one, groups, room, stuck) or not may_move(one):
            return None
        for number, group in enumerate(groups):
            roomy = [disk for disk in group if room[disk.id] >= one.size]
            for disk in roomy:
                move_id = move(one, disk)
                if move_id is not None:
                    return move_id
            if roomy:
                continue
            takes = {d.id for d in group if _target_root(conn, one.title, d.id) is not None}
            for other in older(one, group, stuck):
                if other.disk_id in takes:
                    move_id = send(other, groups[number + 1 :], room, stuck)
                    if move_id is not None:
                        return move_id
                    stuck.add(other.title)
        return None

    def only_lacks_room(one: _Untouched) -> bool:
        return (
            may_move(one)
            and not _not_joined(conn, one.title)
            and any(
                _looked_at(conn, one.title, one.disk_id, disk.id, "room")[0] == _NO_ROOM
                for disk in last
            )
        )

    # By the room beyond what the disks keep ready, then by all there is.
    tries: list[tuple[dict[int, int], set[Title]]] = [(beyond, set()), (spare_on, set())]
    for one in on[fastest[0].id]:
        for room, stuck in tries:
            move_id = send(one, slower, room, stuck)
            if move_id is not None:
                return move_id
    if only_ask and full and _all_there(conn) and any(map(only_lacks_room, on[fastest[0].id])):
        return _WAITS
    return None


def _a_move_is_going(conn: sqlite3.Connection) -> bool:
    rows = conn.execute(f"SELECT * FROM engine_moves WHERE state IN {_ACTIVE}")  # nosec B608
    for row in rows.fetchall():
        move = _move(row)
        if all(_disk_state(conn, d) == "there" for d in (move.from_disk, move.to_disk)):
            return True
    return False


def _failed_lately(conn: sqlite3.Connection, title: Title) -> bool:
    since = (now_utc() - _AGAIN_AFTER).isoformat()
    # A side file that was left is no failure of its title.
    found = conn.execute(
        "SELECT 1 FROM engine_moves WHERE kind = ? AND title_id = ? AND season IS ?"  # nosec B608
        f" AND state = 'failed' AND (error IN {_IN_VAIN} OR updated_at > ?)"
        " AND NOT EXISTS (SELECT 1 FROM json_each(engine_moves.files)"
        " WHERE json_extract(value, '$.why') IS NOT NULL)",
        (*title, since),
    )
    return found.fetchone() is not None


class _Untouched(NamedTuple):
    touched: datetime
    title: Title
    disk_id: int
    size: int
    items: frozenset[str]


def _untouched(conn: sqlite3.Connection, disk_ids: list[int]) -> list[_Untouched]:
    """Each title of Plex with files on the disks, the longest untouched first, with the disk,
    the bytes there and Plex's items."""
    marks = ", ".join("?" * len(disk_ids))
    rows = conn.execute(
        "SELECT 'movie' AS kind, m.id AS title, NULL AS season, r.disk_id, f.size_bytes"  # nosec B608
        " FROM engine_movies m JOIN engine_movie_files f ON f.id = m.file_id"
        " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = f.id"
        f" JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id IN ({marks})"
        " UNION SELECT 'tv', e.series_id, e.season_number, r.disk_id, f.size_bytes"
        " FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
        " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = f.id"
        f" JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id IN ({marks})",
        (*disk_ids, *disk_ids),
    ).fetchall()
    sizes: dict[tuple[Title, int], int] = {}
    for row in rows:
        key = ((row["kind"], row["title"], row["season"]), row["disk_id"])
        sizes[key] = sizes.get(key, 0) + row["size_bytes"]
    listed: dict[Title, list[sqlite3.Row]] = {}
    for row in conn.execute(
        "SELECT 'movie' AS kind, t.id AS title, NULL AS season, m.id, m.added_at,"
        " m.last_watched_at FROM media_items m JOIN engine_movies t ON t.tmdb_id = m.tmdb_id"
        " WHERE m.media_type = 'movie'"
        " UNION ALL SELECT 'tv', t.id, m.season_number, m.id, m.added_at, m.last_watched_at"
        " FROM media_items m JOIN engine_series t ON t.tmdb_id = m.tmdb_id"
        " WHERE m.media_type != 'movie'"
    ):
        listed.setdefault((row["kind"], row["title"], row["season"]), []).append(row)
    found = []
    for (title, disk_id), size in sizes.items():
        items = listed.get(title, [])
        touched = [
            at
            for item in items
            for raw in (item["added_at"], item["last_watched_at"])
            if raw and (at := parse_iso_utc(raw)) is not None
        ]
        if touched:
            ids = frozenset(item["id"] for item in items)
            found.append(_Untouched(max(touched), title, disk_id, size, ids))
    return sorted(found, key=lambda one: (one.touched, one.title[1]))


# Disks.


def _disk_state(conn: sqlite3.Connection, disk_id: int) -> str:
    row = conn.execute(
        "SELECT state, away_since FROM engine_disks WHERE id = ?", (disk_id,)
    ).fetchone()
    if row is None or row["state"] == "gone":
        return "gone"
    return "away" if row["away_since"] else "there"


def _disk_is(conn: sqlite3.Connection, disk_id: int, root: places.Root | None) -> str:
    """``there``, ``away`` or ``gone``, looking at the folder *root* on the disk."""
    state = _disk_state(conn, disk_id)
    if (
        state == "there"
        and root is not None
        and (not os.path.isdir(root.path) or presence.root_away(conn, root))
    ):
        return "away"
    return state


def _root(conn: sqlite3.Connection, root_id: int) -> places.Root | None:
    row = conn.execute("SELECT * FROM engine_root_folders WHERE id = ?", (root_id,)).fetchone()
    if row is None:
        return None
    return places.Root(
        row["id"],
        row["path"],
        row["kind"],
        row["plex_library_id"],
        row["category"],
        row["plex_path"],
        row["disk_id"],
    )


def _ends(conn: sqlite3.Connection, move: _Move, end: str) -> tuple[str, str]:
    """Whether the disk the move's *end* ("src" or "root") is on is there, and that disk's name."""
    video = _videos(move.files)[0]
    disk_id = move.from_disk if end == "src" else move.to_disk
    return _disk_is(conn, disk_id, _root(conn, video[end])), end


# Running.


def run_one(
    conn: sqlite3.Connection,
    plex: PlexClient | None,
    *,
    stop: Callable[[], bool],
    read_sessions: ReadSessions,
) -> int | None:
    """Carry one move on as far as it goes now, after clearing away what ended moves left.
    *read_sessions* tells what Plex plays; where it raises, somebody counts as watching. The id of
    the move looked at last, None with none."""
    if plex is not None:
        _clear_ended(conn, plex)
    _clear_left(conn, stop)
    _drop_ended(conn)
    rows = conn.execute(
        f"SELECT * FROM engine_moves WHERE state IN {_ACTIVE}"  # nosec B608
        " ORDER BY state = 'queued', id"
    ).fetchall()
    last = None
    for row in rows:
        move = _move(row)
        last = move.id
        try:
            _carry(conn, plex, move.id, stop, read_sessions)
            if plex is not None:
                _clear_ended(conn, plex)
            return last
        except _Wait as wait:
            _set(conn, move.id, error=wait.why)
            # The day Plex has to list a copy does not run while it cannot.
            if wait.why in ("plex_silent", "plex_empties_trash"):
                for one in rows:
                    _set(conn, one["id"], updated_at=now_utc().isoformat())
            elif wait.why == "disk_away":
                _set(conn, move.id, updated_at=now_utc().isoformat())
            if wait.why in HOLDS_ALL:
                return last
        except _End as end:
            _finish(conn, move.id, end.state, end.error)
            if plex is not None:
                _clear_ended(conn, plex)
            return last
    return last


def _carry(
    conn: sqlite3.Connection,
    plex: PlexClient | None,
    move_id: int,
    stop: Callable[[], bool],
    read_sessions: ReadSessions,
) -> None:
    for _ in range(8):
        move = _load(conn, move_id)
        if move is None or move.state not in _ACTIVE or stop():
            return
        if plex is None:
            raise _Wait("plex_silent")
        try:
            if move.state == "queued":
                _claim(conn, plex, move)
            elif move.state == "copying":
                _copy(conn, move, stop)
            elif move.state == "copied":
                _await_plex(conn, plex, move, read_sessions)
            else:
                _delete_originals(conn, plex, move, stop, read_sessions)
        except PLEX_ERRORS as exc:
            logger.warning("moves.plex_silent move=%s error=%s", move_id, type(exc).__name__)
            raise _Wait("plex_silent") from exc


def _finish(conn: sqlite3.Connection, move_id: int, state: str, error: str) -> None:
    logger.warning("moves.%s move=%s error=%s", state, move_id, error)
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_moves SET state = ?, error = ?, updated_at = ?"
            " WHERE id = ? AND state IN ('queued', 'copying', 'copied')",
            (state, error, now_iso(), move_id),
        )


def _drop_ended(conn: sqlite3.Connection) -> None:
    """Drop the moves long over that owe nothing: each round reads every row. A title Plex would
    list as another one stays noted, as it would be so again."""
    before = (now_utc() - _DROPPED_AFTER).isoformat()
    with write_transaction(conn):
        conn.execute(
            "DELETE FROM engine_moves WHERE (state IN ('done', 'cancelled')"
            " OR (state = 'failed' AND error != 'other_item')) AND updated_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM json_each(engine_moves.files)"
            " WHERE json_extract(value, '$.made'))",
            (before,),
        )


def _claim(conn: sqlite3.Connection, plex: PlexClient, move: _Move) -> None:
    if conn.execute("SELECT 1 FROM engine_grabs WHERE state = 'importing'").fetchone():
        raise _Wait("importing")
    dest = _target_root(conn, move.title, move.to_disk)
    if dest is None:
        if _disk_state(conn, move.to_disk) == "away":
            raise _Wait("disk_away")
        raise _End("cancelled", "disk_gone")
    files = _files_of(conn, move.title, move.from_disk, dest)
    if not files:
        if _disk_state(conn, move.from_disk) == "away":
            raise _Wait("disk_away")
        raise _End("cancelled", "nothing_there")
    for end, disk_id in (("src", move.from_disk), ("root", move.to_disk)):
        root = _root(conn, _videos(files)[0][end])
        state = _disk_is(conn, disk_id, root)
        if state == "gone":
            raise _End("cancelled", "disk_gone")
        if state == "away":
            raise _Wait("disk_away")
    roots = configured_delete_roots()
    if not all(path_within_delete_roots(v["from"], roots) for v in _videos(files)):
        raise _End("failed", "no_leave")
    spare = _spare(conn, dest.path, move.why)
    if spare is None or spare < sum(f["size"] for f in files):
        if move.why != "asked":
            # It is chosen again where there is room, perhaps on another disk.
            raise _End("cancelled", "no_room")
        raise _Wait("no_room")
    if not plex.trash_stays():
        raise _Wait("plex_empties_trash")
    if not claims.take_move(conn, move.id):
        raise _Wait("title_busy")
    _set(conn, move.id, files=files, bytes_total=sum(f["size"] for f in files), bytes_done=0)


def _copy(conn: sqlite3.Connection, move: _Move, stop: Callable[[], bool]) -> None:
    for end in ("src", "root"):
        _must_be_there(conn, move, end)

    def stopped() -> bool:
        now = _load(conn, move.id)
        return stop() or now is None or now.state != "copying"

    files = move.files
    _sweep(conn, files)
    _take_in_new(conn, move)
    for entry in files:
        entry["part"] = not entry["done"]
    total = sum(f["size"] for f in files)
    # A wait noted before the copy began is over.
    _set(conn, move.id, files=files, bytes_total=total, error=None)
    # Videos last: one that is copied when its disk is lost then has its subtitles too.
    for entry in sorted(files, key=lambda f: f["file_id"] is not None):
        if entry["done"] or entry not in files:
            continue
        if stopped():
            return
        before = sum(f["size"] for f in files if f["done"])
        outcome = _copy_one(conn, move, entry, before, stopped)
        if isinstance(outcome, Failed):
            if outcome.failure is Failure.STOPPED:
                return
            faults.note(conn, entry["from" if outcome.side == "source" else "to"], outcome)
            for end in ("src", "root"):
                _must_be_there(conn, move, end)
            if entry["file_id"] is not None:
                if _why(outcome) == "unread" and _leave_video(conn, move, entry):
                    continue
            elif outcome.failure is not Failure.NO_ROOM:
                _leave_side(conn, move, entry, outcome)
                continue
            _copy_failed(conn, move, outcome)
        _set(conn, move.id, files=files, bytes_done=before + entry["size"])
    _step(conn, move.id, "copying", "copied")


def _sweep(conn: sqlite3.Connection, files: Sequence[Entry]) -> bool:
    """Remove what a copy that was cut off left where *files* go, nearly as large as its file.
    While something is imported, a young one may be the import's and stays: False then."""
    imports = conn.execute("SELECT 1 FROM engine_grabs WHERE state = 'importing'").fetchone()
    for folder in {os.path.dirname(f["to"]) for f in files}:
        with contextlib.suppress(OSError):
            sweep_temp(
                folder, time.time(), MIN_TEMP_AGE if imports else None, partial(note_removal, conn)
            )
    return imports is None


def _take_in_new(conn: sqlite3.Connection, move: _Move) -> list[Entry]:
    """List the side files that have come since."""
    listed = {f["from"] for f in move.files} | _left_behind(conn, move)
    videos = _videos(move.files)
    dest = _root(conn, videos[0]["root"])
    new = [] if dest is None else _sides(conn, move.title, videos, dest.path, listed)
    move.files.extend(new)
    return new


def _leave_video(conn: sqlite3.Connection, move: _Move, unread: Entry) -> bool:
    """Leave the video that cannot be read, with what carries its name, and note it as a failed
    move of its own; False where no video of the title would be left to move."""
    if len(_videos(move.files)) == 1:
        return False
    _split(conn, move, _with_theirs(move.files, [unread]), "failed", "unread")
    return True


def _leave_side(conn: sqlite3.Connection, move: _Move, side: Entry, why: Failed | str) -> None:
    """Go on without a side file, and note why it was left unless it is gone. A copy that was
    made of it stays, as the title's."""
    if isinstance(why, Failed) and why.failure is Failure.SOURCE_VANISHED:
        move.files.remove(side)
        return
    side.update(made=False, part=False, why=why if isinstance(why, str) else _why(why))
    _split(conn, move, [side], "failed", "unread")


def _split(
    conn: sqlite3.Connection, move: _Move, files: list[Entry], state: str, error: str | None
) -> None:
    """Take *files* out of the move, as a move of their own that stands at *state*."""
    stays = [f for f in move.files if f not in files]
    with write_transaction(conn):
        _insert(conn, (move.title, move.from_disk, move.to_disk, move.why), files, state, error)
        _set(conn, move.id, files=stays, bytes_total=sum(f["size"] for f in stays))
    move.files[:] = stays


def _copy_one(
    conn: sqlite3.Connection,
    move: _Move,
    entry: Entry,
    before: int,
    stopped: Callable[[], bool],
) -> Outcome:
    noted = 0

    def progress(done: int, total: int) -> None:
        nonlocal noted
        if done - noted >= _NOTE_EVERY or done >= total:
            noted = done
            _set(conn, move.id, bytes_done=before + done)

    try:
        stamp = file_stamp(entry["from"])
    except OSError as exc:
        return _not_begun(exc, "source")
    try:
        os.makedirs(os.path.dirname(entry["to"]), exist_ok=True)
    except OSError as exc:
        return _not_begun(exc, "target")
    outcome = copy_whole(entry["from"], entry["to"], progress=progress, stop=stopped)
    if not isinstance(outcome, Failed):
        try:
            # It may have grown since it was listed.
            size = os.lstat(entry["to"]).st_size
        except OSError as exc:
            return _not_begun(exc, "target")
        made = entry["made"] or outcome.how == "copied"
        entry.update(made=made, done=True, part=False, stamp=stamp, size=size)
    return outcome


def _not_begun(exc: OSError, side: Side) -> Failed:
    denied = exc.errno in (errno.EACCES, errno.EPERM)
    failure = Failure.PERMISSION_DENIED if denied else Failure.IO_ERROR
    return Failed(failure, str(exc), exc.errno, side)


def _why(failed: Failed) -> str:
    if failed.side == "source" and failed.errno == errno.EIO:
        return "unread"
    return _WHY_FAILED.get(failed.failure, "copy_failed")


def _copy_failed(conn: sqlite3.Connection, move: _Move, failed: Failed) -> None:
    if failed.failure is Failure.SOURCE_VANISHED:
        raise _End("cancelled", "file_changed")
    if (why := _why(failed)) != "copy_failed":
        raise _End("failed", why)
    (tries,) = conn.execute(
        "UPDATE engine_moves SET tries = tries + 1 WHERE id = ? RETURNING tries", (move.id,)
    ).fetchone()
    conn.commit()
    if tries >= _TRIES:
        raise _End("failed", "copy_failed")
    raise _Wait("copy_failed")


def _must_be_there(conn: sqlite3.Connection, move: _Move, end: str) -> None:
    """Wait while the disk is away; end the move where it is gone."""
    state, _ = _ends(conn, move, end)
    if state == "gone":
        raise _End("cancelled", "disk_gone")
    if state == "away":
        raise _Wait("disk_away")


# Plex's word, and the switch.


def _section(conn: sqlite3.Connection, video: Entry) -> str | None:
    root = _root(conn, video["root"])
    if root is None:
        return None
    if root.library:
        return root.library
    row = conn.execute(
        "SELECT plex_library_id FROM engine_library_settings WHERE root_folder_id = ?", (root.id,)
    ).fetchone()
    return None if row is None else str(row[0])


def _to_plex(conn: sqlite3.Connection, path: str) -> str:
    return plex_paths.ToPlex(lambda: conn).map(path)


def _note_for_plex(conn: sqlite3.Connection, videos: Sequence[Entry]) -> None:
    """Have Plex asked for the intros and credits of the copies, which are new files to it."""
    to_plex = plex_paths.ToPlex(lambda: conn)
    for video in videos:
        plex_credits.note(conn, to_plex, video["to"], now_utc())


def _keys_of(conn: sqlite3.Connection, video: Entry) -> list[str]:
    """Plex's keys for the film or the episodes in the file, by what a scan stored of it."""
    paths = {video["from"], video["to"]}
    keys: dict[str, None] = {}
    for row in conn.execute(
        "SELECT media_type, plex_rating_key, file_path, tracked_files, episode_keys FROM media_items"
    ):
        if row["media_type"] == "movie":
            tracked = {f.get("path") for f in json.loads(row["tracked_files"] or "[]")}
            if paths & (tracked | {row["file_path"]}):
                keys[str(row["plex_rating_key"])] = None
        else:
            for episode in json.loads(row["episode_keys"] or "[]"):
                if episode.get("path") in paths:
                    keys[str(episode["key"])] = None
    return list(keys)


def _shows(
    conn: sqlite3.Connection, plex: PlexClient, key: str, video: Entry, ends: Sequence[str]
) -> bool:
    """Whether Plex's item *key* has the file at each of the video's *ends* and reaches it."""
    there = {f.path for f in plex.files_of(key) if f.there}
    return {_to_plex(conn, video[end]) for end in ends} <= there


def _second_item(
    conn: sqlite3.Connection,
    plex: PlexClient,
    move: _Move,
    key: str,
    video: Entry,
    ends: Sequence[str],
) -> bool:
    """Where Plex has the copy as a title of its own, join it to *key*. True once *key* has the
    files at *ends*; raises where the two cannot be joined."""
    section = _section(conn, video)
    assert section is not None
    copy = _to_plex(conn, video["to"])
    # A file of two episodes is listed by both, and each is an item of its own.
    known = {key, *(k for v in _videos(move.files) for k in v["keys"])}
    others = [
        other
        for other, _ in plex.items_of_file(section, copy, shows=move.kind == "tv")
        if other not in known and {f.path for f in plex.files_of(other)} == {copy}
    ]
    if not others or plex.scanning(section):
        return False
    if len(others) == 1:
        try:
            plex.join(key, others[0])
        except PLEX_ERRORS as exc:
            logger.warning("moves.join_failed move=%s error=%s", move.id, type(exc).__name__)
        if _shows(conn, plex, key, video, ends):
            return True
    raise _End("failed", "other_item")


def _read_keys(
    conn: sqlite3.Connection, plex: PlexClient, move: _Move, video: Entry, end: str
) -> list[str]:
    """Plex's keys for what is in the video. Where Plex has none of those on record any more, as
    after it read a library anew, those of the file at its *end*."""
    keys: list[str] = video["keys"] or _keys_of(conn, video)
    section = _section(conn, video)
    if section is None or not keys or any(plex.files_of(key) for key in keys):
        return keys
    found = plex.items_of_file(section, _to_plex(conn, video[end]), shows=move.kind == "tv")
    return [key for key, _ in found] or keys


def _plex_has_the_copy(
    conn: sqlite3.Connection,
    plex: PlexClient,
    move: _Move,
    videos: Sequence[Entry],
    ends: Sequence[str],
) -> bool:
    """Whether every one of the *videos*' own items in Plex has the files at *ends*; asks for a
    scan of the copies' folders where not."""
    changed = False
    for video in videos:
        keys = _read_keys(conn, plex, move, video, ends[0])
        if keys != video["keys"]:
            video["keys"] = keys
            changed = True
    if changed:
        _set(conn, move.id, files=move.files)

    def lacking() -> list[Entry]:
        return [
            video
            for video in videos
            if not video["keys"]
            or not all(
                _shows(conn, plex, key, video, ends)
                or _second_item(conn, plex, move, key, video, ends)
                for key in video["keys"]
            )
        ]

    folders: dict[tuple[str, str], None] = {}
    for video in lacking():
        section = _section(conn, video)
        assert section is not None
        folders[section, os.path.dirname(video["to"])] = None
    if not folders:
        return True
    for section, folder in folders:
        if not plex.scanning(section):
            plex.scan(section, _to_plex(conn, folder))
    return not lacking()


def _watched(conn: sqlite3.Connection, move: _Move, read_sessions: ReadSessions) -> bool:
    """Whether somebody watches the title, or Plex cannot say."""
    keys = {key for video in _videos(move.files) for key in video["keys"]}
    paths = {f[end] for f in _videos(move.files) for end in ("from", "to")}
    items: set[str] = set()
    shows: set[str] = set()
    for row in conn.execute(
        "SELECT id, show_rating_key, plex_rating_key, file_path, tracked_files, episode_keys"
        " FROM media_items"
    ):
        tracked = {f.get("path") for f in json.loads(row["tracked_files"] or "[]")}
        episodes = {str(e["key"]) for e in json.loads(row["episode_keys"] or "[]")}
        if (tracked | {row["file_path"]}) & paths or keys & (episodes | {row["plex_rating_key"]}):
            items.add(row["id"])
            if row["show_rating_key"]:
                shows.add(row["show_rating_key"])
    playing = playing_now(conn, read_sessions)
    played = set(playing.own) | {s.rating_key for s in playing.sessions}
    return (
        not playing.readable
        or bool(items & playing.media_ids)
        or bool(shows & playing.show_keys)
        or bool(keys & played)
    )


def _await_plex(
    conn: sqlite3.Connection, plex: PlexClient, move: _Move, read_sessions: ReadSessions
) -> None:
    for end in ("src", "root"):
        _must_be_there(conn, move, end)
    videos = _videos(move.files)
    if not all(os.path.lexists(v["from"]) and _full(v) for v in videos):
        raise _End("cancelled", "file_changed")
    if not _plex_has_the_copy(conn, plex, move, videos, ("from", "to")):
        if _overdue(move):
            raise _End("failed", "unlisted")
        raise _Wait("waiting_for_plex")
    if _watched(conn, move, read_sessions):
        raise _Wait("watching")
    switch(conn, move.id)


def _overdue(move: _Move) -> bool:
    since = parse_iso_utc(move.updated_at)
    return since is not None and now_utc() - since > LISTED_WITHIN


def switch(conn: sqlite3.Connection, move_id: int) -> bool:
    """Make the copy the title, where the move stands at ``copied``. False where it does not."""
    with write_transaction(conn):
        move = _load(conn, move_id)
        if move is None or move.state != "copied":
            return False
        _take(conn, move, _videos(move.files))
        _step(conn, move.id, "copied", "switched")
        _set(conn, move.id, files=move.files)
    return True


def _take(conn: sqlite3.Connection, move: _Move, videos: Sequence[Entry]) -> None:
    """Make the copies of *videos* the title's files, as part of the caller's transaction: the
    engine's file rows, Plex's items as stored and, where all of the title is there, its home."""
    for video in videos:
        conn.execute(
            f"UPDATE {_FILES[move.kind]} SET root_folder_id = ?, folder = ? WHERE id = ?",  # nosec B608
            (video["root"], video["folder"], video["file_id"]),
        )
    _move_home(conn, move)
    loose = [f for f in _loose(move.files) if f["done"]]
    _repoint(conn, [*_with_theirs(move.files, videos), *loose], "from", "to")


def disk_gone(conn: sqlite3.Connection, disk_id: int) -> None:
    """End what moves have to do with a disk that is to count as gone, as part of the caller's
    transaction and before the titles let go of their files there. What was copied from it and
    compared is the title's from now on, and what may still be on the disk is its second copy. A
    title that had gone over to the disk is given back what is still where it was. What is on
    another disk that is away counts as there."""
    away = {d.id for d in places.disks(conn) if _disk_state(conn, d.id) == "away"}
    for row in conn.execute(
        "SELECT * FROM engine_moves WHERE from_disk = ? AND state NOT IN ('queued', 'done')",
        (disk_id,),
    ).fetchall():
        move = _move(row)
        active = move.state in _ACTIVE
        videos = _videos(move.files)
        if move.state != "switched":
            videos = [
                v
                for v in videos
                if v["done"]
                and (active or v["made"])
                and (move.to_disk in away or _full(v))
                and _lies_at(conn, move, v) == v["from"]
            ]
            if not videos:
                continue
            _take(conn, move, videos)
        for video in videos:
            parted.remember_copy(conn, _FILE_KIND[move.kind], video["file_id"], video["src"])
        _tell_plex_later(conn, videos)
        _note_for_plex(conn, videos)
        if active:
            _done(conn, move)
            continue
        for entry in [*_with_theirs(move.files, videos), *_loose(move.files)]:
            entry["made"] = False
        _set(conn, move.id, files=move.files)
    for row in conn.execute(
        "SELECT * FROM engine_moves WHERE to_disk = ? AND state = 'switched'", (disk_id,)
    ).fetchall():
        move = _move(row)
        there = [
            v for v in _videos(move.files) if move.from_disk in away or os.path.lexists(v["from"])
        ]
        if there:
            _give_back(conn, move, there, "copied")


def _tell_plex_later(conn: sqlite3.Connection, videos: Sequence[Entry]) -> None:
    """Have Plex asked to look at the copies, and its trash wait until it shows them."""
    from mediaman.domain.disks import trash

    for video in videos:
        section = _section(conn, video)
        if section is None:
            continue
        folder = _to_plex(conn, os.path.dirname(video["to"]))
        engine_state.add_scan(conn, section, folder, now_iso())
        for key in video["keys"] or _keys_of(conn, video):
            trash.expect(conn, section, key, video["to"])


def _lies_at(conn: sqlite3.Connection, move: _Move, video: Entry) -> str | None:
    """Where the engine has the file, while a film or episode has it, or let go of it and has no
    other; None where nothing needs it any more."""
    slots = "engine_movies" if move.kind == "movie" else "engine_episodes"
    row = conn.execute(
        "SELECT path FROM engine_file_places f WHERE f.kind = ? AND f.file_id = ? AND ("  # nosec B608
        f"EXISTS (SELECT 1 FROM {slots} s WHERE s.file_id = f.file_id) OR EXISTS (SELECT 1"
        f" FROM engine_parted_files p JOIN {slots} s ON s.id = p.slot_id"
        " WHERE p.kind = f.kind AND p.file_id = f.file_id AND s.file_id IS NULL))",
        (_FILE_KIND[move.kind], video["file_id"]),
    ).fetchone()
    return None if row is None else row["path"]


def _move_home(conn: sqlite3.Connection, move: _Move) -> None:
    """Make the disk the title is now on its home, where nothing of it is left elsewhere."""
    kind = move.kind
    title = "engine_movies" if kind == "movie" else "engine_series"
    slots = (
        "SELECT file_id FROM engine_movies WHERE id = ?"
        if kind == "movie"
        else "SELECT file_id FROM engine_episodes WHERE series_id = ?"
    )
    elsewhere = conn.execute(
        "SELECT 1 FROM engine_file_places p JOIN engine_root_folders r"  # nosec B608
        f" ON r.id = p.root_folder_id WHERE p.kind = ? AND r.disk_id IS NOT ? AND p.file_id IN ({slots})",
        (_FILE_KIND[kind], move.to_disk, move.title_id),
    ).fetchone()
    home = conn.execute(
        f"SELECT root_folder_id, path FROM {title} WHERE id = ?",  # nosec B608
        (move.title_id,),
    ).fetchone()
    if elsewhere or home is None or home["path"] is None:
        return
    video = _videos(move.files)[0]
    if home["root_folder_id"] != video["root"]:
        video["home"] = home["root_folder_id"]
        store.set_title_path(conn, _STORE_KIND[kind], move.title_id, video["root"], home["path"])


def _repoint(conn: sqlite3.Connection, files: Sequence[Entry], old: str, new: str) -> None:
    """Point the paths Plex's items are stored with from each file's *old* place to its *new*."""
    moved = {f[old]: f[new] for f in files}
    for row in conn.execute(
        "SELECT id, file_path, tracked_files, episode_keys FROM media_items"
    ).fetchall():
        tracked = json.loads(row["tracked_files"] or "[]")
        episodes = json.loads(row["episode_keys"] or "[]")
        if not any(f.get("path") in moved for f in (*tracked, *episodes)) and (
            row["file_path"] not in moved
        ):
            continue
        for one in (*tracked, *episodes):
            one["path"] = moved.get(one.get("path"), one.get("path"))
        file_path = moved.get(row["file_path"], row["file_path"])
        if file_path == row["file_path"]:
            file_path = _folder_after(file_path, moved, [f["path"] for f in tracked])
        conn.execute(
            "UPDATE media_items SET file_path = ?, tracked_files = ?, episode_keys = ?"
            " WHERE id = ?",
            (
                file_path,
                json.dumps(tracked) if row["tracked_files"] is not None else None,
                json.dumps(episodes) if row["episode_keys"] is not None else None,
                row["id"],
            ),
        )


def _folder_after(folder: str, moved: dict[str, str], tracked: list[str]) -> str:
    """Where the *folder* a season is listed by is now: it follows once none of its *tracked*
    files is left behind."""
    for before, after in moved.items():
        inside = before[len(folder) :]
        if before.startswith(folder + "/") and after.endswith(inside):
            found = after[: -len(inside)]
            if all(path.startswith(found + "/") for path in tracked):
                return found
    return folder


def _give_back(
    conn: sqlite3.Connection,
    move: _Move,
    videos: list[Entry],
    state: str,
    error: str | None = None,
) -> None:
    """Make the originals of *videos* the title's files again, with the move standing at *state*:
    this one where it has no other video, else a new one of theirs alone."""
    with write_transaction(conn):
        whole = len(videos) == len(_videos(move.files))
        if whole:
            if not _step(conn, move.id, "switched", state):
                return
            conn.execute(
                "UPDATE engine_moves SET error = ? WHERE id = ?",
                (error, move.id),
            )
            theirs = move.files
        else:
            theirs = _with_theirs(move.files, videos)
            _split(conn, move, theirs, state, error)
        for video in videos:
            conn.execute(
                f"UPDATE {_FILES[move.kind]} SET root_folder_id = ? WHERE id = ?",  # nosec B608
                (video["src"], video["file_id"]),
            )
        _repoint(conn, theirs, "to", "from")
        if not whole:
            return
        if "home" in videos[0]:
            table = "engine_movies" if move.kind == "movie" else "engine_series"
            (path,) = conn.execute(
                f"SELECT path FROM {table} WHERE id = ?",  # nosec B608
                (move.title_id,),
            ).fetchone()
            store.set_title_path(
                conn, _STORE_KIND[move.kind], move.title_id, videos[0].pop("home"), path
            )
        _set(conn, move.id, files=move.files)


# The originals.


def _full(entry: Entry) -> bool:
    """Whether the copy is there at its full size."""
    try:
        return bool(os.lstat(entry["to"]).st_size == entry["size"])
    except OSError:
        return False


def _delete_originals(
    conn: sqlite3.Connection,
    plex: PlexClient,
    move: _Move,
    stop: Callable[[], bool],
    read_sessions: ReadSessions,
) -> None:
    """Delete what is left of the originals and end the move. Those that are not to go, or cannot
    for a day, are given back to the title. Off a disk that is being emptied the title stays with
    its copy, and what cannot be deleted is noted as left there."""
    if _ends(conn, move, "src")[0] != "there":
        raise _Wait("disk_away")

    def still_there() -> list[Entry]:
        return [v for v in _videos(move.files) if os.path.lexists(v["from"])]

    left = still_there()
    target_there = _ends(conn, move, "root")[0] == "there"
    if left and not target_there:
        _give_back(conn, move, left, "copied")
        return
    if target_there:
        try:
            changed = _delete_whole(conn, plex, move, left, stop, read_sessions)
        except _End as end:
            _give_back(conn, move, left, end.state, end.error)
            return
        except _Wait as wait:
            keeps = wait.why != "waiting_for_plex" and _being_emptied(conn, move)
            # A disk that lets nothing be deleted, as a failing one, is not waited for.
            in_vain = keeps and not all(parted.may_delete(v["from"]) for v in left)
            if wait.why not in _MAY_STAY or not (_overdue(move) or in_vain):
                raise
            if not keeps and (left := still_there()):
                error = "unlisted" if wait.why == "waiting_for_plex" else wait.why
                _give_back(conn, move, left, "failed", error)
                return
        else:
            if changed:
                _give_back(conn, move, changed, "failed", "file_changed")
                return
    _tidy_and_scan(conn, plex, move)
    with write_transaction(conn):
        if _being_emptied(conn, move):
            _note_left(conn, move)
        _note_for_plex(conn, _videos(move.files))
        _done(conn, move)


def _being_emptied(conn: sqlite3.Connection, move: _Move) -> bool:
    row = conn.execute("SELECT state FROM engine_disks WHERE id = ?", (move.from_disk,)).fetchone()
    return move.why == "emptying" or row["state"] == "emptying"


def _note_left(conn: sqlite3.Connection, move: _Move) -> None:
    """Note the originals that are still there as a failed move of their own, and have the title
    remember its old files, which go once they can be deleted."""
    left = [f for f in move.files if _size(f["from"]) is not None]
    if not left:
        return
    for video in _videos(left):
        parted.remember_copy(
            conn, _FILE_KIND[move.kind], video["file_id"], video["src"], parted.LEFT
        )
    noted = [{**f, "made": False, "part": False, "why": "delete_failed"} for f in left]
    of = (move.title, move.from_disk, move.to_disk, "emptying")
    _insert(conn, of, noted, "failed", "unread")


def _clear_left(conn: sqlite3.Connection, stop: Callable[[], bool]) -> None:
    """Delete the side files that were left on an emptied disk once they can be, and the videos
    left with them have gone: each that is as it was, and whose copy is whole."""
    rows = conn.execute(
        "SELECT * FROM engine_moves WHERE why = 'emptying' AND state = 'failed'"
        " AND error = 'unread' AND files LIKE '%\"why\": \"delete_failed\"%'"
    ).fetchall()
    for move in map(_move, rows):
        left = [
            f for f in move.files if f.get("why") == "delete_failed" and os.path.lexists(f["from"])
        ]
        if not left or _videos(left) or not all(parted.may_delete(f["from"]) for f in left):
            continue
        if any(_disk_state(conn, d) != "there" for d in (move.from_disk, move.to_disk)):
            continue
        whole = [f for f in left if _full(f)]
        try:
            stay = _changed(conn, move, whole, stop)
        except _Wait:
            continue
        going = [f["from"] for f in whole if f not in stay]
        for side in left:
            if side["from"] not in going:
                side["why"] = "old_copy"
        _set(conn, move.id, files=move.files)
        protected = {f[end] for f in move.files for end in ("from", "to")} - set(going)
        try:
            delete_tracked_files(
                [{"path": path} for path in going],
                allowed_roots=configured_delete_roots(),
                protected_paths=protected | fetch_others_paths(conn, going, []),
                note=partial(note_removal, conn),
            )
        except DeletionRefused as exc:
            logger.warning("moves.not_cleared move=%s: %s", move.id, exc)
        _tidy(going, _root_paths(conn))


def _delete_whole(
    conn: sqlite3.Connection,
    plex: PlexClient,
    move: _Move,
    left: list[Entry],
    stop: Callable[[], bool],
    read_sessions: ReadSessions,
) -> list[Entry]:
    """Delete the originals *left*, and the side files whose copies are whole; or none of them,
    where some of *left* and their copies are no longer the same: those are returned."""
    if changed := [v for v in left if not _full(v)]:
        return changed
    if left:
        _copy_new_sides(conn, move, stop)
    sides = [
        f
        for f in move.files
        if f["file_id"] is None and f["done"] and os.path.lexists(f["from"]) and _full(f)
    ]
    if not left and not sides:
        return []
    if not plex.trash_stays():
        raise _Wait("plex_empties_trash")
    if not _plex_has_the_copy(conn, plex, move, left, ("to",)):
        raise _Wait("waiting_for_plex")
    changed = _changed(conn, move, [*left, *sides], stop)
    if videos := _videos(changed):
        return videos
    if _watched(conn, move, read_sessions):
        raise _Wait("watching")
    sides = [f for f in sides if f not in changed]
    for side in changed:
        _leave_side(conn, move, side, "file_changed")
    _delete(conn, move, left, sides)
    return []


def _copy_new_sides(conn: sqlite3.Connection, move: _Move, stop: Callable[[], bool]) -> None:
    """Copy the side files that came since the title was copied."""
    for entry in _take_in_new(conn, move):
        outcome = _copy_one(conn, move, entry, 0, stop)
        if not isinstance(outcome, Failed):
            continue
        if outcome.failure is Failure.STOPPED:
            raise _Wait("copy_failed")
        if any(_ends(conn, move, end)[0] != "there" for end in ("src", "root")):
            raise _Wait("disk_away")
        _leave_side(conn, move, entry, outcome)
    _set(conn, move.id, files=move.files)


def _changed(
    conn: sqlite3.Connection, move: _Move, videos: list[Entry], stop: Callable[[], bool]
) -> list[Entry]:
    """Those whose original is not what was copied: each not as it was is compared again. A side
    file that cannot be compared counts as one of them."""
    found = []
    for video in videos:
        side = video["file_id"] is None
        try:
            if same_file(file_stamp(video["from"]), video.get("stamp")):
                continue
            outcome = copy_whole(video["from"], video["to"], progress=lambda a, b: None, stop=stop)
            if not isinstance(outcome, Failed):
                video["stamp"] = file_stamp(video["from"])
                _set(conn, move.id, files=move.files)
                continue
        except OSError:
            if not side:
                raise
            found.append(video)
            continue
        if outcome.failure is Failure.TARGET_EXISTS or (
            side and outcome.failure is not Failure.STOPPED
        ):
            found.append(video)
        else:
            raise _Wait("copy_failed")
    return found


def _delete(conn: sqlite3.Connection, move: _Move, videos: list[Entry], sides: list[Entry]) -> None:
    """Delete the originals; a side file that cannot be is left."""
    froms = [f["from"] for f in (*videos, *sides)]
    keys = {key for video in videos for key in video.get("keys", ())}
    ours = [
        row["id"]
        for row in conn.execute("SELECT id, plex_rating_key, episode_keys FROM media_items")
        if keys
        & {
            str(row["plex_rating_key"]),
            *(str(e["key"]) for e in json.loads(row["episode_keys"] or "[]")),
        }
    ]
    protected = {f["to"] for f in move.files} | fetch_others_paths(conn, froms, ours)
    # What is not to go here would be taken for what goes with a video.
    protected |= _left_behind(conn, move) | ({f["from"] for f in move.files} - set(froms))

    def standing(entries: list[Entry]) -> list[Entry]:
        """Delete the originals of *entries*; those that are still there."""
        result = delete_tracked_files(
            [{"path": entry["from"]} for entry in entries],
            allowed_roots=configured_delete_roots(),
            protected_paths=protected,
            note=partial(note_removal, conn),
            stamps={entry["from"]: entry.get("stamp") for entry in entries},
        )
        failed = {path for path, _ in result.failed}
        if failed:
            logger.warning("moves.delete_unfinished move=%s failed=%r", move.id, result.failed)
        return [
            entry
            for entry in entries
            if os.path.normpath(entry["from"]) in failed or os.path.lexists(entry["from"])
        ]

    # The side files after, so that a video that cannot go is not left without them.
    try:
        if standing(videos):
            raise _Wait("delete_failed")
    except DeletionRefused as exc:
        logger.warning("moves.delete_refused move=%s: %s", move.id, exc)
        raise _Wait("no_leave") from exc
    try:
        stuck = standing(sides)
    except DeletionRefused as exc:
        logger.warning("moves.delete_refused move=%s: %s", move.id, exc)
        stuck = sides
    if stuck and _ends(conn, move, "src")[0] != "there":
        raise _Wait("disk_away")
    for side in stuck:
        _leave_side(conn, move, side, "delete_failed")


def _tidy(paths: Sequence[str], roots: Sequence[str]) -> None:
    """Remove the folders left empty above *paths*, never one of *roots*."""
    for folder in {os.path.dirname(path) for path in paths}:
        while folder not in roots and any(folder.startswith(r + os.sep) for r in roots):
            try:
                _drop_the_systems(folder)
                os.rmdir(folder)
            except OSError:
                break
            folder = os.path.dirname(folder)


def _drop_the_systems(folder: str) -> None:
    """Remove what the system left in *folder* where nothing else is in it."""
    with os.scandir(folder) as entries:
        found = list(entries)
    if not all(_OF_SYSTEM.fullmatch(entry.name) for entry in found):
        return
    for entry in found:
        if not entry.is_dir(follow_symlinks=False):
            os.unlink(entry.path)
        elif entry.name.lower() == "@eadir":
            shutil.rmtree(entry.path)


def _root_paths(conn: sqlite3.Connection) -> list[str]:
    return [os.path.normpath(r[0]) for r in conn.execute("SELECT path FROM engine_root_folders")]


def _tidy_and_scan(conn: sqlite3.Connection, plex: PlexClient, move: _Move) -> None:
    """Have Plex look at the folders the originals left, and note what it is to show."""
    # Imported here: it is told of moves, and reads through what leads back here.
    from mediaman.domain.disks import trash

    _tidy([f["from"] for f in move.files], _root_paths(conn))
    folders: dict[tuple[str, str], None] = {}
    for video in _videos(move.files):
        root = _root(conn, video["src"])
        section = _section(conn, video)
        if root is None or section is None:
            continue
        folders[section, os.path.join(root.path, video["folder"])] = None
    for section, folder in folders:
        plex.scan(section, _to_plex(conn, folder))
    for video in _videos(move.files):
        section = _section(conn, video)
        if section is not None:
            for key in video["keys"]:
                trash.expect(conn, section, key, video["to"])


def _done(conn: sqlite3.Connection, move: _Move) -> None:
    # Nothing is made any more: a file put at these paths later is nobody's copy.
    for entry in move.files:
        entry["made"] = False
    with write_transaction(conn):
        _step(conn, move.id, move.state, "done")
        _set(conn, move.id, files=move.files, bytes_done=sum(f["size"] for f in move.files))


# Clearing away.


def _clear_ended(conn: sqlite3.Connection, plex: PlexClient) -> None:
    """Settle the copies made by moves that failed or were cancelled, and what one that was cut
    off left, once neither disk is away."""
    rows = conn.execute(
        "SELECT * FROM engine_moves WHERE state IN ('failed', 'cancelled')"
        " AND (files LIKE ? OR files LIKE ?)",
        ('%"made": true%', '%"part": true%'),
    ).fetchall()
    for move in map(_move, rows):
        try:
            if (
                _ends(conn, move, "root")[0] == "there"
                and _ends(conn, move, "src")[0] != "away"
                and plex.trash_stays()
            ):
                _clear(conn, plex, move)
        except (OSError, *PLEX_ERRORS) as exc:
            logger.warning("moves.not_cleared move=%s error=%s", move.id, type(exc).__name__)


def _whole(conn: sqlite3.Connection, move: _Move, entry: Entry) -> bool:
    """Whether the original is there; one cut down to nothing, or that the disk cannot tell of,
    is not."""
    if _disk_state(conn, move.from_disk) == "gone":
        return False
    size = _size(entry["from"])
    return size is not None and (size > 0 or entry["size"] == 0)


def _clear(conn: sqlite3.Connection, plex: PlexClient, move: _Move) -> None:
    """Delete each copy whose original is there and whole, or that nothing needs any more; one
    whose original is lost becomes the title's."""
    parts = [f for f in move.files if f.get("part")]
    if parts and _sweep(conn, parts):
        for entry in parts:
            entry["part"] = False
    titles = {row[0] for row in conn.execute("SELECT path FROM engine_file_places")}
    videos = _videos(move.files)
    lies = {v["to"]: _lies_at(conn, move, v) for v in videos}
    lost = [
        v
        for v in videos
        if v["made"]
        and v["to"] not in titles
        and lies[v["to"]] == v["from"]
        and not _whole(conn, move, v)
    ]
    taken = [v for v in lost if _full(v)]
    if taken:
        with write_transaction(conn):
            if claims.held(conn, *move.title):
                return
            _take(conn, move, taken)
            _note_for_plex(conn, taken)
    stay = [*lost, *(v for v in videos if v["to"] in titles)]
    kept = _with_theirs(move.files, stay)
    if all(v in stay for v in videos):
        kept = move.files
    elif any(lies.values()):
        kept += [f for f in move.files if f["file_id"] is None and not _whole(conn, move, f)]
    made = {f["to"] for f in move.files if f["made"] and f not in kept}
    if made and not _delete_copies(conn, move, made):
        return
    for entry in move.files:
        entry["made"] = False
    _set(conn, move.id, files=move.files)
    _tidy([*made, *(f["to"] for f in parts)], _root_paths(conn))
    from mediaman.domain.disks import trash

    for video in videos:
        section = _section(conn, video)
        if section is None or (video["to"] not in made and video not in taken):
            continue
        plex.scan(section, _to_plex(conn, os.path.dirname(video["to"])))
        if video["to"] in made:
            for key in video["keys"]:
                trash.expect(conn, section, key, video["from"])
    if taken:
        _tidy_and_scan(conn, plex, move._replace(files=_with_theirs(move.files, taken)))


def _delete_copies(conn: sqlite3.Connection, move: _Move, made: set[str]) -> bool:
    # Only what this move wrote goes: whatever else lies beside it stays.
    others = set()
    for folder in {os.path.dirname(path) for path in made}:
        with contextlib.suppress(FileNotFoundError):
            others |= {os.path.join(folder, name) for name in os.listdir(folder)}
    try:
        delete_tracked_files(
            [{"path": path} for path in sorted(made)],
            allowed_roots=configured_delete_roots(),
            protected_paths=others - made,
            note=partial(note_removal, conn),
        )
    except DeletionRefused as exc:
        logger.warning("moves.not_cleared move=%s: %s", move.id, exc)
        return False
    return not any(os.path.lexists(path) for path in made)
