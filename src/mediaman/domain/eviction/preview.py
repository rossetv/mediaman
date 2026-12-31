"""What would go were the eviction settings saved as proposed: a look that changes nothing.

Each disk is reckoned day after day as the evictor's passes take it, with their own plan and
limit, for the saved settings and for the proposed ones, until neither would take any more. The
answer is what goes sooner under the proposed ones than it surely would have, which is what a save
is asked about. Asked for every title, it is all that goes under the proposed ones, which is what
is told as an amount is typed. What goes from another disk together with a title goes for the
disk that title is on.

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
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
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
from mediaman.domain.eviction.disks import (
    LibraryDisk,
    answering_roots,
    frees_now,
    library_disks,
)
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
    paths_on,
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
from mediaman.platform.storage.deletion import paths_deletable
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
    #: The disks' lines once what arrived today no longer waits, and what holds a title now is over.
    tomorrow: across.Lines
    clock: _Clock
    #: Every disk under the same settings, by its key.
    disks: Mapping[str, _Disk]

    @cached_property
    def line(self) -> list[Candidate]:
        return self.run.lines.of(self.disk.disk_key)

    @cached_property
    def may_go_today(self) -> dict[str, Candidate]:
        return {t.media_item_id: t for t in self.line if t.evictable}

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

    def in_doubt(self, title: Candidate) -> bool:
        """Whether *title*, whose files are as recorded, may turn out to stay."""
        # A copy found by today still counts tomorrow.
        found = self.may_go_today.get(title.media_item_id, title)
        return found.status == "unchecked" or title.media_item_id in self.held_now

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
                line.go_on(self.tomorrow, found.days)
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
            if plan.landings:
                if line.left_out(plan, plan.landings[-1], chosen, left):
                    plan.landings.pop()
                    continue
            elif not chosen or (left is not None and line.frees(chosen) > left):
                break
            title = chosen[0]
            line.lines.went(title.media_item_id)
            found.days[title.media_item_id] = day
            found.titles[title.media_item_id] = title
            if not line.doubt:
                found.sure.add(title.media_item_id)
            freed = line.frees([title])
            look = replace(look, free=look.free + freed)
            left = None if left is None else left - freed
        return look, left, bool(need or plan.waiting or plan.held or plan.held_there)

    def held(self) -> list[Held]:
        """The downloads today's limit holds."""
        conn, left = self.run.conn, self.left
        look = self.with_room_given_up(self.look)
        if left is None or not look.incoming.landings:
            return []
        line = _Line(self)
        plan, _ = _plan(self.run, self.disk, look, line, left)

        def told(key: str, landing: Landing, total: int) -> Held:
            row = conn.execute(
                "SELECT evicted_bytes, allowed_bytes FROM eviction_days"
                " WHERE disk_key = ? AND day = ?",
                (key, eviction_day(self.run.now, scan_zone(conn))),
            ).fetchone()
            limit = math.ceil(((row[0] - row[1] if row else 0) + total) / GB)
            return Held(key, landing.title, limit if limit <= DAILY_LIMIT_GB_RANGE[1] else None)

        found, before = [], []
        for landing in look.incoming.landings:
            if landing in plan.landings:
                before.append(landing)
            elif landing in plan.held:
                need = look.short(self.run.keep_free, [*before, landing])
                total = line.frees(line.choose(need, whole=True))
                found.append(told(self.disk.disk_key, landing, total))
        return found + [told(*one) for one in plan.held_there]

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
    """The titles that may go for a disk, in order, each leaving only its own copy of the lines.
    Each is taken to have a copy, and to free what is on record unless its files say otherwise."""

    def __init__(self, on: _Disk) -> None:
        super().__init__(on.run, on.disk, on.line)
        self.disks = on.disks
        self.asked = False
        self.doubt = False
        self.go_on(on.run.lines)

    def go_on(self, lines: across.Lines, without: Iterable[str] = ()) -> None:
        self.lines = lines.with_none_gone()
        for media_item_id in without:
            self.lines.went(media_item_id)

    def choose(self, need: int, *, whole: bool) -> list[Candidate]:
        self.asked = True
        return super().choose(need, whole=whole)

    def _comes_back(self, candidate: Candidate) -> bool:
        on = self.disks[candidate.disk_key]
        if not on.as_recorded(candidate):
            self.sizes[candidate.media_item_id] = 0
            self.doubt = True
        elif on.in_doubt(candidate):
            self.doubt = True
        return True


def _soonest(disks: Iterable[_Disk], *, sure: bool = False) -> dict[str, tuple[Candidate, int]]:
    """What goes from *disks*, only what does whatever turns out with *sure*, and the day it does:
    the first, where it would go for more than one of them."""
    found: dict[str, tuple[Candidate, int]] = {}
    for course in (disk.course for disk in disks):
        for media_id, day in course.days.items():
            if sure and media_id not in course.sure:
                continue
            if media_id not in found or day < found[media_id][1]:
                found[media_id] = (course.titles[media_id], day)
    return found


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
    anyway = _soonest(old if any(d.course.days for d in asks) else (), sure=True)
    going = {
        media_id: (title, day)
        for media_id, (title, day) in _soonest(asks).items()
        if media_id not in anyway or day < anyway[media_id][1]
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
    # Each file is looked at once, for every line it is in.
    looked_at = [
        path
        for conn, disks in ((saved, old), (proposed, new))
        for disk in disks
        if disk.trusted
        for path in paths_on(conn, disk)
    ]
    may = paths_deletable(looked_at, answering_roots())
    clock.check()
    # Each disk's line is read once, however often it is asked what waits for room.
    lines = across.Lines(saved, now=now, disks=old, may=may)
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
        cfg = read_eviction_config(conn)
        run = _Pass(conn, engine, disks, cfg, now, read_sessions, dict)
        run.lines, tomorrow = (
            across.Lines(conn, cfg=cfg, now=at, disks=disks, playing=plays, queue=coming, may=may)
            for at, plays, coming in (
                (now, playing, queue),
                (now + ARRIVED_TODAY_FOR, _NOTHING_PLAYS, ()),
            )
        )
        found: dict[str, _Disk] = {}
        for disk in disks:
            if disk.trusted:
                look = _look_at(run, disk, free, report)
                found[disk.disk_key] = _Disk(run, disk, look, tomorrow, clock, found)
        return list(found.values())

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
