"""The evictor: once a minute, room is made on each disk that needs it, and no more.

What a disk is short of is reckoned, never read off how its free space moves:

    what must stay free there + what downloads have still to write there
    - what is free now - the bytes of the files deleted there in the last ten minutes
    - what a stopped download has there, until the download client has removed it

Whoever deleted them (see ``removed``), their space may be late, so a title may go ten minutes
later than it could, and none goes for space already on its way. Of a title only the files that
will go are counted, not one another title tracks too. While the disk is short, titles
leave it whole, in line order, each through the guarded removal the deletion pass uses.

Room for a download, or for a release that is fetched only once there is room for it, is made
whole or not at all: no title goes for it before enough of them are known to be free to go, to
come back and to fit today's limit. One that cannot be covered waits, and the admin is told in
``eviction_notices``, one row per disk. Where not even half of the space of what the evictor
removed is back after ten minutes, eviction stops on that disk until it is, or until an admin
has it checked again.

What downloads and what lands where is read from the download engine; while it is off or not
running yet, nothing is evicted.

Where a library is on several disks, a disk of it gives up titles only for a download that has
started, which stays on that disk, or for a release not fetched yet for which none of them has
room; being short of its keep-free amount alone costs no title, and neither does what nobody
asked for while one of them is away. The titles that go for one download can be on two of them:
the first season of a show goes, where nothing else is enough, together with its later ones.

With eviction switched off nothing goes.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from functools import cache, cached_property
from itertools import islice
from typing import TYPE_CHECKING, NamedTuple

from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    EngineError,
    EngineUnavailable,
    OldFile,
    QueueItem,
    QueueStatus,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction import across, aside
from mediaman.domain.eviction.config import EvictionConfig, free_enough, read_eviction_config
from mediaman.domain.eviction.copies import check_ahead, check_now, stale_misses
from mediaman.domain.eviction.disks import (
    NO_ANSWER,
    LibraryDisk,
    answering_roots,
    disk_of_path,
    frees_now,
    known_disks,
    library_disks,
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
    paths_on,
    scan_zone,
)
from mediaman.domain.eviction.playing import PlayingNow, playing_now, plex_sessions
from mediaman.domain.eviction.removed import (
    CLIENT_SILENT,
    FILES_STAY,
    Removal,
    Space,
    Watch,
    await_stopped,
    begin_watch,
    follow_stopped,
    forget_old,
    note_removal,
    read_there,
    read_watch,
    removals,
    save_there,
    save_watch,
)
from mediaman.domain.eviction.removing import (
    DiskHangs,
    busy_folders,
    hanging_folders,
    look_apart,
)
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.library.scanner.deletions import (
    DeletionExecutor,
    DeletionResult,
    recover_stuck_deletions,
)
from mediaman.domain.library.scanner.import_dates import ImportDates
from mediaman.domain.library.scanner.repository._protection import cleanup_expired_snoozes
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    DeletionRow,
    drop_eviction,
    drop_unstarted_eviction,
    fetch_deletion,
    fetch_eviction_ids,
    fetch_gone_library_ids,
    forget_finished_evictions,
    is_latest_audit,
    schedule_eviction,
    tracked_paths,
)
from mediaman.domain.setup import plex_server
from mediaman.platform.db import write_transaction
from mediaman.platform.storage.deletion import paths_deletable
from mediaman.platform.storage.disk_reads import DiskReads, patiently
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.audit import log_audit
from mediaman.shared.settings_reader import get_setting, get_string_setting
from mediaman.shared.time import now_iso, now_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.api import Engine
    from mediaman.domain.engine.search.space import Rooms, Ways

logger = logging.getLogger(__name__)

#: Held for a whole pass, and by the library sync and the scan, which may drop titles from under it.
PASS_LOCK = threading.Lock()
#: The notice row of the downloads whose disk cannot be told.
CANNOT_TELL_KEY = "*"
#: Why a disk is left alone for a pass, which needs no telling.
_BUSY = "files are being deleted there"
#: The notice row of an evictor that takes nothing until the download client first answers.
CLIENT_KEY = "client"
_DISK_AUDIT_ID = "_disk:"
_DAYS_KEPT = timedelta(days=30)
_LIBRARY_TYPES = frozenset({"movie", "show"})
#: The disks that did not answer in the last pass: a drive waking from sleep can miss one deadline.
_unanswered: set[str] = set()
#: How long a pass that has nothing to do may be skipped before one is made in full: the full pass
#: is also what checks ahead that the titles first in line have a copy to come back from.
_IDLE_SKIPS = timedelta(minutes=10)
_last_in_full: datetime | None = None
#: The downloads and releases the last full pass could make no room for, and the notices it left:
#: until either changes they need no full pass, which would search for copies of titles again.
_turned_down: (
    tuple[frozenset[str], list[tuple[object, ...]], tuple[CannotTell, ...], dict[str, int]] | None
) = None
#: By disk, what a look at its titles' files that took too long found, for the next pass to go on
#: from, with the folders they were judged by.
_looks_begun: dict[str, tuple[list[str], dict[str, bool]]] = {}
# One for the process: a disk that hangs keeps one thread, and is waited for once.
_free_reads: DiskReads[int] = DiskReads(16, keeps=False)


class CheckedAgain(NamedTuple):
    """A disk eviction stopped on, let go on again."""

    rise_bytes: int | None


@dataclass(frozen=True)
class _Look:
    """What is free on a disk, and what the downloads still do to it, read together."""

    free: int
    incoming: Incoming
    #: The bytes of files deleted there lately, whose space may be on its way.
    coming: int = 0
    #: The bytes there of stopped downloads, which the download client has yet to remove.
    stopped: int = 0

    def by(self, watch: Watch) -> Watch:
        """*watch* once the disk is found like this."""
        stay = [one for one in self.incoming.landings if not (one.passing or one.wish)]
        return watch.seen(
            self.free + self.incoming.leaving + self.stopped,
            {one.download_id: one.bytes for one in stay},
            {one.download_id: one.written for one in stay},
        )

    def without(self, gone: Landing) -> _Look:
        """The disk were the download *gone* stopped, what is there of it still to be removed."""
        held = sum(self.incoming.there.get(gone.download_id, ()))
        incoming = self.incoming.without(gone.download_id)
        return replace(self, incoming=incoming, stopped=self.stopped + held)

    @property
    def as_it_is(self) -> _Look:
        """The disk by what is free there now alone."""
        return replace(self, coming=0, stopped=0)

    @property
    def unanswered(self) -> _Look:
        """The disk without what goes only once the download client answers or removes it."""
        incoming = self.incoming
        sure = max(incoming.leaving - incoming.unsure, 0)
        return replace(self, stopped=0, incoming=replace(incoming, leaving=sure))

    def short(self, keep_free: int, landings: Iterable[Landing]) -> int:
        """The bytes the disk lacks for its keep-free amount and *landings*, 0 when it has them.

        Two things must hold: once all is done the keep-free amount is free, and until then each
        download has the room to be written at all, beside the files it replaces. One not begun
        is written after those before it, which by then have given back what is theirs to give.
        """
        landings = list(landings)
        free, leaving = self.free + self.coming + self.stopped, self.incoming.leaving
        old = [*self.incoming.replaces, *(file for one in landings for file in one.replaces)]
        # By path, so that none counts twice.
        gives = sum({file.path: file.bytes for file in old}.values())
        alone = keep_free - free - leaving - gives
        staying = alone + sum(one.bytes for one in landings if not one.passing)
        after = free + leaving + sum(file.bytes for file in self.incoming.replaces)
        most = 0
        for one in landings:
            if one.wish or (one.waits and not one.passing):
                there = after
            else:
                there = free + (leaving if one.waits else 0)
            most = max(most, one.at_once - there)
            if not one.passing:
                after += one.gives - one.bytes
        if keep_free - staying >= free_enough(keep_free):
            staying = 0
        return max(alone, staying, most, 0)


@dataclass
class _Plan:
    """What room is made for on one disk this pass: its keep-free amount, on top of which the
    downloads covered, and those left waiting for room or held by today's limit."""

    disk_key: str
    keep_free: int
    landings: list[Landing] = field(default_factory=list)
    waiting: list[Landing] = field(default_factory=list)
    held: list[Landing] = field(default_factory=list)
    #: Those that today's limit of another disk alone holds, each with that disk and the bytes
    #: that would go from it.
    held_there: list[tuple[str, Landing, int]] = field(default_factory=list)
    #: Whether a library of the disk is on others too: then nothing goes for it to keep free.
    shared: bool = False

    def short(self, look: _Look) -> int:
        """The bytes the disk lacks by *look* for its keep-free amount and what is covered."""
        return 0 if self.shared and not self.landings else self.lacks(look)

    def lacks(self, look: _Look) -> int:
        """``short``, of a shared disk with nothing covered too."""
        ids = [one.id for one in self.landings]
        return look.short(self.keep_free, (one for one in look.incoming.landings if one.id in ids))

    def short_for(self, landing: Landing, look: _Look) -> int:
        """The bytes *landing* would still lack on top of what is covered."""
        return look.short(self.keep_free, [*self.landings, landing])

    def look_again(self, look: _Look) -> int:
        """Take up what the downloads still do to the disk by *look*; returns the bytes on it of
        those covered that are gone, which come back where they were cancelled."""
        now = {one.id: one for one in look.incoming.landings}
        gone = sum(o.written for o in self.landings if o.id not in now and not o.passing)
        for kept in (self.landings, self.waiting, self.held):
            kept[:] = [now[one.id] for one in kept if one.id in now]
        self.held_there[:] = [
            (key, now[one.id], size) for key, one, size in self.held_there if one.id in now
        ]
        return gone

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


