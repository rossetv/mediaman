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
history entry are removed. A failed download that left a video nobody could place is held
with its folder, for a person to drop; one an upgrade nobody asked for left is removed, and so
are all but the newest ``KEPT_COPIES`` of a film or set of episodes.
A job the client reports as deleted by hand cancels a grab not yet downloaded.
A job the client merely lacks on every read for ``VANISHED_SECONDS``
is no proof of that (its history may have expired while the engine was off, or the client
restarted empty): its folder is looked for under the client's category folders, and imported
when found, if the client keeps downloads still on their way elsewhere; otherwise the grab is
held for the admin, and taken up again if the job comes back.

The first round that reads the client's history also sees to what earlier processes left. Their
failed downloads are removed from the client; one that left a video or a disc is held. A download
held because it was still packed, or it or its runtime could not be read, is imported once more.
The folders still there of imported downloads, and of failed ones whose history entry somebody
deleted, are handed over to be looked through: they lose what the library has, or go when they
hold nothing anyone wants. A folder kept for a video is remembered and not looked through again
until its videos change, and one line says how many are kept. One that could not be judged, as
when its library is not mounted, is handed over again every hour or so.

A download held for nothing but want of room is imported again once its folder has room; one
the client no longer lists by then is imported from its folder, or failed once that is deleted,
and one the client has in its queue again is followed there. While the client no longer calls it
finished, its reason says so, and it goes on waiting. The job of a title evicted meanwhile, a send
that landed after the eviction among them, is removed with its folder and its grab cancelled, and
so is the job of an import an eviction stopped. A held download somebody drops loses its folder,
unless the client forgot it and something in the folder has changed since.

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
injected tidy callable sweeps what a crash left behind, and a grab imported or cancelled with
an import step still open (an old file whose delete waited on an unmounted disk) is handed
over again to finish it. Imports resumed at startup are adopted, so they are cleaned up after
like the rest.
Nothing runs until start() is called.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import math
import os
import posixpath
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
from mediaman.domain.engine.api import NO_ROOM, TakenOut
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.failures import (
    CUT_SHORT,
    NO_VIDEO,
    NOT_A_VIDEO,
    NOTHING_TO_IMPORT,
    UNREAD_RUNTIME,
)
from mediaman.domain.engine.importing import cleanup
from mediaman.domain.engine.importing.run import (
    CANNOT_MARK,
    CANNOT_READ,
    CLEAR,
    DISK_AWAY,
    FINISH_AWAY,
    KEPT_FOLDERS,
    KEPT_SQL,
    NOT_AT,
    NOT_UNPACKED,
    USED,
    Folder,
    ImportResult,
    Judge,
    Result,
    certain_file,
    disk_look,
    folder_owners,
    kept_folders,
    library_root,
    not_placed_reason,
    shows_library,
    there,
    unfinished_titles,
    unreadable_reason,
    waits_for_disk,
    why_kept,
)
from mediaman.domain.engine.importing.sample import NotAVideo, read_runtime
from mediaman.domain.engine.importing.select import (
    SMALL_BYTES,
    JobTooLarge,
    Left,
    Reason,
    UnsafeJobPath,
    VideoFile,
    archive_bytes,
    unplaceable_files,
    video_files,
)
from mediaman.domain.engine.importing.transfer import ROOM_MARGIN, Failure
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.reasons import plain_reason
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.format import format_bytes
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
ASK_AGAIN_SECONDS = 3600.0
#: How long the client may keep listing a failed or imported download, which is removed as it
#: ends, before that is tried again; no more once it is said to refuse.
REMOVE_AGAIN_SECONDS = 120.0
#: How long the client is read for the job of a send judged lost, though nothing else needs it
#: read. When it is read later for something else, that job is looked for all the same.
LATE_SECONDS = 3600.0
#: How long the queue must stand still, with something to download, before the client is asked
#: whether its news server is why, and then between two such questions.
STALL_SECONDS = 600.0
#: Seconds between two runs of the tidy callable.
TIDY_SECONDS = 3600.0
#: The most downloads held for a video nobody could place, of one film or set of episodes.
KEPT_COPIES = 3
#: How many folders of past downloads one round removes, so that none keeps the others waiting.
CLEAR_A_ROUND = 10
#: And for how long it goes on: folders on a slow disk take their time too.
CLEAR_SECONDS = 10.0
#: How often one whose disk does not answer in time is tried before that is told.
SLOW_TRIES = 6
# Why such a folder stays, by how its removal went.
_NEEDED = "another download still needs the folder"
_CHANGED = "its videos have changed since you looked"
_PAST_STAYS = {
    # Of two finished downloads in one folder only the entry goes, and the other takes the folder.
    cleanup.Outcome.REMOVED: _NEEDED,
    cleanup.Outcome.KEPT: _NEEDED,
    cleanup.Outcome.REFUSED: "it isn’t a folder of NZBGet’s downloads alone",
    cleanup.Outcome.FAILED: "the disk refused",
    cleanup.Outcome.ALREADY_GONE: "NZBGet has another download in its place",
}

#: Why a grab whose job the client no longer lists, and whose folder is not found, is held.
#: A grab held for it is still followed, and goes on if the client lists its job again.
MISSING = "the download client no longer lists the download and its folder was not found"
#: Why a finished grab whose job and folder went before its import is held.
REMOVED_BEFORE_IMPORT = "the download was removed from the download client before it was imported"
#: How the reason starts of a download waiting for room that the client no longer calls finished.
NOT_FINISHED = "NZBGet no longer lists the download as finished"

# The grabs a round looks at, and the ones among them the client still has work on.
_WATCHED = ("sending", "queued", "downloading", "completed", "importing")
_BUSY = frozenset({"sending", "queued", "downloading", "completed"})
_NOT_FINISHED = frozenset({"sending", "queued", "downloading"})
_OPEN_STEPS = tuple(state.IMPORT_STEPS[:-1])
_PAST_TRANSFER = frozenset(state.IMPORT_STEPS[state.IMPORT_STEPS.index("recorded") :])
_NO_ROOM = f"{Failure.NO_ROOM}:%"
# The reasons, as LIKE patterns, of a hold that ends once a disk or its files are there again.
_DISK_HOLDS = (
    f"{USED}%",
    f"{DISK_AWAY}%",
    f"{NOT_AT}%",
    "the root folder % is not mounted",
    f"the root folder % {CANNOT_MARK}",
    f"{Failure.SOURCE_VANISHED}:%",
    f"{Failure.TARGET_FOLDER_MISSING}:%",
    f"{CANNOT_READ}: [Errno%",
)
# Why a grab failed whose folder holds nothing of worth.
_NO_WHOLE_VIDEO = (NO_VIDEO, NOT_A_VIDEO, CUT_SHORT)
# What the client says of a download it had no room to unpack, and of one it may have had none
# to move or, a 7z, to unpack: of those only the free space tells.
_UNPACK_FULL = "disk full"
_MAY_BE_FULL = frozenset({_UNPACK_FULL, "move FAILURE", "unpack FAILURE"})

