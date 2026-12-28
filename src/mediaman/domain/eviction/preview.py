"""What would go were the eviction settings saved as proposed: a look that changes nothing.

No pass is simulated. Each disk's line is walked, for the saved settings and for the proposed
ones, until what the disk is short of is covered, and the answer is what goes under the proposed
ones that would not under the saved ones, or not today.

Where it cannot be sure, it errs towards naming more. A title that may stay (no copy check,
files that are not as recorded) covers nothing under the proposed settings and is never taken to
go anyway, though under the saved ones its space counts, so what goes anyway is not overstated.

It reads through a connection that can only read, on which the proposed settings hide the saved
ones, so that the code which reads a disk and its line answers for them unchanged.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, QueueItem, QueueStatus
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import (
    DAILY_LIMIT_GB_RANGE,
    EvictionConfig,
    read_eviction_config,
)
from mediaman.domain.eviction.disks import LibraryDisk, frees_now, library_disks
from mediaman.domain.eviction.incoming import (
    Incoming,
    IncomingReport,
    Landing,
    foresee_engine,
)
from mediaman.domain.eviction.line import (
    ARRIVED_TODAY_FOR,
    GB,
    Candidate,
    eviction_day,
    left_today,
    line_for,
    scan_zone,
)
from mediaman.domain.eviction.playing import PlayingNow, playing_now, plex_sessions
from mediaman.domain.eviction.removed import read_there
from mediaman.domain.eviction.run import _Look, _named
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: Past this the answer is that mediaman cannot tell: whoever asks is waiting to save.
WITHIN_S = 6.0
_NAMED = 3
_NOTHING_PLAYS = PlayingNow(frozenset(), frozenset(), True)


@dataclass(frozen=True)
class Title:
    title: str
    bytes: int


@dataclass(frozen=True)
class Tally:
    count: int = 0
    bytes: int = 0


@dataclass(frozen=True)
class Held:
    """A download today's limit holds; ``limit_gb`` is the smallest limit that lets it start,
    None where only switching the limit off does."""

    disk: str
    title: str
    limit_gb: int | None


@dataclass(frozen=True)
class Preview:
    """What goes to reach the proposed settings: ``count`` titles, ``today`` of them today.

    ``at_most`` says that one of them may turn out to stay. With ``known`` False nothing else
    says anything, and ``reason`` says why.
    """

    known: bool = True
    reason: str | None = None
    titles: tuple[Title, ...] = ()
    more: int = 0
    count: int = 0
    bytes: int = 0
    today: Tally = Tally()
    at_most: bool = False
    held: tuple[Held, ...] = ()


class _CannotTell(Exception):
    """Why nothing can be said, in words for a person."""


class _Clock:
    def __init__(self) -> None:
        self.until = time.monotonic() + WITHIN_S

    def check(self) -> None:
        if time.monotonic() > self.until:
            raise _CannotTell("It took too long to work out.")


@contextmanager
def _reading(path: str, changes: Mapping[str, object]) -> Iterator[sqlite3.Connection]:
    """A connection to the database at *path* that can only read, on which the settings read as
    saved with *changes* made."""
    conn = sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA temp_store=MEMORY")
        if changes:
            # A temporary table hides the real one of its name from every query made here.
            conn.execute("CREATE TEMP TABLE settings AS SELECT * FROM main.settings")
            for key, value in changes.items():
                stored = json.dumps(value) if isinstance(value, list | dict | bool) else str(value)
                conn.execute("DELETE FROM temp.settings WHERE key = ?", (key,))
                conn.execute(
                    "INSERT INTO temp.settings (key, value, encrypted, updated_at)"
                    " VALUES (?, ?, 0, '')",
                    (key, stored),
                )
            conn.commit()
        conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()


@dataclass
class _Disk:
    """One disk as one set of settings has it."""

    conn: sqlite3.Connection
    disk: LibraryDisk
    cfg: EvictionConfig
    now: datetime
    look: _Look
    #: The titles of its line that may be evicted, in order.
    line: list[Candidate]
    #: The same as it reads a day on, when what arrived today no longer waits.
    later: Callable[[], list[Candidate]]
    #: The files more than one title tracks, which going with one title frees nothing.
    shared: frozenset[str]
    clock: _Clock
    _certain: dict[str, bool] = field(default_factory=dict)

    @property
    def keep_free(self) -> int:
        return self.cfg.keep_free_gb * GB

    @property
    def left(self) -> int | None:
        return left_today(self.conn, self.disk.disk_key, self.cfg, self.now)

    def short(self, landings: Sequence[Landing] = ()) -> int:
        return self.look.short(self.keep_free, landings)

    def certain(self, title: Candidate) -> bool:
        """Whether *title* frees what it is taken to, and will not be passed over for want of
        a copy or for files that are not as recorded."""
        found = self._certain.get(title.media_item_id)
        if found is None:
            self.clock.check()
            own = [p for p in title.paths if os.path.normpath(p) not in self.shared]
            found = title.status != "unchecked" and (
                frees_now(self.disk.disk_key, own) == title.size_bytes
            )
            self._certain[title.media_item_id] = found
        return found

    def walk(
        self,
        titles: Sequence[Candidate],
        need: int,
        *,
        all_count: bool,
        left: int | None = None,
    ) -> tuple[list[Candidate], int]:
        """*titles* in order until *need* bytes are covered or *left*, today's limit, is
        reached, with what they cover. Every title counts with *all_count*; else one that may
        stay is taken but covers nothing."""
        taken: list[Candidate] = []
        covered = 0
        for title in titles:
            if covered >= need:
                break
            counts = all_count or self.certain(title)
            if left is not None and title.size_bytes > left - covered:
                if counts:
                    break
                continue
            taken.append(title)
            if counts:
                covered += title.size_bytes
        return taken, covered

    def planned(self, covers: Callable[[int, Landing], bool]) -> int:
        """What the disk is short of with each download that *covers* says room is made for."""
        landings: list[Landing] = []
        for landing in self.look.incoming.landings:
            need = self.short([*landings, landing])
            if landing.passing and need == self.short(landings):
                continue
            if not need or covers(need, landing):
                landings.append(landing)
        return self.short(landings)

    def goes(self, *, sure: bool) -> list[Candidate]:
        """What goes in the end. *sure*: only what goes whatever turns out."""
        titles = self.line
        need = self.short(self.look.incoming.landings)
        if self.walk(titles, need, all_count=False)[1] < need:
            seen = _ids(titles)
            titles = [*titles, *(t for t in self.later() if t.media_item_id not in seen)]

        def covers(need: int, _: Landing) -> bool:
            if self.walk(titles, need, all_count=not sure)[1] < need:
                return False
            if not sure or not self.cfg.daily_limit_on:
                return True
            # One no day's limit can hold never starts.
            return self.walk(titles, need, all_count=True)[1] <= self.cfg.daily_limit_gb * GB

        return self.walk(titles, self.planned(covers), all_count=sure)[0]

    def goes_today(self, *, sure: bool) -> list[Candidate]:
        """What goes before today's limit stops it."""
        left = self.left

        def covers(need: int, _: Landing) -> bool:
            if self.walk(self.line, need, all_count=not sure)[1] < need:
                return False
            total = self.walk(self.line, need, all_count=sure)[1]
            return left is None or max(total, need) <= left

        return self.walk(self.line, self.planned(covers), all_count=sure, left=left)[0]

    def held(self) -> list[Held]:
        """The downloads today's limit holds."""
        left = self.left
        if left is None:
            return []
        row = self.conn.execute(
            "SELECT evicted_bytes, allowed_bytes FROM eviction_days WHERE disk_key = ? AND day = ?",
            (self.disk.disk_key, eviction_day(self.now, scan_zone(self.conn))),
        ).fetchone()
        gone = row[0] - row[1] if row else 0
        found: list[Held] = []

        def covers(need: int, landing: Landing) -> bool:
            total = self.walk(self.line, need, all_count=True)[1]
            if total < need:
                return False
            if total <= left:
                return True
            limit = math.ceil((gone + total) / GB)
            most = DAILY_LIMIT_GB_RANGE[1]
            found.append(Held(self.disk.disk_key, landing.title, limit if limit <= most else None))
            return False

        self.planned(covers)
        return found