def _allowed(conn: sqlite3.Connection) -> dict[str, int]:
    """The bytes allowed beyond the daily limit on each disk, over the days on record."""
    rows = conn.execute(
        "SELECT disk_key, SUM(allowed_bytes) FROM eviction_days WHERE allowed_bytes GROUP BY disk_key"
    )
    return {row[0]: row[1] for row in rows}


def _count_evicted(conn: sqlite3.Connection, disk_key: str, freed: int, now: datetime) -> None:
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES (?, ?, ?) "
        "ON CONFLICT (disk_key, day) DO UPDATE SET evicted_bytes = evicted_bytes + ?",
        (disk_key, eviction_day(now, scan_zone(conn)), freed, freed),
    )


class LimitState(NamedTuple):
    """What more was allowed to go from a disk on a day, and what one more press would allow."""

    day: str
    allowed_bytes: int
    allow_gb: int


def limit_states(
    conn: sqlite3.Connection, now: datetime | None = None
) -> defaultdict[str, LimitState]:
    """Today's state of every disk, by its key."""
    day, gb = (
        eviction_day(now or now_utc(), scan_zone(conn)),
        read_eviction_config(conn).daily_limit_gb,
    )
    states: defaultdict[str, LimitState] = defaultdict(lambda: LimitState(day, 0, gb))
    for key, allowed in conn.execute(
        "SELECT disk_key, allowed_bytes FROM eviction_days WHERE day = ?", (day,)
    ):
        states[key] = LimitState(day, allowed, gb)
    return states


def allow_more_today(
    conn: sqlite3.Connection,
    disk_key: str,
    now: datetime | None = None,
    *,
    seen: LimitState | None = None,
    actor: str | None = None,
) -> int | None:
    """Let one more daily limit go from the disk today; return the bytes allowed.

    None, allowing nothing, when the state is no longer the one *seen* by who presses: the same
    press twice allows once. The disk's limit notice goes at once, so the panel stops saying it
    is held; the next pass makes the room.
    """
    state = limit_states(conn, now)[disk_key]
    seen = seen or state
    if (seen.day, seen.allow_gb) != (state.day, state.allow_gb):
        return None
    allowed = state.allow_gb * GB
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO eviction_days (disk_key, day) VALUES (?, ?)",
            (disk_key, state.day),
        )
        # Compared as it is written, so that of two presses at once one is refused.
        if not conn.execute(
            "UPDATE eviction_days SET allowed_bytes = allowed_bytes + ?"
            " WHERE disk_key = ? AND day = ? AND allowed_bytes = ?",
            (allowed, disk_key, state.day, seen.allowed_bytes),
        ).rowcount:
            return None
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
    save_watch(conn, disk_key, None)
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
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, detail, need_bytes, for_title,"
        " updated_at, reclaimable_bytes, held, free_bytes, for_key, next_bytes)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(disk_key) DO UPDATE SET updated_at = CASE"
        " WHEN kind = excluded.kind AND detail IS excluded.detail THEN updated_at"
        " ELSE excluded.updated_at END,"
        " kind = excluded.kind, detail = excluded.detail, need_bytes = excluded.need_bytes,"
        " for_title = excluded.for_title, reclaimable_bytes = excluded.reclaimable_bytes,"
        " held = excluded.held, free_bytes = excluded.free_bytes, for_key = excluded.for_key,"
        " next_bytes = excluded.next_bytes",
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
    """Free bytes on the disk of *folder*, read now; None when the read fails or hangs."""
    return _free_reads.read(folder, lambda path: shutil.disk_usage(path).free)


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


class _Freed(NamedTuple):
    """What a removal freed: on the disk it was made for, and by key on others with it."""

    here: int
    elsewhere: Mapping[str, int]


