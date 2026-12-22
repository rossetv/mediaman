"""Activity: what the server is busy with, for admins: the line, CPU and memory, by app, now
and over time. Plex and Docker are read with GET requests, NZBGet with its read-only JSON-RPC
methods; nothing is written anywhere but mediaman's own history table.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, QueueStatus
from mediaman.domain.library.activity import history
from mediaman.domain.library.activity.sampler import LIVE_EVERY, SAMPLER, Reading, Sampler
from mediaman.platform.db import is_scan_running
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

# The downloads listed under the line's Downloads row; the rest are counted.
_LISTED = 3


# The engine is read at most this often, however many tabs poll: a read costs a health check and
# a walk of the queue.
_ENGINE_READ_EVERY = 8.0
_engine_lock = threading.Lock()
# (the engine read, when, care lines, searches); None before the first read.
_engine_read: tuple[object, float, list[dict[str, object]], dict[str, int]] | None = None
_engine_error = ""


def _read_engine(engine: Engine) -> tuple[list[dict[str, object]], dict[str, int]]:
    """The care lines and searches counted by what is searched for, movies and shows."""
    care: list[dict[str, object]] = [
        {"line": p, "needs_you": True, "by": None} for p in engine.health().problems
    ]
    searching: dict[str, set[int]] = {}
    for item in engine.queue():
        if item.status is QueueStatus.SEARCHING:
            kind = "movies" if item.key.kind == "movie" else "shows"
            searching.setdefault(kind, set()).add(item.key.tmdb_id)
        elif item.status is QueueStatus.NEEDS_ATTENTION:
            said = f"{item.title} needs attention" + (
                f": {item.attention}" if item.attention else ""
            )
            care.append({"line": said, "needs_you": True, "by": None})
    return care, {k: len(v) for k, v in sorted(searching.items())}


def _engine_work(work: dict[str, object]) -> None:
    """Fill *work*'s care lines, searches and downloads left for an admin from the engine.

    The searches are counted by what is searched for, movies and shows. While the engine
    starts, or cannot be read, the one care line says so. The engine is read once for every
    tab that polls within a few seconds; a read that fails is logged when its error changes,
    not at each poll.
    """
    global _engine_read, _engine_error
    care: list[dict[str, object]] = []
    try:
        engine = arr_or_engine.engine_or_none()
        if engine is None:
            return
        with _engine_lock:
            now = time.monotonic()
            held = _engine_read
            if held is None or held[0] is not engine or now - held[1] >= _ENGINE_READ_EVERY:
                try:
                    read = _read_engine(engine)
                except EngineUnavailable:
                    raise
                except EngineError as exc:
                    said = f"{type(exc).__name__}: {exc}"
                    if said != _engine_error:
                        _engine_error = said
                        logger.warning("activity.engine_unreadable", exc_info=True)
                    read = ([], {})
                else:
                    _engine_error = ""
                held = _engine_read = (engine, now, *read)
        care = [dict(line) for line in held[2]]
        work["searching"] = dict(held[3])
    except EngineUnavailable as exc:
        care = [{"line": str(exc), "needs_you": False, "by": None}]
    work["care"] = care


def _work(conn: sqlite3.Connection) -> dict[str, object]:
    """What mediaman itself is busy with, from its own tables."""
    from mediaman.domain.acquisition.self_care import care_lines

    work: dict[str, object] = {
        "searching": {},
        "fixing": 0,
        "scanning": False,
        "ai": None,
        "care": [],
    }
    try:
        if arr_or_engine.engine_on():
            _engine_work(work)
        else:
            work["care"] = care_lines(conn)
            searching: dict[str, set[str]] = {}
            for (key,) in conn.execute("SELECT key FROM arr_searching_since"):
                service, _, rest = str(key).partition(":")
                searching.setdefault(service, set()).add(rest.partition(":")[0])
            work["searching"] = {k: len(v) for k, v in sorted(searching.items())}
            # A download left for an admin, or given up on, is not being fixed.
            fixing = conn.execute(
                "SELECT fix_plan, next_try_at FROM arr_import_retries WHERE stuck_since IS NOT NULL"
                " AND stopped_at IS NULL AND COALESCE(fix_plan, 'replace') != ''"
                " ORDER BY next_try_at IS NULL, next_try_at"
            ).fetchall()
            work["fixing"] = len(fixing)
            if fixing:
                # What is done next, and when, of the one acted on soonest.
                at = parse_iso_utc(fixing[0][1]) if fixing[0][1] else None
                work["fix_next"] = {
                    "plan": fixing[0][0] or "replace",
                    "at": at.timestamp() if at else None,
                }
        work["scanning"] = is_scan_running(conn)
        row = conn.execute(
            "SELECT status, started_at FROM user_ai_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            started = parse_iso_utc(row[1])
            work["ai"] = {
                "running": row[0] == "running",
                "at": started.timestamp() if started else None,
            }
    except sqlite3.Error:
        logger.warning("activity.work_unreadable", exc_info=True)
    return work


def live_payload(
    conn: sqlite3.Connection, reading: Reading, live: list[dict[str, object]]
) -> dict[str, object]:
    """Everything the Activity tab shows now: the newest point, the last minute, the
    downloads, who is watching and what mediaman is doing."""
    nzb = reading.nzb
    downloads = None
    if nzb is not None:
        busy = sorted(
            nzb.items,
            key=lambda i: {"downloading": 0, "unpacking": 1, "repairing": 1, "finishing": 1}.get(
                i.state, 2
            ),
        )
        downloads = {
            "rate": nzb.rate,
            "left": nzb.left,
            "count": len(nzb.items),
            "items": [
                {"title": i.title, "state": i.state, "done": i.done, "size": i.size, "by": i.by}
                for i in busy[:_LISTED]
            ],
        }
    return {
        "at": reading.at,
        "every": LIVE_EVERY,
        "sources": reading.sources,
        "cores": reading.cores,
        "mem_total": reading.mem_total,
        "point": reading.point,
        "live": live,
        "since": history.since(conn),
        "downloads": downloads,
        "sessions": [
            {
                "user": s.user,
                "device": s.device,
                "kind": s.kind,
                "title": s.title,
                "transcode": s.transcode,
                "local": s.local,
                "rate": s.rate,
                "own": False,
            }
            for s in reading.sessions
        ]
        + [
            {
                "user": "",
                "device": "mediaman",
                "kind": "web",
                "title": title,
                "transcode": False,
                "local": True,
                "rate": 0,
                "own": True,
            }
            for title in reading.own
        ],
        "work": _work(conn),
    }


# How long after a request from the tab the history is still read every step.
WATCH_FOR = 120
_watched_until = 0.0


def watch(now: float | None = None) -> bool:
    """Note that someone has the tab open: the history is read every step until a couple of
    minutes after the last request. True when it was not watched until now."""
    global _watched_until
    at = time.time() if now is None else now
    was = at < _watched_until
    _watched_until = at + WATCH_FOR
    return not was


def sample_every(now: float | None = None) -> int:
    """Seconds between the readings kept in the history: a step while the tab is watched, else a
    minute, as nobody sees them come in."""
    at = time.time() if now is None else now
    return history.STEP if at < _watched_until else history.IDLE_STEP


def sample_and_store(conn: sqlite3.Connection, secret_key: str, sampler: Sampler = SAMPLER) -> None:
    """The scheduler's job: a reading kept in the history, as often as ``sample_every`` says."""
    reading = sampler.read(conn, secret_key, max_age=history.STEP / 3)
    history.store(conn, reading.point, reading.at)


__all__ = [
    "SAMPLER",
    "Sampler",
    "history",
    "live_payload",
    "sample_and_store",
    "sample_every",
    "watch",
]
