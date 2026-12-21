"""One transfer queue per target disk, so copies onto one disk run one at a time and a
slow copy on one disk never holds up another.

Nothing runs until start() is called.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future

from .transfer import Outcome, outcome_of_error, transfer

logger = logging.getLogger(__name__)

Transfer = Callable[..., Outcome]


def disk_key(folder: str) -> int:
    """The key of the disk *folder* is on: its filesystem's device id."""
    return os.stat(folder).st_dev


def same_folder_roots(roots: Iterable[str]) -> list[list[str]]:
    """Groups of library roots that are one folder: the same path written twice, a
    symlink to another root, or a second mount of it. A root that cannot be read is
    left out."""
    groups: dict[tuple[int, int], list[str]] = {}
    for root in roots:
        try:
            found = os.stat(root)
        except OSError:
            continue
        groups.setdefault((found.st_dev, found.st_ino), []).append(root)
    return [group for group in groups.values() if len(group) > 1]


class Job:
    """One file waiting for, or going through, its disk's queue."""

    def __init__(self, src: str, dest: str, keep_source: bool) -> None:
        self.src = src
        self.dest = dest
        self.keep_source = keep_source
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
        self._queues: dict[int, queue.SimpleQueue[Job | None]] = {}
        self._workers: dict[int, threading.Thread] = {}
        self._started = False

    def submit(self, src: str, dest: str, *, keep_source: bool = False) -> Job:
        """Queue *src* for *dest* on the queue of the disk *dest* is on. A target folder
        that cannot be read resolves the job at once with its failure."""
        job = Job(src, dest, keep_source)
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
            for key in self._queues:
                self._start_worker(key)

    def stop(self) -> None:
        """End each worker once the job it is on is done. Jobs still queued are cancelled."""
        with self._lock:
            self._started = False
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

    def _start_worker(self, key: int) -> None:
        if key in self._workers:
            return
        worker = threading.Thread(
            target=self._work, args=(self._queues[key],), name=f"import-disk-{key}", daemon=True
        )
        self._workers[key] = worker
        worker.start()

    def _work(self, jobs: queue.SimpleQueue[Job | None]) -> None:
        while (job := jobs.get()) is not None:
            if not job.result.set_running_or_notify_cancel():
                continue
            try:
                job.result.set_result(
                    self._run(job.src, job.dest, keep_source=job.keep_source, progress=job._report)
                )
            except Exception as exc:
                logger.exception("transfer of %s failed", job.src)
                job.result.set_exception(exc)