@dataclass
class _Pass:
    conn: sqlite3.Connection
    engine: Engine
    disks: Sequence[LibraryDisk]
    cfg: EvictionConfig
    now: datetime
    read_sessions: Callable[[], Sequence[PlexSession]]
    read_libraries: Callable[[], Mapping[str, str]]
    started: float = field(default_factory=time.monotonic)
    #: The files its own evictions removed, whose space the room made this pass counts already.
    own: set[str] = field(default_factory=set)
    #: The downloads and releases it could make no room for.
    left_waiting: list[Landing] = field(default_factory=list)
    #: ``_Plan.held_there`` of every disk.
    held_there: list[tuple[str, Landing, int]] = field(default_factory=list)
    #: The disks with nothing of their own to tell, each with its notice before the pass.
    quiet: dict[str, tuple[str, str | None] | None] = field(default_factory=dict)
    #: Why each file a download replaces is not counted on to go, by its path.
    uncounted: dict[str, str] = field(default_factory=dict)
    #: The disks a removal of its own hung on, left alone until the next pass though they answer.
    hung: set[str] = field(default_factory=set)
    #: Whether mediaman may delete each file of the titles, as looked at once for the pass.
    may: dict[str, bool] = field(default_factory=dict)
    #: The titles passed over as a file of theirs is not of the size on record.
    changed: set[str] = field(default_factory=set)
    #: What more was allowed on each disk as it began: a press since is for the next pass.
    allowed: dict[str, int] = field(init=False)
    #: The disks' lines, by which the disk is picked that makes room for what waits, too.
    lines: across.Lines = field(init=False)

    def __post_init__(self) -> None:
        self.allowed = _allowed(self.conn)
        self.lines = across.Lines(self.conn, cfg=self.cfg, now=self.now, disks=self.disks)

    @property
    def keep_free(self) -> int:
        """The bytes that must stay free on each disk."""
        return self.cfg.keep_free_gb * GB

    def queue(self) -> list[QueueItem]:
        """What is on its way, and what waits only for room to be fetched: what is there of a
        title already is no room for the rest of it."""
        return [
            *self.engine.queue(),
            *(
                QueueItem(one.ref, one.key, one.title, QueueStatus.QUEUED)
                for one, _ in self.engine.wishes(self.lines)
            ),
        ]

    def time(self) -> datetime:
        """The time now, ``now`` being when the pass began."""
        return self.now + timedelta(seconds=time.monotonic() - self.started)

    def coming(self, disk: LibraryDisk) -> tuple[int, int] | None:
        """The bytes of the files that went lately, or are put aside to go, whose space may be on
        its way to *disk*, those of one whose disk cannot be told being maybe on their way to any;
        and the bytes there of stopped downloads. None when the disk does not tell what is put
        aside there; a folder on none of the disks that does not is left out."""
        now, disks = self.time(), list(self.disks)
        put_aside: dict[str, int] = {}
        # Before the notes: a file that goes in between is then told by both, once.
        for folder in aside.folders(self.conn):
            on = disk_of_path(folder, disks)
            if on not in (None, disk):
                continue
            files = aside.waiting(folder)
            if files is None and on is not None:
                return None
            put_aside |= files or {}
        found = [
            one
            for one in removals(self.conn)
            if one.is_recent(now)
            and one.path not in self.own
            and one.path not in put_aside
            and (
                (on := disk_of_path(os.path.dirname(one.path), disks)) is None
                # One a crash or a failure left in place frees nothing.
                or (on == disk and not os.path.lexists(one.path))
            )
        ]
        stopped = sum(one.bytes for one in found if one.held_for)
        lately = sum(one.bytes for one in found) - stopped
        return lately + sum(put_aside.values()), stopped

    def look(self, disk: LibraryDisk) -> _Look | None:
        """What is free on *disk* now, and what the downloads still do to it; None when it
        cannot be read. What goes by itself, or is replaced, is read before the free space too,
        and the most of it taken, so that none that went in between counts as neither."""
        if self.hangs(disk):
            return None
        before = self._incoming(disk)
        free = _free_now(disk.disk_key)
        if free is None:
            return None
        now = self._incoming(disk)
        both = replace(
            now,
            leaving=max(before.leaving, now.leaving),
            unsure=max(before.unsure, now.unsure),
            replaces=(*before.replaces, *now.replaces),
        )
        coming = self.coming(disk)
        return None if coming is None else _Look(free, both, *coming)

    def late_space(self, disk: LibraryDisk, look: _Look) -> tuple[Space, str]:
        """How it stands with the space of what was evicted from *disk* and was not there at once,
        and the title that went last; "back" where none is waited for."""
        watch = read_watch(self.conn, disk.disk_key)
        if watch is None:
            return "back", ""
        if watch.going:
            watch = watch.after_a_crash(removals(self.conn))
            if not watch.gone:
                save_watch(self.conn, disk.disk_key, None)
                return "back", ""
        watch, said = look.by(watch).judged(self.time())
        save_watch(self.conn, disk.disk_key, None if said == "back" else watch)
        return said, watch.title

    def _incoming(self, disk: LibraryDisk) -> Incoming:
        report = _foresee(self.conn, self.engine, self.disks, self.lines)
        return report.by_disk.get(disk.disk_key, Incoming()).counting(self._goes)

    def _goes(self, old: OldFile) -> bool:
        """Whether the import that replaces *old* deletes it: it does so wherever it may, kept or
        played as the title may be."""
        doubt = old.doubt
        if not doubt and not paths_deletable([old.path], self.roots)[old.path]:
            doubt = "it is outside the folders mediaman may delete from"
        if doubt:
            self.uncounted[old.path] = doubt
        return not doubt

    @cached_property
    def roots(self) -> list[str]:
        return answering_roots()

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

    def execute(self, only: set[int], disk: LibraryDisk | None) -> DeletionResult | None:
        """Run the deletion pass on the actions *only*, of titles on *disk*; None when what it must
        know cannot be read. Raises ``DiskHangs`` when the disk stops answering part-way."""
        guards = self.guards
        if guards is None:
            return None
        noted = set(removals(self.conn))
        executor = DeletionExecutor(
            conn=self.conn, roots=self.roots, folders=disk.folders if disk else ()
        )
        try:
            return executor.execute(only=only, **guards._asdict())
        except DiskHangs:
            if disk is not None:
                self.hung.add(disk.disk_key)
                # For the pass that finds the disk answering again.
                watch = read_watch(self.conn, disk.disk_key) or begin_watch()
                going = [
                    one.path
                    for one in set(removals(self.conn)) - noted
                    if self.on(one.path, disk).disk_key == disk.disk_key
                ]
                watch = watch._replace(going=going, hung=True, counted=False)
                save_watch(self.conn, disk.disk_key, watch if going or watch.gone else None)
            # Any folder that hangs would hold up the removals on every disk.
            del self.roots
            raise

    def hangs(self, disk: LibraryDisk) -> bool:
        """Whether a removal hangs on *disk*, or one of this pass did."""
        return disk.disk_key in self.hung or not hanging_folders().isdisjoint(disk.folders)

    def count_cut_off(self) -> None:
        """Count what went in a removal that was cut off against today's limit; where its disk
        hung, once that answers, and as space that may be on its way from now on."""
        conn = self.conn
        for disk in self.disks:
            watch = read_watch(conn, disk.disk_key) if disk.trusted else None
            if watch is None or not watch.going or watch.counted:
                continue
            went = watch.went(removals(conn))
            if watch.hung:
                for one in went:
                    note_removal(conn, one.path, one.bytes, at=self.time())
                watch = watch._replace(since=self.time(), hung=False)
            if went:
                _count_evicted(conn, disk.disk_key, sum(one.bytes for one in went), self.now)
            save_watch(conn, disk.disk_key, watch._replace(counted=True))

    def would_go(self, candidates: Iterable[Candidate]) -> dict[str, set[str]]:
        """The files the deletion pass would remove now of each of *candidates*, by its id; one
        it would hold back, such as one kept since, is left out."""
        conn, guards = self.conn, self.guards
        found: dict[str, set[str]] = {}
        if guards is None:
            return found
        executor = DeletionExecutor(conn=conn, roots=self.roots)
        executor.take_up(**guards._asdict())
        conn.commit()
        for candidate in candidates:
            # Lined up only to be asked about, and by itself, as it would go.
            action_id = schedule_eviction(conn, candidate.media_item_id, "", now_iso())
            row = executor.may_remove(action_id)
            conn.rollback()
            if row is not None and (goes := executor.would_remove(row)):
                found[candidate.media_item_id] = goes
        self.changed |= executor.changed
        return found

    def all_held(self, disk: LibraryDisk) -> bool:
        """Whether the deletion pass would hold every title of *disk*: Plex's libraries cannot be
        read, or each of the disk's is one Plex does not list as films or shows."""
        guards = self.guards
        if guards is None:
            return True
        held = set(guards.unread_libraries)
        return all(lib in held for lib in disk.library_ids)

    def finish_left_over(self) -> None:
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
                "SELECT mi.file_path, sa.media_item_id, mi.show_rating_key "
                "FROM scheduled_actions sa "
                "LEFT JOIN media_items mi ON mi.id = sa.media_item_id "
                "WHERE sa.id = ? AND sa.removed_files IS NOT NULL",
                (action_id,),
            ).fetchone()
            if row is None:
                continue
            disk = disk_of_path(row[0] or "", list(self.disks))
            # One that hangs would hold this up for every disk, and any may be it if none is told.
            if hanging_folders() if disk is None else not disk.trusted or self.hangs(disk):
                continue
            deletion = fetch_deletion(conn, action_id)
            # What the removal has to know is read first, as someone may start the title meanwhile:
            # what plays is asked last, and for each title.
            _ = self.guards
            plays = _plays(self.playing(), row[1], row[2]) is not False
            if deletion is not None and _untouched(deletion):
                if plays or not self._needs_room(disk):
                    drop_eviction(conn, action_id)
                    conn.commit()
                    continue
            elif plays:
                continue
            going = None
            files = (tracked_paths(deletion) or []) if deletion is not None else []
            if disk is not None:
                if (look := self.look(disk)) is None:
                    continue
                watched = read_watch(conn, disk.disk_key) is not None
                here = [path for path in files if self.on(path, disk).disk_key == disk.disk_key]
                title = None if watched or deletion is None else deletion.title
                going = self.begin_removal(disk, look, here, title)._replace(counted=True)
            noted = set(removals(conn))
            try:
                result = self.execute({action_id}, disk)
            except DiskHangs:
                continue
            if result is None:
                return
            if result["reclaimed_bytes"] and disk is not None and going is not None:
                went = self.freed(disk, noted, result["reclaimed_bytes"], files)
                for key, size in ((disk.disk_key, went.here), *went.elsewhere.items()):
                    _count_evicted(conn, key, size, self.now)
                save_watch(conn, disk.disk_key, going if watched else None)

    def begin_removal(
        self, disk: LibraryDisk, look: _Look, paths: Iterable[str], title: str | None = None
    ) -> Watch:
        """The disk's watch, kept for a crash before the files at *paths* of *title* go, or of the
        title that went last: those still there, as one that went before is counted."""
        earlier = read_watch(self.conn, disk.disk_key)
        if earlier is not None and earlier.going:
            earlier = earlier.after_a_crash(removals(self.conn))
        watch = look.by(earlier or begin_watch())
        going = watch._replace(
            back=watch.back if earlier else 0,
            title=watch.title if title is None else title,
            going=[path for path in paths if os.path.lexists(path)],
            counted=False,
        )
        save_watch(self.conn, disk.disk_key, going)
        return going

    def _needs_room(self, disk: LibraryDisk | None) -> bool:
        """Whether *disk* can be told to have less free than it needs, were every download
        about to land on it covered."""
        if disk is None or not disk.trusted:
            return False
        notice = _notice(self.conn, disk.disk_key)
        if notice is not None and notice[0] == "stopped":
            return False
        look = self.look(disk)
        if look is None:
            return False
        landings = _going_for(self.conn, disk, look.incoming.landings, self.lines.ways)
        if not landings and _spans_disks(self.conn, disk):
            return False
        return look.short(self.keep_free, landings) > 0

    def playing(self) -> PlayingNow:
        """What plays now."""
        return playing_now(self.conn, self.read_sessions)

    def on(self, path: str, disk: LibraryDisk) -> LibraryDisk:
        """The disk of the file at *path* of a title of *disk*; *disk* where it cannot be told."""
        return disk_of_path(os.path.dirname(path), list(self.disks)) or disk

    def freed(
        self,
        disk: LibraryDisk,
        noted: Collection[Removal],
        freed: int,
        title: Collection[str],
    ) -> _Freed:
        """Where the *freed* bytes were, of a removal for *disk* of the files at *title*, by the
        removals *noted* before it."""
        folders = tuple(os.path.dirname(path).rstrip("/") + "/" for path in title)
        elsewhere: Counter[str] = Counter()
        for one in set(removals(self.conn)).difference(noted):
            on = self.on(one.path, disk).disk_key
            of_title = on != disk.disk_key and one.path.startswith(folders)
            if of_title and not os.path.lexists(one.path):
                elsewhere[on] += one.bytes
        return _Freed(max(freed - elsewhere.total(), 0), elsewhere)

    def evict(
        self, candidate: Candidate, detail: str, disk: LibraryDisk, *, limited: bool = True
    ) -> int | None:
        """Remove the title through the deletion pass for room on *disk*; the bytes freed
        there, or None if it stayed. With *limited*, what went from other disks with it counts
        against their limit of today. Raises ``DiskHangs`` when the disk stops answering
        part-way."""
        conn = self.conn
        if self.guards is None:
            return None
        noted = set(removals(conn))
        action_id = schedule_eviction(conn, candidate.media_item_id, detail, now_iso())
        conn.commit()
        deletion = fetch_deletion(conn, action_id)
        title = (tracked_paths(deletion) or []) if deletion is not None else []
        result = self.execute({action_id}, disk)
        drop_unstarted_eviction(conn, action_id)
        conn.commit()
        self.own |= {
            one.path
            for one in set(removals(conn)) - noted
            if self.on(one.path, disk).disk_key == disk.disk_key
        }
        if result is None or (not result["deleted"] and not result["reclaimed_bytes"]):
            return None
        went = self.freed(disk, noted, result["reclaimed_bytes"], title)
        for key, size in went.elsewhere.items() if limited else ():
            _count_evicted(conn, key, size, self.now)
        return went.here


