"""The folders each Plex library has on the disks: added and left out as disks come and go.

The one place that changes them. A folder of Plex's that is none of a disk's root folders stays
as it is, and a library is never left without a folder.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from collections.abc import Collection
from typing import TYPE_CHECKING

from mediaman.domain.disks import adding, moved, trash
from mediaman.domain.engine import state
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.plex_scan import PLEX_ERRORS
from mediaman.domain.engine.library import places, plex_paths
from mediaman.domain.engine.library.plex_folders import mapper_of
from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_iso

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

# Libraries whose error is already in the log.
_said: set[str] = set()


def settle(conn: sqlite3.Connection, plex: PlexClient) -> None:
    """Have each Plex library list the folders its disks' root folders have there, and none of a
    disk that is gone or emptied. One that is missing from a disk that is there is not put back
    before it is there again. To be called outside a write transaction."""
    # One being added may be given up meanwhile, and its folder must not be added after that:
    # where its lock is held, it is left to the next time.
    new = conn.execute("SELECT id FROM engine_disks WHERE state = 'adding'").fetchall()
    held, busy = [], set()
    for row in new:
        lock = adding.disk_locks[row["id"]]
        if lock.acquire(blocking=False):
            held.append(lock)
        else:
            busy.add(row["id"])
    try:
        _settle_all(conn, plex, busy)
    finally:
        for lock in held:
            lock.release()


def _settle_all(conn: sqlite3.Connection, plex: PlexClient, busy: set[int]) -> None:
    wanted: dict[str, list[sqlite3.Row]] = defaultdict(list)
    left: dict[str, list[sqlite3.Row]] = defaultdict(list)
    rows = conn.execute(
        "SELECT r.id, r.path, r.plex_path, r.disk_id, d.state,"
        " d.setup, COALESCE(r.plex_library_id, l.plex_library_id) AS library FROM engine_root_folders r"
        " JOIN engine_disks d ON d.id = r.disk_id"
        " LEFT JOIN engine_library_settings l"
        " ON l.root_folder_id = r.id AND r.plex_library_id IS NULL"
        " ORDER BY r.id"
    ).fetchall()
    for row in rows:
        if row["library"] is None or row["disk_id"] in busy:
            continue
        if row["state"] == "empty" and row["id"] in stays(row["setup"]):
            continue
        if row["state"] in ("gone", "empty"):
            left[str(row["library"])].append(row)
        elif row["plex_path"]:
            wanted[str(row["library"])].append(row)
    for library in sorted({*wanted, *left}):
        try:
            _settle(conn, plex, library, wanted.get(library, []), left.get(library, []))
        except (*PLEX_ERRORS, ValueError) as exc:
            if library not in _said:
                _said.add(library)
                logger.warning("the folders of Plex library %s not changed: %s", library, exc)
        else:
            _said.discard(library)


def stays(setup: str | None) -> list[int]:
    """The root folders, by id, that Plex keeps although their disk, one with this *setup*, is
    given up: they were in Plex before."""
    kept: list[int] = json.loads(setup or "{}").get("plex", {}).get("stays", [])
    return kept


def _plain(folder: str) -> str:
    return folder.rstrip("/\\") or folder


def _names(mapper: PathMapper, folder: str, plex_path: str | None, path: str) -> bool:
    """Whether *folder*, one Plex lists, is the root folder at *path*, *plex_path* to Plex."""
    folder = _plain(folder)
    return folder == _plain(plex_path or "") or plex_paths.placed(mapper, folder) == path


def lists(conn: sqlite3.Connection, root: places.Root, listed: Collection[str]) -> bool:
    """Whether the root folder is among those its library has in Plex, *listed*."""
    mapper = mapper_of(plex_paths.in_force(conn), root.library or "")
    return any(_names(mapper, folder, root.plex_path, root.path) for folder in listed)


def _settle(
    conn: sqlite3.Connection,
    plex: PlexClient,
    library: str,
    wanted: list[sqlite3.Row],
    left: list[sqlite3.Row],
) -> None:
    listed = plex.folders(library)
    have = {_plain(folder) for folder in listed}
    keep = {_plain(row["plex_path"]) for row in wanted}
    new = [row for row in wanted if _plain(row["plex_path"]) not in have]
    # Else the folder Plex was told to leave would be put back beside the new one.
    if new and moved.follow(conn, library, listed):
        return
    lost = moved.lost(conn) if new else set()
    added = [row["plex_path"] for row in new if row["path"] not in lost]
    mapper = mapper_of(plex_paths.in_force(conn), library) if left else None
    dropped: dict[str, int] = {}
    for folder in listed:
        if mapper is None or _plain(folder) in keep:
            continue
        for root in left:
            # Only the folder itself: one inside it could not be put back by the one name kept.
            if _names(mapper, folder, root["plex_path"], root["path"]):
                dropped[folder] = root["id"]
    kept = [folder for folder in listed if folder not in dropped]
    if not (added or dropped) or not (kept or added):
        return
    if dropped:
        with write_transaction(conn):
            # How it goes back, should the disk return.
            conn.executemany(
                "UPDATE engine_root_folders SET plex_path = ? WHERE id = ? AND plex_path IS NULL",
                list(dropped.items()),
            )
            trash.mark(conn, library)
    plex.set_folders(library, [*kept, *added])
    for folder in added:
        state.plan_scan(conn, library, folder, now_iso())
