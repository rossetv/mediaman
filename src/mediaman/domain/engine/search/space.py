"""How much room is left on the disk a title's releases land on, for the free-space rule."""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from collections.abc import Mapping

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.live import reads, unwritten
from mediaman.platform.storage.disk_reads import DiskReads

_TABLES = {"movie": "engine_movies", "tv": "engine_series"}
# One for the process: a disk that hangs keeps one thread, and is waited for once.
_free_reads: DiskReads[int] = DiskReads(16, keeps=False)
_temp_reads: DiskReads[tuple[int | None]] = DiskReads(16, keeps=False)


def free_bytes_for(conn: sqlite3.Connection, unit: Unit) -> int | None:
    """What is free on the disk of the title's library root, less what the downloads under way
    have still to write there, whichever library they are for; or on the disk the download
    client downloads to first, where mediaman sees it and it has less. None when the title has no
    root; a disk that does not answer has no room."""
    table = _TABLES[unit.kind]
    row = conn.execute(
        f"SELECT r.path FROM {table} t JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.id = ?",
        (unit.title_id,),
    ).fetchone()
    if row is None:
        return None
    root = str(row["path"])
    # Free space first: what is written after it is read is then not counted twice.
    free = _free_reads.read(root, _free)
    if free is None:
        return 0
    try:
        temp = current.engine().temp_disk()
    except EngineUnavailable:
        temp = None
    temp_free = _temp_reads.read(temp[0], _free_if_seen) if temp else None
    disks = unwritten.library_disks(conn)
    to_write = _still_to_write(conn, disks)
    room = free - to_write[disks.get(root, root)]
    if temp is None:
        return room
    if temp_free is None:
        return 0
    if temp_free[0] is None:
        return room
    folder, to_come = temp
    return min(room, temp_free[0] - max(to_write[disks.get(folder, folder)], to_come))


def _free_if_seen(folder: str) -> tuple[int | None]:
    """What is free on the disk of *folder*; None in it where mediaman does not see the folder,
    as where the client's own is not shared with it. Any other error is the disk's."""
    try:
        return (_free(folder),)
    except (FileNotFoundError, PermissionError):
        return (None,)


def _free(folder: str) -> int:
    stat = os.statvfs(folder)
    return int(stat.f_bavail * stat.f_frsize)


def _still_to_write(conn: sqlite3.Connection, disks: Mapping[str, str]) -> Counter[str]:
    """By disk, as *disks* names it for each library root, the bytes the downloads under way
    have still to write there: all of one whose library is there, and one that only passes through
    once it has begun. One whose need cannot be told, or that changes just now, counts
    at its full size on the disk of its library."""
    by_root = reads.landing_by_disk(conn)
    try:
        uses = current.engine().still_to_write() if by_root else {}
    except EngineUnavailable:
        uses = {}
    total: Counter[str] = Counter()
    for root, landings in by_root.items():
        for landing in landings:
            found = uses.get(landing.ref)
            if found is None:
                total[disks.get(root, root)] += landing.bytes
            for use in found or ():
                folder = use.folder if use.passing else root
                total[disks.get(folder, folder)] += 0 if use.waits else use.left
    return total


def has_room(free: int | None, size_bytes: int) -> bool:
    """Whether a release of *size_bytes* leaves the free-space margin on a disk with *free*
    left (None: not known, so yes). The decision judges each release alone; a caller taking
    several of one title takes each one's size off *free* as it goes."""
    return free is None or free - size_bytes >= MIN_FREE_AFTER_BYTES