def _spans_disks(conn: sqlite3.Connection, disk: LibraryDisk) -> bool:
    """Whether a library of *disk* has a folder on another disk too."""
    # Imported where used: with downloads off the app loads no engine code as it starts.
    from mediaman.domain.engine.library import places

    folders = places.folders(conn)
    others = {f for lib in disk.library_ids for f in folders.get(lib, ())} - set(disk.folders)
    if not others:
        return False
    rows = conn.execute(
        "SELECT r.path, r.disk_id FROM engine_root_folders r JOIN engine_disks d"
        " ON d.id = r.disk_id WHERE d.state != 'adding'"
    )
    return any(os.path.normpath(r[0]) in others and r[1] != disk.disk_id for r in rows)


def _going_for(
    conn: sqlite3.Connection, disk: LibraryDisk, landings: Iterable[Landing], ways: Ways
) -> list[Landing]:
    """Those of *landings* that titles may go from *disk* for; *ways* is the look's own."""
    from mediaman.domain.engine.search import space

    rooms = cache(lambda: space.Rooms(conn, ways=ways))
    return [one for one in landings if _goes_for(conn, disk, one, rooms)]


def _goes_for(
    conn: sqlite3.Connection, disk: LibraryDisk, landing: Landing, rooms: Callable[[], Rooms]
) -> bool:
    """Whether titles may go from *disk* for *landing*: of a title whose library is on several
    disks, for a release not fetched yet only while none of those has room for it. A download
    that has started never goes to another of them."""
    if landing.passing or not _spans_disks(conn, disk):
        return True
    from mediaman.domain.engine import placing
    from mediaman.domain.engine.decide.types import Unit
    from mediaman.domain.engine.library import places, presence
    from mediaman.domain.engine.search import space

    kind, _, tmdb_id = landing.key.partition(":")
    table = "engine_movies" if kind == "movie" else "engine_series"
    row = conn.execute(
        f"SELECT id, plex_library_id FROM {table} WHERE tmdb_id = ?",  # nosec B608
        (tmdb_id,),
    ).fetchone()
    if row is None:
        return False  # where else it may go cannot be told
    unit = Unit("movie" if kind == "movie" else "tv", row[0])
    if not placing.is_shared(conn, unit):
        return True
    if landing.wish:
        largest = placing.largest(conn, unit, (), asked=True, rooms=rooms())
        return largest is None or not space.has_room(largest, landing.bytes)
    grab = conn.execute(
        "SELECT asked OR picked, id FROM engine_grabs WHERE tracking_id = ?",
        (landing.download_id,),
    ).fetchone()
    if grab is None or grab[0]:
        return True
    seasons = conn.execute(
        "SELECT DISTINCT e.season_number FROM engine_grab_items i"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id WHERE i.grab_id = ?",
        (grab[1],),
    ).fetchall()
    if any(placing.is_asked_for(conn, replace(unit, season=season)) for (season,) in seasons):
        return True
    folders = places.folders(conn)
    libraries = (str(row[1]),) if row[1] else disk.library_ids
    own = {f for lib in libraries for f in folders.get(lib, ())}
    return not own & set(presence.away(conn))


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


