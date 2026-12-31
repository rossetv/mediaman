"""What would go were the eviction settings saved as proposed: a look that changes nothing.

Each disk is reckoned day after day as the evictor's passes take it, with their own plan and
limit, for the saved settings and for the proposed ones, until neither would take any more. The
answer is what goes sooner under the proposed ones than it surely would have, which is what a save
is asked about. Asked for every title, it is all that goes under the proposed ones, which is what
is told as an amount is typed.

A title counts for its size though it may turn out to stay, as when nobody has looked for
another copy of it, so the answer may be an estimate. From the first such title on, nothing more
is taken to go anyway under the saved settings; and where the estimate comes to nothing, or a disk
stays short beside titles that may be held only for a while, the answer is that it cannot be told.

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
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from itertools import count
from pathlib import Path

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineError, QueueItem, QueueStatus
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction import across
from mediaman.domain.eviction.config import (
    DAILY_LIMIT_GB_RANGE,
    read_eviction_config,
)
from mediaman.domain.eviction.disks import LibraryDisk, frees_now, library_disks
from mediaman.domain.eviction.incoming import Incoming, IncomingReport, foresee_engine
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
from mediaman.domain.eviction.run import _Look, _named, _notice, _Pass, _plan, _Room
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.scanner.repository._protection import (
    fetch_kept_show_keys,
    fetch_protected_media_ids,
)
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: Past this the answer is that mediaman cannot tell: whoever asks is waiting to save.
WITHIN_S = 6.0
_NAMED = 3
_NOTHING_PLAYS = PlayingNow(frozenset(), frozenset(), True)
#: Later than any date a title is kept until.
_FOR_GOOD = "9999-12-31"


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
    ``titles`` names the first of them, and ``ids`` tells every one, so that a later answer can be
    held against this one.

    ``about`` says that one of them may turn out to stay, and others go instead. With ``known`` False nothing else
    says anything, and ``reason`` says why.

    ``sooner`` tells which of ``ids`` go because of what is proposed: all of them, unless every
    title was asked for, where these are named first; ``sooner_bytes`` is their size.
    ``stopped`` names the disks of some of ``ids`` that eviction has stopped on: it goes on once
    their space comes back or they are checked again, and theirs may then go at once. When is not
    known, so none of theirs is counted in ``today``.
    """

    known: bool = True
    reason: str | None = None
    titles: tuple[Title, ...] = ()
    ids: tuple[str, ...] = ()
    sooner: tuple[str, ...] = ()
    sooner_bytes: int = 0
    more: int = 0
    count: int = 0
    bytes: int = 0
    today: Tally = Tally()
    about: bool = False
    held: tuple[Held, ...] = ()
    stopped: tuple[str, ...] = ()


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
class _Course:
    """What the evictor takes from a disk, day after day."""

    #: Each title that goes, in order, with the day it does, today being 0.
    days: dict[str, int] = field(default_factory=dict)
    titles: dict[str, Candidate] = field(default_factory=dict)
    #: Those that go whatever turns out.
    sure: set[str] = field(default_factory=set)
    #: Whether the disk was short of anything.
    short: bool = False
    #: Whether it is still short of something after the last of them.
    waits: bool = False
    #: Whether a title that may turn out to stay was counted on.
    doubt: bool = False


