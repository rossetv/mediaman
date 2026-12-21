"""One transfer queue per target disk, so copies onto one disk run one at a time and a
slow copy on one disk never holds up another.

Nothing runs until start() is called, and stop() ends a copy part-way.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import threading
from collections.abc import Callable, Hashable
from concurrent.futures import Future

from mediaman.platform.storage.mounts import disk_key, is_own_mount, same_folder_roots

from .transfer import Outcome, outcome_of_error, transfer

logger = logging.getLogger(__name__)

Transfer = Callable[..., Outcome]
__all__ = ["Aborted", "DiskQueues", "Job", "disk_key", "is_own_mount", "same_folder_roots"]


class Aborted(Exception):
    """The job's copy was ended part-way by stop(); its temp file is gone."""


class Job:
    """One file waiting for, or going through, its disk's queue."""

    def __init__(self, src: str, dest: str, keep_source: bool, aside: str | None = None) -> None:
        self.src = src
        self.dest = dest
        self.keep_source = keep_source
        #: Where the old file at *dest* goes just before the copy takes its name.
        self.aside = aside
        self.result: Future[Outcome] = Future()
        self._done = 0
        self._total = 0

    @property
    def progress(self) -> tuple[int, int]:
        """Bytes copied so far and the file's size; (0, 0) until a copy starts."""
        return self._done, self._total

    def _report(self, done: int, total: int) -> None:
        self._total = total
        self._done = done


class DiskQueues:
    def __init__(self, run: Transfer = transfer) -> None:
        self._run = run
        self._lock = threading.Lock()
        self._queues: dict[Hashable, queue.SimpleQueue[Job | None]] = {}
        self._workers: dict[Hashable, threading.Thread] = {}
        self._started = False
        self._stopping = threading.Event()

    def submit(
        self, src: str, dest: str, *, keep_source: bool = False, aside: str | None = None
    ) -> Job:
        """Queue *src* for *dest* on the queue of the disk *dest* is on; *aside* is where an
        old file at *dest* goes, as transfer takes it. A target folder that cannot be read
        resolves the job at once with its failure."""
        job = Job(src, dest, keep_source, aside)
        try:
            key = disk_key(os.path.dirname(dest))
        except OSError as exc:
            job.result.set_result(outcome_of_error(exc, src))
            return job
        with self._lock:
            jobs = self._queues.setdefault(key, queue.SimpleQueue())
            jobs.put(job)
            if self._started:
                self._start_worker(key)
        return job

    def start(self) -> None:
        with self._lock:
            self._started = True
            self._stopping.clear()
            for key in self._queues:
                self._start_worker(key)

    def stop(self) -> None:
        """End each worker. A copy running ends at its next block with Aborted, leaving no
        temp file; jobs still queued are cancelled."""
        with self._lock:
            self._started = False
            self._stopping.set()
            workers = list(self._workers.items())
            self._workers.clear()
            for key, _ in workers:
                jobs = self._queues[key]
                # The worker takes jobs without this lock, so the queue can empty under us.
                with contextlib.suppress(queue.Empty):
                    while True:
                        job = jobs.get_nowait()
                        if job is not None:
                            job.result.cancel()
                jobs.put(None)
        for _, worker in workers:
            worker.join()

    def _start_worker(self, key: Hashable) -> None:
        if key in self._workers:
            return
        worker = threading.Thread(
            target=self._work, args=(self._queues[key],), name="import-disk", daemon=True
        )
        self._workers[key] = worker
        worker.start()

    def _work(self, jobs: queue.SimpleQueue[Job | None]) -> None:
        while (job := jobs.get()) is not None:
            if not job.result.set_running_or_notify_cancel():
                continue
            try:
                job.result.set_result(
                    self._run(
                        job.src,
                        job.dest,
                        keep_source=job.keep_source,
                        progress=self._report(job),
                        aside=job.aside,
                    )
                )
            except Aborted as exc:
                logger.info("copy of %s ended by stop", job.src)
                job.result.set_exception(exc)
            except Exception as exc:
                logger.exception("transfer of %s failed", job.src)
                job.result.set_exception(exc)

    def _report(self, job: Job) -> Callable[[int, int], None]:
        def report(done: int, total: int) -> None:
            if self._stopping.is_set():
                raise Aborted(job.src)
            job._report(done, total)

        return report