HandOver = Callable[[DownloadJob, str], "Future[ImportResult]"]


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
        # When a download held for a person may next be handed over again, by tracking id.
        self._held_looks: dict[str, float] = {}
        # Held downloads left as they are until the next tidy, by tracking id.
        self._stuck: set[str] = set()
        # The imports handed over and not yet cleaned up after, by tracking id.
        self._pending: dict[str, tuple[DownloadJob, Future[ImportResult]]] = {}
        # How many imports of a grab have raised in a row, none for one that waits for someone to
        # stop watching, and when it may be handed over next.
        self._failed: dict[str, tuple[int, float]] = {}
        # The free space of a grab's folder when it was last tried again for want of room.
        self._tried_at_free: dict[int, int] = {}
        # The job of each grab held for a disk, so that the history is not read every round.
        self._held_jobs: dict[str, DownloadJob] = {}
        # How often such a grab was handed over with its disk there, and when it may be next.
        self._disk_tries: dict[str, tuple[int, float]] = {}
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
        # Of the folders of past downloads that are to go: the last one tried, how often one timed
        # out and when it may be tried next, and the delete of one that took too long.
        self._cleared_to = ""
        self._slow: dict[str, tuple[int, float]] = {}
        self._ending: dict[str, Future[Any]] = {}
        # The disks that did not answer: once one does, what was passed over there is seen to.
        self._silent: set[str] = set()
        # When the client was last told to finish a grab's download again.
        self._finished_again: dict[int, float] = {}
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
            f" WHERE state IN ({marks}) OR (state = 'held' AND last_error = ?) ORDER BY id",
            (*_WATCHED, MISSING),
        ).fetchall()
        stray = self._stray(conn)
        late = self._late(conn)
        soon = _iso(self._clock() - LATE_SECONDS)
        busy = 0
        found = None
        late_soon = any(g["state_since"] >= soon for g in late)
        if grabs or not self._recovered or stray or self._silent or late_soon:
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
                # Read again: what was seen to just now may be held for a person since.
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
        self._retry_disk(conn, found)
        self._look_at_held(conn)
        self._reap()
        self._drop_kept(conn)
        more = self._clear_past(conn)
        # A look through old folders may run long, and nothing waits for it.
        return more or busy > 0 or bool(self._pending.keys() - self._looking)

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
        if active:
            return ACTIVE_SECONDS
        soonest = min((at for _tries, at in self._slow.values()), default=math.inf)
        return min(IDLE_SECONDS, max(ACTIVE_SECONDS, soonest - self._clock()))

    def _run_tidy(self, conn: sqlite3.Connection) -> None:
        now = self._clock()
        if self._next_tidy is not None and 0 < self._next_tidy - now <= TIDY_SECONDS:
            return  # one further off was set before the clock was set back
        self._next_tidy = now + TIDY_SECONDS
        # A disk may be back, or a client's job over.
        self._stuck.clear()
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
            f" WHERE g.state IN ('imported', 'cancelled') AND s.step IN ({marks})",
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
            and (tracking not in self._refused or how == "cancelled")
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
        folder of an imported one is then looked through once more, as after a start. One whose
        folder is kept for what is in it stays. A grab is settled only on a round that read the
        history too and found its job in neither the queue nor the history (a job removed from
        the queue as it finished turns up in the history), and a cancelled one only once that is
        older than ``SENDING_GRACE``, since an add on its way may still land. The cancelled job
        the client keeps is asked about again now and then."""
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
            elif folder in kept_folders(conn):
                outcome = cleanup.Outcome.KEPT
            elif now - self._told.get(tracking, now) < REMOVE_AGAIN_SECONDS:
                pass  # what ended it may only just be removing it
            elif how == "failed" and job.status is JobStatus.FAILED:
                outcome = self._remove(job, "a failed download")
            elif how == "imported" and job.in_history:
                self._look_again(tracking, job)
            if outcome is None or (folder is not None and _disk_of(folder) in self._silent):
                # The client was not told to, for its own silence or its disk's: it refuses nothing.
                self._told.pop(tracking, None)
            elif (
                outcome in (cleanup.Outcome.REFUSED, cleanup.Outcome.KEPT)
                or now - self._told.setdefault(tracking, now) >= REFUSES_SECONDS
            ):
                self._told.pop(tracking, None)
                self._refused[tracking] = now
            return
        if history is None:
            return
        if how == "cancelled":
            since = parse_iso_utc(at)
            over = since is None or now - since.timestamp() >= SENDING_GRACE
            if not over or not self._remove_dropped(conn, tracking, since):
                return
        self._settled.add(tracking)
        self._told.pop(tracking, None)
        self._refused.pop(tracking, None)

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

    def _remove_dropped(self, conn: sqlite3.Connection, tracking: str, at: datetime | None) -> bool:
        """Remove the folder of a held download a person dropped that the client lists no more:
        with no job to remove it by, nothing else would. Told by its name alone, it is taken
        for the dropped one only while nothing in it has changed since the drop, *at*. False
        to try again."""
        grab = conn.execute(
            "SELECT id, tracking_id, kind, release_title FROM engine_grabs AS g"
            # Held once, and dropped here: not one whose job was deleted in the client.
            " WHERE tracking_id = ? AND our_fault = 1 AND COALESCE(last_error, '') != ?"
            # The folder of a name another download has may hold that one's files.
            " AND NOT EXISTS (SELECT 1 FROM engine_grabs AS o WHERE o.id != g.id"
            " AND o.release_title = g.release_title COLLATE NOCASE AND o.state != 'cancelled')",
            (tracking, failures.DELETED_BY_HAND),
        ).fetchone()
        if grab is None:
            return True
        try:
            job = self._on_disk(grab)
            if job is None and any(
                self._is_away(_disk_of(place)) for _, place in self._places(grab)
            ):
                return False
        except DownloadClientError as exc:
            logger.warning("download categories not read: %s", exc)
            return False
        folder = None if job is None else self._local(job)
        if job is None or folder is None or at is None:
            return True
        try:
            changed = self._ask("changed", folder, _last_change, afresh=True)
        except TimeoutError:
            return False
        if changed is None or changed > at.timestamp():
            logger.info("%s was left alone: it changed since its download was dropped", folder)
        else:
            self._remove(job, "a dropped download")
            return _disk_of(folder) not in self._silent
        return True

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
            self._still_since = None
            self._missing.clear()
            return None
        at = self._clock()
        self._watch_news_server(client, jobs, at)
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
        needs its job from there. One being imported, or held for a missing job, waits for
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
        if grab["state"] == "held":
            # Held for a missing job that is back: it goes on from its download.
            after = self._move(conn, grab, "downloading", client_job_id=job.client_id)
            back = state.get_grab(conn, grab["id"])
            if after != "downloading" or back is None:
                return self._state_of(conn, grab)
            grab = back
        if job.in_history:
            return self._finished(conn, grab, job)
        target = "downloading" if job.status is JobStatus.DOWNLOADING else "queued"
        return self._move(conn, grab, target, client_job_id=job.client_id)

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
        there is no folder either: the client never had it. So is one held as such a send once
        was, which has no job number. One being sent here, or being imported, is left to its
        sender or importer. The send of an *evicted* title is failed
        as ours once the wait is over: nothing is wanted from it."""
        tracking, current = grab["tracking_id"], str(grab["state"])
        never_taken = current == "sending" or (current == "held" and not grab["client_job_id"])
        if (current == "held" and not never_taken) or tracking in self._pending:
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
        if never_taken and folder is None:
            self._move(conn, grab, "sending")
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
            if category.name not in wanted or not category.dest_dir.strip():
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
            if self._fail(conn, grab, job):
                self._remove(job, "a failed download")
            return self._state_of(conn, grab)
        if job.duplicate:
            return self._skipped(conn, grab, job)
        if job.status is JobStatus.WARNING:
            return self._hold(conn, grab, job.message or "the download finished with a warning")
        if job.status is JobStatus.DELETED:
            if failures.job_deleted(conn, grab["id"], now=_iso(self._clock())):
                return "cancelled"
            if grab["state"] == "completed" or (
                grab["state"] == "importing" and grab["tracking_id"] not in self._pending
            ):
                return self._removed(conn, grab)
            return self._state_of(conn, grab)
        if job.status is not JobStatus.COMPLETED:
            return str(grab["state"])
        if grab["state"] in _NOT_FINISHED:
            news_server.got_through(conn, now=_iso(self._clock()))
        after = self._move(conn, grab, "completed", client_job_id=job.client_id)
        if after in ("completed", "importing") and self._may_import(grab["tracking_id"]):
            return self._import(conn, grab, job, after)
        return after

    def _skipped(self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob) -> str:
        """The client turned *job* away as one it has or had already. Files of it still there are
        imported, or held where they may not be finished; without them the next release is
        grabbed, and this one is left out for a time."""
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
        now = _iso(self._clock())
        if failures.set_aside(conn, grab["id"], failures.SKIPPED, now=now):
            failures.grab_next(conn, grab["id"], now=now, next_release=self._next_release)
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
        reason = job.message or "the download failed"
        failed = failures.release_failed(
            conn, grab["id"], reason, now=now, next_release=self._next_release
        )
        return failed is not None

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
        if job.output_path is None:
            return self._hold(conn, grab, "the client gave no folder for the download")
        try:
            local = self._mapper.map(job.output_path)
        except ValueError as exc:
            return self._hold(conn, grab, f"the download's folder is unusable: {exc}")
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
        history entry go once the import has looked for what was left in them for a person,
        or that of a held one, so its import is tried once more."""
        tracking = job.tracking_id
        if tracking is None or tracking in self._pending or job.output_path is None:
            return
        try:
            local = self._mapper.map(job.output_path)
        except ValueError as exc:
            logger.warning("the download's folder is unusable: %s", exc)
            return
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
            if job is None and tracking in queue:
                # The client is at it again: the grab follows it there.
                self._move(conn, grab, "downloading")
                continue
            if job is not None and job.status not in (JobStatus.COMPLETED, JobStatus.DELETED):
                # It may yet be called finished, so the grab goes on waiting.
                self._say(conn, grab, _not_finished(job, short))
                continue
            if short:
                if grab["last_error"].startswith(NOT_FINISHED):
                    self._say(conn, grab, waiting[0]["error"])
                continue
            self._tried_at_free[grab["id"]] = free
            if job is None or job.status is JobStatus.DELETED:
                sources = [step["source_path"] for step in waiting]
                self._settle_unlisted(conn, client, grab, sources)
            else:
                self._hand_over_again(job)

    def _retry_disk(
        self,
        conn: sqlite3.Connection,
        read: tuple[dict[str, DownloadJob], dict[str, DownloadJob] | None] | None,
    ) -> None:
        """Hand over again each download held for want of a disk or of what is on it, once all
        its import needs is there. Only the disks and the client are asked, no indexer."""
        marks = " OR ".join("last_error LIKE ?" for _ in _DISK_HOLDS)
        held = [
            grab
            for grab in conn.execute(
                "SELECT id, tracking_id, state, kind, release_title, last_error FROM engine_grabs"
                f" WHERE state = 'held' AND our_fault = 1 AND ({marks})",
                _DISK_HOLDS,
            ).fetchall()
            if grab["tracking_id"] not in self._pending
        ]
        if read is None and any(g["tracking_id"] not in self._held_jobs for g in held):
            read = self._read_client([])
        for grab in held:
            try:
                self._retry_one(conn, grab, read)
            except DownloadClientError as exc:
                logger.warning("%s was not tried again: %s", grab["release_title"], exc)
            except Exception:
                logger.exception("%s could not be tried again", grab["release_title"])

    def _retry_one(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        read: tuple[dict[str, DownloadJob], dict[str, DownloadJob] | None] | None,
    ) -> None:
        tracking = grab["tracking_id"]
        if read is not None and read[1] is not None:
            queue, history = read[0], read[1]
            job = history.get(tracking)
            if job is None and tracking in queue:
                # The client is at it again: the grab follows it there.
                self._move(conn, grab, "downloading")
                return
            if job is None:
                job = self._left_on_disk(grab)
                if job is None and tracking not in self._held_jobs:
                    lost = self._lost_reason(conn, grab)
                    if lost and plain_reason(lost) != plain_reason(grab["last_error"]):
                        self._say(conn, grab, lost)
                    return
            if job is not None:
                self._held_jobs[tracking] = job
        job = self._held_jobs.get(tracking)
        if job is None or job.status is not JobStatus.COMPLETED:
            return
        folder = self._local(job)
        if folder is None:
            return
        judge = self._judge(conn, tracking, folder)
        if judge is None:
            return  # the disk does not answer
        missing = judge(conn)
        if missing:
            self._disk_tries.pop(tracking, None)
            if plain_reason(missing) != plain_reason(grab["last_error"]):
                self._say(conn, grab, missing)
            return
        tries, at = self._disk_tries.get(tracking, (0, 0.0))
        if not self._may_import(tracking) or self._clock() < at:
            return
        if not job.client_id:
            client = self._client_for()
            if client is None:
                return
            if self._sharer(client, job) is not cleanup.Sharer.NOBODY:
                self._say(conn, grab, cleanup.SHARED)
                return
        wait = min(RETRY_SECONDS * 2 ** min(tries, 10), MAX_RETRY_SECONDS)
        self._disk_tries[tracking] = (tries + 1, self._clock() + wait)
        self._hand_over_again(job)

    def disk_missing(self, conn: sqlite3.Connection, tracking: str) -> str | None:
        """For a person who asks for a download held for a disk, from any thread: the reason
        it still cannot be imported, or "" when all it needs is there; None where that cannot
        be told now. With "" the next round, which comes at once, imports it."""
        job = self._held_jobs.get(tracking)
        try:
            if job is None:
                # As after a restart: the client is asked, and then its category folders.
                grab = conn.execute(
                    "SELECT kind, release_title, tracking_id FROM engine_grabs"
                    " WHERE tracking_id = ?",
                    (tracking,),
                ).fetchone()
                client = self._client_for()
                if grab is None or client is None:
                    return None
                queue = _by_tracking(client.queue())
                job = _by_tracking(client.history()).get(tracking)
                if job is None:
                    if tracking in queue:
                        return None
                    job = self._left_on_disk(grab)
                    if job is None:
                        return self._lost_reason(conn, grab)
        except DownloadClientError as exc:
            logger.warning("a held download was not looked for: %s", exc)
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
            if not set(job.message.split("; ")) <= _MAY_BE_FULL:
                return
            try:
                # Asked just before: what is moved to a full disk is cut short, and lost.
                dest = self._finishes_in(client, job)
                kept = kept_for_others(conn, str(dest), grab["tracking_id"]) if dest else 0
                if not self._room_to_finish(client, grab, job, kept):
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
        for category in client.categories():
            if category.name == job.category:
                with contextlib.suppress(ValueError):
                    return Path(self._mapper.map(category.dest_dir))
        return None

    def _lacked_room(self, grab: sqlite3.Row, job: DownloadJob) -> bool:
        """Whether what the client says of the *job* it did not finish comes of a full disk."""
        said, client = set(job.message.split("; ")), self._client_for()
        if not said <= _MAY_BE_FULL or _UNPACK_FULL in said or client is None:
            return said <= _MAY_BE_FULL and _UNPACK_FULL in said
        try:
            return self._room_to_finish(client, grab, job) is False
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return False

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
        folder its files were read from while they are there, failed once they are deleted, so
        that another is grabbed. One that cannot be imported is held for that instead, as
        nothing would try it again."""
        try:
            deleted = all(self._ask("deleted", s, _deleted, afresh=True) for s in sources)
            # A bare mount point that kept its marker shows files as deleted that are not.
            unsure = deleted and not all(self._library_there(conn, s) for s in sources)
        except OSError:
            unsure = True
        if unsure:
            del self._tried_at_free[grab["id"]]
            return
        if deleted:
            if self._move(conn, grab, "importing") == "importing":
                failures.release_failed(
                    conn,
                    grab["id"],
                    REMOVED_BEFORE_IMPORT,
                    now=_iso(self._clock()),
                    next_release=self._next_release,
                )
            return
        try:
            job = self._job_around(grab, sources, client.categories())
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
        # A held grab takes another reason only by way of an import.
        if self._move(conn, grab, "importing") == "importing":
            self._hold(conn, grab, why)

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
        # Held first: what is held is not a failed download to remove.
        self._hold_unplaced(conn, history, categories, present)
        self._name_kept(conn, history, categories, present)
        left = self._clean_up_failed(conn, history, categories, present)
        left += restart.uncleaned(conn, history)
        left += self._unlisted_imports(conn, history, categories, present)
        self._look_through(conn, left)
        for job in _held_to_retry(conn, history):
            self._hand_over_again(job)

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

    def _hold_unplaced(
        self,
        conn: sqlite3.Connection,
        history: Mapping[str, DownloadJob],
        categories: Sequence[ClientCategory],
        present: set[str],
    ) -> None:
        """Hold each grab failed as holding nothing to import whose folder still has a video,
        and each failed for having none whose folder holds a disc, so that a person sees it. A
        grab held so is no longer a failed one."""
        unfinished = {grab.title.casefold() for grab in unfinished_titles(conn)}
        for grab in conn.execute(
            "SELECT id, tracking_id, kind, release_title, last_error FROM engine_grabs"
            " WHERE state = 'failed' AND our_fault = 0 AND last_error IN (?, ?, ?)",
            (NOTHING_TO_IMPORT, NO_VIDEO, NOT_A_VIDEO),
        ).fetchall():
            job = history.get(grab["tracking_id"])
            if job is None and grab["release_title"] in present:
                job = self._seen_on_disk(grab, categories)
            if job is not None and grab["release_title"].casefold() in unfinished:
                # What is in the folder may be the other download's: looked at once that is over.
                self._unjudged[grab["tracking_id"]] = job
                continue
            folder = None if job is None else self._local(job)
            if folder is None:
                continue
            videos = grab["last_error"] == NOTHING_TO_IMPORT
            try:
                size = self._ask(
                    f"unplaced {videos}", folder, functools.partial(_unplaced_bytes, videos=videos)
                )
            except TimeoutError:
                continue
            if size is None:
                continue
            reason = not_placed_reason(size)
            if state.hold_failed_grab(conn, grab["id"], _iso(self._clock()), error=reason):
                logger.warning("the download of %s is held: %s", grab["release_title"], reason)

    def _name_kept(
        self,
        conn: sqlite3.Connection,
        history: Mapping[str, DownloadJob],
        categories: Sequence[ClientCategory],
        present: set[str],
    ) -> None:
        """Note what a person could use of each download kept in doubt by a version that did not:
        only where its folder can be no other download's and leaves no question which file it is."""
        for grab in conn.execute(
            f"SELECT g.id, g.tracking_id, g.kind, g.release_title FROM engine_grabs g WHERE {KEPT_SQL}"
            " AND g.in_doubt = 1 AND json_extract(g.kept_file, '$.file') IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM engine_grabs o WHERE o.id != g.id"
            "  AND o.release_title = g.release_title COLLATE NOCASE)"
        ).fetchall():
            job = history.get(grab["tracking_id"])
            if job is None and grab["release_title"] in present:
                job = self._seen_on_disk(grab, categories)
            folder = None if job is None else self._local(job)
            if job is None or folder is None:
                continue
            try:
                files, lengths = self._ask("lengths", folder, _videos_with_lengths)
            except (OSError, JobTooLarge, UnsafeJobPath):
                continue

            def length(path: Path, lengths: _Lengths = lengths) -> float | None:
                if isinstance(found := lengths[path], NotAVideo):
                    raise found
                return found

            if kept := certain_file(conn, job, files, length):
                state.name_kept_file(conn, grab["id"], kept)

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

    def _local(self, job: DownloadJob) -> str | None:
        """Where the folder of *job* is here; None when that cannot be told."""
        if job.output_path is None:
            return None
        try:
            return self._mapper.map(job.output_path)
        except ValueError as exc:
            logger.warning("the download's folder is unusable: %s", exc)
            return None

    def _look_through(self, conn: sqlite3.Connection, jobs: Sequence[DownloadJob]) -> None:
        """Hand over each of *jobs* to have its folder looked through, but for those kept
        before for the videos they still hold."""
        self._forget_gone(conn)
        kept = kept_folders(conn)
        for job in jobs:
            folder = self._local(job)
            if folder is None:
                continue
            try:
                videos = self._ask("videos", folder, _videos_in)
            except TimeoutError:
                continue
            if videos and folder in kept and kept[folder].get("videos") == videos:
                continue
            self._look_again(job.tracking_id or "", job)
        if not self._looking:
            self._tell_kept()

    def _look_at_held(self, conn: sqlite3.Connection) -> None:
        """Hand over again each download held for a person once the file there is one they have
        replaced as it is wrong, which may be all that spoke against it."""
        now = self._clock()
        due = [
            grab
            for grab in state.to_look_at_again(conn)
            if grab["tracking_id"] not in self._pending
            and now >= self._held_looks.get(grab["tracking_id"], 0.0)
        ]
        client = self._client_for() if due else None
        if client is None:
            return
        try:
            history = _by_tracking(client.history())
            for grab in due:
                self._held_looks[grab["tracking_id"]] = now + MAX_RETRY_SECONDS
                job = history.get(grab["tracking_id"]) or self._on_disk(grab)
                if job is not None and job.status is JobStatus.COMPLETED:
                    self._hand_over_again(job)
        except (DownloadClientError, _Unreadable) as exc:
            logger.warning("a held download was not looked at again: %s", exc)

    def _look_again(self, tracking: str, job: DownloadJob) -> None:
        """Hand *job* over to have its folder looked through, which no round waits for."""
        self._hand_over_again(job)
        if tracking in self._pending:
            self._looking.add(tracking)

    def _forget_gone(self, conn: sqlite3.Connection) -> None:
        """Drop from the record of kept folders those that are gone, and those of downloads
        somebody dropped. One whose category folder is away too may be back, but for one that no
        mapping leads to any more."""
        dropped = {
            r[0]
            for r in conn.execute("SELECT tracking_id FROM engine_grabs WHERE state = 'cancelled'")
        }
        categories = self._categories_listed()
        for folder, kept in kept_folders(conn).items():
            try:
                gone = self._has_gone(folder) or self._left_behind(folder, categories)
            except TimeoutError:
                gone = False
            by = set(kept.get("by", []))
            if gone or (by and by <= dropped):
                _keep_folder(conn, folder, None)

    def _looked(self, tracking: str, job: DownloadJob, result: ImportResult | None = None) -> None:
        """Remember a folder that stays for a video once it is looked through, or because it could
        not be, and say in one line, once all of the first round's are, how many stay and what
        their videos hold."""
        folder = self._local(job)
        judged = result is not None and result.folder is Folder.KEPT
        if result is not None and folder and (judged or result.folder is Folder.UNJUDGED):
            conn = self._connect()
            size, why = why_kept(result.flagged)
            before = kept_folders(conn).get(folder, {})
            by = sorted({*before.get("by", []), tracking})
            try:
                videos = self._ask("videos", folder, _videos_in) if judged else []
            except TimeoutError:
                videos = []  # it is then looked through once more at the next start
            record = {"videos": videos, "bytes": size, "by": by, "why": why}
            if "stays" in before:
                record["stays"] = before["stays"]
            if not judged and before.get("videos"):
                record = {**before, "by": by}  # what it was judged to hold still stands
            _keep_folder(conn, folder, record)
            if judged and result.result is Result.IMPORTED and why != before.get("why"):
                logger.warning(
                    "the folder of %s stays for videos the library does not cover, %s%s",
                    job.name, format_bytes(size), f": {why}" if why else "",
                )  # fmt: skip
        if tracking in self._looking:
            self._looking.remove(tracking)
            if not self._looking:
                self._tell_kept()

    def _tell_kept(self) -> None:
        if kept := kept_folders(self._connect()):
            logger.warning(
                "download folders kept for videos the library does not cover: %d, holding %s",
                len(kept),
                format_bytes(sum(k.get("bytes", 0) for k in kept.values())),
            )

    # --- after an import ----------------------------------------------------------

    def _reap(self) -> None:
        for tracking, (job, future) in list(self._pending.items()):
            if not future.done():
                continue
            del self._pending[tracking]
            if future.cancelled():
                self._looked(tracking, job)
                continue
            error = future.exception()
            if error is not None:
                self._looked(tracking, job)
                count = self._failed.get(tracking, (0, 0.0))[0] + 1
                wait = min(RETRY_SECONDS * 2 ** (count - 1), MAX_RETRY_SECONDS)
                self._failed[tracking] = (count, self._clock() + wait)
                logger.warning(
                    "the import of a download failed (try %d, next in %.0f s): %s",
                    count,
                    wait,
                    error,
                )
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
                _keep_folder(self._connect(), self._local(job) or "", None)
                failed = result.result is Result.FAILED
                self._remove(job, "a failed download" if failed else "an imported download")
            elif result.result is Result.STOPPED:
                self._remove(job, "a stopped import")
            elif result.result is Result.IMPORTED and result.folder is Folder.UNSEEN:
                # Its last pass, after a copy, did not see the folder.
                self._hand_over_again(job)
                if tracking in self._pending:
                    continue
            elif result.folder is Folder.UNJUDGED:
                self._unjudged[tracking] = job
            elif result.result in (Result.FAILED, Result.IMPORTED):
                self._remove_bad_files(job, result.flagged)
            self._looked(tracking, job, result)

    def _after_stand_in(self, tracking: str, result: ImportResult) -> None:
        """Clean up after an import handed over without its job, once the client's job is
        found. An imported one is handed over again with it: the import does not know what
        of the download it left for a person until it sees the download's folder."""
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

    def _drop_kept(self, conn: sqlite3.Connection) -> None:
        """Remove the held downloads nobody is to look at: those of an upgrade certainly sent
        unasked for files there are, and of each film, or set of episodes, all but the newest
        KEPT_COPIES whose videos are there. In doubt one stays, and only a job in the client's
        history is ever removed."""
        rows = conn.execute(
            # A person's grab never went under 0, also before grabs said who asked.
            "SELECT g.*, g.origin = 'upgrade' AND g.asked = 0 AND g.priority < 0 AND NOT EXISTS ("
            " SELECT 1 FROM engine_grab_items i LEFT JOIN engine_movies m ON m.id = i.movie_id"
            " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            " WHERE i.grab_id = g.id AND COALESCE(m.file_id, e.file_id) IS NULL) AS unasked,"
            " (SELECT GROUP_CONCAT(COALESCE(i.episode_id, i.movie_id)) FROM engine_grab_items i"
            "  WHERE i.grab_id = g.id) AS items"
            f" FROM engine_grabs g WHERE {KEPT_SQL} ORDER BY g.id DESC"
        ).fetchall()
        groups: dict[tuple[str, frozenset[str]], list[sqlite3.Row]] = {}
        for grab in rows:
            of = (grab["kind"], frozenset(str(grab["items"]).split(",")))
            groups.setdefault(of, []).append(grab)
        skipped = self._stuck | self._pending.keys()
        due = []
        for group in groups.values():
            fresh = [g for g in group if g["tracking_id"] not in skipped]
            if len(fresh) > KEPT_COPIES or any(g["unasked"] for g in fresh):
                due.append(group)
        client = self._client_for() if due else None
        if client is None:
            return
        try:
            # The queue first: a job that finishes between the two reads is then in the history.
            queued = _by_tracking(client.queue())
            history = _by_tracking(client.history())
            look = (client, [*queued.values(), *history.values()])
            for group in due:
                newer = 0
                for grab in group:
                    tracking = grab["tracking_id"]
                    if tracking in self._pending:
                        continue
                    job = None
                    try:
                        if tracking not in queued:
                            job = history.get(tracking) or self._on_disk(grab)
                        folder = None if job is None else self._local(job)
                        there = folder and self._ask("videos", folder, _videos_in)
                    except (_Unreadable, TimeoutError):
                        there = None
                    if job is None or folder is None or not there:
                        self._stuck.add(tracking)
                        continue
                    if not grab["unasked"]:
                        newer += 1
                        if newer <= KEPT_COPIES:
                            continue
                    if not job.client_id:
                        self._stuck.add(tracking)
                    elif tracking not in skipped and not self._remove_kept(
                        conn, grab, job, folder, look
                    ):
                        return
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)

    def _clear_past(self, conn: sqlite3.Connection) -> bool:
        """Remove some of the folders of past downloads that a person said may go, and say whether
        others wait their turn, so that what downloads is followed in between. One that does not go
        is told of again, with why. While a delete goes on, those on its disk wait for its end."""
        going = {folder: kept for folder, kept in kept_folders(conn).items() if kept.get(CLEAR)}
        self._slow = {folder: slow for folder, slow in self._slow.items() if folder in going}
        self._ending = {folder: end for folder, end in self._ending.items() if folder in going}
        due = [
            folder
            for folder, kept in going.items()
            if not self._pending.keys() & set(kept["by"])
            and not self._removing(_disk_of(folder))
            and not self._rests(folder)
            and not self._away_now(folder)
        ]
        client = self._client_for() if due else None
        if client is None:
            return False
        due.sort(key=lambda folder: (folder <= self._cleared_to, folder))
        until = self._clock() + CLEAR_SECONDS
        try:
            # The queue first: a job that finishes between the two reads is then in the history.
            listed = [*client.queue(), *client.history()]
            categories = client.categories()
            for tried, folder in enumerate(due):
                if tried == CLEAR_A_ROUND or self._clock() >= until:
                    return True
                if self._removing(_disk_of(folder)):
                    continue
                self._cleared_to, kept = folder, going[folder]
                try:
                    why = self._clear_folder(folder, kept, (client, listed), categories)
                except TimeoutError:
                    why = self._timed_out(folder)
                    if why is None:
                        continue
                if why is not None:
                    self._tell_past(conn, folder, kept, why)
                self._slow.pop(folder, None)
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
        return False

    def _away_now(self, folder: str) -> bool:
        """Whether the disk of *folder* is away; one that does not answer is not said to be."""
        with contextlib.suppress(TimeoutError):
            return self._is_away(_disk_of(folder))
        return False

    def _has_gone(self, folder: str) -> bool:
        """Whether *folder* is gone now. Raises ``TimeoutError`` where nothing can tell, as on the
        bare mount point of a disk that is away."""
        gone = self._ask("gone", folder, _is_gone, afresh=True)
        if gone and self._is_away(_disk_of(folder)):
            raise TimeoutError(f"the disk of {folder} is away")
        return gone

    def _left_behind(self, folder: str, categories: Sequence[ClientCategory]) -> bool:
        """Whether the record of *folder* is of before the mappings changed: none of the client's
        *categories* leads there now, and nothing stands there. False where that cannot be told.
        Raises ``TimeoutError``."""
        roots = self._roots(categories)
        if not roots or _under(folder, roots):
            return False
        there = self._ask("place", os.path.dirname(folder), os.path.lexists, afresh=True)
        return not there and not self._is_away(_disk_of(folder))

    def _roots(self, categories: Sequence[ClientCategory]) -> list[str]:
        """Where the folders of *categories* are here; none where one of them cannot be told."""
        try:
            return [
                posixpath.normpath(self._mapper.map(c.dest_dir))
                for c in categories
                if c.dest_dir.strip()
            ]
        except ValueError:
            return []

    def _rests(self, folder: str) -> bool:
        """Whether *folder*, which did not answer in time, is not to be asked again yet."""
        _tries, at = self._slow.get(folder, (0, 0.0))
        return 0 < at - self._clock() <= IDLE_SECONDS

    def _timed_out(self, folder: str) -> str | None:
        """Leave *folder*, whose disk did not answer in time, for a while that grows with each such
        try, or for the end of its delete; why it stays, once it was tried often enough."""
        if folder in self._ending:
            return None
        tries = self._slow.get(folder, (0, 0.0))[0] + 1
        if tries == SLOW_TRIES:
            return "its disk doesn’t answer"
        self._slow[folder] = (tries, self._clock() + min(IDLE_SECONDS, ACTIVE_SECONDS * 2**tries))
        return None

    def _clear_folder(
        self,
        folder: str,
        kept: Mapping[str, Any],
        look: tuple[DownloadClient, list[DownloadJob]],
        categories: Sequence[ClientCategory],
    ) -> str | None:
        """Remove the *folder* of a past download that is *kept*; None once it has gone, else why it
        stays, as the end of a sentence. Raises ``TimeoutError`` while its disk does not answer or
        its delete goes on, and ``DownloadClientError``."""
        conn, disk = self._connect(), _disk_of(folder)
        if self._ask("link", folder, os.path.islink, afresh=True):
            return "a link to another place has to be deleted by hand"
        gone = self._has_gone(folder)
        ended = self._ending.pop(folder, None)
        if ended is not None and not gone:
            how = cleanup.Outcome.FAILED if ended.exception() else ended.result().outcome
            if how not in (cleanup.Outcome.REMOVED, cleanup.Outcome.ALREADY_GONE):
                return _PAST_STAYS[how]
        jobs = self._past_jobs(folder, kept["by"], look[1], categories)
        if not jobs and not gone:
            if self._left_behind(folder, categories):
                _keep_folder(conn, folder, None)
                return None
            return "NZBGet has no such download folder any more"
        if not gone:
            if why := self._needed(conn, folder, jobs, look[1], categories):
                return why
            if not self._ask("stands", folder, os.path.isdir, afresh=True):
                if self._is_away(disk):
                    raise TimeoutError(f"the disk of {folder} is away")
                return "its folder can’t be found"
            if self._ask("videos", folder, _videos_in, afresh=True) != kept["videos"]:
                self._look_again(jobs[0].tracking_id or "", jobs[0])
                return _CHANGED
        before, why = self._removals.get(disk), None
        for job in jobs:
            done = self._remove(job, "a past download", look, afresh=False)
            if done is None:
                raise DownloadClientError("it did not answer")
            if done is cleanup.Outcome.REMOVED and job in look[1]:
                look[1].remove(job)
            why = _PAST_STAYS.get(done, why)
        removal = self._removals.get(disk)
        if disk in self._silent and removal is not None and removal is not before:
            # How it went is read once it is over, which the next round comes for.
            self._ending[folder] = removal
            removal.add_done_callback(lambda _: self._wake.set())
        if self._has_gone(folder):
            _keep_folder(conn, folder, None)
            logger.info("the folder of a past download was removed: %s", folder)
            return None
        if disk in self._silent:
            raise TimeoutError(f"the disk of {folder} does not answer")
        return why or _PAST_STAYS[cleanup.Outcome.FAILED]

    def _needed(
        self,
        conn: sqlite3.Connection,
        folder: str,
        past: Sequence[DownloadJob],
        listed: list[DownloadJob],
        categories: Sequence[ClientCategory],
    ) -> str | None:
        """Why *folder*, that of the *past* jobs, may hold files of a download that is not over, as
        the end of a sentence; None where it holds none. That is told by what the client lists, by
        its import, or by its name as the client may have changed it, whatever else is known of
        it. A place it was known at counts only while it is there, below a category's folder as the
        mappings are now. One whose files nothing tells of may have them there, where the folder is of its kind and changed since it was sent."""
        jobs, at = _by_tracking(listed), PurePosixPath(folder.casefold())
        named = cleanup.letters(posixpath.basename(folder))

        def within(path: str) -> bool:
            return PurePosixPath(path.casefold()).is_relative_to(at)

        for one in listed:
            # Its files come here once it is done, whosever it is.
            if not one.in_history and (
                cleanup.letters(one.name) == named or ((to := self._local(one)) and within(to))
            ):
                return _NEEDED
        homes: defaultdict[str, list[str]] = defaultdict(list)
        for home, of in kept_folders(conn).items():
            for tracking in of.get("by", []):
                homes[tracking].append(home)
        roots = self._roots(categories)
        here = {c.name for c in self._categories_at(folder, categories)}
        here |= {job.category for job in past}
        unplaced = []
        for grab in conn.execute(
            "SELECT * FROM engine_grabs WHERE state NOT IN ('imported', 'failed', 'cancelled')"
        ).fetchall():
            tracking, job = grab["tracking_id"], jobs.get(grab["tracking_id"])
            steps = conn.execute(
                "SELECT source_path FROM engine_import_steps WHERE grab_id = ?", (grab["id"],)
            )
            known = [source for (source,) in steps]
            known += homes.get(tracking, [])
            if job is not None and job.in_history and (local := self._local(job)):
                known.append(local)
            if any(map(within, known)) or cleanup.letters(grab["release_title"]) == named:
                return _NEEDED
            queued = job is not None and not job.in_history
            if queued or here <= self._other_kinds(grab["kind"]):
                continue
            try:
                placed = any(
                    _under(path, roots) and self._ask("there", path, os.path.lexists, afresh=True)
                    for path in known
                )
                placed = placed or self._on_disk(grab, categories) is not None
            except (_Unreadable, TimeoutError):
                placed = False
            if not placed:
                unplaced.append(grab)
        if not unplaced:
            return None
        changed = self._ask("changed", folder, _last_change, afresh=True)
        for grab in unplaced:
            sent = parse_iso_utc(grab["created_at"])
            # The disk's clock may be another machine's.
            if changed is None or sent is None or changed >= sent.timestamp() - LATE_SECONDS:
                return f"{grab['release_title']}’s files can’t be found, so they may be in here"
        return None

    def _other_kinds(self, kind: str) -> set[str]:
        """The client's categories that only downloads of another kind than *kind* are sent to."""
        of = {
            k: {names[k] for names in (self._categories, DEFAULT_CATEGORIES)}
            for k in DEFAULT_CATEGORIES
        }
        return set().union(*of.values()) - set().union(*(of[k] for k in _kinds_of(kind)))

    def _categories_at(
        self, folder: str, categories: Sequence[ClientCategory]
    ) -> list[ClientCategory]:
        """Those of *categories* whose folder *folder* lies in."""
        found, above = [], posixpath.dirname(folder)
        for category in categories:
            with contextlib.suppress(ValueError):
                if posixpath.normpath(self._mapper.map(category.dest_dir)) == above:
                    found.append(category)
        return found

    def _past_jobs(
        self,
        folder: str,
        by: Sequence[str],
        listed: Sequence[DownloadJob],
        categories: Sequence[ClientCategory],
    ) -> list[DownloadJob]:
        """The jobs of the downloads *by* that *folder* is of: those the client lists, or one made
        from the category folder it lies in."""
        jobs = [
            job
            for job in listed
            if job.in_history and job.tracking_id in by and self._local(job) == folder
        ]
        if jobs:
            return jobs
        name = posixpath.basename(folder)
        at = self._categories_at(folder, categories)[:1]
        return [_found_job({"tracking_id": by[0]}, category, name) for category in at]

    def _tell_past(
        self, conn: sqlite3.Connection, folder: str, kept: Mapping[str, Any], why: str
    ) -> None:
        """Tell again of a past download's *folder* that stays, with *why* and what it holds now, but
        for what may be another download's."""
        record = {k: v for k, v in kept.items() if k != CLEAR} | {"stays": why}
        videos = []
        if why in (_CHANGED, _PAST_STAYS[cleanup.Outcome.FAILED]):
            with contextlib.suppress(TimeoutError):
                videos = self._ask("videos", folder, _videos_in, afresh=True)
        if videos and videos != kept["videos"]:
            record |= {"videos": videos, "bytes": sum(cast(int, size) for _name, size in videos)}
        _keep_folder(conn, folder, record)
        logger.warning("the folder of a past download stays, as %s: %s", why, folder)

    def _remove_kept(
        self,
        conn: sqlite3.Connection,
        grab: sqlite3.Row,
        job: DownloadJob,
        folder: str,
        look: tuple[DownloadClient, list[DownloadJob]],
    ) -> bool:
        """Remove one held download. False when the client stopped answering."""
        # Released first: a stop part way then leaves at worst files with no card, which the
        # next start holds again, and never a card with no files.
        state.release_kept(conn, grab["id"], _iso(self._clock()))
        done = self._remove(job, "a kept download", look)
        try:
            gone = self._has_gone(folder)
        except TimeoutError:
            gone = False
        if not gone:
            # Its files are there, or may be on a disk that is away.
            state.hold_failed_grab(
                conn, grab["id"], grab["state_since"], error=grab["last_error"],
                in_doubt=bool(grab["in_doubt"]),
            )  # fmt: skip
            self._stuck.add(grab["tracking_id"])
        else:
            _keep_folder(conn, folder, None)
            self._unjudged.pop(grab["tracking_id"], None)
            logger.info("the download kept for %s was removed: %s", grab["release_title"],
                        grab["last_error"])  # fmt: skip
        return done is not None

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
            root = next((c.dest_dir for c in client.categories() if c.name == job.category), None)
            if not job.client_id and self._sharer(client, job, jobs) is not cleanup.Sharer.NOBODY:
                logger.info("the folder of %s was kept: %s", what, cleanup.SHARED)
                return cleanup.Outcome.KEPT
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return None

        owners = folder_owners(self._connect(), but=job.tracking_id)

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
        owners = folder_owners(self._connect(), but=job.tracking_id)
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

    def _remove_bad_files(self, job: DownloadJob, flagged: Sequence[Left]) -> None:
        """Remove the files of a finished import that are no video from a folder that stays
        for what else is in it."""
        bad = [left.file for left in flagged if left.reason is Reason.NOT_A_VIDEO]
        client = self._client_for()
        folder = self._local(job)
        if not bad or client is None or job.output_path is None or folder is None:
            return
        disk = _disk_of(folder)
        if not self._is_back(disk):
            self._silent.add(disk)
            return
        try:
            if not self._may_remove(client, job, "an imported download's bad file"):
                return
            root = next((c.dest_dir for c in client.categories() if c.name == job.category), None)
            if root is None or self._sharer(client, job) is not cleanup.Sharer.NOBODY:
                return
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return

        def remove() -> None:
            for file in bad:
                done = cleanup.remove_job_file(
                    f"{job.output_path}/{file.relative}", category_root=root, mapper=self._mapper
                )
                if done.outcome not in (cleanup.Outcome.REMOVED, cleanup.Outcome.ALREADY_GONE):
                    logger.warning("a file that is no video was kept: %s", done.detail)

        self._let_go(disk, remove)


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
    because the client failed them or they held no video worth keeping: their cleanup never
    ran, or did not work."""
    rows = conn.execute(
        "SELECT tracking_id, last_error FROM engine_grabs WHERE state = 'failed' AND our_fault = 0"
    ).fetchall()
    return [
        history[tracking]
        for tracking, error in rows
        if tracking in history
        and (history[tracking].status is JobStatus.FAILED or error in _NO_WHOLE_VIDEO)
    ]


def _held_to_retry(
    conn: sqlite3.Connection, history: Mapping[str, DownloadJob]
) -> list[DownloadJob]:
    """The finished jobs, from *history* by tracking id, of grabs held for what may have been
    put right since: no file's runtime could be read, the download was still packed, or its
    folder could not be read."""
    rows = conn.execute(
        "SELECT tracking_id FROM engine_grabs WHERE state = 'held' AND our_fault = 1"
        " AND (last_error IN (?, ?) OR last_error LIKE ?)",
        (UNREAD_RUNTIME, NOT_UNPACKED, f"{CANNOT_READ}%"),
    ).fetchall()
    jobs = [history[t] for (t,) in rows if t in history]
    return [job for job in jobs if job.status is JobStatus.COMPLETED]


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
        room = os.statvfs(os.path.dirname(left[0]["target_path"]))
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


def _is_gone(folder: str) -> bool:
    """Whether *folder* is gone from the one around it, which is there; not one that only cannot
    be read."""
    try:
        os.lstat(folder)
    except (FileNotFoundError, NotADirectoryError):
        return os.path.isdir(os.path.dirname(folder))
    except OSError:
        pass
    return False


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


def _unplaced_bytes(folder: str, *, videos: bool) -> int | None:
    """The size of the disc files in *folder*, and of its videos where *videos* are asked for;
    None when it holds none of them, or cannot be looked through."""
    try:
        files = unplaceable_files(Path(folder))
        if videos:
            files += video_files(Path(folder))
    except (OSError, JobTooLarge, UnsafeJobPath):
        return None
    return sum(file.size for file in files) if files else None


def _videos_with_lengths(folder: str) -> tuple[list[VideoFile], _Lengths]:
    """The videos in *folder* and how long each runs; none where it holds a disc or archives too,
    which may be what it was fetched for."""
    root = Path(folder)
    files = video_files(root)
    if unplaceable_files(root) or archive_bytes(root) >= SMALL_BYTES:
        return [], {}
    lengths: _Lengths = {}
    for file in files:
        try:
            lengths[file.path] = read_runtime(file.path)
        except NotAVideo as exc:
            lengths[file.path] = exc
    return files, lengths


def _kinds_of(kind: str) -> tuple[str, ...]:
    """The kinds of category a grab of *kind* may be sent to."""
    return ("movie",) if kind == "movie" else ("tv", "anime")


def _under(path: str, roots: Sequence[str]) -> bool:
    """Whether *path* lies below one of *roots*."""
    return any(root in map(str, PurePosixPath(path).parents) for root in roots)


def _last_change(folder: str) -> float | None:
    """When anything in *folder* was last written, moved or renamed (a time stamp), which
    nobody can set back; None when that cannot be told."""

    def fail(error: OSError) -> None:
        raise error

    try:
        latest = os.lstat(folder).st_ctime
        for at, below, files in os.walk(folder, onerror=fail):
            for name in (*below, *files):
                latest = max(latest, os.lstat(os.path.join(at, name)).st_ctime)
    except OSError:
        return None
    return latest


def _videos_in(folder: str) -> list[list[object]]:
    """The videos and disc files in *folder* by name and size; none when it cannot be looked
    through."""
    try:
        files = video_files(Path(folder)) + unplaceable_files(Path(folder))
    except (OSError, JobTooLarge, UnsafeJobPath):
        return []
    return [[file.relative, file.size] for file in files]


def _keep_folder(conn: sqlite3.Connection, folder: str, kept: Mapping[str, object] | None) -> None:
    """Record what *folder* is kept for, or with None that it is not, beside what else is."""
    folders: dict[str, Any] = kept_folders(conn)
    if folders.pop(folder, None) is None and kept is None:
        return
    if kept is not None:
        folders[folder] = kept
    with state.own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (KEPT_FOLDERS, json.dumps(folders)),
        )


def _not_finished(job: DownloadJob, short: bool) -> str:
    """The reason of a download waiting for room that the client, by *job*, no longer calls
    finished; with *short* there is no room for it either."""
    said = f" ({plain_reason(job.message)})" if job.message else ""
    full = f", and {NO_ROOM[0].lower()}{NO_ROOM[1:]}" if short else ""
    return f"{NOT_FINISHED}{said}{full}"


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
