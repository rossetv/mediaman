"""One import worker per disk: the imports onto one disk run one at a time, in the order
they came, and never wait behind a copy. A file from another disk is copied on that
disk's transfer queue meanwhile; once its copies are made, the import carries on from
the step it left on its disk's worker.

hand_over is the import callable the watcher is given. It returns at once; the import
runs on the worker of the disk the title's root folder is on, and its future resolves
when the import is over, copies and all. A hand-over that only looks through a finished
download's folder runs on a worker of its own, as reading many files is slow and no import
waits for it. Nothing runs until start() is called.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import logging
import os
import threading
from collections.abc import Callable, Hashable
from concurrent.futures import Future, InvalidStateError

from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.daemon_pool import DaemonPool
from mediaman.domain.engine.importing import disks
from mediaman.domain.engine.importing.run import Importer, ImportResult, Result
from mediaman.domain.engine.importing.select import Left
from mediaman.domain.engine.importing.transfer import Outcome, transfer
from mediaman.platform.storage.disk_reads import DiskReads

logger = logging.getLogger(__name__)

# The worker for imports whose root folder is not known or cannot be read; they hold
# their grab at once, so they never wait long behind each other.
_NO_DISK = "none"
# The worker for looks through finished downloads' folders, one for each library.
_LOOK_OVER = "look-over"
# The worker that tidies what crashed imports left.
_TIDY = "tidy"


# So that a disk that hangs never holds up who hands an import over.
_disk_reads: DiskReads[Hashable] = DiskReads(16)


def _size(path: str) -> int:
    """The size of the file at *path*; 0 where it cannot be read."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _key_of(root: str) -> Hashable:
    try:
        return disks.disk_key(root)
    except OSError:
        return _NO_DISK


