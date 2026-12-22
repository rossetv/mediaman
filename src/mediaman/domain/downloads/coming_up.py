"""Coming up: what the engine's calendar expects out over the next weeks, one line a title at
its soonest. Only read, and held a while for everybody, as a calendar changes by the day.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, EpisodeRef, TitleKey

logger = logging.getLogger(__name__)

DAYS = 60
HOLD_S = 15 * 60
# A calendar that did not answer is asked again this soon.
RETRY_S = 60


@dataclass(frozen=True, slots=True)
class Coming:
    kind: Literal["movie", "tv"]
    tmdb_id: int
    title: str
    #: A film's day ("2026-12-04"), or the instant an episode airs.
    date: str
    season: int | None = None
    episode: int | None = None


def _soonest(entries: Iterable[Coming]) -> list[Coming]:
    first: dict[tuple[str, int], Coming] = {}
    for entry in sorted(entries, key=lambda c: c.date):
        first.setdefault((entry.kind, entry.tmdb_id), entry)
    return list(first.values())


_lock = threading.Lock()
_held: tuple[date, float, list[Coming]] | None = None


def soon(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    today: date,
    clock: Callable[[], float] = time.monotonic,
) -> list[Coming]:
    """What is expected out from *today* on, soonest first: the last answer while it is held."""
    global _held
    now = clock()
    with _lock:
        if _held is not None and _held[0] == today and now < _held[1]:
            return _held[2]
    end = today + timedelta(days=DAYS)
    try:
        found, ok = _soonest(_from_engine(current.engine(), today, end)), True
    except EngineUnavailable:
        found, ok = [], False
    except EngineError:
        logger.warning("Failed to read the download engine's calendar", exc_info=True)
        found, ok = [], False
    with _lock:
        _held = (today, now + (HOLD_S if ok else RETRY_S), found)
    return found


def _from_engine(engine: Engine, start: date, end: date) -> list[Coming]:
    """What the engine's calendar has from *start* to *end* that has no file yet. It keeps no
    pictures: the page finds a poster by the title's id."""
    entries = engine.calendar(start, end)
    have: dict[TitleKey, frozenset[EpisodeRef | None]] = {}
    for key in {entry.key for entry in entries}:
        try:
            files = engine.files_of(key)
        except EngineError:
            files = ()
        have[key] = frozenset(e for f in files for e in (f.episodes or (None,)))
    return [
        Coming(
            entry.key.kind,
            entry.key.tmdb_id,
            entry.title,
            entry.date.isoformat(),
            season=entry.episode.season if entry.episode else None,
            episode=entry.episode.number if entry.episode else None,
        )
        for entry in entries
        if entry.episode not in have[entry.key]
    ]


def forget() -> None:
    """Drop the held answer: the next ask reads the calendar again."""
    global _held
    with _lock:
        _held = None