def _side(
    conn: sqlite3.Connection,
    disks: Sequence[LibraryDisk],
    free: Mapping[str, int],
    foresee: Callable[[sqlite3.Connection, Sequence[LibraryDisk]], IncomingReport],
    queue: Sequence[QueueItem],
    playing: PlayingNow,
    now: datetime,
    clock: _Clock,
) -> list[_Disk]:
    """Each trusted disk of *disks* as the settings read on *conn* have it."""
    cfg = read_eviction_config(conn)
    report = foresee(conn, disks)
    out = []
    for disk in disks:
        if not disk.trusted:
            continue
        clock.check()
        line = line_for(conn, disk, playing=playing, queue=queue, cfg=cfg, now=now)

        def later(disk: LibraryDisk = disk) -> list[Candidate]:
            # What holds a title for now is left out of this look, as it lifts by itself.
            found = line_for(
                conn,
                disk,
                playing=_NOTHING_PLAYS,
                queue=(),
                cfg=cfg,
                now=now + ARRIVED_TODAY_FOR,
            )
            return [t for t in found if t.evictable]

        paths = Counter(path for t in line for path in set(map(os.path.normpath, t.paths)))
        # A file a new copy replaces is not counted on to go.
        incoming = report.by_disk.get(disk.disk_key, Incoming()).counting(lambda old: False)
        out.append(
            _Disk(
                conn,
                disk,
                cfg,
                now,
                _Look(free[disk.disk_key], incoming),
                [t for t in line if t.evictable],
                later,
                frozenset(path for path, titles in paths.items() if titles > 1),
                clock,
            )
        )
    return out


