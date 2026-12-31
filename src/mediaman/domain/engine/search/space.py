"""How large a release there is room for: on each disk its download goes through, what is free now
less what the downloads under way have still to write there.

A disk that does not answer has no room.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineUnavailable, Way
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.live import reads, unwritten
from mediaman.domain.eviction.config import free_enough
from mediaman.platform.storage.disk_reads import DiskReads

_ROOT_OF = {
    "movie": "SELECT r.path, r.kind FROM engine_movies t"
    " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.id = ?",
    "tv": "SELECT r.path, CASE s.series_type WHEN 'anime' THEN 'anime' ELSE 'tv' END AS kind"
    " FROM engine_series s JOIN engine_root_folders r ON r.id = s.root_folder_id WHERE s.id = ?",
}
# One for the process: a disk that hangs keeps one thread, and is waited for once.
_free_reads: DiskReads[int] = DiskReads(16, keeps=False)


def free_bytes_for(conn: sqlite3.Connection, unit: Unit) -> int | None:
    """The size of the largest release there is room for now; None when the title has no
    library folder."""
    # Imported here: placing reads the room through this module.
    from mediaman.domain.engine import placing

    return placing.largest(conn, unit, placing.slots_of(conn, unit), asked=False)


def room_in(conn: sqlite3.Connection, root: str) -> int | None:
    """What is free for the library whose folder *root* is, to tell a person; None when its disk
    does not answer."""
    return Rooms(conn).free_in(root)


#: By library folder and kind, what a download writes on its way there.
type Ways = dict[tuple[str, str], tuple[Way, ...] | None]


class Rooms:
    """The room on every disk, read once however many titles are asked about.

    An upgrade nobody asked for keeps out of the way (*upgrade*): what it leaves free on a disk
    is given by *kept*, None where nothing may be written, and what waits in the client's queue
    or for its room to be made counts as taken, wherever the client may put it. For what is
    wanted, such an upgrade counts only once it has begun: until then it makes way.

    *ways* keeps how downloads get to each folder, for the next ``Rooms`` of the same look.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        kept: Callable[[str], int | None] = lambda folder: 0,
        upgrade: bool = False,
        ways: Ways | None = None,
    ) -> None:
        self._conn, self._kept, self._upgrade = conn, kept, upgrade
        #: Whether what must stay free is already held back by *kept*.
        self.upgrade = upgrade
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
        self._ways: Ways = {} if ways is None else ways
        self._count_downloads()
        self._count_moves()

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
                    self._count(root, landing.bytes)
                for use in found or ():
                    if self._upgrade or not (use.passing and use.waits):
                        self._count(use.folder if use.passing else root, use.left)
        for _, claims in self._engine.wishes() if self._engine and self._upgrade else ():
            for use in claims:
                self._count(use.folder, use.at_once)

    def _count_moves(self) -> None:
        """What the move under way has still to write on the disk it goes to."""
        rows = self._conn.execute(
            "SELECT m.id, r.path, m.bytes_total - m.bytes_done AS left FROM engine_moves m"
            " JOIN engine_root_folders r ON r.disk_id = m.to_disk WHERE m.state = 'copying'"
            " ORDER BY r.id"
        ).fetchall()
        counted: set[int] = set()
        for row in rows:
            if row["id"] not in counted and row["path"] in self._disks:
                counted.add(row["id"])
                self._count(row["path"], max(row["left"], 0))

    def is_there(self, root: str) -> bool:
        """Whether the library folder *root* is there and answers."""
        return root in self._disks

    def reserve(self, root: str, size: int) -> None:
        """Count *size* as taken on the disk of the folder *root*."""
        self._count(root, size)

    def _count(self, folder: str, size: int) -> None:
        self._to_write[self._disk(folder)] += size

    def _disk(self, folder: str) -> str:
        return self._disks.get(folder, folder)

    def for_title(self, unit: Unit) -> int | None:
        """The size of the largest release of the title that fits one of the folders it may go to;
        None without a library folder."""
        from mediaman.domain.engine import placing

        roots = placing.shared_roots(self._conn, unit)
        if roots is not None:
            kind = placing.kind_of(self._conn, unit)
            return max((self.into(r.path, kind) for r in roots), default=0)
        row = self._conn.execute(_ROOT_OF[unit.kind], (unit.title_id,)).fetchone()
        if row is None:
            return None
        return self.into(row["path"], row["kind"])

    def into(self, root: str, kind: str, keep: int = 0) -> int:
        """The size of the largest release of a title of *kind* for the library folder *root* that
        fits. *keep* is what the disk it stays on keeps free, beyond every release's margin,
        once the download is done, as nearly as ``free_enough`` asks."""
        ways = self.ways(root, kind)
        keep = max(free_enough(keep), 0)
        rooms = [self._left(way) for way in ways or ()]
        if keep:
            rooms += [(self.left_on(w.folder) or 0) - keep for w in ways or () if not w.passing]
        if self._temp is not None:
            rooms.append(self._temp)
        return min(rooms) if ways else 0

    def free_in(self, root: str) -> int | None:
        """What is left for *root* of its own disk, or of the one the client downloads to first
        where that has less; None where its disk does not answer."""
        spare = self._spare(self._disk(root))
        return spare if spare is None or self._temp is None else min(spare, self._temp)

    def left_on(self, folder: str) -> int | None:
        """What is left on the disk of *folder* for something written straight to it, which never
        passes through the client's own disk; None where it does not answer."""
        return self._spare(self._disk(folder))

    def lacks(self, root: str, kind: str, size: int, keep: int) -> int | None:
        """The bytes the disk of *root* has to get back before ``into``, with the same *keep*, has
        room for a release of *size*; None where giving titles away there cannot do that."""
        ways = self.ways(root, kind)
        if not ways or not self.fits_apart(ways, size):
            return None
        short = 0
        for way in ways:
            if way.passing:
                if not way.apart and not has_room(self._left(way), size):
                    return None
                continue
            spare = self.left_on(way.folder)
            if spare is None:
                return None
            short = max(short, needed(way, size) - spare)
            left = spare - size - MIN_FREE_AFTER_BYTES
            if left < free_enough(keep):
                short = max(short, keep - left)
        return short

    def ways(self, root: str, kind: str) -> tuple[Way, ...] | None:
        """The disks a download for *root* goes through, None where it is not to be taken: they
        are not known, and it is an upgrade."""
        if root not in self._disks:
            return None
        if (root, kind) not in self._ways:
            self._ways[root, kind] = self._engine.way_in(root, kind) if self._engine else None
        ways = self._ways[root, kind]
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

    def _spare(self, disk: str) -> int | None:
        """What is left on the disk; None where it does not answer."""
        if disk not in self._free:
            self._free[disk] = _free_reads.read(disk, unwritten.free_on)
        free, kept = self._free[disk], self._kept(disk)
        if free is None or kept is None:
            return None
        return free - self._to_write[disk] - kept

    def _left(self, way: Way) -> int:
        spare = self._spare(self._disk(way.folder))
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
