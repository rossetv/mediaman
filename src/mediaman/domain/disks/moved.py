"""Which folder a library has: whether one can be its own, and where one is that a person renamed
or moved, and pointed Plex at.

A folder is followed only where it is missing here and Plex lists it no more: of a disk that is
only unplugged, Plex goes on listing the folder. Of a library with several folders, one is followed
only on its own disk. The root folder keeps its row and gets the new path, so each title is found
again with its file, and nothing is downloaded.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from mediaman.domain.disks.adding import _on_mount, _under
from mediaman.domain.engine import config_store, quality_files
from mediaman.domain.engine.importing.plex_scan import PLEX_ERRORS
from mediaman.domain.engine.library import on_disk, places, plex_folders, plex_paths, presence
from mediaman.domain.setup.plex_server import store_setting
from mediaman.platform.db import write_transaction
from mediaman.shared.settings_reader import get_setting

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

# How many of the library's files are looked for in the new folder: one found is enough.
_LOOKED_FOR = 200
#: What a person is told who had a missing folder looked for, of ``{folder}``.
STILL_MISSING = (
    "mediaman still can’t find {folder}. If you renamed or moved it, choose the new folder in"
    " Plex, then look again."
)
_OWN = "Choose the folder that holds only this library."


# === Whether a folder can be a library's ===


def why_not(
    conn: sqlite3.Connection,
    library: str,
    kind: str,
    folder: str,
    listed: Mapping[str, Iterable[str]],
    *,
    root_id: int | None = None,
) -> str | None:
    """Why *folder* cannot be the one of the *library* of titles of *kind*, for a person; None
    where it can. *listed* are the folders Plex has each library in, *root_id* the root folder it
    would take the place of. Reads disks."""
    for row in conn.execute("SELECT id, path, kind FROM engine_root_folders ORDER BY id"):
        if row["id"] == root_id:
            continue
        if row["path"] == folder:
            if (row["kind"] == "movie") == (kind == "movie"):
                return None
            holds = "films" if row["kind"] == "movie" else "shows"
            return f"{folder} is the folder of a library of {holds}. {_OWN}"
        if plex_folders.overlap(folder, row["path"]):
            lies = "is inside" if plex_folders.under(folder, [row["path"]]) else "holds"
            return f"{folder} {lies} {row['path']}, the folder of another library. {_OWN}"
    names = {
        lib: {name for f in folders if (name := f.replace("\\", "/").rstrip("/").split("/")[-1])}
        for lib, folders in listed.items()
    }
    mine = {name.casefold() for name in names.get(library, ())}
    # One of the name Plex has for it is taken at that, whatever is in it.
    called = os.path.basename(folder).casefold()
    if called in mine:
        return None
    every = sorted({name for theirs in names.values() for name in theirs})
    if called in {name.casefold() for name in every}:
        return f"{folder} looks like the folder of another library in Plex. {_OWN}"
    inside = [os.path.join(folder, name) for name in every]
    found = on_disk.look_at_all(inside, os.path.isdir, on_disk.SAVE_SECONDS)
    held = next((path for path in inside if found.get(path)), None)
    return None if held is None else f"{folder} holds {held}, the folder of one library. {_OWN}"


def offered(
    conn: sqlite3.Connection,
    libraries: Sequence[tuple[str, str | None, str | None, list[str]]],
    listed: Mapping[str, Iterable[str]],
) -> dict[str, tuple[str | None, str | None]]:
    """``quality_files.guesses``, without a folder that cannot be the library's: one typed for it
    that cannot gives way to the one Plex has."""
    out = quality_files.guesses(conn, libraries)

    def refused(library: str) -> bool:
        kind, folder = out[library]
        return bool(kind and folder and why_not(conn, library, kind, folder, listed))

    again = [library for library in libraries if refused(library[0])]
    if again:
        out |= quality_files.guesses(conn, again, kept=False)
    return out | {lib[0]: (out[lib[0]][0], None) for lib in again if refused(lib[0])}


def forget_typed(
    conn: sqlite3.Connection, library: str, kind: str, listed: Mapping[str, Iterable[str]]
) -> None:
    """Have the *library*, which was just given its folder, no longer be looked for in one that was
    typed for it before and cannot be its own."""
    thresholds, entry, typed = _typed(conn, library)
    folder = conn.execute(
        "SELECT r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id WHERE l.plex_library_id = ?",
        (library,),
    ).fetchone()
    if not typed or folder is None or not why_not(conn, library, kind, typed, listed):
        return
    entry["path"] = folder["path"]
    with write_transaction(conn):
        store_setting(conn, "disk_thresholds", json.dumps(thresholds))


def _typed(conn: sqlite3.Connection, library: str) -> tuple[Any, dict[str, Any], str]:
    """The setting that holds the folder typed for each library, the *library*'s part of it, and
    the folder, "" for none."""
    thresholds: Any = get_setting(conn, "disk_thresholds", default={})
    entry = thresholds.get(library) if isinstance(thresholds, dict) else None
    if not isinstance(entry, dict):
        return thresholds, {}, ""
    typed = str(entry.get("path") or "").strip()
    return thresholds, entry, os.path.normpath(typed) if typed else ""


# === One that is missing ===


def missing(paths: Iterable[str]) -> set[str]:
    """Those of *paths* that are not there; not one that is closed or whose disk is silent."""
    looks = on_disk.look_at_all(paths, presence.look, on_disk.SAVE_SECONDS)
    return {path for path, look in looks.items() if look is not None and look.missing}


def lost(conn: sqlite3.Connection) -> set[str]:
    """The library folders that are missing from a disk that is there."""
    away = set(presence.disconnected(conn))
    found = set()
    for disk in places.disks(conn, "in_use", "emptying"):
        gone = missing(root.path for root in disk.roots if root.path in away)
        if gone and (any(r.path not in away for r in disk.roots) or _holds_more(disk)):
            found |= gone
    return found


def _holds_more(disk: places.Disk) -> bool:
    """Whether the disk holds anything beside its library folders, as the mount point it leaves
    does not."""
    own = {root.path for root in disk.roots}
    if disk.path in own:
        return False

    def read(folder: str) -> bool:
        with os.scandir(folder) as entries:
            return any(not e.name.startswith(".") and e.path not in own for e in entries)

    return bool(on_disk.look_at_all([disk.path], read, on_disk.SAVE_SECONDS).get(disk.path))


def follow(
    conn: sqlite3.Connection, library: str, listed: Iterable[str], *, asked: bool = False
) -> bool:
    """Take a folder Plex has the *library* in now, one of *listed*, for one of its own that is
    missing; whether one was. It has to hold a file mediaman knows of that folder, or its marker.
    Where a person *asked*, Plex's word alone will do for a library's only folder. To be called
    outside a write transaction."""
    own = _own_folders(conn, library)
    folders = [os.path.normpath(f) for f in plex_folders.posix(listed)]
    left = [
        root
        for root in own.roots
        if not _names(conn, root) & {*folders, *_listed_elsewhere(conn, library, root)}
    ]
    if not left:
        return False
    away = presence.disconnected(conn)
    return any(
        _follow_one(conn, library, root, folders, alone=own.alone, asked=asked)
        for root in left
        if root.path in away
    )


def _follow_one(
    conn: sqlite3.Connection,
    library: str,
    own: places.Root,
    folders: list[str],
    *,
    alone: bool,
    asked: bool,
) -> bool:
    taken = {row["path"] for row in conn.execute("SELECT path FROM engine_root_folders")}
    disk = None if own.disk_id is None else places.disk(conn, own.disk_id)
    for theirs in folders:
        new = quality_files.guesses(conn, [(library, None, None, [theirs])], kept=False)[library][1]
        if new is None or new in taken:
            continue
        if not alone and (disk is None or not _on_mount(new, [disk.path])):
            continue
        if why_not(conn, library, own.kind, new, {library: folders}, root_id=own.id):
            continue
        if _is_it(conn, own, new, on_its_word=alone and asked and new == theirs):
            _take(conn, library, own, new, theirs)
            logger.info("disks.library_folder_moved library=%r", library)
            return True
    return False


def look_again(conn: sqlite3.Connection, root_id: int, listed: Mapping[str, Iterable[str]]) -> bool:
    """``follow``, as asked, for the libraries that have the root folder; *listed* are the folders
    Plex has each library in now. Whether it was found."""
    row = conn.execute("SELECT path FROM engine_root_folders WHERE id = ?", (root_id,)).fetchone()
    rows = conn.execute(
        "SELECT plex_library_id AS library FROM engine_library_settings WHERE root_folder_id = ?1"
        " UNION SELECT plex_library_id FROM engine_root_folders"
        " WHERE id = ?1 AND plex_library_id IS NOT NULL",
        (root_id,),
    ).fetchall()
    # Another folder of the library may be the one that is found first.
    for library in [r["library"] for r in rows]:
        while follow(conn, library, listed.get(library, ()), asked=True):
            now = conn.execute("SELECT path FROM engine_root_folders WHERE id = ?", (root_id,))
            if now.fetchone()["path"] != row["path"]:
                return True
    return False


def follow_plex(conn: sqlite3.Connection, library: str, plex: PlexClient | None) -> bool:
    """``follow``, as asked, by what *plex* lists now."""
    if plex is None or not _own_folders(conn, library).roots:  # Plex need not be asked
        return False
    try:
        listed = plex.folders(library)
    except PLEX_ERRORS:
        logger.warning("disks.plex_folders_unread library=%r", library, exc_info=True)
        return False
    return follow(conn, library, listed, asked=True)


class _Own(NamedTuple):
    #: The folders that may be followed.
    roots: list[places.Root]
    #: Whether the library has no other folder.
    alone: bool


def _own_folders(conn: sqlite3.Connection, library: str) -> _Own:
    settings = config_store.get_library_settings(conn, library)
    own = None if settings is None else settings["root_folder_id"]
    rows = conn.execute(
        "SELECT r.*, d.state FROM engine_root_folders r LEFT JOIN engine_disks d"
        " ON d.id = r.disk_id WHERE r.id = ? OR r.plex_library_id = ? ORDER BY r.id",
        (own, library),
    ).fetchall()
    if len(rows) == 1:
        return _Own([places._root(r) for r in rows if r["id"] == own], True)
    # Plex is left without the folders of a disk that is empty or gone.
    return _Own([places._root(r) for r in rows if r["state"] in ("in_use", "emptying")], False)


def _names(conn: sqlite3.Connection, own: places.Root) -> set[str]:
    """What Plex may call the library's own folder."""
    found = {
        theirs
        for decision in plex_paths.decided(conn).values()
        for theirs, mine in decision.rules
        if mine == own.path
    }
    return found | {own.path, *plex_folders.posix([own.plex_path or ""])}