def _held_json(plan: _Plan, look: _Look, named: Landing | None) -> str | None:
    """The downloads the disk leaves waiting or held by the limit, but the one its notice names."""
    held = [
        {
            "title": landing.title,
            "key": landing.key,
            "kind": kind,
            "need": plan.short_for(landing, look),
        }
        for kind, landings in (
            ("waiting", plan.waiting),
            ("limit", plan.held),
        )
        for landing in landings
        if landing != named
    ]
    return json.dumps(held) if held else None


class _Room:
    """What one pass knows of a disk's line while it makes room: the titles that went or stay,
    and the copy checks asked."""

    def __init__(self, run: _Pass, disk: LibraryDisk, line: list[Candidate]) -> None:
        self.run, self.disk = run, disk
        self.line = [candidate for candidate in line if candidate.evictable]
        #: The titles that went or stay, and the shows a season of which stays.
        self.done: set[str] = set()
        self.found: dict[str, bool] = {}
        #: What the files of each title looked at before it goes take up; until then the last
        #: scan's size stands.
        self.sizes: dict[str, int] = {}

    def size(self, candidate: Candidate) -> int:
        return self.sizes.get(candidate.media_item_id, candidate.size_bytes)

    def open(self, candidate: Candidate) -> bool:
        """Whether *candidate* may still go: no later season of its show stays this pass."""
        return self.done.isdisjoint({candidate.media_item_id, f"show:{candidate.show_rating_key}"})

    def stay(self, candidate: Candidate) -> None:
        """Keep *candidate*, and with a season every earlier one, so a show keeps its start."""
        self.done.add(candidate.media_item_id)
        if candidate.show_rating_key is not None:
            self.done.add(f"show:{candidate.show_rating_key}")

    def _comes_back(self, candidate: Candidate) -> bool:
        """Whether a copy of *candidate* could be found, asked afresh, once a pass, as a stored
        answer may be old; one of which none is found stays."""
        media_id = candidate.media_item_id
        if self.run.cfg.evict_only_recoverable and media_id not in self.found:
            self.found[media_id] = check_now(self.run.conn, media_id).found
            if not self.found[media_id]:
                logger.info("eviction: no copy of %s can be found; it stays", candidate.title)
                self.stay(candidate)
        return self.found.get(media_id, True)

    def reclaimable(self) -> int:
        """What the line could still free."""
        return sum(self.size(c) for c in self.line if self.open(c))

    def choose(self, need: int, *, whole: bool) -> list[Candidate]:
        """The titles next in line that free *need* bytes: with *whole* all of them or none, with
        those on other disks that go before one of them, else the first of them."""
        if whole:
            return self.run.lines.choose(
                self.disk.disk_key,
                need,
                may=self._comes_back,
                is_open=self.open,
                size=self.size,
            )
        first = (c for c in self.line if self.open(c) and self._comes_back(c))
        return list(islice(first, 1))

    def frees(self, chosen: Iterable[Candidate]) -> int:
        """The bytes *chosen* free on the disk."""
        return sum(self.size(c) for c in chosen if c.disk_key == self.disk.disk_key)

    def left_out(
        self, plan: _Plan, landing: Landing, chosen: Sequence[Candidate], left: int | None
    ) -> bool:
        """Note in *plan* that *landing* has to do without its room, where *chosen* are none, or
        more than may go today: from the disk the bytes *left*. Whether it has."""
        going = across.going(chosen, self.size)
        here, lines = going.pop(self.disk.disk_key, 0), self.run.lines
        over = next((key for key, size in going.items() if not lines.fits_today({key: size})), None)
        if not chosen or (over is not None and lines.is_stopped(over)):
            plan.waiting.append(landing)
        elif left is not None and here > left:
            plan.held.append(landing)
        elif over is not None:
            plan.held_there.append((over, landing, going[over]))
        else:
            return False
        return True

    def may_go(self, chosen: list[Candidate]) -> bool | None:
        """Whether every one of *chosen* may go this moment and frees what was counted on; one
        that may not stays from now on, and one that frees less counts for what it does. None
        when what plays cannot be told."""
        playing = self.run.playing()
        if not playing.readable:
            return None
        goes = self.run.would_go(chosen)
        all_go = True
        for candidate in chosen:
            going = goes.get(candidate.media_item_id, ())
            # One another title tracks stays, and frees nothing.
            paths = [path for path in candidate.paths if os.path.normpath(path) in going]
            frees = frees_now(candidate.disk_key, paths)
            if (
                not frees
                or _plays(playing, candidate.media_item_id, candidate.show_rating_key)
                or is_replacing(self.run.conn, candidate.media_item_id)
                or across.is_claimed(self.run.conn, candidate.media_item_id)
            ):
                logger.info("eviction: %s cannot go now; it stays", candidate.title)
                self.stay(candidate)
                all_go = False
            else:
                all_go = all_go and frees >= self.size(candidate)
                self.sizes[candidate.media_item_id] = frees
        return all_go


def _plan(
    run: _Pass, disk: LibraryDisk, look: _Look, room: _Room, left: int | None
) -> tuple[_Plan, int]:
    """The keep-free amount plus each download that titles can cover whole within today's limit;
    any other costs no title. With it, the bytes that would go for the first the limit holds."""
    plan = _Plan(disk.disk_key, run.keep_free, shared=_spans_disks(run.conn, disk))
    over, here = 0, look.as_it_is
    going = _going_for(run.conn, disk, look.incoming.landings, run.lines.ways)
    for landing in look.incoming.landings:
        if landing not in going:
            # One under way can go nowhere else: that it waits has to be told.
            if not landing.wish and plan.short_for(landing, look):
                plan.waiting.append(landing)
            continue
        if landing.passing and plan.short_for(landing, here) == plan.lacks(here):
            continue  # the disk has room for it as it is
        need = plan.short_for(landing, look)
        chosen = room.choose(need, whole=True) if need else []
        if need and room.left_out(plan, landing, chosen, left):
            over = over or (room.frees(chosen) if plan.held else 0)
        else:
            plan.landings.append(landing)
    return plan, over


def _foresee(
    conn: sqlite3.Connection, engine: Engine, disks: Sequence[LibraryDisk], lines: across.Lines
) -> IncomingReport:
    """What the downloads still do to each disk, with what each has there kept for when nothing
    else tells it. Until that was kept once, which takes the client's answer, nothing is."""
    before = read_there(conn)
    may_begin = before is not None or engine.client_known()
    landing, uses = engine.landing_by_disk(), engine.still_to_write()
    report = foresee_engine(landing, disks, uses, engine.wishes(lines), before)
    follow_stopped(conn, engine.taken_out)
    now = {ref: held for ref, held in (before or {}).items() if ref in uses} | report.there()
    # What ends it counts what it has; this is for one that ended as that was being measured.
    stopped = [
        ref for ref in (before or {}).keys() - uses.keys() if engine.taken_out(ref) == "not yet"
    ]
    if may_begin and now != before:
        with conn:
            for ref in stopped:
                await_stopped(conn, ref)
            save_there(conn, now)
    return report


def measure_again(conn: sqlite3.Connection, ref: str) -> None:
    """Keep what the download *ref*, about to be over, has on each disk now: it may have written
    since the last pass. What cannot be told now stays as it was kept."""
    try:
        if read_there(conn) is None:
            return
        engine = current.engine()
        landing, uses = engine.landing_by_disk(), engine.still_to_write()
        held = foresee_engine(landing, known_disks(conn), uses).there().get(ref)
        if held is not None:
            with conn:
                save_there(conn, (read_there(conn) or {}) | {ref: held})
    except (EngineError, sqlite3.Error) as exc:
        # It holds up no cancel and no import.
        logger.info("eviction: what a download has on the disks is not measured: %s", exc)