class ImportWorkers:
    def __init__(self, importer: Importer, transfers: disks.DiskQueues | None = None) -> None:
        self._importer = importer
        self._transfers = transfers or disks.DiskQueues(
            functools.partial(
                transfer,
                note=lambda *part: importer.note_removal(*part),
                in_use=lambda target: importer.in_use(target),
            )
        )
        self._lock = threading.Lock()
        self._pools: dict[object, DaemonPool] = {}
        self._waiting: list[tuple[object, Callable[[], ImportResult], Future[ImportResult]]] = []
        # The import of each grab, by tracking id, while it waits or runs.
        self._busy: dict[str, Future[ImportResult]] = {}
        # The copies each import waits for, with the size of each file.
        self._copies: dict[Future[ImportResult], list[tuple[disks.Job, int]]] = {}
        self._tidying: Future[None] | None = None
        self._started = False

    def hand_over(self, job: DownloadJob, local_path: str) -> Future[ImportResult]:
        """Queue the import of the finished *job*, whose files are at *local_path*. A job
        handed over again while its import waits or runs gets that import's future."""
        if job.tracking_id is None:
            done: Future[ImportResult] = Future()
            done.set_result(ImportResult(Result.NOT_OURS))
            return done
        return self._submit(job.tracking_id, lambda: self._importer.import_job(job, local_path))

    def copying(self, tracking_id: str) -> tuple[int, int] | None:
        """The bytes done and in all of the copies the import of *tracking_id* waits for; None
        when it waits for none."""
        with self._lock:
            busy = self._busy.get(tracking_id)
            copies = None if busy is None else self._copies.get(busy)
        if copies is None:
            return None
        done = total = 0
        for job, size in copies:
            made, of = job.progress
            done += made
            # One not started yet tells no size of its own.
            total += of or size
        return done, total

    def resume_all(self) -> dict[str, Future[ImportResult]]:
        """Queue the unfinished imports a crash or a restart left, each on its disk; their
        futures by tracking id, for the watcher to adopt."""
        return {
            tracking_id: self._submit(
                tracking_id, functools.partial(self._importer.resume, grab_id)
            )
            for grab_id, tracking_id in self._importer.unfinished()
        }

    def tidy(self) -> None:
        """Have the leftovers of crashed imports tidied, on a worker of its own: it looks at every
        library, and one that hangs holds up nothing else and is not looked at again meanwhile."""
        with self._lock:
            if self._started and (self._tidying is None or self._tidying.done()):
                self._tidying = self._pool(_TIDY).submit(self._tidy)

    def _tidy(self) -> None:
        try:
            self._importer.sweep_leftovers()
        except Exception:
            logger.exception("tidying after imports failed")

    def start(self) -> None:
        with self._lock:
            self._started = True
            waiting, self._waiting = self._waiting, []
            for key, work, future in waiting:
                self._pool(key).submit(self._run, key, work, future)
        self._transfers.start()

    def stop(self) -> None:
        """End each worker once the import it is on is done, and end each copy part-way;
        imports still queued or waiting for a copy are cancelled, their steps left to resume."""
        with self._lock:
            self._started = False
            pools, self._pools = list(self._pools.values()), {}
            self._waiting = []
        for pool in pools:
            pool.shutdown(wait=True, cancel_futures=True)
        self._transfers.stop()
        with self._lock:
            outstanding = list(self._busy.values())
        for future in outstanding:
            future.cancel()

    def _submit(self, tracking_id: str, work: Callable[[], ImportResult]) -> Future[ImportResult]:
        with self._lock:
            busy = self._busy.get(tracking_id)
        if busy is not None:
            return busy
        key = self._disk(tracking_id)
        with self._lock:
            busy = self._busy.get(tracking_id)
            if busy is not None:
                return busy
            future: Future[ImportResult] = Future()
            self._busy[tracking_id] = future
            future.add_done_callback(lambda _f: self._done(tracking_id, future))
            if self._started:
                self._pool(key).submit(self._run, key, work, future)
            else:
                self._waiting.append((key, work, future))
        return future

    def _done(self, tracking_id: str, future: Future[ImportResult]) -> None:
        with self._lock:
            self._copies.pop(future, None)
            if self._busy.get(tracking_id) is future:
                del self._busy[tracking_id]

    def _disk(self, tracking_id: str) -> object:
        root = self._importer.root_for(tracking_id)
        if self._importer.is_look_over(tracking_id):
            return _LOOK_OVER, root
        if root is None:
            return _NO_DISK
        # One that does not answer in time keeps its imports to itself, on a worker of its own.
        return _disk_reads.read(root, _key_of) or root

    def _pool(self, key: object) -> DaemonPool:
        pool = self._pools.get(key)
        if pool is None:
            pool = self._pools[key] = DaemonPool(1, "import-disk")
        return pool

    def _run(
        self,
        key: object,
        work: Callable[[], ImportResult],
        future: Future[ImportResult],
        flagged: tuple[Left, ...] = (),
    ) -> None:
        """One pass of an import. The future is left pending, not running, across the
        copies it waits for, so stop() can still cancel it."""
        if future.cancelled():
            return
        try:
            result = work()
        except Exception as exc:
            logger.exception("an import failed")
            with contextlib.suppress(InvalidStateError):
                future.set_exception(exc)
            return
        # A pass after copies does not see the files the first pass flagged.
        result = dataclasses.replace(result, flagged=(*flagged, *result.flagged))
        if result.result is Result.COPYING:
            self._copy(key, result, future)
            return
        with contextlib.suppress(InvalidStateError):
            future.set_result(result)

    def _copy(self, key: object, result: ImportResult, future: Future[ImportResult]) -> None:
        """Queue the copies *result* waits for, then the import's next pass once all are made."""
        # Before any copy starts: one that moves its source takes it away.
        sizes = [_size(src) for _, src, _, _ in result.copies]
        jobs = {
            step_id: self._transfers.submit(src, target, aside=aside)
            for step_id, src, target, aside in result.copies
        }
        with self._lock:
            self._copies[future] = list(zip(jobs.values(), sizes, strict=True))
        left = [len(jobs)]

        def copied(_done: Future[Outcome]) -> None:
            with self._lock:
                left[0] -= 1
                if left[0]:
                    return
            self._copies_made(key, result, jobs, future)

        for job in jobs.values():
            job.result.add_done_callback(copied)

    def _copies_made(
        self,
        key: object,
        result: ImportResult,
        jobs: dict[int, disks.Job],
        future: Future[ImportResult],
    ) -> None:
        outcomes: dict[int, Outcome] = {}
        for step_id, job in jobs.items():
            if job.result.cancelled() or isinstance(job.result.exception(), disks.Aborted):
                # Stopped: the step stays at its transfer, to be copied again on resume.
                future.cancel()
                return
            error = job.result.exception()
            if error is not None:
                with contextlib.suppress(InvalidStateError):
                    future.set_exception(error)
                return
            outcomes[step_id] = job.result.result()
        assert result.grab_id is not None  # a COPYING result names its grab
        work = functools.partial(self._importer.resume, result.grab_id, outcomes)
        with self._lock:
            if self._started:
                self._pool(key).submit(self._run, key, work, future, result.flagged)
                return
        future.cancel()
