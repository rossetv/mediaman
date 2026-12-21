"""The server-side watcher: follow the download client and import what finishes, with no page open.

Each round reads the client's queue and history, matches a job to its grab by the tracking
id it was added with, and moves the grab forward: queued, downloading, completed. A finished
job goes to the injected import callable, and once its import is recorded and nothing was
left for a person to look at, the folder and the client's history entry are removed. A failed
download only marks its grab failed: retrying and blocklisting are decided elsewhere.

Rounds come every few seconds while a grab is on its way and every half minute or so when
none is; wake() brings the next one at once. An import that keeps failing is handed over
again after a longer wait each time. Nothing runs until start() is called.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from datetime import UTC, datetime

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import cleanup
from mediaman.domain.engine.importing.run import ImportResult
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

#: Seconds between rounds while a grab is being sent, downloaded or imported.
ACTIVE_SECONDS = 2.5
#: Seconds between rounds when no grab is.
IDLE_SECONDS = 45.0
#: How long a grab may sit in 'sending' before the client's word on it is taken: while the
#: add call is in flight the sender is about to write the next state itself.
SENDING_GRACE = 120.0
#: Wait before a failed import is handed over again, doubled by each further failure, up to a cap.
RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 600.0

# The grabs a round looks at, and the ones among them the client still has work on.
_WATCHED = ("sending", "queued", "downloading", "completed", "importing")
_BUSY = frozenset({"sending", "queued", "downloading", "completed"})

HandOver = Callable[[DownloadJob, str], "Future[ImportResult]"]


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


class Watcher:
    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        client_for: Callable[[], DownloadClient | None],
        mapper: PathMapper,
        hand_over: HandOver,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """*connect* gives the calling thread's connection; *client_for* the download client,
        or None when none is set up; *mapper* turns a path as the client sees it into one
        here; *hand_over* queues an import and returns its future."""
        self._connect = connect
        self._client_for = client_for
        self._mapper = mapper
        self._hand_over = hand_over
        self._clock = clock
        # The imports handed over and not yet cleaned up after, by tracking id.
        self._pending: dict[str, tuple[DownloadJob, Future[ImportResult]]] = {}
        # How many imports of a grab have raised in a row, and when it may be handed over next.
        self._failed: dict[str, tuple[int, float]] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def poll(self) -> bool:
        """Run one round. True when the next should come soon: a grab is on its way, or an
        import is still to be cleaned up after."""
        conn = self._connect()
        marks = ", ".join("?" for _ in _WATCHED)
        grabs = conn.execute(
            "SELECT id, tracking_id, state, state_since FROM engine_grabs"
            f" WHERE state IN ({marks}) ORDER BY id",
            _WATCHED,
        ).fetchall()
        busy = 0
        if grabs:
            found = self._read_client()
            if found is None:
                # The client's word is missing, not the grabs gone: keep asking quickly.
                busy = sum(grab["state"] in _BUSY for grab in grabs)
            else:
                queue, history = found
                for grab in grabs:
                    if self._due(grab):
                        after = self._follow(conn, grab, queue, history)
                        busy += after in _BUSY
        self._reap()
        return busy > 0 or bool(self._pending)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="download-watcher", daemon=True)
        self._thread.start()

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
            self._wake.wait(ACTIVE_SECONDS if active else IDLE_SECONDS)

    # --- reading the client ---------------------------------------------------

    def _read_client(self) -> tuple[dict[str, DownloadJob], dict[str, DownloadJob]] | None:
        client = self._client_for()
        if client is None:
            return None
        try:
            # The queue first: a job that finishes between the two reads is then in the history.
            queue = client.queue()
            history = client.history()
        except DownloadClientError as exc:
            logger.warning("download client not read: %s", exc)
            return None
        return _by_tracking(queue), _by_tracking(history)

    def _due(self, grab: sqlite3.Row) -> bool:
        if grab["state"] != "sending":
            return True
        since = parse_iso_utc(grab["state_since"])
        return since is None or self._clock() - since.timestamp() >= SENDING_GRACE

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
        job = history.get(tracking)
        if job is not None:
            return self._finished(conn, grab, job)
        job = queue.get(tracking)
        if job is None:
            return str(grab["state"])
        target = "downloading" if job.status is JobStatus.DOWNLOADING else "queued"
        return self._move(conn, grab, target, client_job_id=job.client_id)

    def _finished(self, conn: sqlite3.Connection, grab: sqlite3.Row, job: DownloadJob) -> str:
        if job.status is JobStatus.FAILED:
            reason = job.message or "the download failed"
            return self._move(conn, grab, "failed", error=reason, our_fault=False)
        if job.status is JobStatus.WARNING:
            reason = job.message or "the download finished with a warning"
            return self._move(conn, grab, "held", error=reason, our_fault=job.our_fault)
        if job.status is not JobStatus.COMPLETED:
            return str(grab["state"])
        after = self._move(conn, grab, "completed", client_job_id=job.client_id)
        if after in ("completed", "importing") and self._may_import(grab["tracking_id"]):
            return self._import(conn, grab, job, after)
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
            return self._move(
                conn, grab, "held", error="the client gave no folder for the download"
            )
        try:
            local = self._mapper.map(job.output_path)
        except ValueError as exc:
            return self._move(conn, grab, "held", error=f"the download's folder is unusable: {exc}")
        self._pending[grab["tracking_id"]] = (job, self._hand_over(job, local))
        return at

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

    # --- after an import ----------------------------------------------------------

    def _reap(self) -> None:
        for tracking, (job, future) in list(self._pending.items()):
            if not future.done():
                continue
            del self._pending[tracking]
            if future.cancelled():
                continue
            error = future.exception()
            if error is not None:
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
            if future.result().folder_removable:
                self._clean(job)

    def _clean(self, job: DownloadJob) -> None:
        """Remove the job's folder, then its history entry, and the entry only once the folder
        is gone: while it is not, the entry is what says where the job was."""
        client = self._client_for()
        if client is None:
            return
        try:
            root = next((c.dest_dir for c in client.categories() if c.name == job.category), None)
        except DownloadClientError as exc:
            logger.warning("download categories not read: %s", exc)
            return
        if root is None or job.output_path is None:
            logger.warning("the folder of an imported download was not removed: no category folder")
            return
        folder = cleanup.remove_job_folder(job.output_path, category_root=root, mapper=self._mapper)
        if folder.outcome not in (cleanup.Outcome.REMOVED, cleanup.Outcome.ALREADY_GONE):
            logger.warning(
                "the folder of an imported download was kept, and so was its history entry: %s",
                folder.detail,
            )
            return
        done = cleanup.remove_history(client, job, recorded=True)
        if done.outcome is cleanup.Outcome.FAILED:
            logger.warning("the history entry of an imported download was kept: %s", done.detail)


def _by_tracking(jobs: list[DownloadJob]) -> dict[str, DownloadJob]:
    return {j.tracking_id: j for j in jobs if j.tracking_id is not None}
