"""What goes, and from which of several disks, for a title that none of them has room for.

The disk whose last title to go has been untouched longest gives, by the place each has in its
line. A show goes from its end, as on one disk: a season goes at its place in its own disk's line,
together with the later ones on other disks, and is passed over where one of those may not go.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from copy import copy
from datetime import datetime
from functools import cached_property, partial
from typing import TYPE_CHECKING, NamedTuple

from mediaman.domain.disks import claims
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, QueueItem
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.disks import LibraryDisk, library_disks
from mediaman.domain.eviction.kept import a_keep_could_reach
from mediaman.domain.eviction.line import Candidate, joined, leaving, left_today, line_for
from mediaman.domain.eviction.playing import PlayingNow, playing_now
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
        # By disk, the bytes planned to go that its count of the day does not hold.
        self._planned: Counter[str] = Counter()
        # By disk, its titles by their id in line order: each by its own line alone, and joined.
        self._read: dict[str, dict[str, Candidate]] = {}
        self._joined: dict[str, dict[str, Candidate]] = {}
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

    def _alone(self, disk_key: str) -> dict[str, Candidate]:
        if disk_key not in self._read:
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
            self._read[disk_key] = {c.media_item_id: c for c in line or ()}
        return self._read[disk_key]

    def _whole(self, disk_key: str) -> dict[str, Candidate]:
        if disk_key not in self._joined:
            line = joined(self._alone(disk_key).values(), partial(self._find, self._alone))
            self._joined[disk_key] = {c.media_item_id: c for c in line}
        return self._joined[disk_key]

    def _find(
        self, line: Callable[[str], Mapping[str, Candidate]], media_item_id: str
    ) -> Candidate | None:
        lines = (line(disk.disk_key) for disk in self.disks)
        return next((found[media_item_id] for found in lines if media_item_id in found), None)

    def of(self, disk_key: str) -> list[Candidate]:
        """The line of the disk, but for what went since; none of a disk that is not trusted."""
        return [c for key, c in self._whole(disk_key).items() if key not in self._gone]

    def went(self, media_item_id: str) -> None:
        """Take the title out of the lines: it is gone."""
        self._gone.add(media_item_id)

    def plan(self, one: Candidate, size: int) -> None:
        """Take *one* out of the lines as if it went, its *size* counted for its disk's limit."""
        self.went(one.media_item_id)
        self._planned[one.disk_key] += size

    def with_none_gone(self) -> Lines:
        """The same lines, which lose nothing by what goes from these, nor these by them."""
        fresh = copy(self)
        fresh._gone, fresh._planned = set(), Counter()
        return fresh

    def steps(
        self,
        disk_key: str,
        *,
        may: Callable[[Candidate], bool],
        is_open: Callable[[Candidate], bool] = lambda one: True,
        size: Callable[[Candidate], int] = lambda one: one.size_bytes,
        over_limit: bool = False,
    ) -> Iterator[list[Candidate]]:
        """The titles of the disk's line in the order they go, each after the later seasons of its
        show on other disks that go with it. One of which any may not go is passed over, as is,
        but with *over_limit*, one that takes more from another disk than may go there today."""
        went: list[Candidate] = []
        # The shows a season of which stays, and with it every earlier one.
        stays: set[str | None] = set()
        for one in self.of(disk_key):
            if not one.evictable or one.show_rating_key in stays:
                continue
            found = (self._find(self._whole, key) for key in one.later if key not in self._gone)
            later = [c for c in found if c is not None and c not in went]
            goes = [*sorted(later, key=lambda season: -(season.season_number or 0)), one]
            elsewhere = going([*went, *later], size) if later else Counter()
            del elsewhere[disk_key]
            if not (over_limit or self.fits_today(elsewhere)) or not all(
                is_open(c) and may(c) for c in goes
            ):
                stays |= {one.show_rating_key} - {None}
                continue
            went += goes
            yield goes

    def choose(
        self,
        disk_key: str,
        need: int,
        *,
        may: Callable[[Candidate], bool],
        is_open: Callable[[Candidate], bool] = lambda one: True,
        size: Callable[[Candidate], int] = lambda one: one.size_bytes,
    ) -> list[Candidate]:
        """The titles next in the disk's line that free *need* bytes there, in the order they go,
        none where they cannot. *may* is asked of each only where those that are open are enough,
        for it can take long. Where only today's limit of another disk stands in the way, they are
        told all the same: more can be allowed there."""
        if sum(size(c) for c in self.of(disk_key) if c.evictable and is_open(c)) < need:
            return []
        for over_limit in (False, True):
            chosen: list[Candidate] = []
            total = 0
            for goes in self.steps(
                disk_key, may=may, is_open=is_open, size=size, over_limit=over_limit
            ):
                chosen += goes
                total += size(goes[-1])
                if total >= need:
                    return chosen
        return []

    def is_stopped(self, disk_key: str) -> bool:
        """Whether eviction has stopped on the disk."""
        found = self.conn.execute(
            "SELECT 1 FROM eviction_notices WHERE disk_key = ? AND kind = 'stopped'", (disk_key,)
        )
        return found.fetchone() is not None

    def fits_today(self, going: Mapping[str, int]) -> bool:
        """Whether each disk may lose today the bytes *going* from it."""
        for disk_key, size in going.items():
            left = left_today(self.conn, disk_key, self.cfg, self.now)
            if self.is_stopped(disk_key) or (
                left is not None and size + self._planned[disk_key] > left
            ):
                return False
        return True


def going(
    chosen: Sequence[Candidate], size: Callable[[Candidate], int] = lambda one: one.size_bytes
) -> Counter[str]:
    """By disk, the bytes that go with *chosen*."""
    found: Counter[str] = Counter()
    for one in chosen:
        found[one.disk_key] += size(one)
    return found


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
    have been untouched longest, of equal ones the one that takes fewest, else one that only
    today's limit holds, else the one that lacks least. None where room made on them would not get
    it fetched, or none is made at all. The download is of a title of *kind*, into the first folder
    of each disk; *rooms* holds what is already promised of them.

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
    found: list[tuple[int, float, int, int, Picked]] = []
    for one in mine:
        disk = by_id[one.disk_id or 0]
        root = disk.roots[0]
        lacks = rooms.lacks(root.path, kind or root.kind, size, keep)
        if lacks is None:
            continue
        short = lacks - on_the_way.get(one.disk_key, 0)
        if short <= 0:
            return Picked(disk, True)
        chosen = lines.choose(
            one.disk_key, short, may=lambda c: not is_claimed(conn, c.media_item_id)
        )
        line = lines.of(one.disk_key)
        if lines.is_stopped(one.disk_key):
            rank, among = 3, 0.0
        elif not chosen:
            rank, among = 2, float(short - sum(c.size_bytes for c in line if c.evictable))
        else:
            rank = 0 if lines.fits_today(going(chosen)) else 1
            among = max(c.place for c in chosen if c.place).timestamp()
        found.append((rank, among, len(chosen), disk.id, Picked(disk, rank == 0)))
    return min(found)[4] if found else None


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