def _no_more(new: _Disk, old: _Disk) -> bool:
    """Whether *new* asks no more of the same line than *old*, with no download to cover: what
    it takes is then what *old* takes first, whatever turns out."""
    return (
        not new.look.incoming.landings
        and not old.look.incoming.landings
        and [(t.media_item_id, t.status, t.size_bytes) for t in new.line]
        == [(t.media_item_id, t.status, t.size_bytes) for t in old.line]
        and new.short() <= old.short()
    )


def _ids(titles: Sequence[Candidate]) -> set[str]:
    return {t.media_item_id for t in titles}


def _compare(new: Sequence[_Disk], old: Sequence[_Disk]) -> Preview:
    before = {d.disk.disk_key: d for d in old}
    gone: set[str] = set()
    gone_today: set[str] = set()
    for was in old:
        # Only a certain one: a title that may stay for want of a copy may go under the new
        # settings all the same.
        gone |= _ids([t for t in was.goes(sure=True) if was.certain(t)])
        gone_today |= _ids([t for t in was.goes_today(sure=True) if was.certain(t)])
    for disk in new:
        same = before.get(disk.disk.disk_key)
        if same is not None and _no_more(disk, same):
            gone |= _ids(same.goes(sure=False))
            if same.left is None or (disk.left is not None and disk.left <= same.left):
                gone_today |= _ids(same.goes_today(sure=False))

    answer: dict[str, tuple[Candidate, _Disk]] = {}
    today: dict[str, Candidate] = {}
    for disk in new:
        now = [t for t in disk.goes_today(sure=False) if t.media_item_id not in gone_today]
        today |= {t.media_item_id: t for t in now}
        ever = [t for t in disk.goes(sure=False) if t.media_item_id not in gone]
        for title in (*ever, *now):
            answer.setdefault(title.media_item_id, (title, disk))

    titles = [title for title, _ in answer.values()]
    return Preview(
        titles=tuple(Title(_named(t), t.size_bytes) for t in titles[:_NAMED]),
        more=max(len(titles) - _NAMED, 0),
        count=len(titles),
        bytes=sum(t.size_bytes for t in titles),
        today=Tally(len(today), sum(t.size_bytes for t in today.values())),
        at_most=not all(disk.certain(title) for title, disk in answer.values()),
        held=tuple(one for disk in new for one in disk.held()),
    )


