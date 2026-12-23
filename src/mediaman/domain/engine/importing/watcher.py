"""The server-side watcher: follow the download client and import what finishes, with no page open.

Each round reads the client's queue and matches a job to its grab by the tracking id it was
added with, and moves the grab forward: queued, downloading, completed. The client's history,
which can run to megabytes, is read only when a grab needs it: on the first round, when the
job of a grab on its way is not in the queue (it may have just finished), when a finished
grab is due to be handed over, and otherwise every ``HISTORY_SECONDS``. A grab whose job is
not in the queue is judged only on a round that read the history. A finished
job goes to the injected import callable, and once its import is recorded and says that nothing
in the folder may be missed (run.Folder), the folder and the client's history entry are removed. A failed
download blocklists its release and grabs the next one (engine.failures), and its folder and
history entry are removed, whatever is left in it: it can be fetched again.
A job the client reports as deleted by hand cancels a grab not yet downloaded.
A job the client merely lacks on every read for ``VANISHED_SECONDS``
is no proof of that (its history may have expired while the engine was off, or the client
restarted empty): its folder is looked for under the client's category folders, and imported
when found, if the client keeps downloads still on their way elsewhere; otherwise the grab is held.

A held grab never waits for a person. Each round looks whether its job is back, or what it needs is
there, and tries its import again. How it ends says its reason (run.ending): one that may come right
fails after ``PATIENCE_SECONDS`` in which the client and the disk answered, and the next release is
grabbed; one whose cause is ours is tried on and blames nothing; one that waits for room or a disk
goes on once that is there. While several titles in a row stop for one cause (run.cannot_file) none
of them fails for it, but that the oldest is let go once a day, should its own files be bad. Where
the reason says nothing of the release, as for a job that was lost, the same one may be fetched
again, after a wait that grows once several for it in a row ended so (failures.next_waits).

A job of ours found paused by itself is resumed, unless too much of it is missing, and then it has
failed. One of which only repair files are left that the client never began to unpack is resumed
after ``REPAIR_SECONDS``: it fetches them, and that ends the download. One that still stands with
nothing in its way is removed after ``PATIENCE_SECONDS``, and the client's own delay for new posts,
and fetched again, and blamed the second time within a week. The whole queue is resumed only where
the client's log says that it paused it itself, for want of room; any other pause is a person's.

The first round that reads the client's history also sees to what earlier processes left. Their
failed downloads are removed from the client, those an earlier version held for a person among
them.
The folders still there of imported downloads, and of failed ones whose history entry somebody
deleted, are handed over to be looked through, and go. One whose library is not mounted is handed
over again every hour or so.

A download held for nothing but want of room is imported again once its folder has room; one
the client no longer lists by then is imported from its folder, or failed once that is deleted,
and one the client has in its queue again, or has failed since, is followed there. The job of a
title evicted meanwhile, a send that landed after the eviction among them, is removed with its folder and its grab cancelled, and
so is the job of an import an eviction stopped. A download somebody stops loses its folder, also
once the client has forgotten it.

After a restart (engine.restart), a grab an earlier process left in ``sending`` is adopted
when the client has its job, and handled as above when the client keeps lacking it, except
that it is failed as ours, and searched for again, when no folder of it is there either (a job of
it that shows up later is followed again, or removed once something replaced it); the first
round that reads the client hands over again the finished jobs of grabs that process
imported without cleaning up after. The job of a grab cancelled lately (an add that landed
after the cancel, or one the client was not answering to take back) is removed whenever a
round finds it, on every round until it is gone; once it is, the grab is not asked about
again by this process.

A news server account that has lapsed fails every download, or leaves the queue standing
still. The watcher tells which it is (news_server) and blames no release for it. NZBGet's log is
read only once its queue has stood still for ``STALL_SECONDS``, and no sooner again.

Rounds come every few seconds while a grab is on its way and every half minute or so when
none is; wake() brings the next one at once. An import that keeps failing is handed over
again after a longer wait each time. On the first round and then every hour or so, the
injected tidy callable sweeps what a crash left behind, and a grab that is over with
an import step still open (an old file whose delete waited on an unmounted disk) is handed
over again to finish it. Imports resumed at startup are adopted, so they are cleaned up after
like the rest.
Nothing runs until start() is called.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from concurrent.futures import wait as wait_for
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast

from mediaman.domain.engine import failures, news_server, restart, state
from mediaman.domain.engine.api import TakenOut
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    JobStatus,
    category_folder,
    same_category,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing import cleanup
from mediaman.domain.engine.importing.run import (
    DISK_AWAY,
    FINISH_AWAY,
    IMPORT_RAISES,
    NO_FOLDER,
    UNUSABLE,
    Ending,
    Folder,
    ImportResult,
    Judge,
    Result,
    cannot_file,
    cause,
    disk_look,
    ending,
    library_root,
    shows_library,
    there,
    unfinished_titles,
    unreadable_reason,
    waits_for_disk,
)
from mediaman.domain.engine.importing.run import MISSING as MISSING
from mediaman.domain.engine.importing.run import REMOVED_BEFORE_IMPORT as REMOVED_BEFORE_IMPORT
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.transfer import ROOM_MARGIN, Failure
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.reasons import plain_reason
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

#: How long each video of a folder runs, None where that cannot be read, or that it is none.
type _Lengths = dict[Path, float | NotAVideo | None]

#: Seconds between rounds while a grab is being sent, downloaded or imported.
ACTIVE_SECONDS = 2.5
#: Seconds between rounds when no grab is.
IDLE_SECONDS = 45.0
#: Longest wait between two reads of the client's history while grabs are watched.
HISTORY_SECONDS = 45.0
#: How long a grab may sit in 'sending' before the client's word on it is taken: while the
#: add call is in flight the sender is about to write the next state itself.
SENDING_GRACE = 120.0
#: How long the client must keep lacking a grab's job before it counts as deleted by hand, so
#: one bad read never cancels a download.
VANISHED_SECONDS = 60.0
#: Wait before a failed import is handed over again, doubled by each further failure, up to a cap.
RETRY_SECONDS = 5.0
#: Wait before an import that waits for someone to stop watching is handed over again.
WATCHED_SECONDS = 60.0
MAX_RETRY_SECONDS = 600.0
#: The longest a round waits for a download's files to go.
REMOVE_SECONDS = 2.0
#: Seconds before a download the client could not finish, though every disk has room, is tried
#: again there.
FINISH_AGAIN_SECONDS = 3600.0
#: How long the client may keep listing a stopped download it was told to remove, answering all the
#: while, before it is said to refuse; it is then told again this often.
REFUSES_SECONDS = 600.0
#: How long before a download that is over and was not removed is asked about again: a cancelled
#: one, and a failed or imported one only where it was kept for another download's files.
ASK_AGAIN_SECONDS = 3600.0
#: How long the client may keep listing a failed or imported download, which is removed as it
#: ends, before that is tried again; no more once a guard or the client is said to refuse.
REMOVE_AGAIN_SECONDS = 120.0
#: How long the client is read for the job of a send judged lost, though nothing else needs it
#: read. When it is read later for something else, that job is looked for all the same.
LATE_SECONDS = 3600.0
#: How long the queue must stand still, with something to download, before the client is asked
#: whether its news server is why, and then between two such questions.
STALL_SECONDS = 600.0
#: Seconds between two runs of the tidy callable.
TIDY_SECONDS = 3600.0
#: How long a held grab that may come right is tried again, counted only while the client and the
#: disk answer, before it fails.
PATIENCE_SECONDS = 1800.0
#: While nothing can be put in the library, one held for that this long is let go, and no more often.
ANEW_SECONDS = 86400.0
#: How long a download may stand with only repair files left before it is resumed: each does for a
#: moment before the client unpacks it.
REPAIR_SECONDS = 10.0
#: How long after it started the client may still write off, as failed, what it was stopped at.
WRITE_OFF_SECONDS = 60
#: Of how many starts of the client a download is finished again: one that ends the client itself as
#: it is unpacked is not to do so for ever.
STOPS_FORGIVEN = 3
#: How often an import may raise, some half an hour in all, before it is held as any that fails.
IMPORT_TRIES = 10
#: How the reason started in an earlier version of a download waiting for room that the client no
#: longer called finished.
NOT_FINISHED = "NZBGet no longer lists the download as finished"

# The grabs a round looks at, and the ones among them the client still has work on.
_WATCHED = ("sending", "queued", "downloading", "completed", "importing")
_BUSY = frozenset({"sending", "queued", "downloading", "completed"})
_NOT_FINISHED = frozenset({"sending", "queued", "downloading"})
_OPEN_STEPS = tuple(state.IMPORT_STEPS[:-1])
_PAST_TRANSFER = frozenset(state.IMPORT_STEPS[state.IMPORT_STEPS.index("recorded") :])
_NO_ROOM = f"{Failure.NO_ROOM}:%"
_LOST = (MISSING, REMOVED_BEFORE_IMPORT)
_ENDS = (Ending.RETRIES, Ending.AGAIN)
#: The key in engine_meta: when the client's queue was last known to run, as a pause or the end of one
#: was first seen, so that who paused it can be told after a restart too.
_RAN_KEY = "client_queue_ran"
# By database, whether the client paused itself for want of room; None or absent where that is not
# known yet. The watcher finds it out as it sees the pause, and until it is over the answer stays.
_PAUSED_ITSELF: dict[str, bool | None] = {}
# What the client says of a download it had no room to unpack, and of one it may have had none
# to move or, a 7z, to unpack: of those only the free space tells.
_UNPACK_FULL = "disk full"
_MAY_BE_FULL = frozenset({_UNPACK_FULL, "move FAILURE", "unpack FAILURE"})
# How the reasons start of the downloads _retry_no_room sees to.
_FOR_ROOM = (_NO_ROOM[:-1], NOT_FINISHED, _UNPACK_FULL, FINISH_AWAY)

# What it says of one it was stopped at as it repaired or unpacked, as of one it failed at.
_CUT_OFF = frozenset({"par FAILURE", "unpack FAILURE"})

HandOver = Callable[[DownloadJob, str], "Future[ImportResult]"]


def _database(conn: sqlite3.Connection) -> str:
    return str(conn.execute("PRAGMA database_list").fetchone()[2])


def paused_for_room(conn: sqlite3.Connection) -> bool:
    """Whether the client's pause of all downloading is its own, for want of room: the watcher
    ends it once there is enough. Any other is a person's."""
    return bool(_PAUSED_ITSELF.get(_database(conn)))


def _keep_ran(conn: sqlite3.Connection, at: float) -> None:
    with state.own_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (_RAN_KEY, _iso(at))
        )


def _last_ran(conn: sqlite3.Connection) -> float | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_RAN_KEY,)).fetchone()
    at = None if row is None else parse_iso_utc(row[0])
    return None if at is None else at.timestamp()


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


class _Unreadable(DownloadClientError):
    """A download folder that cannot be read: as unknown as what a silent client has."""

    def __init__(self, job: DownloadJob, path: str, error: OSError) -> None:
        super().__init__(f"{path} cannot be read: {error}")
        #: The job there would be, with the folder, and why it cannot be looked at.
        self.job, self.path, self.error = job, path, error


