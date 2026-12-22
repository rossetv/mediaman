"""The evictor: once a minute, room is made on each disk that needs it, and no more.

A disk needs its keep-free amount free, plus room for the downloads about to land on it.
While it has less, titles leave it in line order, one at a time, each through the guarded
removal the deletion pass uses. The disk and what its downloads have still to write are read
again before each, in that order, and the disk after each: free space must
rise, else eviction stops on that disk until an admin has it checked again. A download costs
no title until enough of the line is known to come back to cover it whole; one that the line,
or what is left of today's limit, cannot cover waits, and the admin is told in
``eviction_notices``, one row per disk.

What downloads and what lands where is read from the download engine; while it is off or not
running yet, nothing is evicted.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, OldFile, QueueItem
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.copies import check_ahead, check_now, stale_misses
from mediaman.domain.eviction.disks import (
    NO_ANSWER,
    LibraryDisk,
    disk_of_path,
    has_titles,
    library_disks,
    linked_now,
    remember_disks,
)
from mediaman.domain.eviction.incoming import (
    CannotTell,
    Incoming,
    IncomingReport,
    Landing,
    foresee_engine,
)
from mediaman.domain.eviction.line import (
    GB,
    Candidate,
    eviction_day,
    is_replacing,
    left_today,
    line_for,
    scan_zone,
)
from mediaman.domain.eviction.playing import PlayingNow, playing_now, plex_sessions
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.library.scanner.deletions import DeletionExecutor, DeletionResult
from mediaman.domain.library.scanner.import_dates import ImportDates
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    DeletionRow,
    cleanup_expired_snoozes,
    drop_eviction,
    drop_unstarted_eviction,
    fetch_deletion,
    fetch_eviction_ids,
    fetch_gone_library_ids,
    forget_finished_evictions,
    schedule_eviction,
    tracked_paths,
)
from mediaman.domain.library.scanner.repository.settings import (
    read_delete_allowed_roots_setting,
)
from mediaman.domain.setup import plex_server
from mediaman.platform.storage.deletion import paths_deletable
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.audit import log_audit
from mediaman.shared.settings_reader import get_setting, get_string_setting
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.api import Engine

logger = logging.getLogger(__name__)

#: Held for a whole pass, and by the library sync and the scan, which may drop titles from under it.
PASS_LOCK = threading.Lock()
#: The notice row of the downloads whose disk cannot be told.
CANNOT_TELL_KEY = "*"
_DISK_AUDIT_ID = "_disk:"
_RISE_READS = 3
_RISE_WAIT_SECONDS = 2.5
_DAYS_KEPT = timedelta(days=30)
#: A shortage for downloads this small evicts nothing: free space falls a little more than the
#: bytes written, by the disk's own records and a copy's last block.
_SLACK = 256 << 20
#: How long the space of files an eviction removed may take to be seen as free.
_SETTLES = timedelta(minutes=10)
#: How far ahead of the clock a removal may be noted; one later still was before it was set back.
_CLOCK_SLIP = timedelta(minutes=1)
#: The ``eviction_meta`` key of when files last went from a disk whose space is not back yet.
_REMOVED_KEY = "removed:"
#: Stands for the disk of a title that is on none known: every disk waits for its space.
_ANY_DISK = "*"
_LIBRARY_TYPES = frozenset({"movie", "show"})
#: The disks that did not answer in the last pass: a drive waking from sleep can miss one deadline.
_unanswered: set[str] = set()
#: How long a pass that has nothing to do may be skipped before one is made in full: the full pass
#: is also what checks ahead that the titles first in line have a copy to come back from.
_IDLE_SKIPS = timedelta(minutes=10)
_last_in_full: datetime | None = None


class CheckedAgain(NamedTuple):
    """A disk eviction stopped on, let go on again."""

    rise_bytes: int | None


@dataclass
class _Plan:
    """What one disk needs this pass: its keep-free amount and the downloads room is made for,
    and the downloads left waiting for room or held by today's limit."""

    disk_key: str
    keep_free: int
    landings: list[Landing] = field(default_factory=list)
    waiting: list[Landing] = field(default_factory=list)
    held: list[Landing] = field(default_factory=list)
    #: The bytes of downloads there now that go by themselves.
    leaving: int = 0
    #: The files downloads written whole are to replace.
    replaces: tuple[OldFile, ...] = ()

    def short(self, free: int) -> int:
        """The bytes the disk lacks for its keep-free amount and the downloads covered, 0 when
        it has them."""
        return self._short(free, self.landings)

    def short_for(self, landing: Landing, free: int) -> int:
        """The bytes *landing* would still lack on top of what is covered."""
        return self._short(free, [*self.landings, landing])

    def _short(self, free: int, landings: Sequence[Landing]) -> int:
        """Two things must hold: once all is done the keep-free amount is free, and until then
        each download has the room to be written at all, beside the files it replaces."""
        old = [*self.replaces, *(file for landing in landings for file in landing.replaces)]
        # By path, so that none counts twice.
        gives = sum({file.path: file.bytes for file in old}.values())
        alone = self.keep_free - free - self.leaving - gives
        staying = alone + sum(landing.bytes for landing in landings if not landing.passing)
        most = max((landing.at_once for landing in landings), default=0) - free
        return max(alone, staying if staying > _SLACK else 0, most, 0)

    def look_again(self, incoming: Incoming) -> None:
        """Take up what the downloads still do to the disk now."""
        now = {(landing.download_id, landing.passing): landing for landing in incoming.landings}
        self.leaving, self.replaces = incoming.leaving, incoming.replaces
        for held in (self.landings, self.waiting, self.held):
            known = [(landing.download_id, landing.passing) for landing in held]
            held[:] = [now[key] for key in known if key in now]

    @property
    def named(self) -> Landing | None:
        """The download a notice of the plan names."""
        return self.landings[0] if self.landings else None

    @property
    def for_title(self) -> str | None:
        return self.named.title if self.named else None

    @property
    def for_key(self) -> str | None:
        return self.named.key if self.named else None

    @property
    def detail(self) -> str:
        return f"for:{self.for_title}" if self.landings else f"keep_free:{self.disk_key}"


