"""Activity: what the server is busy with, for admins: the line, CPU and memory, by app, now
and over time. Plex and Docker are read with GET requests, NZBGet with its read-only JSON-RPC
methods; nothing is written anywhere but mediaman's own history table.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time

from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    GOES_ON,
    NO_ROOM,
    ROOM_GOES_ON,
    Engine,
    EngineError,
    EngineUnavailable,
    QueueStatus,
)
from mediaman.domain.library.activity import history
from mediaman.domain.library.activity.sampler import LIVE_EVERY, SAMPLER, Reading, Sampler
from mediaman.platform.db import is_scan_running
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

# The downloads listed under the line's Downloads row; the rest are counted.
_LISTED = 3


# The engine is read at most this often, however many tabs poll: a read costs a health check and
# a walk of the queue.
_ENGINE_READ_EVERY = 8.0
_engine_lock = threading.Lock()
# (the engine read, when, care lines, searches, titles searched for); None before the first read.
_Work = tuple[list[dict[str, object]], dict[str, int], list[dict[str, str]]]
_engine_read: tuple[object, float, _Work] | None = None
_engine_error = ""


def _read_engine(conn: sqlite3.Connection, engine: Engine) -> _Work:
    """The care lines, the searches counted by what is searched for, movies and shows, and the
    first few of those titles. A film not out yet is not searched for in vain, so is left out. A
    download that waits for room on its way (domain.downloads.space) needs nobody."""
    from mediaman.domain.downloads.queue.from_engine import not_out_yet
    from mediaman.domain.downloads.space import NO_ROOM_WORDS, Space
    from mediaman.domain.engine.failures import held_problems
    from mediaman.domain.eviction.incoming import notice_key

    # The queue says which held downloads need someone, so health's line for each is left out.
    held = set(held_problems(conn))
    health = engine.health()
    # What passes by itself needs nobody, as a folder still being checked does. Rows not moved
    # over wait, and only a person ends that.
    passing = {
        p.text
        for p in health.found
        if p.code in ("folder_checking", "nzbget_news_unproven")
        or (p.level == "wait" and p.code != "not_moved_over")
    }
    care: list[dict[str, object]] = [
        {"line": p, "needs_you": not (p in passing or p.endswith((GOES_ON, ROOM_GOES_ON)))}
        # A line that sends a person to a page leads there.
        | ({"to": "/?you=settings/files"} if "under Quality & Files" in p else {})
        for p in health.problems
        if p not in held
    ]
    space = Space(conn, engine, stored=True)
    disks = space.disk_lines()
    # Two disks can say the same; each line once.
    for said in dict.fromkeys(line._replace(key=None) for line in disks):
        entry = {"line": said.line, "why": said.why, "needs_you": said.needs_you}
        if said.to:
            entry["to"] = said.to
        if said.see_all:
            entry["more"] = [said.see_all, "/storage"]
        care.append(entry)
    asked = {line.key for line in disks if line.key and line.needs_you}
    searching: dict[str, set[int]] = {}
    named: dict[str, str] = {}  # the title of each search, by its ref
    queue = engine.queue()
    coming = not_out_yet(engine, queue, now_utc().date())
    for item in queue:
        if item.status is QueueStatus.SEARCHING:
            if item.key in coming:
                continue
            kind = "movies" if item.key.kind == "movie" else "shows"
            searching.setdefault(kind, set()).add(item.key.tmdb_id)
            named.setdefault(f"tmdb-{item.key.kind}-{item.key.tmdb_id}", item.title)
        elif item.status is QueueStatus.NEEDS_ATTENTION:
            why = item.attention
            if why == NO_ROOM:
                # A disk's line that asks an admin about this download has said it.
                if space.waits(item.key, item.title, item.ref) or notice_key(item.key) in asked:
                    continue
                why = NO_ROOM_WORDS
            line = f"{item.title} needs attention" + (f": {why}" if why else "")
            care.append({"line": line, "needs_you": True})
    titles = [{"ref": ref, "title": title} for ref, title in list(named.items())[:_LISTED]]
    return care, {k: len(v) for k, v in sorted(searching.items())}, titles


def _engine_work(conn: sqlite3.Connection, work: dict[str, object]) -> None:
    """Fill *work*'s care lines and searches from the engine.

    The searches are counted by what is searched for, movies and shows, the first few of them
    named. While the engine
    is off or starting, or cannot be read, the one care line says so. The engine is read once
    for every tab that polls within a few seconds; a read that fails is logged when its error
    changes, not at each poll.
    """
    global _engine_read, _engine_error
    care: list[dict[str, object]] = []
    try:
        engine = current.engine()
        with _engine_lock:
            now = time.monotonic()
            held = _engine_read
            if held is None or held[0] is not engine or now - held[1] >= _ENGINE_READ_EVERY:
                try:
                    read = _read_engine(conn, engine)
                except EngineUnavailable:
                    raise
                except EngineError as exc:
                    said = f"{type(exc).__name__}: {exc}"
                    if said != _engine_error:
                        _engine_error = said
                        logger.warning("activity.engine_unreadable", exc_info=True)
                    read = ([], {}, [])
                else:
                    _engine_error = ""
                held = _engine_read = (engine, now, read)
        lines, counts, titles = held[2]
        care = [dict(line) for line in lines]
        work["searching"] = dict(counts)
        work["searching_titles"] = list(titles)
    except EngineUnavailable as exc:
        care = [{"line": str(exc), "needs_you": False}]
    work["care"] = care


def _work(conn: sqlite3.Connection, *, engine: bool = True) -> dict[str, object]:
    """What mediaman itself is busy with, from the engine and its own tables; without *engine*
    it is not read, as that can ask NZBGet, and the care lines are None."""
    work: dict[str, object] = {
        "searching": {},
        "searching_titles": [],
        "scanning": False,
        "ai": None,
        "care": None,
    }
    try:
        if engine:
            _engine_work(conn, work)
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
    conn: sqlite3.Connection,
    reading: Reading,
    live: list[dict[str, object]],
    *,
    engine: bool = True,
) -> dict[str, object]:
    """Everything the Activity tab shows now: the newest point, the last minute, the
    downloads, who is watching and what mediaman is doing (``_work``)."""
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
                {"title": i.title, "state": i.state, "done": i.done, "size": i.size}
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
        "work": _work(conn, engine=engine),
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