class Watcher:
    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        client_for: Callable[[], DownloadClient | None],
        mapper: PathMapper,
        hand_over: HandOver,
        *,
        tidy: Callable[[], object] | None = None,
        next_release: failures.NextRelease | None = None,
        clock: Callable[[], float] = time.time,
        categories: Mapping[str, str] = DEFAULT_CATEGORIES,
    ) -> None:
        """*connect* gives the calling thread's connection; *client_for* the download client,
        or None when none is set up; *mapper* turns a path as the client sees it into one
        here; *hand_over* queues an import and returns its future; *tidy* sweeps what a
        crash left; *next_release* grabs the next release after a failed download (a retry
        search is queued without it); *categories* names the client's category for each kind
        of library. A grab sent before this watcher was made was sent by an earlier process."""
        self._connect = connect
        self._client_for = client_for
        self._mapper = mapper
        self._categories = categories
        self._hand_over = hand_over
        self._tidy = tidy
        self._next_tidy: float | None = None
        self._next_release = next_release
        self._clock = clock
        self._began = clock()
        self._recovered = False
        # The last queue the client gave and when it was read: the list as read, not a copy.
        # A failed read leaves the last good one in place, so a reader judges it by its age.
        self._last_queue: tuple[list[DownloadJob], float] | None = None
        # When a read of the queue last failed.
        self._queue_failed_at: float | None = None
        # Each job's bytes a second between the last two good reads, by tracking id.
        self._speeds: dict[str, int] = {}
        # Since when the queue stands still with something to download, and when the client was
        # last asked why.
        self._still_since: float | None = None
        self._asked_why_at: float | None = None
        # When the client's history was last read.
        self._history_at: float | None = None
        # When a read of it last failed, so the next waits as long as after a good one.
        self._history_failed_at: float | None = None
        # When the client was first seen lacking a grab's job, by tracking id.
        self._missing: dict[str, float] = {}
        # Grabs that are over whose job this process saw removed or gone, by tracking id.
        self._settled: set[str] = set()
        # Those it was told to remove and still lists, by when it was first told since it last
        # failed to answer; and those it will not remove, by when it was last told.
        self._told: dict[str, float] = {}
        self._refused: dict[str, float] = {}
        # Those of them kept for another download's files, which that one lets go of in time.
        self._kept: set[str] = set()
        # The imports handed over and not yet cleaned up after, by tracking id.
        self._pending: dict[str, tuple[DownloadJob, Future[ImportResult]]] = {}
        # How many imports of a grab have raised in a row, none for one that waits for someone to
        # stop watching, and when it may be handed over next.
        self._failed: dict[str, tuple[int, float]] = {}
        # The free space of a grab's folder when it was last tried again for want of room.
        self._tried_at_free: dict[int, int] = {}
        # The job of each held grab, so that the history is not read every round.
        self._held_jobs: dict[str, DownloadJob] = {}
        # How often such a grab was handed over with its disk there, and when it may be next.
        self._disk_tries: dict[str, tuple[int, float]] = {}
        # For how long the client and the disk have answered for it, and when they last did; None
        # once one of them did not.
        self._patience: dict[str, tuple[float, float | None]] = {}
        # When the client's queue was last read well, None once it was not. For each job in it, by
        # tracking id: for how long nothing of it changed while the client was free to go on, and for
        # how long of that nothing else moved either, for which it may have waited.
        self._read_at: float | None = None
        self._standing: dict[str, tuple[float, float]] = {}
        # When the whole client was last seen not paused, None from when it is paused and before it
        # is first seen (_RAN_KEY has it then); when its room was last asked for; and when it was
        # last resumed with nothing seen to be full since.
        self._open_at: float | None = None
        self._room_asked_at = -math.inf
        self._resumed_at = -math.inf
        # The jobs that lacked articles while the client was paused for its full disk, by tracking id:
        # it counts what it could not write as missing.
        self._cut_short: set[str | None] = set()
        # So that a disk that hangs never holds the rounds up. The reads of each disk, or of the
        # disks a download goes between, are apart: one takes no other's few threads.
        self._disk_reads: dict[tuple[str, str | None], DiskReads[Judge]] = defaultdict(
            lambda: DiskReads(4)
        )
        self._room_reads: dict[tuple[str, str | None], DiskReads[tuple[int, int] | None]] = (
            defaultdict(lambda: DiskReads(4, keeps=False))
        )
        # What _ask reads. What came too late answers a later round, up to HISTORY_SECONDS away;
        # what decides that something goes is read afresh.
        self._looks: dict[str, DiskReads[tuple[Any, OSError | None]]] = defaultdict(
            lambda: DiskReads(4, late_ttl=150.0)
        )
        self._fresh_looks: dict[str, DiskReads[tuple[Any, OSError | None]]] = defaultdict(
            lambda: DiskReads(4, keeps=False)
        )
        # The latest removal from each disk, which may still be going on.
        self._removals: dict[str, Future[Any]] = {}
        # The disks that did not answer: once one does, what was passed over there is seen to.
        self._silent: set[str] = set()
        # When the client was last told to finish a grab's download again.
        self._finished_again: dict[int, float] = {}
        # Of each finished again as the client was stopped at it, the starts of the client after it.
        self._stopped_at: dict[int, list[int]] = defaultdict(list)
        # The finished downloads handed over only to have their folder looked through, and those
        # whose folder could not be judged yet.
        self._looking: set[str] = set()
        self._unjudged: dict[str, DownloadJob] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def poll(self) -> bool:
        """Run one round. True when the next should come soon: a grab is on its way, or an
        import is still to be cleaned up after."""
        conn = self._connect()
        self._run_tidy(conn)
        marks = ", ".join("?" for _ in _WATCHED)
        grabs = conn.execute(
            "SELECT id, tracking_id, state, state_since, kind, release_title, size_bytes,"
            " client_job_id FROM engine_grabs"
            f" WHERE state IN ({marks}) ORDER BY id",
            _WATCHED,
        ).fetchall()
        held = self._held(conn)
        stray = self._stray(conn)
        late = self._late(conn)
        soon = _iso(self._clock() - LATE_SECONDS)
        busy = 0
        found = None
        late_soon = any(g["state_since"] >= soon for g in late)
        if grabs or held or not self._recovered or stray or self._silent or late_soon:
            found = self._read_client(grabs)
            if found is None:
                self._told.clear()
                # The client's word is missing, not the grabs gone: keep asking quickly.
                busy = sum(grab["state"] in _BUSY for grab in grabs)
            else:
                queue, read = found
                if read is not None:
                    back = {disk for disk in list(self._silent) if self._is_back(disk)}
                    self._silent -= back
                    if back or not self._recovered:
                        self._recovered = True
                        self._see_to_the_past(conn, read)
                # Read again: what was seen to just now may be over since.
                self._sweep(conn, self._stray(conn), queue, read)
                history = read or {}
                busy += self._take_back(conn, late, queue, history)
                for grab in grabs:
                    if not self._due(grab):
                        continue
                    if read is None and grab["tracking_id"] not in queue:
                        # Only the history can say where its job went.
                        busy += grab["state"] in _BUSY
                        continue
                    try:
                        if grab["state"] in _BUSY and self._evicted(conn, grab):
                            after = self._drop(conn, grab, queue, history)
                        else:
                            after = self._follow(conn, grab, queue, history)
                    except Exception:
                        logger.exception("%s could not be followed", grab["release_title"])
                        continue
                    busy += after in _BUSY
                watched = {grab["tracking_id"] for grab in grabs}
                self._missing = {t: at for t, at in self._missing.items() if t in watched}
        self._retry_no_room(conn, found)
        self._retry_held(conn, found)
        self._reap()
        # A look through old folders may run long, and nothing waits for it.
        return busy > 0 or bool(self._pending.keys() - self._looking)

    def adopt(self, imports: Mapping[str, Future[ImportResult]]) -> None:
        """Clean up after imports started elsewhere (those resumed at startup), given by
        tracking id, as after the ones a round hands over. Call before start()."""
        for tracking, future in imports.items():
            self._pending.setdefault(tracking, (_stand_in(tracking), future))

    def start(self) -> None:
        """Start the rounds. Only an engine switched on starts a watcher, so the first start
        marks it so (engine.restart.mark_switched_on)."""
        if self._thread is not None:
            return
        restart.mark_switched_on(self._connect(), now=_iso(self._clock()))
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="download-watcher", daemon=True)
        self._thread.start()

    def last_read(self) -> tuple[list[DownloadJob], float] | None:
        """The client's queue as the latest good round read it, and when (the clock's
        seconds); None before the first one. Rounds only read the queue while a grab is
        watched, so the age says how stale it is. The list is shared: do not change it."""
        return self._last_queue

    def last_failed_read(self) -> float | None:
        """When a round last failed to read the client's queue (the clock's seconds); None
        when none has."""
        return self._queue_failed_at

    def speeds(self) -> Mapping[str, int]:
        """Each job's download speed in bytes a second, by tracking id, from how far it got
        between the last two good reads of the queue; a job seen once, or not moving, has
        none. Do not change it."""
        return self._speeds

    def wake(self) -> None:
        """Run the next round now rather than when the wait ends: a grab was just sent."""
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            active = False
            try:
                active = self.poll()
            except Exception:
                logger.exception("download watcher round failed")
            self._wake.wait(self._wait(active))

    def _wait(self, active: bool) -> float:
        """How long until the next round, after one that says whether another should come soon."""
        return ACTIVE_SECONDS if active else IDLE_SECONDS

    def _run_tidy(self, conn: sqlite3.Connection) -> None:
        now = self._clock()
        if self._next_tidy is not None and 0 < self._next_tidy - now <= TIDY_SECONDS:
            return  # one further off was set before the clock was set back
        self._next_tidy = now + TIDY_SECONDS
        news_server.try_again(conn, now=_iso(now))
        if self._tidy is not None:
            try:
                self._tidy()
            except Exception:
                logger.exception("tidying after imports failed")
        busy = {grab.title.casefold() for grab in unfinished_titles(conn)}
        for tracking, job in self._unjudged.items():
            if job.name.casefold() not in busy:
                self._look_again(tracking, job)
        marks = ", ".join("?" for _ in _OPEN_STEPS)
        left = conn.execute(
            "SELECT DISTINCT g.tracking_id FROM engine_grabs g"
            " JOIN engine_import_steps s ON s.grab_id = g.id"
            f" WHERE g.state IN ('imported', 'cancelled', 'failed') AND s.step IN ({marks})",
            _OPEN_STEPS,
        ).fetchall()
        for (tracking,) in left:
            # It is not followed, as it is no longer watched; its job is found once it is done.
            if tracking not in self._pending:
                self._pending[tracking] = (
                    _stand_in(tracking),
                    self._hand_over(_stand_in(tracking), ""),
                )

    # --- the jobs of grabs that are over ------------------------------------------

    def taken_out(self, conn: sqlite3.Connection, tracking: str) -> TakenOut:
        """What became of the job of the grab *tracking*, which is over, and so of its files."""
        if tracking in self._refused:
            return "refused"
        there = tracking not in self._settled and any(
            tracking == each for each, *_ in self._over(conn)
        )
        return "not yet" if there else "gone"

    def past_is_known(self, conn: sqlite3.Connection) -> bool:
        """Whether nothing a download that is over left may lie with the client unseen: it has
        answered, and each is removed or stays. So it is with no client set up."""
        if self._client_for() is None:
            return True
        return self._recovered and all(
            tracking in self._settled or tracking in self._refused
            for tracking, *_ in self._over(conn)
        )

    def refused(self) -> list[str]:
        """The grabs that are over whose job the client will not remove, or that stays."""
        return list(self._refused)

    def _over(self, conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
        since = _iso(self._clock() - restart.STRAY_DAYS * 86400)
        return restart.stray(conn, since=since)

    def _stray(self, conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
        asked_since = self._clock() - ASK_AGAIN_SECONDS
        return [
            (tracking, at, how)
            for tracking, at, how in self._over(conn)
            if tracking not in self._settled
            and tracking not in self._pending
            and (tracking not in self._refused or tracking in self._kept or how == "cancelled")
            and self._refused.get(tracking, asked_since) <= asked_since
        ]

    def _sweep(
        self,
        conn: sqlite3.Connection,
        stray: list[tuple[str, str, str]],
        queue: dict[str, DownloadJob],
        history: dict[str, DownloadJob] | None,
    ) -> None:
        """Remove the job of each cancelled grab in *stray* the client still holds, and of each
        failed one that the client itself failed, where that was not done as it failed. The
        folder of any other is then looked through once more, as after a start. A grab is settled only on a round that read the
        history too and found its job in neither the queue nor the history (a job removed from
        the queue as it finished turns up in the history), and a cancelled one only once that is
        older than ``SENDING_GRACE``, since an add on its way may still land. The cancelled job
        the client keeps, and one kept for another download's files, is asked about again now and
        then."""
        for tracking, at, how in stray:
            try:
                self._sweep_one(conn, tracking, at, how, queue, history)
            except Exception:
                logger.exception("the download of a grab that is over could not be removed")

    def _sweep_one(
        self,
        conn: sqlite3.Connection,
        tracking: str,
        at: str,
        how: str,
        queue: dict[str, DownloadJob],
        history: dict[str, DownloadJob] | None,
    ) -> None:
        now = self._clock()
        job = (history or {}).get(tracking) or queue.get(tracking)
        if job is not None:
            outcome: cleanup.Outcome | None = cleanup.Outcome.REMOVED
            folder = self._local(job)
            if how == "cancelled":
                outcome = self._remove(job, "a cancelled grab's download")
            elif folder is not None and not self._is_back(_disk_of(folder)):
                self._silent.add(_disk_of(folder))
            elif (
                tracking not in self._refused
                and now - self._told.get(tracking, now) < REMOVE_AGAIN_SECONDS
            ):
                pass  # what ended it may only just be removing it
            elif how == "failed" and (job.status is JobStatus.FAILED or not job.in_history):
                outcome = self._remove(job, "a failed download")
            elif job.in_history:
                self._look_again(tracking, job)
            if outcome is None or (folder is not None and _disk_of(folder) in self._silent):
                # The client was not told to, for its own silence or its disk's: it refuses nothing.
                self._told.pop(tracking, None)
            elif (
                outcome in (cleanup.Outcome.REFUSED, cleanup.Outcome.KEPT)
                or now - self._told.setdefault(tracking, now) >= REFUSES_SECONDS
            ):
                self._put_off(tracking, kept=outcome is cleanup.Outcome.KEPT)
            return
        if history is None:
            return
        if how == "cancelled":
            since = parse_iso_utc(at)
            over = since is None or now - since.timestamp() >= SENDING_GRACE
            if not over or not self._remove_dropped(conn, tracking):
                return
        self._settled.add(tracking)
        self._told.pop(tracking, None)
        self._refused.pop(tracking, None)
        self._kept.discard(tracking)

    def _put_off(self, tracking: str, *, kept: bool) -> None:
        self._told.pop(tracking, None)
        self._refused[tracking] = self._clock()
        if kept:
            self._kept.add(tracking)
        else:
            self._kept.discard(tracking)

    def _late(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return [g for g in restart.late(conn) if g["tracking_id"] not in self._settled]

    def _take_back(
        self,
        conn: sqlite3.Connection,
        late: list[sqlite3.Row],
        queue: dict[str, DownloadJob],
        history: dict[str, DownloadJob],
    ) -> int:
        """Follow again each send judged lost whose job the client has after all. Once another
        brought what it was for, or that is no longer wanted, the job goes with what it fetched;
        while another is only on its way both stay. Returns how many are followed again."""
        back = 0
        for grab in late:
            tracking = grab["tracking_id"]
            job = history.get(tracking) or queue.get(tracking)
            if job is None:
                continue
            replaced = state.replaced_by(conn, grab["id"])
            wanted = not self._evicted(conn, grab) and _still_wanted(conn, grab["id"])
            if wanted and replaced == "active":
                continue
            if wanted and state.take_back_grab(
                conn, grab["id"], _iso(self._clock()), client_job_id=job.client_id
            ):
                back += 1
                continue
            outcome = self._remove(job, "a download something else replaced")
            if outcome in (cleanup.Outcome.REFUSED, cleanup.Outcome.KEPT):
                self._settled.add(tracking)
        return back

    def _remove_dropped(self, conn: sqlite3.Connection, tracking: str) -> bool:
        """Remove the folder of a download that was stopped and that the client lists no more: with
        no job to remove it by, nothing else would. NZBGet leaves one itself where its job is
        deleted while it unpacks. False to try again."""
        grab = conn.execute(
            "SELECT id, tracking_id, kind, release_title FROM engine_grabs AS g"
            # Not one whose job was deleted in the client.
            " WHERE tracking_id = ? AND COALESCE(last_error, '') != ?"
            # The folder of a name another download has may hold what that one still brings.
            " AND NOT EXISTS (SELECT 1 FROM engine_grabs AS o WHERE o.id != g.id"
            " AND o.release_title = g.release_title COLLATE NOCASE"
            " AND o.state NOT IN ('imported', 'failed', 'cancelled'))",
            (tracking, failures.DELETED_BY_HAND),
        ).fetchone()
        if grab is None:
            return True
        try:
            job = self._on_disk(grab)
            if job is None:
                return not any(self._is_away(_disk_of(place)) for _, place in self._places(grab))
        except DownloadClientError as exc:
            logger.warning("download categories not read: %s", exc)
            return False
        self._remove(job, "a dropped download")
        folder = self._local(job)
        return folder is None or _disk_of(folder) not in self._silent

    # --- reading the client ---------------------------------------------------

    def _read_client(
        self, grabs: list[sqlite3.Row]
    ) -> tuple[dict[str, DownloadJob], dict[str, DownloadJob] | None] | None:
        """The client's queue, and its history when it is due (None otherwise), by tracking
        id; None when the client is not read."""
        client = self._client_for()
        if client is None:
            return None
        history = None
        try:
            # The queue first: a job that finishes between the two reads is then in the history.
            jobs = client.queue()
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            self._queue_failed_at = self._clock()
            self._read_at = None
            self._still_since = None
            self._missing.clear()
            return None
        at = self._clock()
        self._watch_news_server(client, jobs, at)
        self._watch_pause(client, at)
        if client.queue_paused and paused_for_room(self._connect()):
            self._cut_short |= {job.tracking_id for job in jobs if job.articles_failed}
        self._watch_standing(jobs, at)
        self._speeds = _speeds(self._last_queue, jobs, at)
        self._last_queue = (jobs, at)
        queue = _by_tracking(jobs)
        if self._history_due(grabs, queue):
            try:
                history = _past(client.history(), queue)
            except DownloadClientError as exc:
                # A reply over the size cap would otherwise be fetched again every round.
                if self._history_failed_at is None:
                    logger.warning("download client history not read: %s", exc)
                self._history_failed_at = self._clock()
                self._missing.clear()
                return None
            self._history_failed_at = None
            self._history_at = self._clock()
        return queue, history

    def _watch_pause(self, client: DownloadClient, at: float) -> None:
        """Resume the whole client once there is room, where its log says that it paused itself
        since it last ran, which it never ends itself. Any other pause is a person's, and stays: a
        full disk alone proves nothing, as it may be why they paused."""
        conn = self._connect()
        database = _database(conn)
        if not client.queue_paused:
            if self._open_at is None:
                _keep_ran(conn, at)
            self._open_at = at
            _PAUSED_ITSELF.pop(database, None)
            return
        if self._open_at is not None:
            _keep_ran(conn, self._open_at)
            self._open_at = None
        itself = _PAUSED_ITSELF.get(database)
        if itself is False or 0 <= at - self._room_asked_at < HISTORY_SECONDS:
            return
        self._room_asked_at = at
        try:
            if itself is None:
                ran = _last_ran(conn)
                # With no record, or one still to come, nothing tells whose pause it is.
                itself = ran is not None and ran <= at and client.paused_for_room(ran)
                _PAUSED_ITSELF[database] = itself
            if not itself or (spare := client.spare_room()) is None:
                return
            if spare < ROOM_MARGIN:
                self._resumed_at = -math.inf
            elif at - self._resumed_at >= FINISH_AGAIN_SECONDS:
                # Paused again with room there, it cannot write for another reason: less often then.
                self._resumed_at = at
                client.resume_all()
        except DownloadClientError as exc:
            logger.warning("the download client's room not read: %s", exc)

    def _watch_standing(self, jobs: Sequence[DownloadJob], at: float) -> None:
        """Count, against the read before, for how long each job has stood with no change."""
        before = {} if self._last_queue is None else {j.client_id: j for j in self._last_queue[0]}
        # As in _spend. Nothing counts across a read that failed.
        gone_by = 0.0 if self._read_at is None else at - self._read_at
        gone_by, self._read_at = min(max(gone_by, 0.0), 2 * IDLE_SECONDS), at
        moved = {j.client_id for j in jobs if before.get(j.client_id) != j}
        busy = any(j.client_paused or j.finishing for j in jobs)
        standing = {}
        for job in jobs:
            if job.tracking_id is None or busy or job.client_id in moved:
                continue
            still, alone = self._standing.get(job.tracking_id, (0.0, 0.0))
            waits = moved and not job.only_repair_left  # its turn may come after theirs
            standing[job.tracking_id] = still + gone_by, 0.0 if waits else alone + gone_by
        self._standing = standing

    def _watch_news_server(
        self, client: DownloadClient, jobs: Sequence[DownloadJob], at: float
    ) -> None:
        """Take note of what the queue just read says of the news server, against the last
        read: that an article got through, or that nothing moves and the client says why."""
        before = {} if self._last_queue is None else {j.client_id: j for j in self._last_queue[0]}
        same = [(before[j.client_id], j) for j in jobs if j.client_id in before]
        if any(new.articles_got > old.articles_got for old, new in same):
            news_server.got_through(self._connect(), now=_iso(at))
        waits = any(
            j.remaining_bytes > 0
            and j.status in (JobStatus.QUEUED, JobStatus.DOWNLOADING)
            and not j.client_paused
            for j in jobs
        )
        if not waits or any(new.remaining_bytes != old.remaining_bytes for old, new in same):
            self._still_since = None
        # A time still to come was taken before the clock was set back.
        if waits and (self._still_since is None or self._still_since > at):
            self._still_since = at
        since, asked = self._still_since, self._asked_why_at
        if since is None or at - since < STALL_SECONDS:
            return
        if asked is not None and 0 <= at - asked < STALL_SECONDS:
            return
        self._asked_why_at = at
        try:
            if client.news_server_fails(since):
                news_server.stalled(self._connect(), now=_iso(at))
        except DownloadClientError as exc:
            logger.warning("the download client's log not read: %s", exc)

    def _history_due(self, grabs: list[sqlite3.Row], queue: dict[str, DownloadJob]) -> bool:
        """Whether this round reads the client's history: a grab on its way whose job is not
        in the queue may have just finished, and a finished grab due to be handed over
        needs its job from there. One being imported, or held, waits for
        the next read every ``HISTORY_SECONDS``."""
        if (
            self._history_failed_at is not None
            and self._clock() - self._history_failed_at < HISTORY_SECONDS
        ):
            return False
        if not self._recovered or self._history_at is None:
            return True
        if self._clock() - self._history_at >= HISTORY_SECONDS:
            return True
        for grab in grabs:
            tracking, current = grab["tracking_id"], grab["state"]
            if tracking in queue or not self._due(grab):
                continue
            if current in ("sending", "queued", "downloading"):
                return True
            if current in ("completed", "importing") and self._may_import(tracking):
                return True
        return False

    def _due(self, grab: sqlite3.Row) -> bool:
        if grab["state"] != "sending":
            return True
        if self._orphan(grab):
            return True
        since = parse_iso_utc(grab["state_since"])
        return since is not None and self._clock() - since.timestamp() >= SENDING_GRACE

    def _orphan(self, grab: sqlite3.Row) -> bool:
        """Whether the grab is in ``sending`` since before this watcher was made: the process
        that was sending it stopped, and nothing here will send it again."""
        since = parse_iso_utc(grab["state_since"])
        return since is None or since.timestamp() < self._began

    # --- moving a grab ----------------------------------------------------------

    def _follow(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        queue: dict[str, DownloadJob],
        history: dict[str, DownloadJob],
    ) -> str:
        """Move *grab* to where the client has it; returns the state it is in after."""
        tracking = grab["tracking_id"]
        job = history.get(tracking) or queue.get(tracking)
        if job is None:
            return self._lacking(conn, grab, queue, history)
        self._missing.pop(tracking, None)
        if job.in_history or job.status is JobStatus.FAILED:
            return self._finished(conn, grab, job)
        still, alone = self._standing.get(tracking, (0.0, 0.0))
        if alone >= PATIENCE_SECONDS and self._stood_still(conn, grab, job, still, alone):
            return self._state_of(conn, grab)
        paused = job.status is JobStatus.PAUSED and job.remaining_bytes and not job.client_paused
        if paused or (job.only_repair_left and still >= REPAIR_SECONDS):
            self._standing[tracking] = 0.0, alone
            client = self._client_for()
            try:
                if client is not None:
                    client.resume(job)
            except DownloadClientError as exc:
                logger.warning("%s stays paused for now: %s", grab["release_title"], exc)
        target = "downloading" if job.status is JobStatus.DOWNLOADING else "queued"
        return self._move(conn, grab, target, client_job_id=job.client_id)

    def _stood_still(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        job: DownloadJob,
        still: float,
        seconds: float,
    ) -> bool:
        """End *grab*, whose *job* stood for *still* seconds, and for *seconds* of them was not
        waiting for another, unless the client says what keeps it, or may hold it back. The others
        begin their time again: one goes at a time, should it be something nobody sees that holds
        all of them. Where another release stood still too, and none came in since, it is that: none is
        blamed then, and the next is sent after longer and longer waits, this one left as it is."""
        self._standing = {tracking: (still, 0.0) for tracking, (still, _) in self._standing.items()}
        client, now = self._client_for(), self._clock()
        try:
            if client is None or news_server.problems(conn) or not client.is_free(now - seconds):
                return False
            # It may hold a new post back, which it says nowhere of the download itself.
            paused = job.status is JobStatus.PAUSED
            if not paused and still < PATIENCE_SECONDS + client.propagation_delay():
                return False
        except DownloadClientError as exc:
            logger.warning("the download client's state not read: %s", exc)
            return False
        at, following = _iso(now), self._next_release
        if failures.another_stood_still(conn, grab["release_title"]):
            if failures.next_waits(conn, grab["id"], now=at):
                return False
            failures.blameless(
                conn, grab["id"], failures.STOOD_STILL, now=at, next_release=following
            )
        else:
            failures.release_failed(
                conn, grab["id"], failures.STOOD_STILL, now=at, next_release=following
            )
        if self._state_of(conn, grab) != "failed":
            return False
        self._remove(job, "a download that stood still")
        return True

    def _lacking(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        queue: dict[str, DownloadJob],
        history: dict[str, DownloadJob],
        *,
        evicted: bool = False,
    ) -> str:
        """The client has no job for *grab*. That is no proof the job was deleted by hand:
        once it has lacked it for ``VANISHED_SECONDS``, its folder is looked for, and
        imported when found, where only a finished download can be there (_finished_apart).
        Otherwise the grab is held, but a send an earlier process left is failed as ours when
        there is no folder either: the client never had it. One being sent here, or being
        imported, is left to its sender or importer. The send of an *evicted* title is failed
        as ours once the wait is over: nothing is wanted from it."""
        tracking, current = grab["tracking_id"], str(grab["state"])
        if tracking in self._pending:
            return current
        if current == "sending" and not self._orphan(grab):
            return current
        now = self._clock()
        first = self._missing.setdefault(tracking, now)
        if first > now:  # the clock was set back
            first = self._missing[tracking] = now
        if now - first < VANISHED_SECONDS:
            return current
        if evicted:
            del self._missing[tracking]
            restart.lost_send(conn, grab["id"], now=_iso(now))
            return self._state_of(conn, grab)
        try:
            folder = self._on_disk(grab)
            found = folder if self._finished_apart(queue, history) else None
        except _Unreadable as exc:
            del self._missing[tracking]
            logger.warning("%s", exc)
            if self._finished_apart(queue, history):
                # Looked at from then on: once it can be read, it is there or it is gone.
                self._held_jobs[tracking] = exc.job
            return self._hold(conn, grab, unreadable_reason(conn, exc.path, exc.error))
        except DownloadClientError as exc:
            # Unknown, not absent: ask again next round.
            logger.warning("download categories not read: %s", exc)
            return current
        del self._missing[tracking]
        if found is not None:
            return self._import_from_disk(conn, grab, found)
        if current == "sending" and folder is None:
            if restart.lost_send(conn, grab["id"], now=_iso(now)):
                failures.grab_next(conn, grab["id"], now=_iso(now), next_release=self._next_release)
            return self._state_of(conn, grab)
        if current in ("completed", "importing"):
            return self._removed(conn, grab)
        return self._hold(conn, grab, MISSING)

    def _finished_apart(
        self, queue: dict[str, DownloadJob], history: dict[str, DownloadJob]
    ) -> bool:
        """Whether a folder in a category folder can only be a finished download. NZBGet
        writes a download into its InterDir (under a name ending in ".#<id>") and moves it
        into the category folder once it has finished; with no InterDir it writes straight
        into the category folder. A client that lists no job at all may have just
        restarted, with its downloads still on their way."""
        client = self._client_for()
        if client is None or (not queue and not history):
            return False
        try:
            return bool(client.inter_dir())
        except DownloadClientError as exc:
            logger.warning("the download client's settings not read: %s", exc)
            return False

    def _on_disk(
        self, grab: sqlite3.Row, categories: Sequence[ClientCategory] | None = None
    ) -> DownloadJob | None:
        """A job for *grab* built from its finished folder, found under one of its category
        folders by the name the release was sent with; None when there is none. Raises
        DownloadClientError when the client's *categories* are not given and cannot be read,
        and _Unreadable when none has it and one could not be looked into."""
        unreadable: _Unreadable | None = None
        for category, local in self._places(grab, categories):
            try:
                if self._ask("there", local, _is_folder):
                    return _found_job(grab, category, str(grab["release_title"]))
            except OSError as exc:
                job = _found_job(grab, category, str(grab["release_title"]))
                unreadable = _Unreadable(job, local, exc)
        if unreadable is not None:
            raise unreadable
        return None

    def _places(
        self, grab: sqlite3.Row, categories: Sequence[ClientCategory] | None = None
    ) -> list[tuple[ClientCategory, str]]:
        """Where the finished folder of *grab* may be here, with each category folder's
        category. Raises DownloadClientError as _on_disk does."""
        name = str(grab["release_title"] or "")
        if not name or name in (".", "..") or any(c in name for c in "/\\\0"):
            return []
        client = self._client_for()
        if client is None:
            return []
        kinds = _kinds_of(grab["kind"])
        # The default names too: a download may have been sent before a client named others.
        wanted = {names[k] for names in (self._categories, DEFAULT_CATEGORIES) for k in kinds}
        places = []
        for category in client.categories() if categories is None else categories:
            ours = any(same_category(category.name, name) for name in wanted)
            if not ours or not category.dest_dir.strip():
                continue
            # NZBGet names a finished job's folder after the NZB.
            with contextlib.suppress(ValueError):
                places.append((category, self._mapper.map(_in_category(category, name))))
        return places

    def _seen_on_disk(
        self, grab: sqlite3.Row, categories: Sequence[ClientCategory]
    ) -> DownloadJob | None:
        """_on_disk among *categories*, None for a folder that cannot be read, so that the
        other downloads are still looked at."""
        try:
            return self._on_disk(grab, categories)
        except _Unreadable as exc:
            logger.warning("%s", exc)
            return None

    def _import_from_disk(
        self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob
    ) -> str:
        after = self._move(conn, grab, "completed")
        if after in ("completed", "importing") and self._may_import(grab["tracking_id"]):
            return self._import(conn, grab, job, after)
        return after

    def _finished(self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob) -> str:
        if job.status in (JobStatus.FAILED, JobStatus.WARNING) and self._lacked_room(grab, job):
            return self._hold(conn, grab, self._why_unfinished(job))
        if job.status is JobStatus.FAILED:
            if grab["tracking_id"] in self._pending:
                return str(grab["state"])
            if job.message in _CUT_OFF and self._finishes_what_it_was_stopped_at(grab, job):
                return self._move(conn, grab, "downloading", client_job_id=job.client_id)
            if grab["state"] == "completed":
                self._move(conn, grab, "importing")  # only from there may it fail
            if self._fail(conn, grab, job):
                self._remove(job, "a failed download")
            return self._state_of(conn, grab)
        if job.duplicate:
            return self._skipped(conn, grab, job)
        if not self._files_seen(job):
            return self._hold(conn, grab, job.message)
        if job.status is JobStatus.DELETED:
            if failures.job_deleted(conn, grab["id"], now=_iso(self._clock())):
                return "cancelled"
            if grab["state"] == "completed" or (
                grab["state"] == "importing" and grab["tracking_id"] not in self._pending
            ):
                return self._removed(conn, grab)
            return self._state_of(conn, grab)
        if grab["state"] in _NOT_FINISHED:
            news_server.got_through(conn, now=_iso(self._clock()))
        after = self._move(conn, grab, "completed", client_job_id=job.client_id)
        if after in ("completed", "importing") and self._may_import(grab["tracking_id"]):
            return self._import(conn, grab, job, after)
        return after

    def _finishes_what_it_was_stopped_at(self, grab: sqlite3.Row, job: DownloadJob) -> bool:
        """Whether the client is told to finish *job* again, which it is once for each of a few
        starts: it was stopped as it repaired or unpacked it, and says no more of that than that it
        failed."""
        client, starts = self._client_for(), self._stopped_at[grab["id"]]
        if client is None or not job.ended_at or len(starts) >= STOPS_FORGIVEN:
            return False
        try:
            started = client.started_at()
            # The two times it is worked out from may be a second apart.
            same = starts and started <= starts[-1] + 5
            if not started or same or job.ended_at > started + WRITE_OFF_SECONDS:
                return False
            client.finish_again(job)
        except DownloadClientError as exc:
            logger.warning("%s was not finished again: %s", job.name, exc)
            return False
        starts.append(started)
        logger.info("%s is finished again: NZBGet was stopped at it", job.name)
        return True

    def _files_seen(self, job: DownloadJob) -> bool:
        """Whether the finished *job* is where its files decide: false for one the client could not
        move whose folder cannot be seen. A disk that is away or does not answer says nothing."""
        if job.status is not JobStatus.WARNING or not _said(job):
            return True
        folder = self._local(job)
        if folder is None:
            return False
        try:
            return self._is_away(_disk_of(folder)) or self._ask("there", folder, _is_folder)
        except TimeoutError:
            return True
        except OSError:
            return False

    def _skipped(self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob) -> str:
        """The client turned *job* away as one it has or had already. Files of it still there are
        imported, or held where they may not be finished; without them it is over
        (failures.skipped)."""
        tracking, current = grab["tracking_id"], str(grab["state"])
        if tracking in self._pending:
            return current
        try:
            folder = self._on_disk(grab)
        except DownloadClientError as exc:
            logger.warning("download categories not read: %s", exc)
            return current
        if folder is not None:
            if self._finished_apart({}, {tracking: job}):
                return self._import_from_disk(conn, grab, folder)
            return self._hold(conn, grab, job.message)
        if current not in _NOT_FINISHED:
            return self._removed(conn, grab)
        failures.skipped(conn, grab["id"], now=_iso(self._clock()), next_release=self._next_release)
        return self._state_of(conn, grab)

    def _server_fails(self, since: str) -> bool | None:
        """Whether the client's log says its news server failed since *since*; None when that
        cannot be told."""
        client, at = self._client_for(), parse_iso_utc(since)
        if client is None or at is None:
            return None
        try:
            return client.news_server_fails(at.timestamp())
        except DownloadClientError as exc:
            logger.warning("the download client's log not read: %s", exc)
            return None

    def _fail(self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob) -> bool:
        """The client failed *job*: blame its release, unless not an article of it came and the
        news server is why. False when the grab could not fail from where it is."""
        now = _iso(self._clock())
        if (
            grab["state"] in _NOT_FINISHED
            and job.nothing_downloaded
            and job.articles_failed > 0
            and news_server.at_fault(conn, grab["id"], now=now, server_fails=self._server_fails)
        ):
            return failures.set_aside(conn, grab["id"], news_server.SET_ASIDE, now=now)
        reason = self._why_failed(job, job.message or "the download failed")
        failed = failures.release_failed(
            conn,
            grab["id"],
            reason,
            now=now,
            next_release=self._next_release,
            dead=failures.articles_missing(job),
        )
        return failed is not None

    def _why_failed(self, job: DownloadJob | None, reason: str) -> str:
        """*reason*, or that a full disk cut *job* short, which is forgiven once."""
        cut = job and job.tracking_id in self._cut_short and failures.articles_missing(job)
        return failures.CUT_SHORT if cut else reason

    def _evicted(self, conn: sqlite3.Connection, grab: sqlite3.Row) -> bool:
        if grab["tracking_id"] in self._pending:
            return False
        items = conn.execute(
            "SELECT episode_id, movie_id FROM engine_grab_items WHERE grab_id = ?", (grab["id"],)
        ).fetchall()
        episodes = [i["episode_id"] for i in items if i["episode_id"] is not None]
        movie = next((i["movie_id"] for i in items if i["movie_id"] is not None), None)
        return store.is_evicted(conn, episode_ids=episodes, movie_id=movie)

    def _drop(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        queue: dict[str, DownloadJob],
        history: dict[str, DownloadJob],
    ) -> str:
        """Cancel the grab of an evicted title, then remove its job from the client with the
        job's folder. A grab still being sent is left until the client has its job."""
        job = history.get(grab["tracking_id"]) or queue.get(grab["tracking_id"])
        if job is None and grab["state"] == "sending":
            return self._lacking(conn, grab, queue, history, evicted=True)
        after = str(grab["state"])
        if after != "cancelled":
            after = self._move(conn, grab, "cancelled", error="the title was evicted")
        if after == "cancelled" and job is not None:
            self._remove(job, "an evicted title's download")
        return after

    def _may_import(self, tracking: str) -> bool:
        if tracking in self._pending:
            return False
        failed = self._failed.get(tracking)
        return failed is None or self._clock() >= failed[1]

    def _import(
        self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob, at: str
    ) -> str:
        local = self._local(job)
        if local is None:
            return self._hold(conn, grab, UNUSABLE if job.output_path else NO_FOLDER)
        self._pending[grab["tracking_id"]] = (job, self._hand_over(job, local))
        return at

    def _hold(self, conn: sqlite3.Connection, grab: sqlite3.Row, reason: str) -> str:
        failures.hold(conn, grab["id"], reason, now=_iso(self._clock()))
        return self._state_of(conn, grab)

    def _removed(self, conn: sqlite3.Connection, grab: sqlite3.Row) -> str:
        """Hold a grab whose finished job went before its import; but one with a file in place
        already, that only waits for its old file to go, goes on without the job."""
        tracking = grab["tracking_id"]
        placed = conn.execute(
            "SELECT 1 FROM engine_import_steps WHERE grab_id = ? AND step = 'recorded'",
            (grab["id"],),
        ).fetchone()
        if grab["state"] != "importing" or placed is None:
            return self._hold(conn, grab, REMOVED_BEFORE_IMPORT)
        if self._may_import(tracking):
            self._pending[tracking] = (
                _stand_in(tracking),
                self._hand_over(_stand_in(tracking), ""),
            )
        return str(grab["state"])

    def _hand_over_again(self, job: DownloadJob) -> None:
        """Hand the finished *job* over again: that of an imported grab, so its folder and
        history entry go, or that of a held one, so its import is tried once more."""
        tracking = job.tracking_id
        if tracking is None or tracking in self._pending or job.output_path is None:
            return
        local = self._local(job)
        if local is not None:
            self._pending[tracking] = (job, self._hand_over(job, local))

    def _retry_no_room(
        self,
        conn: sqlite3.Connection,
        read: tuple[dict[str, DownloadJob], dict[str, DownloadJob] | None] | None,
    ) -> None:
        """Hand over again each download held for nothing but want of room, once its folder
        has it, beside what is kept there for another. Only sizes are compared until then;
        a try that fails is made again only with more free than it had. One the client itself
        had no room to finish is finished there again. One the client lists no more is settled
        (_settle_unlisted). The history is this round's *read* of it, or is read no sooner than
        ``HISTORY_SECONDS`` after the last read."""
        # Imported here: the evictor reads the engine.
        from mediaman.domain.eviction.orders import kept_for_others

        unfinished: list[sqlite3.Row] = []
        due: list[tuple[sqlite3.Row, list[sqlite3.Row], int, bool]] = []
        for grab in conn.execute(
            "SELECT id, tracking_id, state, kind, release_title, size_bytes, last_error"
            " FROM engine_grabs WHERE state = 'held' AND our_fault = 1"
            # The bare word of the client is how an earlier version held one.
            " AND (last_error LIKE ? OR last_error LIKE ? OR last_error IN (?, ?))",
            (_NO_ROOM, f"{NOT_FINISHED}%", _UNPACK_FULL, FINISH_AWAY),
        ).fetchall():
            if grab["tracking_id"] in self._pending:
                continue
            waiting = _waiting_for_room(conn, grab["id"])
            if waiting is None:
                continue
            if not waiting:
                unfinished.append(grab)
                continue
            disks = self._disks(conn, grab["tracking_id"], waiting[0]["source_path"])
            if not all(map(self._answers, filter(None, disks))):
                continue
            room = self._room_reads[disks].read(
                str(grab["id"]),
                lambda _, left=waiting: _room_for(left),  # type: ignore[misc]
            )
            if room is None:
                continue
            free, needed = room
            folder = os.path.dirname(waiting[0]["target_path"])
            free -= kept_for_others(conn, folder, grab["tracking_id"]) if needed else 0
            short = free < needed
            if short:
                self._tried_at_free.pop(grab["id"], None)
            elif free <= self._tried_at_free.get(grab["id"], -1):
                continue
            due.append((grab, waiting, free, short))
        client = self._client_for() if due or unfinished else None
        if client is None:
            return
        if read is not None and read[1] is not None:
            queue, history = read[0], read[1]
        else:
            now = self._clock()
            last = (self._history_at, self._history_failed_at)
            if any(at is not None and now - at < HISTORY_SECONDS for at in last):
                return
            try:
                queue = _by_tracking(client.queue())
                history = _past(client.history(), queue)
            except DownloadClientError as exc:
                logger.warning("download client history not read: %s", exc)
                self._history_failed_at = now
                return
            self._history_at = now
        for grab in unfinished:
            tracking = grab["tracking_id"]
            self._finish_again(conn, client, grab, history.get(tracking) or queue.get(tracking))
        for grab, waiting, free, short in due:
            tracking = grab["tracking_id"]
            job = history.get(tracking)
            if (job is None and tracking in queue) or (job and job.status is JobStatus.FAILED):
                # The client is at it again, or gave it up: the grab follows it there.
                self._move(conn, grab, "downloading")
                continue
            if short:
                continue
            self._tried_at_free[grab["id"]] = free
            if job is None or job.status is JobStatus.DELETED:
                sources = [step["source_path"] for step in waiting]
                self._settle_unlisted(conn, client, grab, sources)
            else:
                self._hand_over_again(job)

    def _held(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        """The held grabs but those that only wait for room (_retry_no_room)."""
        return [
            grab
            for grab in conn.execute(
                "SELECT id, tracking_id, state, kind, release_title, last_error, created_at"
                " FROM engine_grabs WHERE state = 'held' ORDER BY id"
            ).fetchall()
            if not (
                str(grab["last_error"]).startswith(_FOR_ROOM)
                and _waiting_for_room(conn, grab["id"]) is not None
            )
        ]

    def _retry_held(
        self,
        conn: sqlite3.Connection,
        read: tuple[dict[str, DownloadJob], dict[str, DownloadJob] | None] | None,
    ) -> None:
        """Try each held download again, and end each that has had its time (run.ending). Only
        the disks and the client are asked, no indexer."""
        held = self._held(conn)
        kept = {grab["tracking_id"] for grab in held} | self._pending.keys()
        self._patience = {t: had for t, had in self._patience.items() if t in kept}
        stops_all = cannot_file(conn) if held else None
        anew = None if stops_all is None else self._fetched_anew(conn, held, stops_all.what)
        for grab in held:
            tracking = grab["tracking_id"]
            if tracking in self._pending:
                continue
            answered: bool | None = False
            try:
                answered = self._retry_one(conn, grab, read)
            except _Unreadable as exc:
                # A disk that answers that it cannot read the folder has answered.
                answered = not isinstance(exc.error, TimeoutError)
            except DownloadClientError as exc:
                logger.warning("%s was not tried again: %s", grab["release_title"], exc)
            except Exception:
                logger.exception("%s could not be tried again", grab["release_title"])
            stopped = stops_all is not None and cause(str(grab["last_error"])) == stops_all.what
            if stopped and tracking != anew:
                self._patience.pop(tracking, None)  # its time begins once that is over
            elif answered is not None:
                self._spend(conn, grab, answered)

    def _fetched_anew(
        self, conn: sqlite3.Connection, held: Sequence[sqlite3.Row], what: str
    ) -> str | None:
        """Of the *held* downloads that *what* stops the oldest that may end, if none ended for a day:
        its own files may be bad by now, and then it would never show that the cause is gone."""
        day_ago = _iso(self._clock() - ANEW_SECONDS)
        if conn.execute(
            "SELECT 1 FROM engine_grabs WHERE state = 'failed' AND our_fault = 1"
            " AND state_since > ? LIMIT 1",
            (day_ago,),
        ).fetchone():
            return None
        for grab in held:
            why = str(grab["last_error"])
            if cause(why) == what and ending(why) in _ENDS and grab["created_at"] <= day_ago:
                return str(grab["tracking_id"])
        return None

    def _spend(self, conn: sqlite3.Connection, grab: sqlite3.Row, answered: bool) -> None:
        """Count the time since the round before for a held *grab*, if the client and the disk
        *answered* in both, and give it up once it has had all of it."""
        row = state.get_grab(conn, grab["id"])
        if row is None:
            return
        tracking, reason, now = grab["tracking_id"], str(row["last_error"]), self._clock()
        counts = answered and ending(reason) in _ENDS
        had, last = self._patience.get(tracking, (0.0, None))
        if counts and last is not None:
            # No more than a long wait between two rounds: the machine may have slept.
            had += min(max(now - last, 0.0), 2 * IDLE_SECONDS)
        self._patience[tracking] = had, now if counts else None
        if counts and had >= PATIENCE_SECONDS and tracking not in self._pending:
            self._give_up(conn, row, reason, self._held_jobs.get(tracking))

    def _give_up(
        self, conn: sqlite3.Connection, grab: sqlite3.Row, reason: str, job: DownloadJob | None
    ) -> None:
        """Fail the held *grab*, whose *job* goes with its folder, and have the next one grabbed.
        One of a film or an episode too many of whose downloads ended with nothing blamed stays held
        until its wait is over."""
        now = _iso(self._clock())
        skipped = job is not None and job.duplicate and reason not in _LOST
        stops_all = cannot_file(conn)
        ours = stops_all is not None and cause(reason) == stops_all.what
        blamed = ending(reason) is Ending.RETRIES and not ours
        if not (blamed or skipped) and failures.next_waits(conn, grab["id"], now=now):
            return
        if self._move(conn, grab, "importing") != "importing":
            return
        dead = job is not None and failures.articles_missing(job)
        job = job or self._seen_on_disk(grab, self._categories_listed())
        ended, following = grab["id"], self._next_release
        if skipped:
            failures.skipped(conn, ended, now=now, next_release=following)
        elif blamed:
            reason = self._why_failed(job, reason)
            failures.release_failed(conn, ended, reason, now=now, next_release=following, dead=dead)
        else:
            failures.blameless(conn, ended, reason, now=now, next_release=following)
        if job is not None:
            self._remove(job, "a failed download")

    def _retry_one(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        read: tuple[dict[str, DownloadJob], dict[str, DownloadJob] | None] | None,
    ) -> bool | None:
        """Look whether *grab* can go on, and let it. Returns whether the client and the disk both
        answered; None where only the client's history, not read this round, can tell."""
        if read is None:
            return False
        tracking = grab["tracking_id"]
        queue, history = read
        job = queue.get(tracking) if history is None else history.get(tracking, queue.get(tracking))
        if job is not None and (
            not job.in_history
            or job.status in (JobStatus.FAILED, JobStatus.DELETED)
            or grab["last_error"] == MISSING
        ):
            # The client is at it again, has ended it, or has it back: the grab follows it there.
            self._patience.pop(tracking, None)
            after = self._move(conn, grab, "downloading", client_job_id=job.client_id)
            back = state.get_grab(conn, grab["id"])
            if after == "downloading" and back is not None:
                self._follow(conn, back, queue, history or {})
            return None
        if history is not None:
            job = job or self._left_on_disk(grab)
            if job is None and tracking not in self._held_jobs:
                lost = self._lost_reason(conn, grab)
                if lost and not (lost in _LOST and grab["last_error"] in _LOST):
                    self._say(conn, grab, lost)
                return bool(lost) and not waits_for_disk("held", lost)
            if job is not None:
                self._held_jobs[tracking] = job
        job = self._held_jobs.get(tracking)
        if job is None:
            return None
        folder = self._local(job)
        if job.duplicate or folder is None or not self._files_seen(job):
            return True
        judge = self._judge(conn, tracking, folder)
        if judge is None:
            return False  # the disk does not answer
        missing = judge(conn)
        if missing:
            self._disk_tries.pop(tracking, None)
            if plain_reason(missing) != plain_reason(grab["last_error"]):
                self._say(conn, grab, missing)
            return not waits_for_disk("held", missing)
        tries, at = self._disk_tries.get(tracking, (0, 0.0))
        if not self._may_import(tracking) or self._clock() < at:
            return True
        if not job.client_id:
            client = self._client_for()
            if client is None:
                return False
            if self._sharer(client, job) is not cleanup.Sharer.NOBODY:
                self._say(conn, grab, cleanup.SHARED)
                return True
        wait = min(RETRY_SECONDS * 2 ** min(tries, 10), MAX_RETRY_SECONDS)
        self._disk_tries[tracking] = (tries + 1, self._clock() + wait)
        self._hand_over_again(job)
        return True

    def disk_missing(self, conn: sqlite3.Connection, tracking: str) -> str | None:
        """For a person who asks for a download held for a disk, from any thread: the reason
        it still cannot be imported, or "" when all it needs is there; None where that cannot
        be told now. With "" the next round, which comes at once, imports it."""
        job = self._held_jobs.get(tracking)
        if job is None:
            # As after a restart: the next round, which comes at once, looks for it.
            self.wake()
            return None
        folder = self._local(job)
        if folder is None:
            return None
        judge = self._judge(conn, tracking, folder)
        if judge is None:
            return DISK_AWAY  # the disk does not answer
        missing = judge(conn)
        if not missing:
            self._held_jobs[tracking] = job
            self._disk_tries.pop(tracking, None)
            self._failed.pop(tracking, None)
            self.wake()
        return missing

    def _judge(self, conn: sqlite3.Connection, tracking: str, folder: str) -> Judge | None:
        """disk_look at *folder* by a thread of its own; None when the disks do not answer."""
        disks = self._disks(conn, tracking, folder)
        if not all(map(self._answers, filter(None, disks))):
            return None
        look = disk_look(conn, tracking)
        return self._disk_reads[disks].read(f"{tracking}:{folder}", lambda _: look(folder))

    def _disks(self, conn: sqlite3.Connection, tracking: str, path: str) -> tuple[str, str | None]:
        """The disk a download's files are on, with *path* one of them, and that they go to."""
        return _disk_of(path), library_root(conn, tracking)

    def _left_on_disk(self, grab: sqlite3.Row) -> DownloadJob | None:
        """The job of a grab held for a disk that the client lists no more, built from its
        folder. Only where the client downloads elsewhere: its category folders then hold
        finished downloads alone. Raises DownloadClientError."""
        client = self._client_for()
        if client is None or not client.inter_dir():
            return None
        return self._on_disk(grab)

    def _lost_reason(self, conn: sqlite3.Connection, grab: sqlite3.Row) -> str | None:
        """Why a download held for a disk is held when neither its job nor its folder is found:
        a disk that may hold it is away, or else it is gone. None when that cannot be told now.
        Raises DownloadClientError."""
        for _category, folder in self._places(grab):
            judge = self._judge(conn, grab["tracking_id"], folder)
            if judge is None:
                return None
            why = judge(conn)
            if waits_for_disk("held", why):
                return why
        return MISSING

    def _library_there(self, conn: sqlite3.Connection, path: str) -> bool:
        """Whether the library of the download at *path* is there. Raises OSError."""
        library = _disk_of(path)
        return there(conn, library, self._ask("library", library, presence.look, afresh=True))

    def _finish_again(
        self,
        conn: sqlite3.Connection,
        client: DownloadClient,
        grab: sqlite3.Row,
        job: DownloadJob | None,
    ) -> None:
        """Have the client finish the *job* it had no room to, once there is room."""
        # Imported here: the evictor reads the engine.
        from mediaman.domain.eviction.orders import kept_for_others

        if job is None:
            self._say(conn, grab, MISSING)
            return
        if job.status in (JobStatus.WARNING, JobStatus.FAILED):
            why = self._why_unfinished(job)
            if FINISH_AWAY in (why, grab["last_error"]):
                self._say(conn, grab, why)
            if why == FINISH_AWAY:
                return
            now = self._clock()
            if now - self._finished_again.get(grab["id"], -math.inf) < FINISH_AGAIN_SECONDS:
                return
            if not _said(job) <= _MAY_BE_FULL:
                self._move(conn, grab, "downloading")  # that is no want of room: it is judged again
                return
            try:
                # Asked just before: what is moved to a full disk is cut short, and lost.
                dest = self._finishes_in(client, job)
                kept = kept_for_others(conn, str(dest), grab["tracking_id"]) if dest else 0
                if not self._room_to_finish(client, grab, job, kept):
                    return
                if grab["id"] in self._finished_again:
                    # There was room the last time too: it is not that.
                    self._give_up(conn, grab, job.message, job)
                    return
                client.finish_again(job)
            except DownloadClientError as exc:
                logger.warning("%s was not finished again: %s", grab["release_title"], exc)
                return
            self._finished_again[grab["id"]] = now
        # The client is at it again, or done: the grab follows it there.
        self._move(conn, grab, "downloading")

    def _why_unfinished(self, job: DownloadJob) -> str:
        """Why *job*, which the client could not finish, is held until it can: its library's disk
        is away, or full."""
        client = self._client_for()
        try:
            dest = client and self._finishes_in(client, job)
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            dest = None
        if dest and self._is_away(_disk_of(str(dest))):
            return FINISH_AWAY
        return f"{Failure.NO_ROOM}: NZBGet says {job.message}"

    def _finishes_in(self, client: DownloadClient, job: DownloadJob) -> Path | None:
        """The folder the client finishes *job* in. Raises DownloadClientError."""
        with contextlib.suppress(ValueError):
            if (dest := category_folder(client.categories(), job.category)) is not None:
                return Path(self._mapper.map(dest))
        return None

    def _lacked_room(self, grab: sqlite3.Row, job: DownloadJob) -> bool:
        """Whether what the client says of the *job* it did not finish comes of a full disk."""
        said, client = _said(job), self._client_for()
        if not said or not said <= _MAY_BE_FULL or _UNPACK_FULL in said or client is None:
            return said <= _MAY_BE_FULL and _UNPACK_FULL in said
        try:
            return self._room_to_finish(client, grab, job) is False
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return True  # nothing is blamed on a guess: _finish_again asks again

    def _room_to_finish(
        self, client: DownloadClient, grab: sqlite3.Row, job: DownloadJob, kept: int = 0
    ) -> bool | None:
        """Whether the folder the client finishes *job* in has room for all of it, beside *kept*
        there for others, and the disk it
        downloads to, by its own word, as much; None when the folder cannot be read. Raises
        DownloadClientError."""
        needed = max(job.total_bytes, grab["size_bytes"] or 0) + ROOM_MARGIN
        dest = self._finishes_in(client, job)
        if dest is None:
            return None
        if self._is_away(_disk_of(str(dest))):
            return False  # what stands there meanwhile is another disk

        def read(_: str) -> int:
            folder = dest
            if cleanup.INCOMING in dest.parts and not dest.is_dir():
                # Made as the first download is finished there.
                folder = Path(*dest.parts[: dest.parts.index(cleanup.INCOMING)])
            if not folder.is_dir():
                raise FileNotFoundError(folder)
            room = os.statvfs(folder)
            return room.f_bavail * room.f_frsize

        try:
            free = self._ask("free", str(dest), read, afresh=True)
        except OSError:
            return None
        own = client.inter_disk()
        return free - kept >= needed and (own is None or own[1] >= needed)

    def _say(self, conn: sqlite3.Connection, grab: sqlite3.Row, reason: str) -> None:
        """Give a held grab another *reason*, which it takes only by way of an import."""
        if grab["last_error"] != reason and self._move(conn, grab, "importing") == "importing":
            self._hold(conn, grab, reason)

    def _settle_unlisted(
        self,
        conn: sqlite3.Connection,
        client: DownloadClient,
        grab: sqlite3.Row,
        sources: Sequence[str],
    ) -> None:
        """A download held for want of room that the client lists no more: imported from the
        folder its files were read from while they are there, and held as gone once they are
        deleted. One that cannot be imported is held for that instead."""
        try:
            deleted = all(self._ask("deleted", s, _deleted, afresh=True) for s in sources)
            # A bare mount point that kept its marker shows files as deleted that are not.
            unsure = deleted and not all(self._library_there(conn, s) for s in sources)
        except OSError:
            unsure = True
        if unsure:
            del self._tried_at_free[grab["id"]]
            return
        try:
            job = None if deleted else self._job_around(grab, sources, client.categories())
            if job is None:
                why = REMOVED_BEFORE_IMPORT
            elif self._sharer(client, job) is not cleanup.Sharer.NOBODY:
                why = cleanup.SHARED
            else:
                self._hand_over_again(job)
                return
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            del self._tried_at_free[grab["id"]]
            return
        self._say(conn, grab, why)

    def _job_around(
        self, grab: sqlite3.Row, sources: Sequence[str], categories: Sequence[ClientCategory]
    ) -> DownloadJob | None:
        """A job for *grab* built from the one folder in a category folder that holds all of
        *sources*, the files its import read; None when there is no such folder."""
        for category in categories:
            if not category.dest_dir.strip():
                continue
            try:
                local = Path(self._mapper.map(category.dest_dir))
            except ValueError:
                continue
            paths = [Path(source) for source in sources]
            if not all(path.is_relative_to(local) for path in paths):
                continue
            names = {path.relative_to(local).parts[0] for path in paths}
            if len(names) == 1:
                name = names.pop()
                return _found_job(grab, category, name)
        return None

    @staticmethod
    def _state_of(conn: sqlite3.Connection, grab: sqlite3.Row) -> str:
        row = state.get_grab(conn, grab["id"])
        return str(grab["state"] if row is None else row["state"])

    def _move(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        target: str,
        **fields: str | bool,
    ) -> str:
        """Move *grab* to *target* when the state machine allows it; otherwise leave it.
        Returns the state the grab is in after."""
        row = state.get_grab(conn, grab["id"])
        current = str(grab["state"] if row is None else row["state"])
        if row is None or current == target:
            return current
        allowed = state.GRAB_TRANSITIONS[current]
        now = _iso(self._clock())
        try:
            if target not in allowed and target == "held" and "downloading" in allowed:
                # A queued grab is held by way of the download it was about to start.
                state.set_grab_state(conn, grab["id"], "downloading", now)
                current = "downloading"
            elif target not in allowed:
                return current
            state.set_grab_state(conn, grab["id"], target, now, **fields)  # type: ignore[arg-type]
        except (ValueError, LookupError):
            # Someone else moved the grab since it was read.
            logger.debug("grab %s could not go to %s", grab["id"], target)
            return current
        return target

    # --- reading a disk ------------------------------------------------------------

    def _ask[T](self, what: str, path: str, read: Callable[[str], T], *, afresh: bool = False) -> T:
        """What *read* finds at *path*, by a thread that a disk that hangs may keep; *what* names
        the read. Raises ``TimeoutError`` when the disk does not answer in time."""

        def tried(_: str) -> tuple[T | None, OSError | None]:
            try:
                return read(path), None
            except OSError as exc:
                return None, exc

        disk = _disk_of(path)
        reads = (self._fresh_looks if afresh else self._looks)[disk]
        # The disk first, so that one that hangs is waited for once and not for each path on it.
        found = reads.read(f"{what}\0{path}", tried) if self._answers(disk) else None
        if found is None:
            self._silent.add(disk)
            raise TimeoutError(f"the disk of {path} does not answer")
        if found[1] is not None:
            raise found[1]
        return cast(T, found[0])

    def _answers(self, disk: str) -> bool:
        """Whether the library folder *disk* can be listed in time, or says at once it cannot."""

        def listed(_: str) -> tuple[None, None]:
            with contextlib.suppress(OSError), os.scandir(disk) as entries:
                next(entries, None)
            return None, None

        return self._looks[disk].read("answers", listed) is not None

    def _is_back(self, disk: str) -> bool:
        """Whether what lies on *disk* may be removed now."""
        return not self._removing(disk) and self._answers(disk) and not self._is_away(disk)

    def _is_away(self, folder: str) -> bool:
        """Whether *folder* is a library's whose disk is away: what stands there is its bare
        mount point, and no word on the files of the library."""
        conn = self._connect()
        if folder not in {root["path"] for root in store.list_root_folders(conn)}:
            return False
        try:
            return presence.is_away(conn, folder, self._ask("library", folder, presence.look))
        except OSError:
            return True

    def _removing(self, disk: str) -> bool:
        last = self._removals.get(disk)
        return last is not None and not last.done()

    def _let_go[T](self, disk: str, remove: Callable[[], T]) -> T | None:
        """What *remove*, which deletes from *disk*, returns; None when it is not over in time,
        or could not begin as the disk does not answer or the removal before it still goes on.
        By a thread of its own: a dead disk may list its folders from memory, and then keep
        whoever deletes from it for ever. One not over is looked at again (_silent)."""
        if not self._removing(disk) and self._answers(disk):
            over = self._removals[disk] = Future()

            def run() -> None:
                try:
                    over.set_result(remove())
                except Exception as exc:
                    over.set_exception(exc)

            threading.Thread(target=run, name="download-remove", daemon=True).start()
            if wait_for([over], REMOVE_SECONDS).done:
                return cast(T, over.result())
        self._silent.add(disk)
        return None

    # --- what earlier processes left ----------------------------------------------

    def _see_to_the_past(
        self, conn: sqlite3.Connection, history: Mapping[str, DownloadJob]
    ) -> None:
        """The first round's work on what earlier processes left in the client and in its
        folders. Only folders that are there are looked at."""
        categories = self._categories_listed()
        present = self._folders_present(categories)
        if kept := state.fail_kept(conn, _iso(self._clock())):
            logger.info("downloads held for a person that are fetched again instead: %d", kept)
        left = self._clean_up_failed(conn, history, categories, present)
        left += restart.uncleaned(conn, history)
        left += self._unlisted_imports(conn, history, categories, present)
        for job in left:
            self._look_again(job.tracking_id or "", job)

    def _categories_listed(self) -> Sequence[ClientCategory]:
        """The client's category folders; none when it cannot be asked."""
        client = self._client_for()
        if client is None:
            return ()
        try:
            return client.categories()
        except DownloadClientError as exc:
            logger.warning("download categories not read: %s", exc)
            return ()

    def _folders_present(self, categories: Sequence[ClientCategory]) -> set[str]:
        """The names of the folders in the category folders."""
        names: set[str] = set()
        for category in categories:
            if not category.dest_dir.strip():
                continue
            try:
                names |= self._ask("names", self._mapper.map(category.dest_dir), _folder_names)
            except (OSError, ValueError):
                continue
        return names

    def _clean_up_failed(
        self,
        conn: sqlite3.Connection,
        history: Mapping[str, DownloadJob],
        categories: Sequence[ClientCategory],
        present: set[str],
    ) -> list[DownloadJob]:
        """Remove the downloads the client failed that it still has, by *history*, all from one
        look at the client. Returns those to be looked through first: the finished ones refused
        for holding no video, and a job for the folder of each failed grab gone from the
        client, as somebody deleted its entry and nothing else would remove the folder."""
        failed = _failed_jobs(conn, history)
        left = [job for job in failed if job.status is JobStatus.FAILED]
        refused = [job for job in failed if job.status is not JobStatus.FAILED]
        gone = [
            grab
            for grab in conn.execute(
                "SELECT tracking_id, kind, release_title FROM engine_grabs"
                " WHERE state = 'failed' AND our_fault = 0"
            ).fetchall()
            if grab["tracking_id"] not in history and grab["release_title"] in present
        ]
        client = self._client_for() if left or gone else None
        if client is None:
            return refused
        try:
            # The queue first: a job that finishes between the two reads is then in the history.
            listed = client.queue() + client.history()
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return refused
        for job in left:
            if self._remove(job, "a failed download", (client, listed)) is None:
                return refused  # the client stopped answering
        return refused + self._forgotten(conn, categories, listed, gone)

    def _forgotten(
        self,
        conn: sqlite3.Connection,
        categories: Sequence[ClientCategory],
        listed: Sequence[DownloadJob],
        grabs: Sequence[sqlite3.Row],
    ) -> list[DownloadJob]:
        """A job for the folder of each of *grabs*: the one named as its release in a category
        folder, that no job and no unfinished grab is named after."""
        marks = ", ".join("?" for _ in _OPEN_STEPS)
        unfinished = {grab.title.casefold() for grab in unfinished_titles(conn)}
        unfinished.update(
            title.casefold()
            for (title,) in conn.execute(
                "SELECT g.release_title FROM engine_grabs g JOIN engine_import_steps s"
                f" ON s.grab_id = g.id WHERE s.step IN ({marks})",
                _OPEN_STEPS,
            )
        )
        found = []
        for grab in grabs:
            job = self._seen_on_disk(grab, categories)
            if job is None or job.output_path is None:
                continue
            if grab["release_title"].casefold() in unfinished or _used(job.output_path, listed):
                continue
            found.append(job)
        return found

    def _unlisted_imports(
        self,
        conn: sqlite3.Connection,
        history: Mapping[str, DownloadJob],
        categories: Sequence[ClientCategory],
        present: set[str],
    ) -> list[DownloadJob]:
        """A job for each folder still there of an imported grab the client lists no more."""
        grabs = conn.execute(
            "SELECT tracking_id, kind, release_title FROM engine_grabs WHERE state = 'imported'"
        ).fetchall()
        found = (
            self._seen_on_disk(g, categories)
            for g in grabs
            if g["release_title"] in present and g["tracking_id"] not in history
        )
        return [job for job in found if job is not None]

    def _look_again(self, tracking: str, job: DownloadJob) -> None:
        """Hand *job* over to have its folder looked through, which no round waits for."""
        self._hand_over_again(job)
        if tracking in self._pending:
            self._looking.add(tracking)

    def _local(self, job: DownloadJob) -> str | None:
        """Where the folder of *job* is here; None when that cannot be told."""
        if job.output_path is None:
            return None
        try:
            return self._mapper.map(job.output_path)
        except ValueError as exc:
            logger.debug("the download's folder is unusable: %s", exc)
            return None

    # --- after an import ----------------------------------------------------------

    def _reap(self) -> None:
        for tracking, (job, future) in list(self._pending.items()):
            if not future.done():
                continue
            del self._pending[tracking]
            if future.cancelled():
                self._looking.discard(tracking)
                continue
            error = future.exception()
            if error is not None:
                self._looking.discard(tracking)
                count = self._failed.get(tracking, (0, 0.0))[0] + 1
                wait = min(RETRY_SECONDS * 2 ** (count - 1), MAX_RETRY_SECONDS)
                self._failed[tracking] = (count, self._clock() + wait)
                logger.warning(
                    "the import of a download failed (try %d, next in %.0f s): %s",
                    count,
                    wait,
                    error,
                )
                conn = self._connect()
                grab = conn.execute(
                    "SELECT id, state FROM engine_grabs WHERE tracking_id = ?", (tracking,)
                ).fetchone()
                if count >= IMPORT_TRIES and grab is not None:
                    self._hold(conn, grab, IMPORT_RAISES)
                continue
            self._failed.pop(tracking, None)
            result = future.result()
            self._unjudged.pop(tracking, None)
            if result.result is Result.WATCHED:
                self._failed[tracking] = (0, self._clock() + WATCHED_SECONDS)
                continue
            if result.result is Result.HELD and job.output_path is not None:
                self._held_jobs[tracking] = job
            if not job.client_id and job.output_path is None:
                self._after_stand_in(tracking, result)
                continue
            if result.folder_removable:
                failed = result.result is Result.FAILED
                what = "a failed download" if failed else "an imported download"
                # Told before: this was the try that the sweep handed it over for.
                if self._remove(job, what) is cleanup.Outcome.KEPT and tracking in self._told:
                    self._put_off(tracking, kept=True)
            elif result.result is Result.STOPPED:
                self._remove(job, "a stopped import")
            elif result.result is Result.IMPORTED and result.folder is Folder.UNSEEN:
                # Its last pass, after a copy, did not see the folder.
                self._hand_over_again(job)
                if tracking in self._pending:
                    continue
            elif result.folder is Folder.UNJUDGED:
                self._unjudged[tracking] = job
            self._looking.discard(tracking)

    def _after_stand_in(self, tracking: str, result: ImportResult) -> None:
        """Clean up after an import handed over without its job, once the client's job is
        found. An imported one is handed over again with it, for its folder to go."""
        if result.result not in (Result.IMPORTED, Result.STOPPED):
            return
        client = self._client_for()
        if client is None:
            return
        try:
            job = _past(client.history(), {}).get(tracking)
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return
        if job is None:
            return
        if result.result is Result.STOPPED:
            self._remove(job, "a stopped import")
            return
        self._hand_over_again(job)

    def _remove(
        self,
        job: DownloadJob,
        what: str,
        look: tuple[DownloadClient, list[DownloadJob]] | None = None,
        *,
        afresh: bool = True,
    ) -> cleanup.Outcome | None:
        """Remove the job from the client with its folder, by cleanup.remove_job; one found on
        disk and not in the client loses only its folder. Returns how it went; None when the
        client could not be asked. *look* is a client and what it listed just now, so that many
        removals in a row read it once; but for who else has files in the folder, which is asked
        *afresh* unless that look is of this very moment."""
        client = self._client_for() if look is None else look[0]
        if client is None:
            return None
        folder = self._local(job)
        disk = None if folder is None else _disk_of(folder)
        if disk is not None and not self._is_back(disk):
            self._silent.add(disk)
            return cleanup.Outcome.FAILED
        jobs = None if look is None or afresh else look[1]
        try:
            if not self._may_remove(client, job, what, None if look is None else look[1]):
                return cleanup.Outcome.ALREADY_GONE  # this grab's entry is not there
            root = category_folder(client.categories(), job.category)
            if not job.client_id and self._sharer(client, job, jobs) is not cleanup.Sharer.NOBODY:
                logger.info("the folder of %s was kept: %s", what, cleanup.SHARED)
                return cleanup.Outcome.KEPT
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return None

        owners = unfinished_titles(self._connect(), but=job.tracking_id)

        def remove() -> cleanup.Cleaned:
            if job.client_id:
                return cleanup.remove_job(
                    client,
                    job,
                    category_root=root,
                    mapper=self._mapper,
                    sharer=lambda: self._sharer_among(client, job, owners, jobs),
                )
            if job.output_path is None:
                return cleanup.Cleaned(cleanup.Outcome.ALREADY_GONE)
            if root is None:
                return cleanup.Cleaned(cleanup.Outcome.REFUSED, f"no folder for {job.category}")
            return cleanup.remove_job_folder(
                job.output_path, category_root=root, mapper=self._mapper
            )

        done = remove() if disk is None else self._let_go(disk, remove)
        if done is None:
            logger.info("the job of %s goes once its disk lets it", what)
            return cleanup.Outcome.FAILED
        if done.outcome not in (cleanup.Outcome.REMOVED, cleanup.Outcome.ALREADY_GONE):
            logger.warning("the job of %s was kept: %s", what, done.detail)
        return done.outcome

    def _may_remove(
        self,
        client: DownloadClient,
        job: DownloadJob,
        what: str,
        listed: list[DownloadJob] | None = None,
    ) -> bool:
        """Whether the client's entry under the job's number is this grab's own, as the saved
        client may since point at another NZBGet, which numbers its jobs itself. A job found
        on disk has no number. Logs why not. Raises DownloadClientError."""
        # The queue first: a job that finishes between the two reads is then in the history.
        if not job.client_id or any(
            e.client_id == job.client_id and e.tracking_id == job.tracking_id is not None
            for e in (client.queue() + client.history() if listed is None else listed)
        ):
            return True
        logger.warning(
            "%s was left alone: the download client's entry %s is not it", what, job.client_id
        )
        return False

    def _sharer(
        self,
        client: DownloadClient,
        job: DownloadJob,
        jobs: Sequence[DownloadJob] | None = None,
    ) -> cleanup.Sharer:
        """Who else has files in the job's folder. Raises DownloadClientError."""
        owners = unfinished_titles(self._connect(), but=job.tracking_id)
        return self._sharer_among(client, job, owners, jobs)

    def _sharer_among(
        self,
        client: DownloadClient,
        job: DownloadJob,
        grabs: Sequence[cleanup.Grabbed],
        jobs: Sequence[DownloadJob] | None = None,
    ) -> cleanup.Sharer:
        """_sharer, with the *grabs* that may own the folder read before: for another thread. *jobs*
        are the client's, where they were just read."""
        if jobs is None:
            # The queue first: a job that finishes between the two reads is then in the history.
            jobs = client.queue() + client.history()
        folder = self._local(job)

        def direct() -> bool:
            if folder is not None:
                try:
                    self._ask("unpacks", os.path.join(folder, "_unpack"), os.path.isdir)
                except TimeoutError:
                    return True  # it may be: the folder is then left to the others
            return cleanup.writes_direct(client, job, self._mapper)

        return cleanup.sharer_of(job, jobs, grabs, direct=direct)


def _still_wanted(conn: sqlite3.Connection, grab_id: int) -> bool:
    """Whether anything the grab was for is still to be had: a person may have stopped it."""
    return any(
        search_state.is_wanted(
            conn,
            Unit(kind, title_id, None if kind == "movie" else season),  # type: ignore[arg-type]
        )
        for kind, title_id, season in state.grab_units(conn, grab_id)
    )


def _failed_jobs(conn: sqlite3.Connection, history: Mapping[str, DownloadJob]) -> list[DownloadJob]:
    """The jobs, from *history* by tracking id, of grabs recorded as failed for their release
    because the client failed them or the import refused them: their cleanup never ran, or did not
    work."""
    rows = conn.execute(
        "SELECT tracking_id FROM engine_grabs WHERE state = 'failed' AND our_fault = 0"
    ).fetchall()
    return [history[tracking] for (tracking,) in rows if tracking in history]


def _waiting_for_room(conn: sqlite3.Connection, grab_id: int) -> list[sqlite3.Row] | None:
    """The import steps of a grab whose file has still to go to its folder, none where no import
    has planned it yet; None when they all have gone, or are held for more than room."""
    latest = {
        r["source_path"]: r
        for r in conn.execute(
            "SELECT source_path, target_path, step, error FROM engine_import_steps"
            " WHERE grab_id = ? AND target_path IS NOT NULL ORDER BY id",
            (grab_id,),
        )
    }
    if not latest:
        return []
    left = [r for r in latest.values() if r["step"] not in _PAST_TRANSFER]
    if not left or not all(str(r["error"]).startswith(_NO_ROOM[:-1]) for r in left):
        return None
    return left


def _room_for(steps: Sequence[sqlite3.Row]) -> tuple[int, int] | None:
    """The free bytes of the folder the files of *steps* go to, and the bytes they need there;
    None when that cannot be told."""
    # Deleted files need no room; with all of them gone the grab is ready to settle.
    left = [step for step in steps if not _deleted(step["source_path"])]
    if not left:
        return 0, 0
    try:
        needed = sum(os.stat(r["source_path"]).st_size for r in left) + ROOM_MARGIN
        folder = os.path.dirname(left[0]["target_path"])
        while not os.path.isdir(folder) and folder != "/":
            folder = os.path.dirname(folder)  # it is made again as the file goes there
        room = os.statvfs(folder)
    except OSError:
        return None
    return room.f_bavail * room.f_frsize, needed


def _disk_of(path: str) -> str:
    """The library folder a download at *path* is in; outside one, the folder around it."""
    parts = Path(path).parts
    if cleanup.INCOMING in parts:
        return str(Path(*parts[: parts.index(cleanup.INCOMING)]))
    return os.path.dirname(path)


def _is_folder(path: str) -> bool:
    return Path(path).is_dir() and not Path(path).is_symlink()


def _folder_names(folder: str) -> set[str]:
    with os.scandir(folder) as entries:
        return {e.name for e in entries if e.is_dir(follow_symlinks=False)}


def _deleted(path: str) -> bool:
    """Whether the disk shows the downloaded file at *path* deleted: its library shows as one
    and holds its category's folder. Whether that library is the real one is the database's to
    say (run.there)."""
    parts = Path(path).parts
    if cleanup.INCOMING not in parts:
        return False
    at = parts.index(cleanup.INCOMING)
    # os.path: a disk that fails says nothing, where Path.is_dir raises.
    if not (shows_library(str(Path(*parts[:at]))) and os.path.isdir(Path(*parts[: at + 2]))):
        return False
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _used(folder: str, jobs: Sequence[DownloadJob]) -> bool:
    """Whether any of *jobs* is named after *folder*, or has its files at or under it. Letter
    case is ignored, as some disks do."""
    key = PurePosixPath(folder.casefold())
    return any(
        job.name.casefold() == key.name
        or (
            job.output_path is not None
            and PurePosixPath(job.output_path.casefold()).is_relative_to(key)
        )
        for job in jobs
    )


def _kinds_of(kind: str) -> tuple[str, ...]:
    """The kinds of category a grab of *kind* may be sent to."""
    return ("movie",) if kind == "movie" else ("tv", "anime")


def _said(job: DownloadJob) -> set[str]:
    """What the client says went wrong with *job*, but for a script of its own."""
    return {said for said in job.message.split("; ") if not said.startswith("script ")}


def _in_category(category: ClientCategory, name: str) -> str:
    return f"{category.dest_dir.rstrip('/')}/{name}"


def _found_job(
    grab: sqlite3.Row | Mapping[str, str], category: ClientCategory, name: str
) -> DownloadJob:
    """The finished job of *grab* whose folder is *name* in *category*'s, which the client
    does not list."""
    return DownloadJob(
        client_id="", tracking_id=grab["tracking_id"], name=name, status=JobStatus.COMPLETED,
        category=category.name, total_bytes=0, remaining_bytes=0, in_history=True,
        output_path=_in_category(category, name),
    )  # fmt: skip


def _stand_in(tracking_id: str) -> DownloadJob:
    """A job that carries only the tracking id, to hand a grab over by."""
    return DownloadJob(
        client_id="", tracking_id=tracking_id, name="", status=JobStatus.COMPLETED,
        category="", total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip


def _speeds(
    last: tuple[list[DownloadJob], float] | None, jobs: list[DownloadJob], at: float
) -> dict[str, int]:
    if last is None or at <= last[1]:
        return {}
    before = {j.tracking_id: j.remaining_bytes for j in last[0] if j.tracking_id is not None}
    elapsed = at - last[1]
    return {
        j.tracking_id: int((before[j.tracking_id] - j.remaining_bytes) / elapsed)
        for j in jobs
        if j.tracking_id in before and before[j.tracking_id] > j.remaining_bytes
    }


def _past(
    history: Sequence[DownloadJob], queue: Mapping[str, DownloadJob]
) -> dict[str, DownloadJob]:
    """The client's *history* by tracking id. A job sent twice, as when the first send got no
    answer, leaves an entry of the second as a duplicate, which says nothing while the first is
    in the *queue* or the history itself."""
    ran = _by_tracking([j for j in history if not j.duplicate])
    skipped = _by_tracking([j for j in history if j.duplicate])
    return {**{t: job for t, job in skipped.items() if t not in queue}, **ran}


def _by_tracking(jobs: list[DownloadJob]) -> dict[str, DownloadJob]:
    return {j.tracking_id: j for j in jobs if j.tracking_id is not None}