def _listed_elsewhere(conn: sqlite3.Connection, library: str, own: places.Root) -> set[str]:
    """What Plex lists for the other libraries that have the same folder."""
    known = plex_paths.locations(conn)
    sharing = {
        s["plex_library_id"]
        for s in config_store.list_library_settings(conn)
        if s["root_folder_id"] == own.id and s["plex_library_id"] != library
    }
    return {f for other in sharing for f in plex_folders.posix(known.get(other, []))}


def _is_it(conn: sqlite3.Connection, own: places.Root, new: str, *, on_its_word: bool) -> bool:
    files = [
        os.path.join(row["folder"], row["relative_path"])
        for row in conn.execute(
            "SELECT folder, relative_path FROM engine_file_places WHERE root = ? LIMIT ?",
            (own.path, _LOOKED_FOR),
        )
    ]

    def read(folder: str) -> tuple[presence.Look, bool]:
        found = any(os.path.isfile(os.path.join(folder, file)) for file in files)
        return presence.look(folder), found

    # One that is closed to mediaman, or does not answer, is left out.
    seen = on_disk.look_at_all([new], read, on_disk.SAVE_SECONDS).get(new)
    if seen is None:
        return False
    look, found = seen
    if look.mark and look.mark == presence.mark_of(conn, own.path):
        return True
    return look.holds and (found or not files or on_its_word)