def _plan(
    disk: LibraryDisk,
    free: int,
    cfg: EvictionConfig,
    incoming: Incoming,
    reclaimable: int,
    left: int | None,
) -> _Plan:
    """Keep-free plus each download that the disk's reclaimable space and today's limit cover.

    A download either is covered whole or costs no title.
    """
    plan = _Plan(
        disk.disk_key, cfg.keep_free_gb * GB, leaving=incoming.leaving, replaces=incoming.replaces
    )
    for landing in incoming.landings:
        if landing.passing and landing.at_once <= free:
            continue
        short = plan.short_for(landing, free)
        if short > reclaimable:
            plan.waiting.append(landing)
        elif left is not None and short > left:
            plan.held.append(landing)
        else:
            plan.landings.append(landing)
    return plan


def _count_evicted(conn: sqlite3.Connection, disk_key: str, freed: int, now: datetime) -> None:
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES (?, ?, ?) "
        "ON CONFLICT (disk_key, day) DO UPDATE SET evicted_bytes = evicted_bytes + ?",
        (disk_key, eviction_day(now, scan_zone(conn)), freed, freed),
    )


def allow_more_today(
    conn: sqlite3.Connection,
    disk_key: str,
    now: datetime | None = None,
    *,
    actor: str | None = None,
) -> int:
    """Let one more daily limit go from the disk today; return the bytes allowed.

    The disk's limit notice goes at once, so the panel stops saying it is held; the
    next pass makes the room.
    """
    allowed = read_eviction_config(conn).daily_limit_gb * GB
    with conn:
        conn.execute(
            "INSERT INTO eviction_days (disk_key, day, allowed_bytes) VALUES (?, ?, ?) "
            "ON CONFLICT (disk_key, day) DO UPDATE SET allowed_bytes = allowed_bytes + ?",
            (disk_key, eviction_day(now or now_utc(), scan_zone(conn)), allowed, allowed),
        )
        conn.execute(
            "DELETE FROM eviction_notices WHERE disk_key = ? AND kind = 'limit'", (disk_key,)
        )
        log_audit(
            conn, _DISK_AUDIT_ID + disk_key, "eviction_allowed", f"allowed:{allowed}", actor=actor
        )
    return allowed


def check_again(
    conn: sqlite3.Connection, disk_key: str, *, actor: str | None = None
) -> CheckedAgain | None:
    """Let eviction go on again on a disk it stopped on, so the next pass reads it afresh.

    None, changing nothing, when eviction has not stopped on the disk. The rise is how far free
    space has risen since eviction stopped, None when that is not known or there is none.
    """
    row = conn.execute(
        "SELECT free_bytes FROM eviction_notices WHERE disk_key = ? AND kind = 'stopped'",
        (disk_key,),
    ).fetchone()
    if row is None:
        return None
    _note_removal(conn, disk_key, None)
    now = _free_now(disk_key)
    rise = now - row[0] if now is not None and row[0] is not None and now > row[0] else None
    with conn:
        gone = conn.execute(
            "DELETE FROM eviction_notices WHERE disk_key = ? AND kind = 'stopped'", (disk_key,)
        ).rowcount
        if gone:
            log_audit(
                conn, _DISK_AUDIT_ID + disk_key, "eviction_resumed", "check_again", actor=actor
            )
    return CheckedAgain(rise) if gone else None


def _record_facts(
    conn: sqlite3.Connection,
    audit_id: int,
    disk_key: str,
    need: int | None,
    for_title: str | None,
    keep_free: int,
    free_before: int | None = None,
    free_after: int | None = None,
    evicted_title: str | None = None,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO eviction_facts (audit_id, disk_key, need_bytes, free_before_bytes,"
        " free_after_bytes, for_title, keep_free_bytes, evicted_title)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (audit_id, disk_key, need, free_before, free_after, for_title, keep_free, evicted_title),
    )


def _notice(conn: sqlite3.Connection, disk_key: str) -> tuple[str, str | None] | None:
    row = conn.execute(
        "SELECT kind, detail FROM eviction_notices WHERE disk_key = ?", (disk_key,)
    ).fetchone()
    return None if row is None else (row[0], row[1])


def _set_notice(
    conn: sqlite3.Connection,
    disk_key: str,
    kind: str,
    detail: str | None,
    *,
    need: int | None = None,
    for_title: str | None = None,
    for_key: str | None = None,
    reclaimable: int | None = None,
    held: str | None = None,
    free: int | None = None,
    next_bytes: int | None = None,
) -> None:
    """Write the disk's notice, keeping when it began while it says the same. Commits."""
    if _notice(conn, disk_key) == (kind, detail):
        conn.execute(
            "UPDATE eviction_notices SET need_bytes = ?, reclaimable_bytes = ?, held = ?,"
            " free_bytes = ?, for_key = ?, next_bytes = ? WHERE disk_key = ?",
            (need, reclaimable, held, free, for_key, next_bytes, disk_key),
        )
    else:
        conn.execute(
            "INSERT OR REPLACE INTO eviction_notices (disk_key, kind, detail, need_bytes,"
            " for_title, updated_at, reclaimable_bytes, held, free_bytes, for_key, next_bytes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                disk_key,
                kind,
                detail,
                need,
                for_title,
                now_iso(),
                reclaimable,
                held,
                free,
                for_key,
                next_bytes,
            ),
        )
    conn.commit()