def _take_back(run: _Pass, look: _Look, short: Callable[[_Look], int]) -> _Look:
    """Stop better copies nobody asked for, as few as it takes, before a title goes for want of
    the room they hold, by what the disk is *short* of; the disk as it then is."""
    past: set[str] = set()
    while need := short(look):
        may = [
            (short(look.without(one)), one.written, one)
            for one in look.incoming.landings
            if one.yields and one.download_id not in past
        ]
        # Of those that are enough alone, the one with the least downloaded for nothing; else the
        # one that helps most.
        left, _, one = min(may, key=lambda each: each[:2], default=(need, 0, None))
        if one is None or left >= need:
            break
        past.add(one.download_id)
        if run.engine.take_back(one.download_id):
            logger.info("eviction: the better copy of %s gives up its room", one.title)
            look = look.without(one)
    return look


def _go(
    run: _Pass, disk: LibraryDisk, look: _Look, candidate: Candidate, plan: _Plan, short: int
) -> tuple[int | None, _Look | None]:
    """Remove *candidate* from *disk*, last looked at as *look* and *short* of so many bytes, for
    what *plan* covers: the bytes freed, None where it stayed, and the disk after it, None where
    it cannot be read. Raises ``DiskHangs`` when the disk stops answering part-way."""
    conn, key = run.conn, disk.disk_key
    earlier = read_watch(conn, key)
    going = run.begin_removal(disk, look, candidate.paths, _named(candidate))
    watch = going._replace(going=())
    last_audit = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
    freed = run.evict(candidate, plan.detail, disk)
    after = run.look(disk)
    if freed is not None:
        run.lines.went(candidate.media_item_id)
        _count_evicted(conn, key, freed, run.now)
        # The deletion pass writes the eviction's audit entry, so its id is found after it.
        for (audit_id,) in conn.execute(
            "SELECT id FROM audit_log WHERE id > ? AND action = 'evicted' AND media_item_id = ?",
            (last_audit, candidate.media_item_id),
        ).fetchall():
            _record_facts(
                conn,
                audit_id,
                key,
                short,
                plan.for_title,
                plan.keep_free,
                look.free,
                after.free if after is not None and after.free > look.free else None,
            )
        # With what it counts, so that a crash has neither counted twice nor not at all.
        save_watch(conn, key, going._replace(counted=True))
    if after is not None:
        watch = after.by(watch)._replace(gone=watch.gone + (freed or 0))
        # Space that is there at once needs no watching.
        save_watch(conn, key, watch if earlier or not (watch.half_back or freed is None) else None)
    return freed, after


def _goes_elsewhere(run: _Pass, candidate: Candidate, plan: _Plan, short: int) -> bool:
    """Remove *candidate* from another disk than the one *plan* is of, where a season that goes
    after it is; whether it went."""
    disk = next(d for d in run.disks if d.disk_key == candidate.disk_key)
    look = run.look(disk)
    if look is None:
        return False
    try:
        return _go(run, disk, look, candidate, plan, short)[0] is not None
    except DiskHangs:
        return False


def _make_room(run: _Pass, disk: LibraryDisk, missed_before: Collection[str]) -> bool:
    """Evict from *disk* until it has what it needs, and tell the admin what holds it back;
    return whether its free space could not be read."""
    conn, cfg, key = run.conn, run.cfg, disk.disk_key
    before = _notice(conn, key)
    stopped = before is not None and before[0] == "stopped"
    if stopped and read_watch(conn, key) is None:
        return False  # by an earlier version, until an admin has it checked again
    now = run.look(disk)
    if now is None:
        _unread(conn, key, before, missed_before)
        return True
    late, evicted = run.late_space(disk, now)
    if late == "missing" and not stopped:
        _stop(run, disk, now, evicted, before)
    room = _Room(run, disk, run.lines.of(key))
    if late == "unsure" and not stopped:
        landings = _going_for(conn, disk, now.incoming.landings, run.lines.ways)
        waits = _Plan(key, run.keep_free, landings, shared=_spans_disks(conn, disk))
        _tell(run, waits, now, room, before, 0, False, 0)
    if late in ("missing", "unsure"):
        return False
    if stopped:
        _go_on(conn, key, "stopped", "space_back")
        before = None
    left = left_today(conn, key, cfg, run.now)
    if now.short(run.keep_free, now.incoming.landings) and run.all_held(disk):
        logger.warning("eviction: the deletion pass would hold every title on %s now", key)
        _clear_notice(conn, key)
        return False
    now = _take_back(run, now, lambda one: one.short(run.keep_free, one.incoming.landings))
    start = now
    plan, over_limit = _plan(run, disk, start, room, left)
    short_at_start = plan.short(start)
    if short_at_start:
        for path, why in run.uncounted.items():
            logger.info("eviction: %s is not counted on to go for a new copy: %s", path, why)
    by_limit = False
    # What went this pass, and what a download that was cancelled gives back.
    back = 0
    # By the start as well: while the space of what went is late, only that tells of it.
    while need := max(min(plan.short(start) - back, plan.short(now)), 0):
        chosen = room.choose(need, whole=bool(plan.landings))
        if plan.landings:
            if room.left_out(plan, plan.landings[-1], chosen, left):
                plan.landings.pop()
                over_limit = over_limit or (room.frees(chosen) if plan.held else 0)
                continue
        elif not chosen:
            break
        elif left is not None and room.frees(chosen) > left:
            by_limit, over_limit = True, room.frees(chosen)
            break
        # Finding copies can take minutes, in which any of them may have begun to play.
        may_go = room.may_go(chosen)
        if may_go is None:
            logger.warning("eviction: Plex's sessions could not be read; evicting nothing more")
            _clear_notice(conn, key)
            return False
        if not may_go:
            continue
        _set_notice(
            conn,
            key,
            "making_room",
            plan.detail,
            need=need,
            for_title=plan.for_title,
            for_key=plan.for_key,
            reclaimable=room.reclaimable(),
            held=_held_json(plan, now, plan.named),
        )
        now = run.look(disk)
        if now is None:
            _unread(conn, key, before, missed_before)
            return True
        back += plan.look_again(now)
        # Room may have been freed on another disk since the plan was made.
        plan.landings[:] = _going_for(conn, disk, plan.landings, run.lines.ways)
        if min(plan.short(start) - back, plan.short(now)) <= 0:
            continue
        candidate = chosen[0]
        if candidate.disk_key != key:
            if not _goes_elsewhere(run, candidate, plan, short_at_start):
                room.stay(candidate)
            continue
        try:
            freed, after = _go(run, disk, now, candidate, plan, short_at_start)
        except DiskHangs:
            _unread(conn, key, before, missed_before)
            return True
        room.stay(candidate) if freed is None else room.done.add(candidate.media_item_id)
        if freed is not None:
            back += freed
            left = left_today(conn, key, cfg, run.now)
        if after is None:
            _unread(conn, key, before, missed_before)
            return True
        now = after
        back += plan.look_again(now)
    run.left_waiting += plan.waiting + plan.held + [one for _, one, _ in plan.held_there]
    run.held_there += plan.held_there
    _tell(run, plan, now, room, before, need, by_limit, over_limit)
    return False


