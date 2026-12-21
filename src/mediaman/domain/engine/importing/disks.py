"""One transfer queue per target disk, so copies onto one disk run one at a time and a
slow copy on one disk never holds up another.

Nothing runs until start() is called, and stop() ends a copy part-way.
"""

from __future__ import annotations

import contextlib
import logging
import os
import posixpath
import queue
import re
import threading
from collections.abc import Callable, Hashable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass

from .transfer import Outcome, outcome_of_error, transfer

logger = logging.getLogger(__name__)

Transfer = Callable[..., Outcome]
_MOUNTINFO = "/proc/self/mountinfo"
_ESCAPED = re.compile(r"\\([0-7]{3})")


@dataclass(frozen=True)
class _Mount:
    point: str
    device: str
    source: str
    #: The folder of its filesystem that the mount shows: a bind mount's host-side folder.
    root: str


def _mounts() -> list[_Mount] | None:
    """The mount table, in mount order; None where there is none to read."""
    try:
        with open(_MOUNTINFO, "rb") as handle:
            text = os.fsdecode(handle.read())
    except OSError:
        return None
    mounts = []
    for line in text.splitlines():
        # The optional fields before " - " vary in number, so split there first.
        head, sep, tail = line.partition(" - ")
        fields, after = head.split(), tail.split()
        if not sep or len(fields) < 5 or len(after) < 2:
            continue
        mounts.append(
            _Mount(_unescape(fields[4]), fields[2], _unescape(after[1]), _unescape(fields[3]))
        )
    return mounts


def _unescape(field: str) -> str:
    return _ESCAPED.sub(lambda found: chr(int(found.group(1), 8)), field)


def _place(path: str) -> tuple[_Mount, str] | None:
    """The mount *path* lives on and where in that mount it is, or None where there is no
    mount table. A container's file-sharing mounts all report one device id, so the device
    id alone cannot tell them apart. Raises OSError when *path* cannot be read."""
    os.stat(path)
    mounts = _mounts()
    if not mounts:
        return None
    real = os.path.realpath(path)
    best: tuple[_Mount, str] | None = None
    for mount in mounts:
        if real == mount.point:
            rest = ""
        elif real.startswith(mount.point.rstrip("/") + "/"):
            rest = real[len(mount.point.rstrip("/")) + 1 :]
        else:
            continue
        # A later mount on the same point hides the earlier one.
        if best is None or len(mount.point) >= len(best[0].point):
            best = (mount, rest)
    return best


def is_own_mount(path: str) -> bool:
    """Whether *path* is a mount point itself, not a folder on its parent's mount. False
    where there is no mount table to tell. Raises OSError when *path* cannot be read."""
    found = _place(path)
    return found is not None and found[1] == ""


def disk_key(folder: str) -> Hashable:
    """The key of the disk *folder* is on: the mount it lives on, so two bind mounts of
    different host folders are two disks, and two mounts of one host folder are one.
    The device id where there is no mount table."""
    found = _place(folder)
    if found is None:
        return os.stat(folder).st_dev
    mount, _ = found
    return (mount.device, mount.source, mount.root)


def same_folder_roots(roots: Iterable[str]) -> list[list[str]]:
    """Groups of library roots that are one folder: the same path written twice, a
    symlink to another root, or a second mount of it. A root that cannot be read is
    left out."""
    groups: dict[Hashable, list[str]] = {}
    for root in roots:
        try:
            found = _place(root)
            if found is None:
                info = os.stat(root)
                key: Hashable = (info.st_dev, info.st_ino)
            else:
                # Inode numbers from different host disks can match under one device id.
                mount, rest = found
                key = (
                    mount.device,
                    mount.source,
                    posixpath.normpath(posixpath.join(mount.root, rest)),
                )
        except OSError:
            continue
        groups.setdefault(key, []).append(root)
    return [group for group in groups.values() if len(group) > 1]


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