def _note_removal(conn: sqlite3.Connection, disk_key: str, at: str | None) -> None:
    """Note that files went from the disk *at* that time; None forgets it. Commits."""
    if at is None:
        conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_REMOVED_KEY + disk_key,))
    else:
        conn.execute(
            "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
            (_REMOVED_KEY + disk_key, at),
        )
    conn.commit()


def _last_removal(conn: sqlite3.Connection, disk_key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM eviction_meta WHERE key = ?", (_REMOVED_KEY + disk_key,)
    ).fetchone()
    return None if row is None else row[0]


def _clear_notice(conn: sqlite3.Connection, disk_key: str) -> None:
    conn.execute("DELETE FROM eviction_notices WHERE disk_key = ?", (disk_key,))
    conn.commit()


def _audit_change(
    conn: sqlite3.Connection,
    disk_key: str,
    before: tuple[str, str | None] | None,
    kind: str,
    detail: str | None,
    action: str,
    audit_detail: str,
    *,
    need: int | None = None,
    for_title: str | None = None,
    keep_free: int | None = None,
    evicted_title: str | None = None,
) -> None:
    """Audit *action* when the disk's notice was not already *kind* with *detail*, with the room
    still short and the keep-free amount when there is a *need*, and the title whose eviction a
    stop followed."""
    if before != (kind, detail):
        audit_id = log_audit(conn, _DISK_AUDIT_ID + disk_key, action, audit_detail)
        if need is not None and keep_free is not None:
            _record_facts(conn, audit_id, disk_key, need, for_title, keep_free)
        elif evicted_title is not None and keep_free is not None:
            _record_facts(
                conn, audit_id, disk_key, None, None, keep_free, evicted_title=evicted_title
            )
        conn.commit()


def _free_now(folder: str) -> int | None:
    """Free bytes on the disk of *folder*, read now; None when the read fails or hangs.

    A reader of its own, so no answer an earlier read left behind can stand in.
    """
    reads: DiskReads[int] = DiskReads(1)
    return reads.read(folder, lambda path: shutil.disk_usage(path).free)