def _tell(
    run: _Pass,
    plan: _Plan,
    look: _Look,
    room: _Room,
    before: tuple[str, str | None] | None,
    need: int,
    by_limit: bool,
    over_limit: int,
) -> None:
    """Tell the admin what the disk still lacks once no more goes: *need* bytes for what is
    covered, room for a download, or space that is on its way."""
    conn, key = run.conn, plan.disk_key
    named, detail = plan.named, plan.detail
    if need:
        kind = "limit" if by_limit else "waiting"
    elif plan.waiting or plan.held:
        kind = "waiting" if plan.waiting else "limit"
        named = (plan.waiting or plan.held)[0]
        detail, need = f"for:{named.title}", plan.short_for(named, look)
    elif need := plan.short(look.unanswered.as_it_is):
        kind = "making_room"
        if plan.short(look.unanswered):
            detail = CLIENT_SILENT if look.incoming.unsure else FILES_STAY
    else:
        run.quiet[key] = before
        return
    for_title = named.title if named else None
    too_much = kind == "limit" and over_limit > run.cfg.daily_limit_gb * GB
    reclaimable, held = room.reclaimable(), _held_json(plan, look, named)
    # One step, so that more allowed meanwhile is either seen here or takes this notice away.
    with write_transaction(conn):
        if kind == "limit" and _allowed(conn).get(key) != run.allowed.get(key):
            _clear_notice(conn, key)
            return
        _set_notice(
            conn,
            key,
            kind,
            detail,
            need=need,
            for_title=for_title,
            for_key=named.key if named else None,
            reclaimable=reclaimable,
            held=held,
            next_bytes=over_limit if too_much else None,
        )
    if kind == "waiting":
        _tell_changed(run, room)
    if kind != "making_room":
        _audit_change(
            conn,
            key,
            before,
            kind,
            detail,
            f"eviction_{kind}",
            detail,
            need=need,
            for_title=for_title,
            keep_free=plan.keep_free,
        )


def _tell_held_there(run: _Pass) -> None:
    """Tell of each download that the limit of another disk holds on that disk, where allowing
    more lets it go on, and clear the notices of the disks with nothing to tell."""
    conn = run.conn
    held: dict[str, list[tuple[Landing, int]]] = {}
    for key, landing, size in run.held_there:
        held.setdefault(key, []).append((landing, size))
    for key in run.quiet.keys() - held.keys():
        _clear_notice(conn, key)
    for key, those in held.items():
        with write_transaction(conn):
            own = None if key in run.quiet else _notice(conn, key)
            if _allowed(conn).get(key) != run.allowed.get(key):
                if own is None:
                    _clear_notice(conn, key)
                continue
            listed = [
                {"title": one.title, "key": one.key, "kind": "limit", "need": size}
                for one, size in those[own is None :]
            ]
            if own is not None:
                (raw,) = conn.execute(
                    "SELECT held FROM eviction_notices WHERE disk_key = ?", (key,)
                ).fetchone()
                # One the pass did not write anew lists them already.
                others = [h for h in json.loads(raw or "[]") if h not in listed]
                conn.execute(
                    "UPDATE eviction_notices SET held = ? WHERE disk_key = ?",
                    (json.dumps([*others, *listed]), key),
                )
                continue
            first, size = those[0]
            detail = f"for:{first.title}"
            _set_notice(
                conn,
                key,
                "limit",
                detail,
                need=size,
                for_title=first.title,
                for_key=first.key,
                reclaimable=sum(c.size_bytes for c in run.lines.of(key) if c.evictable),
                held=json.dumps(listed) if listed else None,
                next_bytes=size if size > run.cfg.daily_limit_gb * GB else None,
            )
        _audit_change(
            conn,
            key,
            run.quiet.get(key),
            "limit",
            detail,
            "eviction_limit",
            detail,
            need=size,
            for_title=first.title,
            keep_free=run.keep_free,
        )


def _tell_changed(run: _Pass, room: _Room) -> None:
    """Say in History, once, where every title in line stays as its files changed."""
    if not room.line or any(c.media_item_id not in run.changed for c in room.line):
        return
    first, more = room.line[0], len(room.line) - 1
    others = f" and {more} more title{'' if more == 1 else 's'} in line" if more else ""
    detail = (
        f"Not deleted: {_named(first)}{others} — their files changed since Plex last read them; "
        "they can go once Plex has scanned the library"
    )
    if not is_latest_audit(run.conn, first.media_item_id, "delete_refused", detail):
        log_audit(run.conn, first.media_item_id, "delete_refused", detail)


def _stop(
    run: _Pass,
    disk: LibraryDisk,
    look: _Look,
    evicted: str,
    before: tuple[str, str | None] | None,
) -> None:
    """Tell the admin nothing more goes from *disk*, as the space of what went, *evicted* last,
    did not come back."""
    conn, key = run.conn, disk.disk_key
    logger.error(
        "eviction: free space on %s did not rise after %s was evicted, or something else used it;"
        " evicting nothing more"
        " there until it does, or an admin checks it again",
        key,
        evicted,
    )
    plan = _Plan(key, run.keep_free, waiting=list(look.incoming.landings))
    _set_notice(
        conn,
        key,
        "stopped",
        "no_rise",
        for_title=evicted,
        held=_held_json(plan, look, None),
        free=look.free,
    )
    _audit_change(
        conn,
        key,
        before,
        "stopped",
        "no_rise",
        "eviction_stopped",
        "no_rise",
        keep_free=plan.keep_free,
        evicted_title=evicted,
    )


def _go_on(conn: sqlite3.Connection, key: str, kind: str, why: str) -> None:
    """Clear the disk's or folder's notice of *kind* and say eviction goes on there."""
    with conn:
        conn.execute("DELETE FROM eviction_notices WHERE disk_key = ? AND kind = ?", (key, kind))
        log_audit(conn, _DISK_AUDIT_ID + key, "eviction_resumed", why)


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


def _may_hold(conn: sqlite3.Connection, disk: LibraryDisk) -> bool:
    """Whether a title Plex lists is, or may be, on *disk*."""
    # Imported where used: with downloads off the app loads no engine code as it starts.
    from mediaman.domain.engine.library import plex_paths

    return plex_paths.may_hold(conn, *disk.folders)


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
    if not told and (not _may_hold(conn, disk) or (no_answer and key not in missed_before)):
        return no_answer
    _untrusted(conn, key, before, disk.reason)
    return no_answer


def _untrusted_keys(conn: sqlite3.Connection, disk: LibraryDisk) -> list[str]:
    """*disk* and those of its folders the admin was told could not be trusted."""
    keys = {disk.disk_key, *disk.folders}
    rows = conn.execute("SELECT disk_key FROM eviction_notices WHERE kind = 'untrusted'")
    return [r[0] for r in rows if r[0] in keys]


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
    forget_old(conn, now)