@dataclass
class _Disk:
    """One disk as one set of settings has it."""

    run: _Pass
    disk: LibraryDisk
    look: _Look
    playing: PlayingNow
    queue: Sequence[QueueItem]
    clock: _Clock

    @cached_property
    def line(self) -> list[Candidate]:
        run = self.run
        return line_for(
            run.conn, self.disk, playing=self.playing, queue=self.queue, cfg=run.cfg, now=run.now
        )

    def line_tomorrow(self) -> list[Candidate]:
        """The line once what arrived today no longer waits, and what holds a title now is over."""
        run = self.run
        found = line_for(
            run.conn,
            self.disk,
            playing=_NOTHING_PLAYS,
            queue=(),
            cfg=run.cfg,
            now=run.now + ARRIVED_TODAY_FOR,
        )
        # A copy found by today still counts tomorrow.
        today = {t.media_item_id: t for t in self.line if t.evictable}
        return [today.get(t.media_item_id, t) for t in found if t.evictable]

    @cached_property
    def held_now(self) -> set[str]:
        """The titles held by what may go on for longer than today."""
        return {t.media_item_id for t in self.line if t.status in ("playing", "downloading")}

    @cached_property
    def shared(self) -> set[str]:
        """The files more than one title tracks, which going with one title frees nothing."""
        paths = Counter(p for t in self.line for p in set(map(os.path.normpath, t.paths)))
        return {path for path, titles in paths.items() if titles > 1}

    def as_recorded(self, title: Candidate) -> bool:
        self.clock.check()
        own = [p for p in title.paths if os.path.normpath(p) not in self.shared]
        return frees_now(self.disk.disk_key, own) == title.size_bytes

    @property
    def stopped(self) -> bool:
        """Whether eviction has stopped on the disk, as the evictor noted."""
        notice = _notice(self.run.conn, self.disk.disk_key)
        return notice is not None and notice[0] == "stopped"

    @property
    def left(self) -> int | None:
        return left_today(self.run.conn, self.disk.disk_key, self.run.cfg, self.run.now)

    def with_room_given_up(self, look: _Look) -> _Look:
        """The disk once the better copies nobody asked for are stopped that the evictor stops
        before a title goes, chosen as it chooses them."""

        def short(one: _Look) -> int:
            return one.short(self.run.keep_free, one.incoming.landings)

        while need := short(look):
            each = [
                (one.written, look.without(one)) for one in look.incoming.landings if one.yields
            ]
            best = min(each, key=lambda one: (short(one[1]), one[0]), default=None)
            if best is None or short(best[1]) >= need:
                break
            look = best[1]
        return look

    @cached_property
    def course(self) -> _Course:
        """What goes, pass after pass, until a whole day lets none go."""
        found, line = _Course(), _Line(self)
        look, left = self.look, self.left
        for day in count():
            if day == 1:
                line.line = [t for t in self.line_tomorrow() if t.media_item_id not in found.days]
            if day and self.run.cfg.daily_limit_on:
                left = self.run.cfg.daily_limit_gb * GB
            by_yesterday = len(found.days)
            while True:
                self.clock.check()
                before = len(found.days)
                look, left, waits = self._pass(line, look, left, day, found)
                if not waits or len(found.days) == before:
                    break
            if not waits or (day and before == by_yesterday):
                break
        found.short, found.waits, found.doubt = line.asked, waits, line.doubt
        return found

    def may_yet_go(self) -> bool:
        """Whether the disk stays short beside a title that is not kept for good: what holds one
        now, such as a failed copy check or a keep with an end, may end."""
        if not self.course.waits:
            return False
        stay = [t for t in self.line if t.media_item_id not in self.course.days]
        conn = self.run.conn
        kept = fetch_protected_media_ids(conn, [t.media_item_id for t in stay], _FOR_GOOD)
        shows = fetch_kept_show_keys(
            conn, sorted({t.show_rating_key for t in stay if t.show_rating_key}), _FOR_GOOD
        )
        return any(t.media_item_id not in kept and t.show_rating_key not in shows for t in stay)

    def _pass(
        self, line: _Line, look: _Look, left: int | None, day: int, found: _Course
    ) -> tuple[_Look, int | None, bool]:
        """One pass of the evictor, noted in *found*: the disk and the limit after it, and
        whether anything still waits for room."""
        look = self.with_room_given_up(look)
        plan, _ = _plan(self.run, self.disk, look, line, left)
        while need := plan.short(look):
            chosen = line.choose(need, whole=bool(plan.landings))
            fits = chosen and (left is None or sum(map(line.size, chosen)) <= left)
            if plan.landings and not fits:
                plan.held.append(plan.landings.pop())
                continue
            if not fits:
                break
            title = line.line.pop(0)
            found.days[title.media_item_id] = day
            found.titles[title.media_item_id] = title
            if not line.doubt:
                found.sure.add(title.media_item_id)
            look = replace(look, free=look.free + line.size(title))
            left = None if left is None else left - line.size(title)
        return look, left, bool(need or plan.waiting or plan.held)

    def held(self) -> list[Held]:
        """The downloads today's limit holds."""
        conn, left = self.run.conn, self.left
        look = self.with_room_given_up(self.look)
        if left is None or not look.incoming.landings:
            return []
        line = _Line(self)
        plan, _ = _plan(self.run, self.disk, look, line, left)
        if not plan.held:
            return []
        row = conn.execute(
            "SELECT evicted_bytes, allowed_bytes FROM eviction_days WHERE disk_key = ? AND day = ?",
            (self.disk.disk_key, eviction_day(self.run.now, scan_zone(conn))),
        ).fetchone()
        gone = row[0] - row[1] if row else 0
        found, before = [], []
        for landing in look.incoming.landings:
            if landing in plan.landings:
                before.append(landing)
            elif landing in plan.held:
                need = look.short(self.run.keep_free, [*before, landing])
                total = sum(map(line.size, line.choose(need, whole=True)))
                limit = math.ceil((gone + total) / GB)
                most = DAILY_LIMIT_GB_RANGE[1]
                found.append(
                    Held(self.disk.disk_key, landing.title, limit if limit <= most else None)
                )
        return found

    def asks_no_more_than(self, old: _Disk) -> bool:
        """Whether nothing can go sooner here than from *old*, the same disk as saved, whatever
        turns out."""
        mine, its = self.run.cfg, old.run.cfg
        if (
            self.disk.folders != old.disk.folders
            or self.disk.library_ids != old.disk.library_ids
            or mine.evict_only_recoverable != its.evict_only_recoverable
            or self.look != old.look
        ):
            return False
        limit, its_limit = (
            cfg.daily_limit_gb if cfg.daily_limit_on else math.inf for cfg in (mine, its)
        )
        if (mine.keep_free_gb, limit) == (its.keep_free_gb, its_limit):
            return True
        # Beside a download, less to keep free may be what lets the limit hold its room.
        return (
            not self.look.incoming.landings
            and mine.keep_free_gb <= its.keep_free_gb
            and limit <= its_limit
        )


