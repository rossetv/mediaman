"""The evictor: once a minute, room is made on each disk that needs it, and no more.

A disk needs its keep-free amount free, plus room for the downloads about to land on it.
While it has less, titles leave it in line order, one at a time, each through the guarded
removal the deletion pass uses, and the disk is read again after each: free space must
rise, else eviction stops on that disk until an admin has it checked again. A download costs
no title until enough of the line is known to come back to cover it whole; one that the line,
or what is left of today's limit, cannot cover waits, and the admin is told in
``eviction_notices``, one row per disk.

With the download engine on, what downloads and what lands where is read from the engine and
no Radarr or Sonarr is asked; while the engine is not running yet, nothing is evicted.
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
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from typing import TYPE_CHECKING, Literal, NamedTuple

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.build import (
    arr_key_unreadable,
    build_radarr_from_db,
    build_sonarr_from_db,
)
from mediaman.domain.acquisition.removal import ArrRefused, plan_movie, plan_season
from mediaman.domain.engine.api import EngineUnavailable, QueueItem
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.copies import check_ahead, check_now, stale_misses
from mediaman.domain.eviction.disks import (
    NO_ANSWER,
    LibraryDisk,
    disk_of_path,
    has_titles,
    library_disks,
    linked_now,
)
from mediaman.domain.eviction.incoming import (
    ArrView,
    CannotTell,
    DiskIncoming,
    IncomingReport,
    Landing,
    _read,
    foresee,
    foresee_engine,
    room_made_for,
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
from mediaman.domain.eviction.playing import PlayingNow, playing_now
from mediaman.domain.library.activity.sources import PlexActivity, PlexSession
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.library.scanner.arr_dates import ArrDateCache
from mediaman.domain.library.scanner.deletions import DeletionExecutor, DeletionResult
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    _ARR_FREED_KEY,
    DeletionRow,
    arr_delete_asked_at,
    cleanup_expired_snoozes,
    drop_eviction,
    drop_unstarted_eviction,
    fetch_deletion,
    fetch_eviction_ids,
    fetch_gone_library_ids,
    forget_finished_evictions,
    schedule_eviction,
    take_arr_freed,
    tracked_paths,
)
from mediaman.platform.http import allowed_outbound_hosts
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.audit import log_audit
from mediaman.shared.settings_reader import get_setting, get_string_setting
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.acquisition.base import ArrClient

logger = logging.getLogger(__name__)

#: Held for a whole pass, and by the library sync and the scan, which may drop titles from under it.
PASS_LOCK = threading.Lock()
#: The notice row of the downloads whose disk cannot be told.
CANNOT_TELL_KEY = "*"
_DISK_AUDIT_ID = "_disk:"
_RISE_READS = 3
_RISE_WAIT_SECONDS = 2.5
_DAYS_KEPT = timedelta(days=30)
_LIBRARY_TYPES = frozenset({"movie", "show"})
#: How long a delete Radarr/Sonarr accepted is waited on to take the files it left on disk.
_ARR_DELETE_WAIT = timedelta(hours=72)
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
    reserved: int = 0

    @property
    def need(self) -> int:
        """Keep-free and the downloads covered, with what earlier covered downloads have yet to
        write when there is one; with none the disk is asked for its keep-free alone."""
        if not self.landings:
            return self.keep_free
        return self.keep_free + self.reserved + sum(landing.bytes for landing in self.landings)

    def short_for(self, landing: Landing, free: int) -> int:
        """The bytes *landing* would still lack on top of what is covered."""
        return self.need + landing.bytes - free + (0 if self.landings else self.reserved)

    @property
    def for_title(self) -> str | None:
        return self.landings[0].title if self.landings else None

    @property
    def detail(self) -> str:
        return f"for:{self.for_title}" if self.landings else f"keep_free:{self.disk_key}"


def _plan(
    disk: LibraryDisk,
    free: int,
    cfg: EvictionConfig,
    incoming: DiskIncoming | None,
    reclaimable: int,
    left: int | None,
) -> _Plan:
    """Keep-free plus each download that the disk's reclaimable space and today's limit cover.

    A download either is covered whole or costs no title.
    """
    plan = _Plan(
        disk.disk_key, cfg.keep_free_gb * GB, reserved=incoming.reserved if incoming else 0
    )
    for landing in incoming.landings if incoming else ():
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
    reclaimable: int | None = None,
    held: str | None = None,
    free: int | None = None,
) -> None:
    """Write the disk's notice, keeping when it began while it says the same. Commits."""
    if _notice(conn, disk_key) == (kind, detail):
        conn.execute(
            "UPDATE eviction_notices SET need_bytes = ?, reclaimable_bytes = ?, held = ?,"
            " free_bytes = ? WHERE disk_key = ?",
            (need, reclaimable, held, free, disk_key),
        )
    else:
        conn.execute(
            "INSERT OR REPLACE INTO eviction_notices (disk_key, kind, detail, need_bytes,"
            " for_title, updated_at, reclaimable_bytes, held, free_bytes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (disk_key, kind, detail, need, for_title, now_iso(), reclaimable, held, free),
        )
    conn.commit()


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


