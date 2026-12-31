"""A library folder that a person renamed or moved, and pointed Plex at where it is now.

Only for a library with one folder, one that is missing here and that Plex lists no more: of a
disk that is only unplugged, Plex goes on listing the folder. The root folder keeps its row and
gets the new path, so each title is found again with its file, and nothing is downloaded.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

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


def follow(
    conn: sqlite3.Connection, library: str, listed: Iterable[str], *, asked: bool = False
) -> bool:
    """Take the folder Plex has the *library* in now, one of *listed*, for its own that is
    missing; whether it was. It has to hold a file mediaman knows of the library, or the marker
    of the old folder. Where a person *asked*, Plex's word alone will do. To be called outside a
    write transaction."""
    own = _only_folder(conn, library)
    if own is None:
        return False
    folders = [os.path.normpath(f) for f in plex_folders.posix(listed)]
    if _names(conn, own) & {*folders, *_listed_elsewhere(conn, library, own)}:
        return False
    if own.path not in presence.disconnected(conn):
        return False
    others = [
        r["path"]
        for r in conn.execute("SELECT path FROM engine_root_folders")
        if r["path"] != own.path
    ]
    for theirs in folders:
        new = quality_files.guesses(conn, [(library, None, None, [theirs])], kept=False)[library][1]
        if new is None or new == own.path or any(plex_folders.overlap(new, o) for o in others):
            continue
        if _is_it(conn, own, new, on_its_word=asked and new == theirs):
            _take(conn, library, own, new, theirs)
            logger.info("disks.library_folder_moved library=%r", library)
            return True
    return False


def look_again(conn: sqlite3.Connection, root_id: int, listed: Mapping[str, Iterable[str]]) -> bool:
    """``follow``, as asked, for the library that has the root folder; *listed* are the folders
    Plex has each library in now. Whether it was found."""
    rows = conn.execute(
        "SELECT plex_library_id AS library FROM engine_library_settings WHERE root_folder_id = ?",
        (root_id,),
    ).fetchall()
    libraries = [row["library"] for row in rows]
    return any(follow(conn, lib, listed.get(lib, ()), asked=True) for lib in libraries)


def follow_plex(conn: sqlite3.Connection, library: str, plex: PlexClient | None) -> bool:
    """``follow``, as asked, by what *plex* lists now."""
    if plex is None or _only_folder(conn, library) is None:  # Plex need not be asked
        return False
    try:
        listed = plex.folders(library)
    except PLEX_ERRORS:
        logger.warning("disks.plex_folders_unread library=%r", library, exc_info=True)
        return False
    return follow(conn, library, listed, asked=True)


def _only_folder(conn: sqlite3.Connection, library: str) -> places.Root | None:
    """The one folder the library has; None where it has none or several."""
    settings = config_store.get_library_settings(conn, library)
    own = None if settings is None else settings["root_folder_id"]
    rows = conn.execute(
        "SELECT * FROM engine_root_folders WHERE id = ? OR plex_library_id = ?", (own, library)
    ).fetchall()
    return places._root(rows[0]) if len(rows) == 1 and rows[0]["id"] == own else None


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
    thresholds: Any = get_setting(conn, "disk_thresholds", default={})
    entry: Any = thresholds.get(library) if isinstance(thresholds, dict) else None
    typed = str(entry.get("path") or "").strip() if isinstance(entry, dict) else ""
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_root_folders SET path = ?, disk_id = ?,"
            " plex_path = CASE WHEN plex_path IS NULL THEN NULL ELSE ? END WHERE id = ?",
            (new, disk_id, theirs, own.id),
        )
        presence.renamed(conn, own.path, new)
        if typed and _under(own.path, os.path.normpath(typed)) and not _under(new, typed):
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