def _risen(
    folder: str,
    before: int,
    freed: int,
    since: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> int | None:
    """Free bytes once they are above *before* (read at *since*, by *clock*), read up to three
    times; None if they never are.

    A download landing on the disk meanwhile can take up what went: then free space is read
    twice more, and what lands in the time since *before* is allowed for, at the pace it fell
    between those two reads. Half of *freed* must show for the space to count as risen.
    """
    for attempt in range(_RISE_READS):
        if attempt:
            sleep(_RISE_WAIT_SECONDS)
        after = _free_now(folder)
        if after is not None and after > before:
            return after
    first = _free_now(folder)
    sleep(_RISE_WAIT_SECONDS)
    last = _free_now(folder)
    if first is None or last is None:
        return None
    landed = max(first - last, 0) / _RISE_WAIT_SECONDS * (clock() - since)
    return last if last + landed >= before + freed // 2 else None


def _plex_libraries(conn: sqlite3.Connection, secret_key: str) -> Callable[[], dict[str, str]]:
    def read() -> dict[str, str]:
        plex = build_plex_from_db(conn, secret_key)
        if plex is None:
            raise LookupError("Plex is not set up")
        return {lib["id"]: lib["type"] for lib in plex.get_libraries()}

    return read


def _plex_is_known(conn: sqlite3.Connection) -> bool:
    """Whether the saved address answers as the server the libraries were chosen on. With no
    address saved nothing can be read of what plays, so the pass stops by itself."""
    url = get_string_setting(conn, "plex_url")
    if not url:
        return True
    found = plex_server.server_at(url)
    if found and plex_server.is_known_server(conn, found):
        return True
    if not found:
        plex_server.note_silent(conn)
    logger.warning("eviction: evicting nothing: %s", plex_server.trouble(conn))
    return False


def _ticked_libraries(conn: sqlite3.Connection) -> list[str]:
    ticked = get_setting(conn, "plex_libraries", default=[])
    return [str(lib) for lib in ticked] if isinstance(ticked, list) else []


class _Guards(NamedTuple):
    """What the guarded removal needs to know of Plex, the libraries and the file dates."""

    unread_libraries: Collection[str]
    gone_libraries: Collection[int]
    import_dates: ImportDates


@dataclass
class _Pass:
    conn: sqlite3.Connection
    engine: Engine
    disks: Sequence[LibraryDisk]
    cfg: EvictionConfig
    now: datetime
    read_sessions: Callable[[], Sequence[PlexSession]]
    read_libraries: Callable[[], Mapping[str, str]]
    sleep: Callable[[float], None]
    clock: Callable[[], float] = time.monotonic
    started: float = field(init=False)
    #: What each file of the library has against its going, once the disks' lines are known.
    against: Callable[[str], str] | None = None
    #: Why each file a download replaces is not counted on to go, by its path.
    uncounted: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.started = self.clock()

    def time(self) -> datetime:
        """The time now, ``now`` being when the pass began."""
        return self.now + timedelta(seconds=self.clock() - self.started)

    def settling(self, disk_key: str) -> bool:
        """Whether files went from the disk so lately that their space may not be back yet."""
        noted = (_last_removal(self.conn, key) for key in (disk_key, _ANY_DISK))
        times = (parse_iso_utc(at) for at in noted)
        return any(at and -_CLOCK_SLIP <= self.time() - at < _SETTLES for at in times)

    def remove(self, disk_key: str, action_id: int) -> DeletionResult | None:
        """Run the deletion pass on one action, noting when files went from the disk: before it
        too, for a crash part-way."""
        conn = self.conn
        earlier = _last_removal(conn, disk_key)
        _note_removal(conn, disk_key, self.time().isoformat())
        result = self.execute({action_id})
        went = result is not None and (result["deleted"] or result["reclaimed_bytes"])
        _note_removal(conn, disk_key, self.time().isoformat() if went else earlier)
        return result

    def look(self, disk: LibraryDisk) -> tuple[int, Incoming] | None:
        """What is free on *disk* now, and what the downloads still do to it; None when it
        cannot be read. What goes by itself, or is replaced, is read before the free space too,
        and the most of it taken, so that none that went in between counts as neither."""
        before = self._incoming(disk)
        free = _free_now(disk.disk_key)
        if free is None:
            return None
        now = self._incoming(disk)
        return free, replace(
            now,
            leaving=max(before.leaving, now.leaving),
            replaces=(*before.replaces, *now.replaces),
        )

    def _incoming(self, disk: LibraryDisk) -> Incoming:
        engine = self.engine
        report = foresee_engine(engine.landing_by_disk(), self.disks, engine.still_to_write())
        return report.by_disk.get(disk.disk_key, Incoming()).counting(self._goes)

    def _goes(self, old: OldFile) -> bool:
        doubt = old.doubt or (self.against(old.path) if self.against else "")
        if doubt:
            self.uncounted[old.path] = doubt
        return not doubt

    @cached_property
    def guards(self) -> _Guards | None:
        """What Plex and the engine say now, read once, at the first removal of the pass.

        None when any of it cannot be read: nothing is removed then, since a library Plex
        did not list or a date that could not be read is what the guards hold back for.
        """
        try:
            listed = dict(self.read_libraries())
            if not listed:
                raise LookupError("Plex lists no library")
            dates = ImportDates()
            dates.ensure_loaded()
        except (
            Exception
        ):  # rationale: a reading that fails holds every removal back, never the pass
            logger.warning(
                "eviction: the libraries or dates could not be read; evicting nothing",
                exc_info=True,
            )
            return None
        ticked = _ticked_libraries(self.conn)
        return _Guards(
            {lib for lib in ticked if listed.get(lib) not in _LIBRARY_TYPES},
            fetch_gone_library_ids(self.conn, listed),
            dates,
        )

    def execute(self, only: set[int]) -> DeletionResult | None:
        """Run the deletion pass on the actions *only*; None when what it must know cannot be read."""
        guards = self.guards
        if guards is None:
            return None
        return DeletionExecutor(conn=self.conn).execute(only=only, **guards._asdict())

    def all_held(self, disk: LibraryDisk) -> bool:
        """Whether the deletion pass would hold every title of *disk*: Plex's libraries cannot be
        read, or each of the disk's is one Plex does not list as films or shows."""
        guards = self.guards
        if guards is None:
            return True
        held = set(guards.unread_libraries)
        return all(lib in held for lib in disk.library_ids)

    def finish_left_over(self, playing: PlayingNow) -> None:
        """Drop the evictions a crash left lined up but never begun, and finish those that
        removed part of their title, counting what they free against today's limit.

        One never begun is dropped, not carried out: whether its title may go is asked again
        of the disk, the line and what plays now. So is one whose files are all still on disk,
        when its title plays now or its disk no longer needs the room. One that removed part
        of its title waits, kept, while its title plays, and is finished by a later pass.
        """
        conn = self.conn
        for action_id in fetch_eviction_ids(conn):
            drop_unstarted_eviction(conn, action_id)
        conn.commit()
        for action_id in fetch_eviction_ids(conn):
            row = conn.execute(
                "SELECT mi.file_path, sa.media_item_id, mi.show_rating_key, sa.scheduled_at "
                "FROM scheduled_actions sa "
                "LEFT JOIN media_items mi ON mi.id = sa.media_item_id "
                "WHERE sa.id = ? AND sa.removed_files IS NOT NULL",
                (action_id,),
            ).fetchone()
            if row is None:
                continue
            disk = disk_of_path(row[0] or "", list(self.disks))
            deletion = fetch_deletion(conn, action_id)
            plays = _plays(playing, row[1], row[2]) is not False
            if deletion is not None and _untouched(deletion):
                if plays or not self._needs_room(disk):
                    drop_eviction(conn, action_id)
                    conn.commit()
                    continue
            elif plays:
                continue
            key = disk.disk_key if disk else _ANY_DISK
            if deletion is not None and not _untouched(deletion) and not _last_removal(conn, key):
                # Files went, though nothing is left to remove: their space may not be back yet.
                _note_removal(conn, key, row[3])
            result = self.remove(key, action_id)
            if result is None:
                return
            freed = result["reclaimed_bytes"]
            if freed and disk is not None:
                _count_evicted(conn, disk.disk_key, freed, self.now)
                conn.commit()

    def _needs_room(self, disk: LibraryDisk | None) -> bool:
        """Whether *disk* can be told to have less free than it needs, were every download
        about to land on it covered; not while the space of files just gone may be to come."""
        if disk is None or not disk.trusted or self.settling(disk.disk_key):
            return False
        notice = _notice(self.conn, disk.disk_key)
        if notice is not None and notice[0] == "stopped":
            return False
        look = self.look(disk)
        if look is None:
            return False
        free, incoming = look
        return _plan(disk, free, self.cfg, incoming, sys.maxsize, None).short(free) > 0

    def plays(self, candidate: Candidate) -> bool | None:
        """Whether something plays the title now; None when that cannot be told."""
        playing: PlayingNow = playing_now(self.conn, self.read_sessions)
        return _plays(playing, candidate.media_item_id, candidate.show_rating_key)

    def evict(self, disk_key: str, candidate: Candidate, detail: str) -> int | None:
        """Remove the title through the deletion pass; bytes freed, or None if it stayed."""
        conn = self.conn
        if self.guards is None:
            return None
        action_id = schedule_eviction(conn, candidate.media_item_id, detail, now_iso())
        conn.commit()
        result = self.remove(disk_key, action_id)
        drop_unstarted_eviction(conn, action_id)
        conn.commit()
        if result is None or (not result["deleted"] and not result["reclaimed_bytes"]):
            return None
        return result["reclaimed_bytes"]


def _plays(playing: PlayingNow, media_item_id: str, show_key: str | None) -> bool | None:
    """Whether *playing* holds the title; None when what plays cannot be told."""
    if not playing.readable:
        return None
    return media_item_id in playing.media_ids or show_key in playing.show_keys


def _untouched(row: DeletionRow) -> bool:
    """Whether the deletion has removed none of its title's files: none recorded, all on disk."""
    if row.removed_paths or row.removed_bytes:
        return False
    return all(os.path.lexists(path) for path in tracked_paths(row) or [row.file_path or ""])


def _named(candidate: Candidate) -> str:
    """A film's title, or a season's as "Show · Season 2", as the rest of the app writes it."""
    if candidate.season_number is None:
        return candidate.title
    show = candidate.show_title or candidate.title
    return f"{show} \u00b7 " + (
        "Specials" if candidate.season_number == 0 else f"Season {candidate.season_number}"
    )


def _held_json(
    plan: _Plan, free: int, named: Landing | None, *, with_landings: bool = False
) -> str | None:
    """The downloads the disk leaves waiting or held by the limit, but the one its notice names;
    with *with_landings*, those room was to be made for too."""
    held = [
        {
            "title": landing.title,
            "key": landing.key,
            "kind": kind,
            "need": plan.short_for(landing, free),
        }
        for kind, landings in (
            ("waiting", plan.landings + plan.waiting if with_landings else plan.waiting),
            ("limit", plan.held),
        )
        for landing in landings
        if landing != named
    ]
    return json.dumps(held) if held else None


class _Room:
    """What one pass knows of a disk's line while it makes room: the shows a season of which
    stays, and the copy checks asked."""

    def __init__(self, run: _Pass, line: list[Candidate]) -> None:
        self.run = run
        self.line = line
        self.stays: set[str] = set()
        self.found: dict[str, bool] = {}
        self.gone: set[str] = set()

    def open(self, candidate: Candidate) -> bool:
        """Whether *candidate* may still go: no later season of its show stays this pass."""
        return candidate.show_rating_key is None or candidate.show_rating_key not in self.stays

    def stay(self, candidate: Candidate) -> None:
        """Keep *candidate*, and with a season every earlier one, so a show keeps its start."""
        if candidate.show_rating_key is not None:
            self.stays.add(candidate.show_rating_key)

    def asked(self, candidate: Candidate) -> bool:
        """Whether a copy of *candidate* could be found, asked once a pass."""
        media_id = candidate.media_item_id
        if media_id not in self.found:
            result = check_now(self.run.conn, media_id)
            self.found[media_id] = result.found
            if not result.found:
                self.stay(candidate)
        return self.found[media_id]

    def counted(self, candidate: Candidate) -> bool:
        """Whether *candidate* can be counted on to go: a stored answer may be old, so each title
        counted towards covering a download is asked afresh, once a pass."""
        return not self.run.cfg.evict_only_recoverable or self.asked(candidate)

    def covers(self, start: int, short: int) -> bool:
        """Whether the line from *start* holds *short* bytes known to come back."""
        total = 0
        for candidate in self.line[start:]:
            if total >= short:
                break
            if self.open(candidate) and self.counted(candidate):
                total += candidate.size_bytes
        return total >= short

    def reclaimable(self) -> int:
        """What the line could still free: titles not gone, not staying, not found missing."""
        return sum(
            c.size_bytes
            for c in self.line
            if c.media_item_id not in self.gone
            and self.open(c)
            and self.found.get(c.media_item_id, True)
        )


def _make_room(
    run: _Pass,
    disk: LibraryDisk,
    line: list[Candidate],
    missed_before: Collection[str],
) -> bool:
    """Evict from *disk* until it has what it needs, and tell the admin what holds it back;
    return whether its free space could not be read.

    Before each eviction made with a download in the need, the rest of the line must be known to
    cover it, asking for copies as it goes; the last download it cannot cover is let go. While
    the disk settles, the space of files just removed there may not be back yet: nothing more goes.
    """
    conn, cfg, key = run.conn, run.cfg, disk.disk_key
    before = _notice(conn, key)
    if before is not None and before[0] == "stopped":
        return False
    look = run.look(disk)
    if look is None:
        _unread(conn, key, before, missed_before)
        return True
    free, incoming = look
    evictable = [c for c in line if c.evictable]
    room = _Room(run, evictable)
    keep_free = cfg.keep_free_gb * GB
    left = left_today(conn, key, cfg, run.now)
    plan = _plan(disk, free, cfg, incoming, sum(c.size_bytes for c in evictable), left)
    short_at_start = plan.short(free)
    if short_at_start and run.settling(key):
        _set_notice(
            conn,
            key,
            "making_room",
            plan.detail,
            need=short_at_start,
            for_title=plan.for_title,
            for_key=plan.for_key,
            reclaimable=room.reclaimable(),
            held=_held_json(plan, free, plan.named),
        )
        return False
    if short_at_start:
        for path, why in run.uncounted.items():
            logger.info("eviction: %s is not counted on to go for a new copy: %s", path, why)
    by_limit = False
    # The size of a title no day's limit lets go by itself, when the line stops at one.
    over_limit = 0
    for place, candidate in enumerate(evictable):
        while plan.landings and not room.covers(place, plan.short(free)):
            plan.waiting.append(plan.landings.pop())
        if not plan.short(free):
            break
        if not room.open(candidate) or room.found.get(candidate.media_item_id) is False:
            continue
        if left is not None and candidate.size_bytes > left:
            by_limit = True
            if candidate.size_bytes > cfg.daily_limit_gb * GB:
                over_limit = candidate.size_bytes
            break
        if run.all_held(disk):
            logger.warning("eviction: the deletion pass would hold every title on %s now", key)
            _clear_notice(conn, key)
            return False
        _set_notice(
            conn,
            key,
            "making_room",
            plan.detail,
            need=plan.short(free),
            for_title=plan.for_title,
            for_key=plan.for_key,
            reclaimable=room.reclaimable(),
            held=_held_json(plan, free, plan.named),
        )
        plays = run.plays(candidate)
        if plays is None:
            logger.warning("eviction: Plex's sessions could not be read; evicting nothing more")
            _clear_notice(conn, key)
            return False
        if plays:
            room.stay(candidate)
            continue
        searched = candidate.media_item_id not in room.found
        if cfg.evict_only_recoverable and not room.asked(candidate):
            logger.info("eviction: no copy of %s can be found; it stays", candidate.title)
            continue
        if is_replacing(conn, candidate.media_item_id):
            room.stay(candidate)
            continue
        if linked_now(key, candidate.paths) is not False:
            logger.info(
                "eviction: the files of %s could not be read, or are linked; it stays",
                candidate.title,
            )
            room.found[candidate.media_item_id] = False
            continue
        if cfg.evict_only_recoverable and searched:
            # A search can take its turn and more; what plays is read again after it.
            plays = run.plays(candidate)
            if plays is None:
                logger.warning("eviction: Plex's sessions could not be read; evicting nothing more")
                _clear_notice(conn, key)
                return False
            if plays:
                room.stay(candidate)
                continue
        # The checks above can take minutes, in which downloads are written, end or are cancelled.
        look = run.look(disk)
        if look is None:
            _unread(conn, key, before, missed_before)
            return True
        start, incoming = look
        plan.look_again(incoming)
        if not plan.short(start):
            free = start
            break
        since = run.clock()
        last_audit = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
        freed = run.evict(key, candidate, plan.detail)
        if freed is None:
            room.stay(candidate)
            continue
        room.gone.add(candidate.media_item_id)
        _count_evicted(conn, key, freed, run.now)
        conn.commit()
        if left is not None:
            left = left_today(conn, key, cfg, run.now)
        after = _risen(key, start, freed, since, run.sleep, run.clock)
        # The deletion pass writes the eviction's audit entry, so its id is found after it.
        for (audit_id,) in conn.execute(
            "SELECT id FROM audit_log WHERE id > ? AND action = 'evicted' AND media_item_id = ?",
            (last_audit, candidate.media_item_id),
        ).fetchall():
            _record_facts(
                conn, audit_id, key, short_at_start, plan.for_title, keep_free, start, after
            )
        conn.commit()
        if after is None:
            logger.error(
                "eviction: free space on %s did not rise after %s was evicted; "
                "evicting nothing more there until an admin checks it again",
                key,
                candidate.title,
            )
            evicted = _named(candidate)
            _set_notice(
                conn,
                key,
                "stopped",
                "no_rise",
                for_title=evicted,
                held=_held_json(plan, start, None, with_landings=True),
                free=start,
            )
            _audit_change(
                conn,
                key,
                before,
                "stopped",
                "no_rise",
                "eviction_stopped",
                "no_rise",
                keep_free=keep_free,
                evicted_title=evicted,
            )
            return False
        _note_removal(conn, key, None)
        look = run.look(disk)
        if look is None:
            _unread(conn, key, before, missed_before)
            return True
        free, incoming = look
        plan.look_again(incoming)
    reclaimable = room.reclaimable()
    if need := plan.short(free):
        kind = "limit" if by_limit else "waiting"
        action = "eviction_limit" if by_limit else "eviction_waiting"
        _set_notice(
            conn,
            key,
            kind,
            plan.detail,
            need=need,
            for_title=plan.for_title,
            for_key=plan.for_key,
            reclaimable=reclaimable,
            held=_held_json(plan, free, plan.named),
            next_bytes=over_limit or None,
        )
        _audit_change(
            conn,
            key,
            before,
            kind,
            plan.detail,
            action,
            plan.detail,
            need=need,
            for_title=plan.for_title,
            keep_free=keep_free,
        )
    elif plan.waiting or plan.held:
        kind, action, landing = (
            ("waiting", "eviction_waiting", plan.waiting[0])
            if plan.waiting
            else ("limit", "eviction_limit", plan.held[0])
        )
        detail = f"for:{landing.title}"
        short = plan.short_for(landing, free)
        _set_notice(
            conn,
            key,
            kind,
            detail,
            need=short,
            for_title=landing.title,
            for_key=landing.key,
            reclaimable=reclaimable,
            held=_held_json(plan, free, landing),
        )
        _audit_change(
            conn,
            key,
            before,
            kind,
            detail,
            action,
            detail,
            need=short,
            for_title=landing.title,
            keep_free=keep_free,
        )
    else:
        _clear_notice(conn, key)
    return False


def _untrusted(
    conn: sqlite3.Connection, key: str, before: tuple[str, str | None] | None, reason: str | None
) -> None:
    _set_notice(conn, key, "untrusted", reason)
    _audit_change(conn, key, before, "untrusted", reason, "eviction_stopped", "untrusted")


def _unread(
    conn: sqlite3.Connection,
    key: str,
    before: tuple[str, str | None] | None,
    missed_before: Collection[str],
) -> None:
    """Tell the admin eviction stopped on the disk *key*, whose free space could not be read,
    unless it missed only this pass; a disk already told of stays as it was told."""
    if before is not None and before[0] == "untrusted":
        _set_notice(conn, key, *before)
    elif key in missed_before:
        _untrusted(conn, key, before, "the disk cannot be read")


def _hold(conn: sqlite3.Connection, disk: LibraryDisk, missed_before: Collection[str]) -> bool:
    """Tell the admin eviction stopped on the untrusted *disk*, unless no tracked title is stored
    there or it missed only this pass's deadline; return whether it did not answer.

    A disk eviction stopped on stays so, to be checked again by an admin.
    """
    key = disk.disk_key
    before = _notice(conn, key)
    no_answer = disk.reason == NO_ANSWER
    if before is not None and before[0] == "stopped":
        return no_answer
    told = before is not None and before[0] == "untrusted"
    if not told and (
        not has_titles(conn, *disk.folders) or (no_answer and key not in missed_before)
    ):
        return no_answer
    _untrusted(conn, key, before, disk.reason)
    return no_answer


def _untrusted_keys(conn: sqlite3.Connection, disk: LibraryDisk) -> list[str]:
    """*disk* and those of its folders the admin was told could not be trusted."""
    keys = {disk.disk_key, *disk.folders}
    rows = conn.execute("SELECT disk_key FROM eviction_notices WHERE kind = 'untrusted'")
    return [r[0] for r in rows if r[0] in keys]


def _trusted_again(conn: sqlite3.Connection, keys: Collection[str]) -> None:
    """Say eviction goes on again on the disks and folders *keys*, told they could not be trusted."""
    for key in keys:
        with conn:
            conn.execute(
                "DELETE FROM eviction_notices WHERE disk_key = ? AND kind = 'untrusted'", (key,)
            )
            log_audit(conn, _DISK_AUDIT_ID + key, "eviction_resumed", "trusted")


def _clear_notices_but_stopped(conn: sqlite3.Connection) -> None:
    """Clear the notices; a disk eviction stopped on stays so until an admin checks it again."""
    with conn:
        conn.execute("DELETE FROM eviction_notices WHERE kind != 'stopped'")


def _note_cannot_tell(conn: sqlite3.Connection, cannot: Sequence[CannotTell]) -> None:
    if not cannot:
        _clear_notice(conn, CANNOT_TELL_KEY)
        return
    detail = "; ".join(f"{c.title}: {c.reason}" for c in cannot)
    # Each by itself too, for Activity to ask an admin about those they can put right.
    each = json.dumps([asdict(c) for c in cannot])
    _set_notice(conn, CANNOT_TELL_KEY, "cannot_tell", detail, for_title=cannot[0].title, held=each)


def _prune(conn: sqlite3.Connection, now: datetime) -> None:
    with conn:
        conn.execute(
            "DELETE FROM eviction_days WHERE day < ?",
            (eviction_day(now - _DAYS_KEPT, scan_zone(conn)),),
        )
        forget_finished_evictions(conn)


def _against(conn: sqlite3.Connection, lines: Iterable[list[Candidate]]) -> Callable[[str], str]:
    """What tells why a library file may not go when a download replaces it, "" where it may."""
    status: dict[str, set[str]] = {}
    for candidate in (c for line in lines for c in line):
        for path in candidate.paths:
            status.setdefault(os.path.normpath(path), set()).add(candidate.status)
    roots = read_delete_allowed_roots_setting(conn, quiet=True)

    def against(path: str) -> str:
        if path not in status:
            return "Plex does not list it"
        if held := status[path] & {"kept", "playing"}:
            return f"it is {min(held)}"
        if not paths_deletable([path], roots)[path]:
            return "it is outside the folders mediaman may delete from"
        return ""

    return against


def _nothing_to_do(
    conn: sqlite3.Connection,
    cfg: EvictionConfig,
    disks: Sequence[LibraryDisk],
    report: IncomingReport,
) -> bool:
    """Whether a pass has nothing to do: every disk can be trusted and has its keep-free space
    and room for what lands on it, with no file counted on to be replaced, no download cannot be told, no eviction or notice is left over.
    Plex's sessions and the titles' line are then not worth reading, which is what makes a pass
    costly."""
    return (
        all(
            d.trusted
            and not _plan(
                d,
                d.free_bytes,
                cfg,
                report.by_disk.get(d.disk_key, Incoming()).counting(lambda old: False),
                sys.maxsize,
                None,
            ).short(d.free_bytes)
            for d in disks
        )
        and not report.cannot_tell
        and not fetch_eviction_ids(conn)
        and conn.execute("SELECT 1 FROM eviction_notices LIMIT 1").fetchone() is None
    )


def _one_pass(
    conn: sqlite3.Connection,
    now: datetime,
    read_sessions: Callable[[], Sequence[PlexSession]],
    read_libraries: Callable[[], Mapping[str, str]],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    cfg = read_eviction_config(conn)
    _prune(conn, now)
    with conn:
        cleanup_expired_snoozes(conn, now.isoformat())
    if cfg.mode == "off" or engine_mode() != "on" or library_still_in_arr(conn):
        _clear_notices_but_stopped(conn)
        return
    disks = library_disks(conn)
    remember_disks(conn, disks)
    try:
        engine = current.engine()
        queue: Sequence[QueueItem] = engine.queue()
        # After the disks' free space, which library_disks has read.
        report = foresee_engine(engine.landing_by_disk(), disks, engine.still_to_write())
    except EngineUnavailable as exc:
        logger.info("eviction: evicting nothing: %s", exc)
        return
    global _last_in_full
    if (
        _last_in_full is not None
        and timedelta(0) <= now - _last_in_full < _IDLE_SKIPS
        and _nothing_to_do(conn, cfg, disks, report)
    ):
        _unanswered.clear()
        return
    _last_in_full = now
    if not _plex_is_known(conn):
        return
    playing = playing_now(conn, read_sessions)
    if not playing.readable:
        logger.warning("eviction: Plex's sessions could not be read; evicting nothing this pass")
        return
    run = _Pass(
        conn,
        engine,
        disks,
        cfg,
        now,
        read_sessions,
        read_libraries,
        sleep,
        clock,
    )
    run.finish_left_over(playing)

    def lines() -> dict[str, list[Candidate]]:
        return {
            d.disk_key: line_for(conn, d, playing=playing, queue=queue, cfg=cfg, now=now)
            for d in disks
            if d.trusted
        }

    by_disk = lines()
    missed = stale_misses(conn, now)
    ahead = [
        [c.media_item_id for c in line if c.evictable or c.media_item_id in missed]
        for line in by_disk.values()
    ]
    if check_ahead(conn, ahead, now=now):
        by_disk = lines()

    run.against = _against(conn, by_disk.values())
    _note_cannot_tell(conn, report.cannot_tell)
    missed = set()
    for disk in disks:
        if disk.trusted:
            told = _untrusted_keys(conn, disk)
            key = disk.disk_key
            if _make_room(run, disk, by_disk[key], _unanswered):
                missed.add(disk.disk_key)
            else:
                _trusted_again(conn, told)
        elif _hold(conn, disk, _unanswered):
            missed.add(disk.disk_key)
    _unanswered.clear()
    _unanswered.update(missed)
    keys = [CANNOT_TELL_KEY, *(d.disk_key for d in disks)]
    with conn:
        # rationale: only "?" placeholders are interpolated; every value is bound
        conn.execute(
            f"DELETE FROM eviction_notices WHERE kind != 'stopped' "  # nosec B608
            f"AND disk_key NOT IN ({','.join('?' * len(keys))})",
            keys,
        )


def run_eviction(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    now: datetime | None = None,
    read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
    read_libraries: Callable[[], Mapping[str, str]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wait_seconds: float = 0.0,
) -> bool:
    """Make the room each library disk needs now, as the eviction settings say; one pass.

    *read_sessions* reads what plays on Plex and *read_libraries* the type of each library
    it lists (both from its saved address unless given). Returns False, doing nothing, while
    another pass, a library sync or a scan's storing and pruning of titles runs; the scan's
    follow-ups after that hold no pass back. With *wait_seconds* it waits that long for them
    to end first: a sync due at the same moment as every pass would otherwise leave none a turn.
    """
    if not PASS_LOCK.acquire(timeout=max(wait_seconds, 0.0)):
        logger.info("eviction: a pass, a library sync or a scan is running; skipping this one")
        return False
    try:
        _one_pass(
            conn,
            now or now_utc(),
            read_sessions or (lambda: plex_sessions(conn, secret_key)),
            read_libraries or _plex_libraries(conn, secret_key),
            sleep,
            clock,
        )
        return True
    finally:
        PASS_LOCK.release()