class _Line(_Room):
    """The titles of a disk that may go, in order, the front one leaving first. Each is taken to
    have a copy, and to free what is on record unless its files say otherwise."""

    def __init__(self, on: _Disk) -> None:
        super().__init__(on.run, on.disk, on.line)
        self.on = on
        self.asked = False
        self.doubt = False

    def choose(self, need: int, *, whole: bool) -> list[Candidate]:
        self.asked = True
        if whole and sum(title.size_bytes for title in self.line) < need:
            return []
        chosen: list[Candidate] = []
        total = 0
        for title in self.line:
            chosen.append(title)
            if not self.on.as_recorded(title):
                self.sizes[title.media_item_id] = 0
                self.doubt = True
            elif title.status == "unchecked" or title.media_item_id in self.on.held_now:
                self.doubt = True
            total += self.size(title)
            if total >= need or not whole:
                return chosen
        return []


def _compare(
    new: Sequence[_Disk], old: Sequence[_Disk], sooner: Sequence[str] | None = None
) -> Preview:
    """What goes from the disks of *new* sooner than from those of *old*. With *sooner*, those
    are named first and told as the ones that go sooner; every title goes so where *old* is empty."""
    before = {d.disk.disk_key: d for d in old}
    asks = [
        disk
        for disk in new
        if (was := before.get(disk.disk.disk_key)) is None or not disk.asks_no_more_than(was)
    ]
    # The saved settings' disks are reckoned only where there is something to hold against them.
    anyway = {
        media_id: day
        for disk in (old if any(d.course.days for d in asks) else ())
        for media_id, day in disk.course.days.items()
        if media_id in disk.course.sure
    }
    going = {
        media_id: (disk.course.titles[media_id], day)
        for disk in asks
        for media_id, day in disk.course.days.items()
        if day < anyway.get(media_id, math.inf)
    }
    doubt = any(disk.course.doubt for disk in asks)
    if doubt and not going:
        raise _CannotTell("mediaman has yet to check whether the next titles in line may go.")
    if not going and any(disk.may_yet_go() for disk in asks):
        raise _CannotTell("A disk stays short of space, and titles held now may go later.")
    first = going if sooner is None else set(sooner)
    ids = sorted(going, key=lambda media_id: media_id not in first)
    titles = [going[media_id][0] for media_id in ids]
    stopped = [disk for disk in asks if disk.stopped and disk.course.days.keys() & going.keys()]
    waiting = {media_id for disk in stopped for media_id in disk.course.days}
    today = [title for key, (title, day) in going.items() if day == 0 and key not in waiting]
    return Preview(
        titles=tuple(Title(_named(t), t.size_bytes) for t in titles[:_NAMED]),
        ids=tuple(ids),
        sooner=tuple(media_id for media_id in ids if media_id in first),
        sooner_bytes=sum(going[media_id][0].size_bytes for media_id in ids if media_id in first),
        more=max(len(titles) - _NAMED, 0),
        count=len(titles),
        bytes=sum(t.size_bytes for t in titles),
        today=Tally(len(today), sum(t.size_bytes for t in today)),
        about=doubt,
        held=tuple(one for disk in new for one in disk.held()),
        stopped=tuple(disk.disk.name for disk in stopped),
    )


