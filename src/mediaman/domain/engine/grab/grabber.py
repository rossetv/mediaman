"""Take a release: refuse it, or record the grab, fetch its NZB and hand it to the client.

Nothing goes out before the grab and its items are written, so two grabs can never cover
the same episode or movie, and a crash never loses one that was sent. A grab says it
replaces a file through its origin ``upgrade``.

When the download client gives no answer, the grab is looked for in the client's queue and
history before it is sent again: an add that got no answer may still have landed. A grab
the client could not take waits in state ``sending`` and is sent again every
``RESEND_INTERVAL_S`` by the resend thread, which ``start`` starts.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from mediaman.domain.engine import state
from mediaman.domain.engine.api import (
    EngineError,
    EngineUnavailable,
    Evicted,
    GrabRefused,
    RejectionKind,
    ReleaseGone,
)
from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    DownloadNoAnswerError,
    DownloadRefusedError,
)
from mediaman.domain.engine.decide.types import TitleContext, Unit, Verdict
from mediaman.domain.engine.grab.nzb_fetch import HostPacer, blocked_everywhere, fetch_first
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

MOVIE_CATEGORY = "mm-movies"
TV_CATEGORY = "mm-tv"
ANIME_CATEGORY = "mm-anime"

#: The download client's priority for a grab a person pressed for.
PRESS_PRIORITY = 100
#: For a new episode the RSS feed brought.
NEW_EPISODE_PRIORITY = 50
#: For a retry of a failed download: ahead of the backlog, behind what is new.
RETRY_PRIORITY = 0
#: For upgrades and the backlog.
LOW_PRIORITY = -50

RESEND_INTERVAL_S = 30.0


@dataclass(frozen=True)
class _Waiting:
    """A grab whose NZB is fetched and not yet in the client."""

    grab_id: int
    tracking_id: str
    name: str
    category: str
    priority: int
    nzb: bytes = field(repr=False)


class Grabber:
    def __init__(
        self,
        client: DownloadClient,
        indexers: Mapping[int, IndexerSlot],
        status: IndexerStatusService,
        *,
        connect: Callable[[], sqlite3.Connection] = get_db,
        pacer: HostPacer | None = None,
        clock: Callable[[], datetime] = now_utc,
        resend_interval: float = RESEND_INTERVAL_S,
    ) -> None:
        self._client = client
        self._indexers = indexers
        self._status = status
        # Called on the thread that uses it: get_db gives each thread its own connection.
        self._connect = connect
        self._pacer = pacer or HostPacer()
        self._clock = clock
        self._resend_interval = resend_interval
        self._waiting: dict[int, _Waiting] = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(
            target=self._resend_loop, name="engine-grab-resend", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        self._stopping.set()
        if self._thread.is_alive():
            self._thread.join(timeout)

    def grab(
        self,
        verdict: Verdict,
        ctx: TitleContext,
        *,
        origin: str,
        replace_existing: bool = False,
        requested_by: int | None = None,
    ) -> str:
        """Take the verdict's release for the title of *ctx* and return the grab's ref.

        *origin* is why it is taken: ``press``, ``rss``, ``backlog``, ``retry``, or
        ``upgrade`` (which needs *replace_existing*). With *replace_existing* it is stored
        as ``upgrade``, and a release whose rejections are all ``EXISTING_FILE`` is taken.
        A grab the client could not take yet is returned too: it waits for the client.
        Raises ``Evicted``, ``GrabRefused``, ``ReleaseGone`` and ``EngineUnavailable``.
        """
        if origin == "upgrade" and not replace_existing:
            raise ValueError("an upgrade grab replaces a file: pass replace_existing")
        candidate = verdict.candidate
        unit = ctx.unit
        slots = candidate.episode_ids if unit.kind == "tv" else (unit.title_id,)
        conn = self._connect()
        if ctx.evicted.intersection(slots) or _evicted(conn, unit, slots):
            raise Evicted(f"{candidate.name}: part of what it holds was evicted")
        if not all(
            replace_existing and r.kind is RejectionKind.EXISTING_FILE for r in verdict.rejections
        ):
            raise GrabRefused("; ".join(r.text for r in verdict.rejections))

        if blocked_everywhere(candidate, self._indexers, self._status):
            raise EngineUnavailable(
                f"{candidate.name}: every indexer that offers it is backing off or over its"
                " daily grab limit"
            )

        priority = _priority(origin, replace_existing=replace_existing)
        tracking_id = uuid.uuid4().hex
        quality, revision = candidate.quality, candidate.revision
        try:
            grab_id = state.begin_grab(
                conn,
                tracking_id=tracking_id,
                kind=unit.kind,
                title_id=unit.title_id,
                release_title=candidate.name,
                origin="upgrade" if replace_existing else origin,
                now=self._now(),
                episode_ids=candidate.episode_ids if unit.kind == "tv" else (),
                movie_id=unit.title_id if unit.kind == "movie" else None,
                guid=candidate.guid,
                indexer_id=candidate.indexer_id,
                size_bytes=candidate.size_bytes or None,
                quality_source=quality.source.name.lower(),
                quality_resolution=quality.resolution,
                quality_modifier=quality.modifier.name.lower(),
                quality_name=quality.name,
                revision_version=revision.version,
                revision_real=min(revision.real, 1),
                priority=priority,
                requested_by=requested_by,
            )
        except state.GrabRefused as exc:
            raise GrabRefused(f"{candidate.name}: a download already covers it") from exc

        try:
            fetched = fetch_first(candidate, self._indexers, self._status, self._pacer)
        except Exception as exc:
            # A link may sit in an error this module did not raise, so only ours are kept.
            error = str(exc) if isinstance(exc, EngineError) else type(exc).__name__
            self._fail(conn, grab_id, error, our_fault=not isinstance(exc, ReleaseGone))
            raise

        waiting = _Waiting(
            grab_id,
            tracking_id,
            fetched.candidate.name,
            _category(ctx),
            priority,
            fetched.nzb,
        )
        if not self._hand_over(conn, waiting, look_first=False):
            raise GrabRefused(f"{candidate.name}: the download client refused it")
        return tracking_id

    def resend_waiting(self) -> None:
        """Hand each waiting grab to the client, unless the client already has it or the
        grab has moved on; one that still cannot go waits for the next round."""
        with self._lock:
            waiting = list(self._waiting.values())
        if not waiting:
            return
        conn = self._connect()
        for w in waiting:
            row = state.get_grab(conn, w.grab_id)
            if row is None or row["state"] != "sending":
                self._forget(w)
                continue
            self._hand_over(conn, w, look_first=True)

    def _hand_over(self, conn: sqlite3.Connection, w: _Waiting, *, look_first: bool) -> bool:
        """Give the NZB to the client; False when the client refused it (the grab is failed
        then). One the client could not take waits."""
        try:
            job = self._find(w.tracking_id) if look_first else None
            if job is not None:
                job_id = job.client_id
            else:
                try:
                    job_id = self._client.add_nzb(
                        w.nzb, w.name, w.category, w.priority, w.tracking_id
                    )
                except DownloadNoAnswerError:
                    job = self._find(w.tracking_id)
                    if job is None:
                        raise
                    job_id = job.client_id
        except DownloadRefusedError:
            self._forget(w)
            self._fail(conn, w.grab_id, "the download client refused it", our_fault=False)
            return False
        except DownloadClientError as exc:
            with self._lock:
                self._waiting[w.grab_id] = w
            logger.warning("%s waits for the download client: %s", w.name, type(exc).__name__)
            return True
        self._forget(w)
        state.set_grab_state(conn, w.grab_id, "queued", self._now(), client_job_id=job_id)
        return True

    def _find(self, tracking_id: str) -> DownloadJob | None:
        """The client's job for the grab, in its queue or history; raises
        ``DownloadClientError`` when the client cannot tell."""
        for job in (*self._client.queue(), *self._client.history()):
            if job.tracking_id == tracking_id:
                return job
        return None

    def _forget(self, w: _Waiting) -> None:
        with self._lock:
            self._waiting.pop(w.grab_id, None)

    def _fail(self, conn: sqlite3.Connection, grab_id: int, error: str, *, our_fault: bool) -> None:
        state.set_grab_state(conn, grab_id, "failed", self._now(), error=error, our_fault=our_fault)

    def _now(self) -> str:
        return self._clock().isoformat()

    def _resend_loop(self) -> None:
        while not self._stopping.wait(self._resend_interval):
            try:
                self.resend_waiting()
            except Exception:
                logger.exception("sending waiting grabs again failed")


def _priority(origin: str, *, replace_existing: bool) -> int:
    if origin == "press":
        return PRESS_PRIORITY
    if origin == "retry":
        return RETRY_PRIORITY
    if origin == "rss" and not replace_existing:
        return NEW_EPISODE_PRIORITY
    return LOW_PRIORITY


def _category(ctx: TitleContext) -> str:
    if ctx.unit.kind == "movie":
        return MOVIE_CATEGORY
    return ANIME_CATEGORY if ctx.series_type == "anime" else TV_CATEGORY


def _evicted(conn: sqlite3.Connection, unit: Unit, slots: tuple[int, ...]) -> bool:
    """Whether the store has any of *slots* evicted now, whatever the context was told."""
    if unit.kind == "movie":
        row = conn.execute(
            "SELECT 1 FROM engine_movies WHERE id = ? AND evicted_at IS NOT NULL", (unit.title_id,)
        ).fetchone()
        return row is not None
    if not slots:
        return False
    marks = ", ".join("?" * len(slots))
    row = conn.execute(
        "SELECT 1 FROM engine_episodes e JOIN engine_seasons n"
        " ON n.series_id = e.series_id AND n.season_number = e.season_number"
        f" WHERE e.id IN ({marks}) AND n.evicted_at IS NOT NULL LIMIT 1",
        slots,
    ).fetchone()
    return row is not None