def _plex_sessions(conn: sqlite3.Connection, secret_key: str) -> Callable[[], list[PlexSession]]:
    def read() -> list[PlexSession]:
        url = get_string_setting(conn, "plex_url")
        token = get_string_setting(conn, "plex_token", secret_key=secret_key)
        return PlexActivity(url, token, allowed_hosts=allowed_outbound_hosts(conn)).sessions()

    return read


def _plex_libraries(conn: sqlite3.Connection, secret_key: str) -> Callable[[], dict[str, str]]:
    def read() -> dict[str, str]:
        plex = build_plex_from_db(conn, secret_key)
        if plex is None:
            raise LookupError("Plex is not set up")
        return {lib["id"]: lib["type"] for lib in plex.get_libraries()}

    return read


def _ticked_libraries(conn: sqlite3.Connection) -> list[str]:
    ticked = get_setting(conn, "plex_libraries", default=[])
    return [str(lib) for lib in ticked] if isinstance(ticked, list) else []


class _Guards(NamedTuple):
    """What the guarded removal needs to know of Plex, the libraries and Radarr/Sonarr."""

    unread_libraries: Collection[str]
    gone_libraries: Collection[int]
    arr_dates: ArrDateCache


@dataclass
class _Pass:
    conn: sqlite3.Connection
    secret_key: str
    cfg: EvictionConfig
    now: datetime
    read_sessions: Callable[[], Sequence[PlexSession]]
    read_libraries: Callable[[], Mapping[str, str]]
    sleep: Callable[[float], None]
    clients: dict[str, ArrClient | None]
    unusable_arrs: set[str]
    disks: Sequence[LibraryDisk]
    clock: Callable[[], float] = time.monotonic

    def executor(self) -> DeletionExecutor:
        return DeletionExecutor(
            conn=self.conn,
            radarr_client=self.clients["Radarr"],
            sonarr_client=self.clients["Sonarr"],
            unusable_arrs=self.unusable_arrs,
        )

    @cached_property
    def guards(self) -> _Guards | None:
        """What Plex and Radarr/Sonarr say now, read once, at the first removal of the pass.

        None when any of it cannot be read: nothing is removed then, since a library Plex
        did not list or a date Radarr/Sonarr did not give is what the guards hold back for.
        """
        try:
            listed = dict(self.read_libraries())
            if not listed:
                raise LookupError("Plex lists no library")
            dates = ArrDateCache(
                radarr_client=self.clients["Radarr"],
                sonarr_client=self.clients["Sonarr"],
                unusable=self.unusable_arrs,
            )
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
        result = self.executor().execute(only=only, **guards._asdict())
        self.count_arr_freed()
        return result

    def count_arr_freed(self) -> None:
        """Count to the day it was seen gone what Radarr/Sonarr took of an eviction; the
        deletion pass that saw it, or startup recovery, credits it to the row alone.

        What no trusted disk holds stays noted for a later pass to count, rather than being
        lost or charged to a folder that is not a disk."""
        conn = self.conn
        disks = list(self.disks)

        def place(path: str) -> str | None:
            disk = disk_of_path(path, disks)
            return disk.disk_key if disk is not None and disk.trusted else None

        for disk_key, seen, size in take_arr_freed(conn, place, self.now - _DAYS_KEPT):
            if size:
                _count_evicted(conn, disk_key, size, datetime.fromisoformat(seen))
        conn.commit()

    def all_held(self, disk: LibraryDisk) -> bool:
        """Whether the deletion pass would hold every title of *disk*: Plex's libraries cannot be
        read, or each of the disk's is one Plex does not list as films or shows."""
        guards = self.guards
        if guards is None:
            return True
        held = set(guards.unread_libraries)
        return all(lib in held for lib in disk.library_ids)

    def finish_left_over(
        self, disks: Sequence[LibraryDisk], report: IncomingReport, playing: PlayingNow
    ) -> None:
        """Drop the evictions a crash left lined up but never begun, and finish those that
        removed part of their title, counting what they free against today's limit.

        One never begun is dropped, not carried out: whether its title may go is asked again
        of the disk, the line and what plays now. So is one whose files are all still on disk
        though Radarr/Sonarr was asked to delete them, when its title plays now or its disk no
        longer needs the room, and the service still holds them. One the service may have
        taken is kept and not carried out again, for the files' going to be booked, until it has
        waited long enough with the files still there and the service holding none of them: it is
        dropped then, its files left as they are, and the title goes back to the line. One that
        removed part of its title waits, kept, while its title plays, and is finished by a later pass.
        """
        conn = self.conn
        for action_id in fetch_eviction_ids(conn):
            drop_unstarted_eviction(conn, action_id)
        conn.commit()
        for action_id in fetch_eviction_ids(conn):
            row = conn.execute(
                "SELECT mi.file_path, sa.media_item_id, mi.show_rating_key "
                "FROM scheduled_actions sa "
                "LEFT JOIN media_items mi ON mi.id = sa.media_item_id "
                "WHERE sa.id = ? AND sa.removed_files IS NOT NULL",
                (action_id,),
            ).fetchone()
            if row is None:
                continue
            disk = disk_of_path(row[0] or "", list(disks))
            deletion = fetch_deletion(conn, action_id)
            plays = _plays(playing, row[1], row[2]) is not False
            if deletion is not None and _untouched(deletion):
                answer = self._arr_answer(deletion)
                if answer == "gone":
                    if self._waited_out(arr_delete_asked_at(conn, action_id, self.now.isoformat())):
                        self._let_go(deletion)
                    conn.commit()
                    continue
                if answer != "holds":
                    continue
                if plays or not self._needs_room(disk, report):
                    drop_eviction(conn, action_id)
                    conn.commit()
                    continue
            elif plays:
                continue
            result = self.execute({action_id})
            if result is None:
                return
            freed = result["reclaimed_bytes"]
            if freed and disk is not None:
                _count_evicted(conn, disk.disk_key, freed, self.now)
                conn.commit()

    def _arr_answer(self, row: DeletionRow) -> Literal["holds", "gone", "unsure"]:
        """Whether a delete Radarr/Sonarr was asked for of *row* may have been taken: "holds"
        when it was not asked or still holds the title's files, "gone" when it holds none of
        them, and "unsure" when it cannot be asked.

        A delete it accepted takes the files whatever mediaman does after.
        """
        if not row.arr_removal:
            return "holds"
        movie = row.media_type == "movie"
        service = "Radarr" if movie else "Sonarr"
        client = self.clients[service]
        if client is None:
            return "unsure" if service in self.unusable_arrs else "holds"
        # No write may be held through the request below.
        self.conn.commit()
        try:
            plan = (
                plan_movie(
                    client,
                    stored_id=row.radarr_id,
                    tmdb_id=row.tmdb_id,
                    tracked_files=row.tracked_files or [],
                )
                if movie
                else plan_season(
                    client,
                    stored_id=row.sonarr_id,
                    tvdb_id=row.tvdb_id,
                    season=row.season_number,
                    tracked_files=row.tracked_files or [],
                )
            )
        except ArrRefused:
            return "holds"
        # rationale: a service that cannot answer may have taken the delete; ask again next pass
        except Exception:
            logger.warning(
                "eviction: %s could not be asked whether it took the delete of %r",
                service,
                row.title,
                exc_info=True,
            )
            return "unsure"
        return "gone" if plan is None else "holds"

    def _waited_out(self, asked_at: str | None) -> bool:
        """Whether a delete asked at *asked_at* has had its time to take the files."""
        asked = parse_iso_utc(asked_at)
        return asked is not None and self.now - asked >= _ARR_DELETE_WAIT

    def _let_go(self, row: DeletionRow) -> None:
        """Drop the eviction of a title whose files a delete Radarr/Sonarr accepted long ago
        left on disk, so the title goes back to the line; its files are left as they are."""
        service = "Radarr" if row.media_type == "movie" else "Sonarr"
        if drop_eviction(self.conn, row.id):
            log_audit(
                self.conn,
                row.media_item_id,
                "delete_incomplete",
                f"Not deleted: {row.title} — {service} took the delete but left its files on "
                "disk; mediaman stopped waiting for it",
            )
            logger.warning(
                "eviction: %s left the files of %r after taking their delete; letting it go",
                service,
                row.title,
            )
        self.conn.commit()

    def _needs_room(self, disk: LibraryDisk | None, report: IncomingReport) -> bool:
        """Whether *disk* can be told to have less free than it needs, were every download
        about to land on it covered."""
        if disk is None or not disk.trusted:
            return False
        notice = _notice(self.conn, disk.disk_key)
        if notice is not None and notice[0] == "stopped":
            return False
        free = _free_now(disk.disk_key)
        if free is None:
            return False
        plan = _plan(disk, free, self.cfg, report.by_disk.get(disk.disk_key), sys.maxsize, None)
        return free < plan.need

    def plays(self, candidate: Candidate) -> bool | None:
        """Whether something plays the title now; None when that cannot be told."""
        playing: PlayingNow = playing_now(self.conn, self.read_sessions)
        return _plays(playing, candidate.media_item_id, candidate.show_rating_key)

    def evict(self, candidate: Candidate, detail: str) -> int | None:
        """Remove the title through the deletion pass; bytes freed, or None if it stayed."""
        conn = self.conn
        if self.guards is None:
            return None
        action_id = schedule_eviction(conn, candidate.media_item_id, detail, now_iso())
        conn.commit()
        result = self.execute({action_id})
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
    plan: _Plan, free: int, named: str | None, *, with_landings: bool = False
) -> str | None:
    """The downloads the disk leaves waiting or held by the limit, but the one its notice names;
    with *with_landings*, those room was to be made for too."""
    held = [
        {"title": landing.title, "kind": kind, "need": plan.short_for(landing, free)}
        for kind, landings in (
            ("waiting", plan.landings + plan.waiting if with_landings else plan.waiting),
            ("limit", plan.held),
        )
        for landing in landings
        if landing.title != named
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
            result = check_now(self.run.conn, media_id, secret_key=self.run.secret_key)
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
    incoming: DiskIncoming | None,
    missed_before: Collection[str],
) -> bool:
    """Evict from *disk* until it has what it needs, and tell the admin what holds it back;
    return whether its free space could not be read.

    Before each eviction made with a download in the need, the rest of the line must be known to
    cover it, asking for copies as it goes; the last download it cannot cover is let go.
    """
    conn, cfg, key = run.conn, run.cfg, disk.disk_key
    before = _notice(conn, key)
    if before is not None and before[0] == "stopped":
        return False
    free = _free_now(key)
    if free is None:
        _unread(conn, key, before, missed_before)
        return True
    evictable = [c for c in line if c.evictable]
    room = _Room(run, evictable)
    keep_free = cfg.keep_free_gb * GB
    left = left_today(conn, key, cfg, run.now)
    plan = _plan(disk, free, cfg, incoming, sum(c.size_bytes for c in evictable), left)
    short_at_start = plan.need - free
    by_limit = False
    for place, candidate in enumerate(evictable):
        while plan.landings and not room.covers(place, plan.need - free):
            plan.waiting.append(plan.landings.pop())
        if free >= plan.need:
            break
        if not room.open(candidate) or room.found.get(candidate.media_item_id) is False:
            continue
        if left is not None and candidate.size_bytes > left:
            by_limit = True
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
            need=plan.need - free,
            for_title=plan.for_title,
            reclaimable=room.reclaimable(),
            held=_held_json(plan, free, plan.for_title),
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
        start = _free_now(key)
        if start is None:
            _unread(conn, key, before, missed_before)
            return True
        since = run.clock()
        last_audit = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
        freed = run.evict(candidate, plan.detail)
        if freed is None:
            room.stay(candidate)
            continue
        room.gone.add(candidate.media_item_id)
        _count_evicted(conn, key, freed, run.now)
        conn.commit()
        if left is not None:
            # Read again: the pass may also have counted what Radarr/Sonarr took meanwhile.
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
        free = after
    reclaimable = room.reclaimable()
    if free < plan.need:
        kind = "limit" if by_limit else "waiting"
        action = "eviction_limit" if by_limit else "eviction_waiting"
        need = plan.need - free
        _set_notice(
            conn,
            key,
            kind,
            plan.detail,
            need=need,
            for_title=plan.for_title,
            reclaimable=reclaimable,
            held=_held_json(plan, free, plan.for_title),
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
            reclaimable=reclaimable,
            held=_held_json(plan, free, landing.title),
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
    if free >= plan.need:
        room_made_for(key, free, plan.landings)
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
    _set_notice(conn, CANNOT_TELL_KEY, "cannot_tell", detail, for_title=cannot[0].title)


def _prune(conn: sqlite3.Connection, now: datetime) -> None:
    with conn:
        conn.execute(
            "DELETE FROM eviction_days WHERE day < ?",
            (eviction_day(now - _DAYS_KEPT, scan_zone(conn)),),
        )
        forget_finished_evictions(conn)


def _arr_clients(conn: sqlite3.Connection, secret_key: str) -> dict[str, ArrClient | None]:
    return {
        "Radarr": build_radarr_from_db(conn, secret_key),
        "Sonarr": build_sonarr_from_db(conn, secret_key),
    }


def _unusable_arrs(
    conn: sqlite3.Connection, secret_key: str, clients: dict[str, ArrClient | None]
) -> set[str]:
    """The services set up whose saved key cannot be read, so their titles stay marked."""
    return {
        name
        for name, client in clients.items()
        if client is None and arr_key_unreadable(conn, name.lower(), secret_key)
    }


def _nothing_to_do(
    conn: sqlite3.Connection,
    cfg: EvictionConfig,
    disks: Sequence[LibraryDisk],
    report: IncomingReport,
) -> bool:
    """Whether a pass has nothing to do: every disk can be trusted and has its keep-free space
    and more, no download is about to land or cannot be told, no eviction or notice is left over.
    Plex's sessions and the titles' line are then not worth reading, which is what makes a pass
    costly."""
    return (
        all(d.trusted and d.free_bytes >= cfg.keep_free_gb * GB for d in disks)
        and not report.by_disk
        and not report.cannot_tell
        and not fetch_eviction_ids(conn)
        and conn.execute("SELECT 1 FROM eviction_notices LIMIT 1").fetchone() is None
        and conn.execute(
            "SELECT 1 FROM eviction_meta WHERE key LIKE ? LIMIT 1", (f"{_ARR_FREED_KEY}%",)
        ).fetchone()
        is None
    )


def _one_pass(
    conn: sqlite3.Connection,
    secret_key: str,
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
    if cfg.mode == "off":
        _clear_notices_but_stopped(conn)
        return
    disks = library_disks(conn)
    queue: Sequence[Mapping[str, object]] | Sequence[QueueItem] | None
    try:
        engine = arr_or_engine.engine_or_none()
        if engine is None:
            clients = _arr_clients(conn, secret_key)
            views: list[ArrView] = [_read(name, c) for name, c in clients.items() if c is not None]
            report = foresee(views, disks)
            queue = (
                None if any(not v.readable for v in views) else [r for v in views for r in v.queue]
            )
        else:
            clients = {"Radarr": None, "Sonarr": None}
            report = foresee_engine(engine.landing_by_disk(), disks)
            queue = engine.queue()
    except EngineUnavailable:
        logger.warning("eviction: the download engine is not running yet; evicting nothing")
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
    playing = playing_now(conn, read_sessions)
    if not playing.readable:
        logger.warning("eviction: Plex's sessions could not be read; evicting nothing this pass")
        return
    run = _Pass(
        conn,
        secret_key,
        cfg,
        now,
        read_sessions,
        read_libraries,
        sleep,
        clients,
        _unusable_arrs(conn, secret_key, clients) if engine is None else set(),
        disks,
        clock,
    )
    run.count_arr_freed()
    run.finish_left_over(disks, report, playing)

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
    if check_ahead(conn, ahead, secret_key=secret_key, now=now):
        by_disk = lines()

    _note_cannot_tell(conn, report.cannot_tell)
    missed = set()
    for disk in disks:
        if disk.trusted:
            told = _untrusted_keys(conn, disk)
            incoming = report.by_disk.get(disk.disk_key)
            if _make_room(run, disk, by_disk[disk.disk_key], incoming, _unanswered):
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
            secret_key,
            now or now_utc(),
            read_sessions or _plex_sessions(conn, secret_key),
            read_libraries or _plex_libraries(conn, secret_key),
            sleep,
            clock,
        )
        return True
    finally:
        PASS_LOCK.release()
