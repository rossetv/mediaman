"""What goes, and from which of several disks, for a title that none of them has room for.

The disk whose last title to go has been untouched longest gives, by the place each has in its
line, and it alone: what lies on the others makes no room there.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from mediaman.domain.disks import claims
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, QueueItem
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.disks import LibraryDisk, frees_now, library_disks
from mediaman.domain.eviction.kept import a_keep_could_reach
from mediaman.domain.eviction.line import Candidate, leaving, left_today, line_for
from mediaman.domain.eviction.playing import PlayingNow, playing_now
from mediaman.domain.eviction.removed import read_watch
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.library import places
    from mediaman.domain.engine.search.space import Rooms, Ways


_GB = 1024**3


class Lines:
    """The disks' lines as one look finds them: each is worked out once, however many downloads
    wait, and loses what goes meanwhile.

    Read now but for what is given. Without *playing* and the download engine's *queue* read with
    it, Plex is not asked what plays; *may* is ``line_for``'s.

    ``waiting`` is what waits for room, whose own files are not to go for it, and ``ways`` how
    downloads get to each library folder.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        cfg: EvictionConfig | None = None,
        now: datetime | None = None,
        disks: Sequence[LibraryDisk] | None = None,
        playing: PlayingNow | None = None,
        queue: Sequence[QueueItem] | None = None,
        may: Mapping[str, bool] | None = None,
        ways: Ways | None = None,
    ) -> None:
        self.conn = conn
        self.cfg = cfg or read_eviction_config(conn)
        self.now = now or now_utc()
        self.waiting: Sequence[QueueItem] = ()
        self.ways: Ways = {} if ways is None else ways
        self._may = may
        self._gone: set[str] = set()
        self._found: dict[str, list[Candidate]] = {}
        # Whether each title that was asked frees something if it goes now.
        self._frees: dict[str, bool] = {}
        # A ``cached_property`` given here is not read.
        if disks is not None:
            self.disks = disks
        if playing is not None:
            self.playing, self.queue = playing, queue

    @cached_property
    def disks(self) -> Sequence[LibraryDisk]:
        return library_disks(self.conn)

    @cached_property
    def playing(self) -> PlayingNow:
        return playing_now(self.conn, lambda: ())

    @cached_property
    def queue(self) -> Sequence[QueueItem] | None:
        try:
            return [*current.engine().queue(), *self.waiting]
        except EngineUnavailable:
            return None

    @cached_property
    def _could_reach(self) -> set[str]:
        return a_keep_could_reach(self.conn)

    def of(self, disk_key: str) -> list[Candidate]:
        """The line of the disk, but for what went since; none of a disk that is not trusted."""
        if disk_key not in self._found:
            disk = next((d for d in self.disks if d.disk_key == disk_key and d.trusted), None)
            line = disk and line_for(
                self.conn,
                disk,
                playing=self.playing,
                queue=self.queue,
                cfg=self.cfg,
                now=self.now,
                may=self._may,
                could_reach=self._could_reach,
            )
            self._found[disk_key] = [c for c in line or () if c.media_item_id not in self._gone]
        return self._found[disk_key]

    def went(self, media_item_id: str) -> None:
        """Take the title out of the lines: it is gone."""
        self._gone.add(media_item_id)
        for line in self._found.values():
            line[:] = [c for c in line if c.media_item_id != media_item_id]

    def stays(self, disk_key: str, one: Candidate) -> None:
        """Take *one* out of the disk's line, with the earlier seasons of its show: it cannot go."""
        line = self._found.get(disk_key, [])
        show = one.show_rating_key
        line[:] = [
            c
            for c in line
            if c.media_item_id != one.media_item_id and (not show or c.show_rating_key != show)
        ]

    def choose(self, disk_key: str, need: int) -> list[Candidate]:
        """The titles next in the disk's line that free *need* bytes there; none where they
        cannot."""

        def may(one: Candidate) -> bool:
            if is_claimed(self.conn, one.media_item_id):
                return False
            if one.media_item_id not in self._frees:
                self._frees[one.media_item_id] = bool(frees_now(disk_key, one.paths))
            return self._frees[one.media_item_id]

        line = [c for c in self.of(disk_key) if c.evictable]
        return choose(line, need, may=may, size=lambda c: c.size_bytes)


def choose(
    line: Sequence[Candidate],
    need: int,
    *,
    may: Callable[[Candidate], bool],
    size: Callable[[Candidate], int],
) -> list[Candidate]:
    """The titles next in *line* that free *need* bytes, in the order they go, none where they
    cannot. *may* is asked of each only where all of them are enough, for it can take long."""
    if sum(map(size, line)) < need:
        return []
    chosen: list[Candidate] = []
    total = 0
    # The shows a season of which stays, and with it every earlier one.
    stays: set[str | None] = set()
    for one in line:
        if one.show_rating_key in stays or not may(one):
            stays |= {one.show_rating_key} - {None}
            continue
        chosen.append(one)
        total += size(one)
        if total >= need:
            return chosen
    return []