def _unread_library(new: Sequence[_Disk], old: Sequence[LibraryDisk]) -> bool:
    """Whether a disk that is short counts a library it did not before and whose titles mediaman
    has none of on record, so cannot name."""
    counted = {lib for disk in old for lib in disk.library_ids}
    return any(
        not disk.run.conn.execute(
            "SELECT 1 FROM media_items WHERE CAST(plex_library_id AS TEXT) = ?", (lib,)
        ).fetchone()
        and disk.course.short
        for disk in new
        for lib in disk.disk.library_ids
        if lib not in counted
    )


def _look_at(
    run: _Pass, disk: LibraryDisk, free: Mapping[str, int], report: IncomingReport
) -> _Look:
    """*disk* as the evictor finds it, but that nothing is noted of what the downloads have there."""
    coming = run.coming(disk)
    if coming is None:
        raise _CannotTell(f"mediaman can’t read the disk of {disk.name}.")
    incoming = report.by_disk.get(disk.disk_key, Incoming()).counting(run._goes)
    return _Look(free[disk.disk_key], incoming, *coming)


def _work_out(
    saved: sqlite3.Connection,
    proposed: sqlite3.Connection,
    now: datetime,
    read_sessions: Callable[[], Sequence[PlexSession]],
    clock: _Clock,
    every: bool,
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
    # Each disk's line is read once, however often it is asked what waits for room.
    lines = across.Lines(saved, now=now, disks=old)
    try:
        engine: Engine = current.engine()
        queue = [
            *engine.queue(),
            *(
                QueueItem(one.ref, one.key, one.title, QueueStatus.QUEUED)
                for one, _ in engine.wishes(lines)
            ),
        ]
        by_root, uses = engine.landing_by_disk(), engine.still_to_write()
        wishes = engine.wishes(lines)
    except EngineError as exc:
        raise _CannotTell("mediaman can’t read its downloads just now.") from exc
    playing = playing_now(saved, read_sessions)
    if not playing.readable:
        raise _CannotTell("mediaman can’t ask Plex what is playing.")
    clock.check()

    def side(conn: sqlite3.Connection, disks: Sequence[LibraryDisk]) -> list[_Disk]:
        report = foresee_engine(by_root, disks, uses, wishes, read_there(conn))
        run = _Pass(conn, engine, disks, read_eviction_config(conn), now, read_sessions, dict)
        return [
            _Disk(run, disk, _look_at(run, disk, free, report), playing, queue, clock)
            for disk in disks
            if disk.trusted
        ]

    new_side = side(proposed, new)
    if _unread_library(new_side, old):
        raise _CannotTell("mediaman has not read a library’s titles yet.")
    old_side = side(saved, old) if read_eviction_config(saved).mode == "on" else []
    found = _compare(new_side, old_side)
    if every:
        # With nothing held against it, everything the proposed settings take is told.
        found = _compare(new_side, [], found.ids)
    clock.check()
    return found


def would_go(
    conn: sqlite3.Connection,
    changes: Mapping[str, object],
    *,
    secret_key: str,
    now: datetime | None = None,
    read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
    every: bool = False,
) -> Preview:
    """What would be evicted were the settings saved with *changes*, each value as a save
    stores it: what goes sooner for them, or with *every* all that has to go for them, what
    would go without them too. *conn* only tells which database to read; nothing is written
    to it."""
    clock = _Clock()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    try:
        with _reading(path, {}) as saved, _reading(path, changes) as proposed:
            if read_eviction_config(proposed).mode == "off" or engine_mode() != "on":
                return Preview()
            read = read_sessions or (lambda: plex_sessions(saved, secret_key))
            return _work_out(saved, proposed, now or now_utc(), read, clock, every)
    except _CannotTell as exc:
        return Preview(known=False, reason=str(exc))
    except Exception:  # rationale: whatever fails, the answer is "cannot tell", never "nothing"
        logger.warning("eviction: what would go could not be worked out", exc_info=True)
        return Preview(known=False, reason="mediaman couldn’t work this out just now.")
