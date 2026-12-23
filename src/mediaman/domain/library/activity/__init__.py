"""Activity: what the server is busy with, for admins: the line, CPU and memory, by app, now
and over time. Plex and Docker are read with GET requests, NZBGet with its read-only JSON-RPC
methods; nothing is written anywhere but mediaman's own history table.
"""

from __future__ import annotations

import sqlite3
import time

from mediaman.domain.library.activity import history, measures, needs
from mediaman.domain.library.activity.sampler import LIVE_EVERY, SAMPLER, Reading, Sampler

# The readings the calm line under each measure is taken over, so it does not flip with each.
_CALM = 5


def live_payload(
    conn: sqlite3.Connection,
    secret_key: str,
    reading: Reading,
    live: list[dict[str, object]],
    *,
    known: bool = False,
) -> dict[str, object]:
    """Everything the Activity tab shows now: the newest point, the last minute, who is watching,
    and what needs an admin or goes on (``needs.say``). With *known* that last is None, not yet
    asked: it can wait on NZBGet or a disk."""
    mem_total = reading.mem_total
    sessions: list[dict[str, object]] = [
        {
            "user": s.user,
            "device": s.device,
            "kind": s.kind,
            "title": s.title,
            "transcode": s.transcode,
            "paused": s.paused,
            "local": s.local,
            "rate": s.rate,
            "own": False,
        }
        for s in reading.sessions
    ] + [
        {
            "user": "",
            "device": "mediaman",
            "kind": "web",
            "title": title,
            "transcode": False,
            "paused": False,
            "local": True,
            "rate": 0,
            "own": True,
        }
        for title, _ in reading.own
    ]
    why = None
    said: dict[str, object] = dict.fromkeys(("needs", "now", "verdict", "settings"))
    if not known:
        converting = sum(s.transcode and not s.paused for s in reading.sessions)
        calm = measures.measured(history.average((live or [reading.point])[-_CALM:]), mem_total)
        # What has stopped answering is named at once, not once its older readings are past.
        for measure, parts in measures.measured(reading.point, mem_total).items():
            if parts["total"] is None:
                calm[measure] = parts
        why = measures.said(calm, sources=reading.sources, converting=converting)
        said = needs.say(
            conn,
            secret_key,
            sources=reading.sources,
            rate=reading.point.get("dl"),
            watching=len(sessions),
        )

    def shown(point: dict[str, object]) -> dict[str, object]:
        return measures.told(point, mem_total)

    return {
        "at": reading.at,
        "every": LIVE_EVERY,
        "sources": reading.sources,
        "cores": reading.cores,
        "mem_total": mem_total,
        "point": shown(reading.point),
        "live": [shown(point) for point in live],
        "why": why,
        "since": history.since(conn),
        "sessions": sessions,
        **said,
    }


def nzbget_changed() -> None:
    """NZBGet was just asked to try again or resumed: the next look at Activity asks anew."""
    SAMPLER.ask_again("nzbget")
    needs.forget()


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
    "measures",
    "nzbget_changed",
    "sample_and_store",
    "sample_every",
    "watch",
]