def _take(conn: sqlite3.Connection, library: str, own: places.Root, new: str, theirs: str) -> None:
    disk = None if own.disk_id is None else places.disk(conn, own.disk_id)
    disk_id, path = _disk_for(conn, own, disk, new)
    thresholds, entry, typed = _typed(conn, library)
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_root_folders SET path = ?, disk_id = ?,"
            " plex_path = CASE WHEN plex_path IS NULL THEN NULL ELSE ? END WHERE id = ?",
            (new, disk_id, theirs, own.id),
        )
        presence.renamed(conn, own.path, new)
        if typed and _under(own.path, typed) and not _under(new, typed):
            entry["path"] = new
            store_setting(conn, "disk_thresholds", json.dumps(thresholds))
        if disk is not None:
            if disk_id == disk.id:
                conn.execute("UPDATE engine_disks SET path = ? WHERE id = ?", (path, disk.id))
            elif len(disk.roots) == 1:
                conn.execute("DELETE FROM engine_disks WHERE id = ?", (disk.id,))
    if disk_id is None:
        places.ensure_disks(conn)


def _disk_for(
    conn: sqlite3.Connection, own: places.Root, disk: places.Disk | None, new: str
) -> tuple[int | None, str]:
    """The disk the folder *new* is on, None for one to be made, and that disk's path."""
    if disk is None:
        return None, new
    if disk.path != own.path and _on_mount(new, [disk.path]):
        return disk.id, disk.path
    others = [d for d in places.disks(conn, "in_use", "emptying", "empty") if d.id != disk.id]
    for other in others:
        if _on_mount(new, [other.path]):
            return other.id, other.path
    away = presence.away(conn)
    if any(root.id != own.id and root.path not in away for root in disk.roots):
        return None, new
    # All of the disk is elsewhere now: it stays the disk it was, at its new place.
    above = places._above([new])
    taken = {row["path"] for row in conn.execute("SELECT path FROM engine_disks")}
    return disk.id, new if above in taken - {disk.path} else above