def is_claimed(conn: sqlite3.Connection, media_item_id: str) -> bool:
    """Whether the title is being worked on, or has two copies until one is left."""
    item = conn.execute(
        "SELECT media_type, season_number, tmdb_id FROM media_items WHERE id = ?",
        (media_item_id,),
    ).fetchone()
    if item is None:
        return False
    kind = "movie" if item[0] == "movie" else "tv"
    table = "engine_movies" if kind == "movie" else "engine_series"
    season = None if kind == "movie" else item[1]
    ids = conn.execute(f"SELECT id FROM {table} WHERE tmdb_id = ?", (item[2],))  # nosec B608
    return any(
        claims.held(conn, kind, title_id, season) or claims.two_copies(conn, kind, title_id, season)
        for (title_id,) in ids.fetchall()
    )


def _is_stopped(conn: sqlite3.Connection, disk_key: str) -> bool:
    """Whether eviction has stopped on the disk."""
    found = conn.execute(
        "SELECT 1 FROM eviction_notices WHERE disk_key = ? AND kind = 'stopped'", (disk_key,)
    )
    return found.fetchone() is not None


class Picked(NamedTuple):
    """The disk room is to be made on."""

    disk: places.Disk
    #: Whether what may go from it today is enough; else the download waits for it there.
    covers: bool


def pick(
    conn: sqlite3.Connection,
    disks: Sequence[places.Disk],
    size: int,
    *,
    kind: str | None = None,
    rooms: Rooms | None = None,
    lines: Lines | None = None,
) -> Picked | None:
    """The one of *disks* to make room for *size* bytes on: the one whose titles that have to go
    have been untouched longest, else one that only today's limit holds, else the one that lacks
    least. None where room made on them would not get it fetched, or none is made at all. The
    download is of a title of *kind*, into the first folder of each disk; *rooms* holds what is
    already promised of them.

    An estimate, which the evictor asks again before anything goes.
    """
    # Imported here, so that a start with downloads off loads no engine, and as what is read
    # through leads back to the search queue.
    from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
    from mediaman.domain.engine.search.space import Rooms

    lines = lines or Lines(conn)
    cfg = lines.cfg
    if cfg.mode != "on" or engine_mode() != "on" or library_still_in_arr():
        return None
    by_id = {disk.id: disk for disk in disks}
    mine = [d for d in lines.disks if d.disk_id in by_id and d.trusted and not d.pooled]
    rooms = rooms or Rooms(conn)
    keep = max(cfg.keep_free_gb * _GB - MIN_FREE_AFTER_BYTES, 0)
    on_the_way = leaving(conn, mine, lines.now) if mine else {}
    found: list[tuple[int, float, int, Picked]] = []
    for one in mine:
        disk = by_id[one.disk_id or 0]
        root = disk.roots[0]
        lacks = rooms.lacks(root.path, kind or root.kind, size, keep)
        if lacks is None:
            continue
        short = lacks - on_the_way.get(one.disk_key, 0)
        stopped = _is_stopped(conn, one.disk_key)
        # What went from it may not be free yet: until that is given up, nothing more goes for it.
        if not stopped and (watch := read_watch(conn, one.disk_key)) is not None:
            short -= max(watch.gone - watch.back, 0)
        if short <= 0:
            return Picked(disk, True)
        chosen = lines.choose(one.disk_key, short)
        if stopped:
            rank, among = 3, 0.0
        elif not chosen:
            line = lines.of(one.disk_key)
            rank, among = 2, float(short - sum(c.size_bytes for c in line if c.evictable))
        else:
            left = left_today(conn, one.disk_key, cfg, lines.now)
            rank = int(left is not None and sum(c.size_bytes for c in chosen) > left)
            among = max(c.place for c in chosen if c.place).timestamp()
        found.append((rank, among, disk.id, Picked(disk, rank == 0)))
    return min(found)[3] if found else None


def gives_up(
    conn: sqlite3.Connection,
    disks: Sequence[places.Disk],
    size: int,
    *,
    kind: str | None = None,
    rooms: Rooms | None = None,
) -> places.Disk | None:
    """The disk ``pick`` finds, where titles would go from it today; else None."""
    picked = pick(conn, disks, size, kind=kind, rooms=rooms)
    return picked.disk if picked is not None and picked.covers else None
