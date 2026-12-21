"""One import worker per disk: the imports onto one disk run one at a time, in the order
they came, and a slow copy onto one disk never holds up the imports onto another.

hand_over is the import callable the watcher is given. It returns at once; the import
runs on the worker of the disk the title's root folder is on. Nothing runs until
start() is called.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.importing import disks
from mediaman.domain.engine.importing.run import Importer, ImportResult, Result

logger = logging.getLogger(__name__)

# The worker for imports whose root folder is not known or cannot be read; they hold
# their grab at once, so they never wait long behind each other.
_NO_DISK = "none"


class ImportWorkers:
    def __init__(self, importer: Importer) -> None:
        self._importer = importer
        self._lock = threading.Lock()
        self._pools: dict[object, ThreadPoolExecutor] = {}
        self._waiting: list[tuple[object, Callable[[], ImportResult], Future[ImportResult]]] = []
        # The import of each grab, by tracking id, while it waits or runs.
        self._busy: dict[str, Future[ImportResult]] = {}
        self._started = False

    def hand_over(self, job: DownloadJob, local_path: str) -> Future[ImportResult]:
        """Queue the import of the finished *job*, whose files are at *local_path*. A job
        handed over again while its import waits or runs gets that import's future."""
        if job.tracking_id is None:
            done: Future[ImportResult] = Future()
            done.set_result(ImportResult(Result.NOT_OURS))
            return done
        return self._submit(job.tracking_id, lambda: self._importer.import_job(job, local_path))

    def resume_all(self) -> list[Future[ImportResult]]:
        """Queue the unfinished imports a crash or a restart left, each on its disk."""
        return [
            self._submit(tracking_id, functools.partial(self._importer.resume, grab_id))
            for grab_id, tracking_id in self._importer.unfinished()
        ]

    def start(self) -> None:
        with self._lock:
            self._started = True
            waiting, self._waiting = self._waiting, []
            for key, work, future in waiting:
                self._pool(key).submit(_run, work, future)

    def stop(self) -> None:
        """End each worker once the import it is on is done; imports still queued are cancelled."""
        with self._lock:
            self._started = False
            pools, self._pools = list(self._pools.values()), {}
            self._waiting = []
            outstanding = list(self._busy.values())
        for pool in pools:
            pool.shutdown(wait=True, cancel_futures=True)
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
                self._pool(key).submit(_run, work, future)
            else:
                self._waiting.append((key, work, future))
        return future

    def _done(self, tracking_id: str, future: Future[ImportResult]) -> None:
        with self._lock:
            if self._busy.get(tracking_id) is future:
                del self._busy[tracking_id]

    def _disk(self, tracking_id: str) -> object:
        root = self._importer.root_for(tracking_id)
        if root is None:
            return _NO_DISK
        try:
            return disks.disk_key(root)
        except OSError:
            return _NO_DISK

    def _pool(self, key: object) -> ThreadPoolExecutor:
        pool = self._pools.get(key)
        if pool is None:
            pool = self._pools[key] = ThreadPoolExecutor(1, thread_name_prefix="import-disk")
        return pool


def _run(work: Callable[[], ImportResult], future: Future[ImportResult]) -> None:
    if not future.set_running_or_notify_cancel():
        return
    try:
        future.set_result(work())
    except Exception as exc:
        logger.exception("an import failed")
        future.set_exception(exc)
