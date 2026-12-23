"""How large a release there is room for: on each disk its download goes through, what is free now
less what the downloads under way have still to write there, and what is kept there for another
title, which an admin had others removed for.

A disk that does not answer has no room.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineUnavailable, TitleKey, Way
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.live import reads, unwritten
from mediaman.platform.storage.disk_reads import DiskReads

_ROOT_OF = {
    "movie": "SELECT r.path, r.kind, t.tmdb_id FROM engine_movies t"
    " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.id = ?",
    "tv": "SELECT r.path, CASE s.series_type WHEN 'anime' THEN 'anime' ELSE 'tv' END AS kind,"
    " s.tmdb_id"
    " FROM engine_series s JOIN engine_root_folders r ON r.id = s.root_folder_id WHERE s.id = ?",
}
# One for the process: a disk that hangs keeps one thread, and is waited for once.
_free_reads: DiskReads[int] = DiskReads(16, keeps=False)


def free_bytes_for(conn: sqlite3.Connection, unit: Unit) -> int | None:
    """The size of the largest release there is room for now; None when the title has no
    library folder."""
    return Rooms(conn).for_title(unit)


def room_in(conn: sqlite3.Connection, root: str) -> int | None:
    """What is free for the library whose folder *root* is, to tell a person; None when its disk
    does not answer."""
    return Rooms(conn).free_in(root)


class Rooms:
    """The room on every disk, read once however many titles are asked about.

    An upgrade nobody asked for keeps out of the way (*upgrade*): what it leaves free on a disk
    is given by *kept*, None where nothing may be written, and what waits in the client's queue
    or for its room to be made counts as taken, wherever the client may put it. For what is
    wanted, such an upgrade counts only once it has begun: until then it makes way.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        kept: Callable[[str], int | None] = lambda folder: 0,
        upgrade: bool = False,
    ) -> None:
        self._conn, self._kept, self._upgrade = conn, kept, upgrade
        self._disks = unwritten.library_disks(conn)
        # Free space first: what is written after it is read is then not counted twice.
        self._free = _free_reads.read_all(dict.fromkeys(self._disks.values()), unwritten.free_on)
        self._to_write: Counter[str] = Counter()
        #: Each upgrade not begun, by its ref: what it will write, by disk.
        self.idle: dict[str, Counter[str]] = {}
        self._engine: Engine | None
        try:
            self._engine = current.engine()
        except EngineUnavailable:
            self._engine = None
        self._temp = self._engine.temp_room() if self._engine else None
        #: What is counted of each download and wish on each disk, by its ref.
        self._counted: Counter[tuple[str, str]] = Counter()
        self._count_downloads()
        #: What more is kept on each disk, with the title it is not kept from.
        self._reserved = self._count_reserves()

    def _count_downloads(self) -> None:
        """All of a download whose library is on a disk counts there, and one that only passes
        through once it has begun. One whose need cannot be told, or that changes just now,
        counts at its full size on the disk of its library."""
        by_root = reads.landing_by_disk(self._conn)
        uses = self._engine.still_to_write() if self._engine and by_root else {}
        for root, landings in by_root.items():
            for landing in landings:
                found = uses.get(landing.ref)
                # One whose library's disk is away gives up no room: nothing tells what is there.
                there = root in self._disks
                if there and landing.unasked and found and all(use.waits for use in found):
                    idle = self.idle[landing.ref] = Counter()
                    for use in found:
                        idle[self._disk(use.folder if use.passing else root)] += use.left
                    if not self._upgrade:
                        continue
                if found is None or any(u.guessed and not (u.left or u.passing) for u in found):
                    self._count(landing.ref, root, landing.bytes)
                for use in found or ():
                    if self._upgrade or not (use.passing and use.waits):
                        self._count(landing.ref, use.folder if use.passing else root, use.left)
        for wish, claims in self._engine.wishes() if self._engine and self._upgrade else ():
            for use in claims:
                self._count(wish.ref, use.folder, use.at_once)

    def _count(self, ref: str, folder: str, size: int) -> None:
        self._to_write[self._disk(folder)] += size
        self._counted[ref, self._disk(folder)] += size

    def _count_reserves(self) -> list[tuple[str, int, str]]:
        """What of the room kept for a title its downloads do not already count for, on each disk,
        and the title that may take it: one still to be fetched."""
        # Imported here: the evictor reads the engine.
        from mediaman.domain.eviction.orders import is_on, reserves

        found = []
        for kept in reserves(self._conn):
            for disk in dict.fromkeys(self._disks.values()):
                more = kept.bytes - sum(self._counted[ref, disk] for ref in kept.refs)
                if more > 0 and is_on(self._conn, kept, f"{disk}/-"):
                    found.append((disk, more, kept.key))
        return found

    def _disk(self, folder: str) -> str:
        return self._disks.get(folder, folder)

    def for_title(self, unit: Unit) -> int | None:
        """The size of the largest release of the title that fits; None without a library folder."""
        row = self._conn.execute(_ROOT_OF[unit.kind], (unit.title_id,)).fetchone()
        if row is None:
            return None
        return self.into(row["path"], row["kind"], TitleKey(unit.kind, row["tmdb_id"]))

    def into(self, root: str, kind: str, title: TitleKey | None = None) -> int:
        """The size of the largest release of *title* for the library folder *root*, of *kind*,
        that fits."""
        ways = self.ways(root, kind)
        rooms = [self._left(way, title) for way in ways or ()]
        if self._temp is not None:
            rooms.append(self._temp)
        return min(rooms) if ways else 0

    def free_in(self, root: str) -> int | None:
        """What is left for *root* of its own disk, or of the one the client downloads to first
        where that has less; None where its disk does not answer."""
        spare = self._spare(self._disk(root))
        return spare if spare is None or self._temp is None else min(spare, self._temp)

    def ways(self, root: str, kind: str) -> tuple[Way, ...] | None:
        """The disks a download for *root* goes through, None where it is not to be taken: they
        are not known, and it is an upgrade."""
        if root not in self._disks:
            return None
        ways = self._engine.way_in(root, kind) if self._engine else None
        if self._upgrade:
            return ways
        # What the client tells nothing of does not hold back what is wanted.
        return tuple(way for way in ways or (Way(root),) if not way.unsure)

    def withdraw(self, ref: str) -> bool:
        """Whether the upgrade *ref*, not begun, no longer has its room beside what is wanted: it
        is then no longer counted. A disk that does not answer says nothing of it."""
        idle = self.idle[ref]
        if all((self._spare(disk) or 0) >= 0 for disk in idle):
            return False
        self._to_write.subtract(idle)
        return True

    def _spare(self, disk: str, title: TitleKey | None = None) -> int | None:
        """What is left on the disk for *title*; None where it does not answer."""
        if disk not in self._free:
            self._free[disk] = _free_reads.read(disk, unwritten.free_on)
        free, kept = self._free[disk], self._kept(disk)
        if free is None or kept is None:
            return None
        ours = f"{title.kind}:{title.tmdb_id}" if title else None
        reserved = sum(size for on, size, key in self._reserved if on == disk and key != ours)
        return free - self._to_write[disk] - kept - reserved

    def _left(self, way: Way, title: TitleKey | None = None) -> int:
        spare = self._spare(self._disk(way.folder), title)
        return 0 if spare is None else (spare - way.margin) // way.times

    def most_apart(self, ways: tuple[Way, ...]) -> int | None:
        """The largest release the disks no library is on have room for; None where there are
        none of them."""
        rooms = [self._left(way) for way in ways if way.apart]
        if self._temp is not None:
            rooms.append(self._temp)
        return min(rooms) - MIN_FREE_AFTER_BYTES if rooms else None

    def fits_apart(self, ways: tuple[Way, ...], size: int) -> bool:
        """Whether the disks no library is on have room for a release of *size*."""
        apart = [self._left(way) for way in ways if way.apart]
        return all(has_room(room, size) for room in (*apart, self._temp))


def needed(way: Way, size: int) -> int:
    """What must be free on the disk of *way* for a release of *size* to be taken."""
    return way.times * (size + MIN_FREE_AFTER_BYTES) + way.margin


def has_room(free: int | None, size_bytes: int) -> bool:
    """Whether a release of *size_bytes* leaves the free-space margin on a disk with *free*
    left (None: not known, so yes). The decision judges each release alone; a caller taking
    several of one title takes each one's size off *free* as it goes."""
    return free is None or free - size_bytes >= MIN_FREE_AFTER_BYTES