def _notices(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    rows = conn.execute("SELECT disk_key, kind, detail FROM eviction_notices ORDER BY disk_key")
    return [tuple(row) for row in rows]


def _nothing_to_do(
    conn: sqlite3.Connection,
    cfg: EvictionConfig,
    disks: Sequence[LibraryDisk],
    report: IncomingReport,
) -> bool:
    """Whether a pass has nothing to do: every disk has its keep-free space and room for what
    lands on it, with no file counted on to be replaced, or is away and told of as that; no
    download cannot be told, no eviction or notice is left over but of what the last full pass
    told of or could make no room for. Plex's sessions and the titles' line are then not worth
    reading, which is what makes a pass costly."""
    allowed = _allowed(conn)
    refused, notices, cannot_tell, then = _turned_down or (frozenset(), [], (), allowed)
    there = {one.download_id for found in report.by_disk.values() for one in found.landings}

    def short(disk: LibraryDisk) -> int:
        incoming = report.by_disk.get(disk.disk_key, Incoming()).counting(lambda old: False)
        asked = [one for one in incoming.landings if one.download_id not in refused]
        landings = _going_for(conn, disk, asked, {})
        if not landings and _spans_disks(conn, disk):
            return 0
        return _Look(disk.free_bytes, incoming).unanswered.short(cfg.keep_free_gb * GB, landings)

    def settled(disk: LibraryDisk) -> bool:
        told = _untrusted_keys(conn, disk)
        if disk.trusted:
            return not told and not short(disk)
        return bool(told) or not _may_hold(conn, disk)

    return (
        all(map(settled, disks))
        and report.cannot_tell == cannot_tell
        and not fetch_eviction_ids(conn)
        and refused <= there
        and _notices(conn) == notices
        and allowed == then
    )


def _left_alone(disk: LibraryDisk, reason: str) -> LibraryDisk:
    return replace(disk, trusted=False, total_bytes=0, free_bytes=0, reason=reason)


def _looked_at(run: _Pass, disk: LibraryDisk) -> LibraryDisk:
    """*disk*, once each file of its titles is looked at for *run*; untrusted for this pass while
    files are deleted there, or when it does not tell of them all in time."""
    if not disk.trusted:
        return disk
    if not busy_folders().isdisjoint(disk.folders):
        return _left_alone(disk, _BUSY)
    paths, roots = paths_on(run.conn, disk), run.roots
    judged_by, known = _looks_begun.pop(disk.disk_key, (roots, {}))
    if judged_by != roots:
        known = {}
    found = look_apart(
        lambda got_on: paths_deletable(paths, roots, known=known, got_on=got_on), disk.folders
    )
    if found is None:
        _looks_begun[disk.disk_key] = roots, known
        return _left_alone(disk, NO_ANSWER)
    run.may |= found
    return disk


def _one_pass(
    conn: sqlite3.Connection,
    now: datetime,
    read_sessions: Callable[[], Sequence[PlexSession]],
    read_libraries: Callable[[], Mapping[str, str]],
) -> None:
    cfg = read_eviction_config(conn)
    _prune(conn, now)
    with conn:
        cleanup_expired_snoozes(conn, now.isoformat())
    if cfg.mode == "off" or engine_mode() != "on" or library_still_in_arr():
        _clear_notices_but_stopped(conn)
        with conn:
            save_there(conn, None)  # not followed meanwhile
        recover_stuck_deletions(conn, book=False)
        return
    # Wakes a parked drive before anything is decided. Only here: after what plays is asked, a
    # longer wait would let a title that has since started still go.
    with patiently():
        disks = library_disks(conn)
    if read_eviction_config(conn) != cfg:
        return  # changed meanwhile, perhaps to off: the next pass goes by it
    silent: list[str] = []
    # After the disks: one whose removal ended since is left alone until the next pass.
    recover_stuck_deletions(conn, book=False, silent=silent)
    lost = [disk_of_path(path, disks) for path in silent]
    disks = [_left_alone(disk, NO_ANSWER) if disk in lost else disk for disk in disks]
    disks = remember_disks(conn, disks, now)
    try:
        engine = current.engine()
        run = _Pass(conn, engine, disks, cfg, now, read_sessions, read_libraries)
        queue = run.queue()
        # After the disks' free space, which library_disks has read.
        report = _foresee(conn, engine, disks, run.lines)
    except EngineUnavailable as exc:
        logger.info("eviction: evicting nothing: %s", exc)
        return
    if read_there(conn) is None:
        logger.info("eviction: evicting nothing until the download client says what it has")
        _set_notice(conn, CLIENT_KEY, "waits", CLIENT_SILENT)
        return
    _clear_notice(conn, CLIENT_KEY)
    global _last_in_full, _turned_down
    if (
        _last_in_full is not None
        and timedelta(0) <= now - _last_in_full < _IDLE_SKIPS
        and _nothing_to_do(conn, cfg, disks, report)
    ):
        _unanswered.clear()
        return
    _last_in_full, _turned_down = now, None
    # Before what plays is read: it can take minutes.
    disks = run.disks = [_looked_at(run, disk) for disk in disks]
    if not _plex_is_known(conn):
        return
    playing = playing_now(conn, read_sessions)
    if not playing.readable:
        logger.warning("eviction: Plex's sessions could not be read; evicting nothing this pass")
        return
    run.count_cut_off()
    run.finish_left_over()

    def lines() -> across.Lines:
        return across.Lines(
            conn,
            cfg=cfg,
            now=now,
            disks=disks,
            playing=playing,
            queue=queue,
            may=run.may,
            ways=run.lines.ways,
        )

    run.lines = lines()
    missed = stale_misses(conn, now)
    ahead = [
        [
            c.media_item_id
            for c in run.lines.of(d.disk_key)
            if c.evictable or c.media_item_id in missed
        ]
        for d in disks
        if d.trusted
    ]
    if check_ahead(conn, ahead, now=now):
        run.lines = lines()

    _note_cannot_tell(conn, report.cannot_tell)
    missed = set()
    for disk in disks:
        if disk.trusted:
            told = _untrusted_keys(conn, disk)
            if _make_room(run, disk, _unanswered):
                missed.add(disk.disk_key)
            else:
                for each in told:
                    _go_on(conn, each, "untrusted", "trusted")
        elif disk.reason != _BUSY and _hold(conn, disk, _unanswered):
            missed.add(disk.disk_key)
    _tell_held_there(run)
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
    if run.left_waiting or not all(disk.trusted for disk in disks):
        refused = frozenset(landing.download_id for landing in run.left_waiting)
        _turned_down = refused, _notices(conn), report.cannot_tell, run.allowed


def run_eviction(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    now: datetime | None = None,
    read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
    read_libraries: Callable[[], Mapping[str, str]] | None = None,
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
        )
        return True
    finally:
        PASS_LOCK.release()


def evict_named(
    conn: sqlite3.Connection,
    ids: Collection[str],
    *,
    disk_id: int,
    secret_key: str,
    now: datetime | None = None,
    read_sessions: Callable[[], Sequence[PlexSession]] | None = None,
    read_libraries: Callable[[], Mapping[str, str]] | None = None,
    wait_seconds: float = 0.0,
) -> list[str]:
    """Evict those of the titles *ids* that may go from the disk *disk_id*, for an emptying a
    person gave leave for; returns those that went.

    The leave holds with automatic eviction off, and is beyond the daily limit, against which it
    counts nothing. Else a title goes as in a pass:
    not one that is kept, played or worked on, or of which no copy is found. Nothing goes, and
    the list is empty, while a pass runs.
    """
    if not ids or not PASS_LOCK.acquire(timeout=max(wait_seconds, 0.0)):
        return []
    try:
        return _evict_named(
            conn,
            set(ids),
            disk_id,
            now or now_utc(),
            read_sessions or (lambda: plex_sessions(conn, secret_key)),
            read_libraries or _plex_libraries(conn, secret_key),
        )
    finally:
        PASS_LOCK.release()


def _evict_named(
    conn: sqlite3.Connection,
    ids: set[str],
    disk_id: int,
    now: datetime,
    read_sessions: Callable[[], Sequence[PlexSession]],
    read_libraries: Callable[[], Mapping[str, str]],
) -> list[str]:
    cfg = read_eviction_config(conn)
    if engine_mode() != "on" or library_still_in_arr():
        return []
    with patiently():
        disks = library_disks(conn)
    try:
        engine = current.engine()
        run = _Pass(conn, engine, disks, cfg, now, read_sessions, read_libraries)
        queue = run.queue()
    except EngineUnavailable as exc:
        logger.info("eviction: evicting nothing: %s", exc)
        return []
    if not _plex_is_known(conn):
        return []
    gone: list[str] = []
    for disk in [_looked_at(run, one) for one in disks if one.disk_id == disk_id]:
        if not disk.trusted:
            continue
        playing = playing_now(conn, read_sessions)
        if not playing.readable:
            break
        line = line_for(conn, disk, playing=playing, queue=queue, cfg=cfg, now=now, may=run.may)
        room = _Room(run, disk, line)
        for candidate in room.line:
            if candidate.media_item_id not in ids:
                room.stay(candidate)  # and so the earlier seasons of its show
                continue
            if not room.open(candidate) or not room._comes_back(candidate):
                continue
            may_go = room.may_go([candidate])
            if may_go is None:
                return gone
            if not room.open(candidate):
                continue
            try:
                detail = f"emptying:{disk.name}"
                freed = run.evict(candidate, detail, disk, limited=False)
            except DiskHangs:
                break
            if freed is None:
                room.stay(candidate)
            else:
                gone.append(candidate.media_item_id)
    return gone