def _unread_library(new: Sequence[_Disk], old: Sequence[LibraryDisk]) -> bool:
    """Whether a disk that is short counts a library it did not before and whose titles mediaman
    has none of on record, so cannot name."""
    counted = {lib for disk in old for lib in disk.library_ids}
    return any(
        disk.short(disk.look.incoming.landings)
        and not disk.conn.execute(
            "SELECT 1 FROM media_items WHERE CAST(plex_library_id AS TEXT) = ?", (lib,)
        ).fetchone()
        for disk in new
        for lib in disk.disk.library_ids
        if lib not in counted
    )


def _work_out(
    saved: sqlite3.Connection,
    proposed: sqlite3.Connection,
    now: datetime,
    read_sessions: Callable[[], Sequence[PlexSession]],
    clock: _Clock,
) -> Preview:
    # Imported where used: with downloads off the app loads no engine code as it starts.
    from mediaman.domain.engine.library import plex_paths

    old, new = library_disks(saved), library_disks(proposed)
    clock.check()
    for disk in new:
        if not disk.trusted and plex_paths.may_hold(proposed, *disk.folders):
            raise _CannotTell(f"mediaman can’t read the disk of {disk.name}.")
    # One reading of each disk for both sides, the lower where the two differ.
    free: dict[str, int] = {}
    for disk in (*old, *new):
        if disk.trusted:
            free[disk.disk_key] = min(free.get(disk.disk_key, disk.free_bytes), disk.free_bytes)
    try:
        engine = current.engine()
        queue = [
            *engine.queue(),
            *(
                QueueItem(one.ref, one.key, one.title, QueueStatus.QUEUED)
                for one, _ in engine.wishes()
            ),
        ]
        by_root, uses, wishes = engine.landing_by_disk(), engine.still_to_write(), engine.wishes()
    except EngineError as exc:
        raise _CannotTell("mediaman can’t read its downloads just now.") from exc
    playing = playing_now(saved, read_sessions)
    if not playing.readable:
        raise _CannotTell("mediaman can’t ask Plex what is playing.")
    clock.check()

    def foresee(conn: sqlite3.Connection, disks: Sequence[LibraryDisk]) -> IncomingReport:
        return foresee_engine(by_root, disks, uses, wishes, read_there(conn))

    def side(conn: sqlite3.Connection, disks: Sequence[LibraryDisk]) -> list[_Disk]:
        return _side(conn, disks, free, foresee, queue, playing, now, clock)

    new_side = side(proposed, new)
    if _unread_library(new_side, old):
        raise _CannotTell("mediaman has not read a library’s titles yet.")
    old_side = side(saved, old) if read_eviction_config(saved).mode == "on" else []
    found = _compare(new_side, old_side)
    clock.check()
    return found


def would_go(
    conn: sqlite3.Connection,
    changes: Mapping[str, object],
    *,
    secret_key: str,
    now: datetime | None = None,
    read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
) -> Preview:
    """What would be evicted were the settings saved with *changes*, each value as a save
    stores it. *conn* only tells which database to read; nothing is written to it."""
    clock = _Clock()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    try:
        with _reading(path, {}) as saved, _reading(path, changes) as proposed:
            if read_eviction_config(proposed).mode == "off" or engine_mode() != "on":
                return Preview()
            read = read_sessions or (lambda: plex_sessions(saved, secret_key))
            return _work_out(saved, proposed, now or now_utc(), read, clock)
    except _CannotTell as exc:
        return Preview(known=False, reason=str(exc))
    except Exception:  # rationale: whatever fails, the answer is "cannot tell", never "nothing"
        logger.warning("eviction: what would go could not be worked out", exc_info=True)
        return Preview(known=False, reason="mediaman couldn’t work this out just now.")
