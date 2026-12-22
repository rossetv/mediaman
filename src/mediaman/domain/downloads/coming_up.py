"""Coming up: what Radarr's and Sonarr's calendars, or the engine's while it is on, expect out
over the next weeks, one line a title at its soonest. Only read, and held a while for
everybody, as a calendar changes by the day.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.base import ArrClient, ArrError
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, EpisodeRef, TitleKey
from mediaman.platform.http import SafeHTTPError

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
    #: The service's poster: Radarr's is TMDB's; Sonarr's is often another site's.
    poster: str = ""
    season: int | None = None
    episode: int | None = None


def _tmdb_id(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _poster(record: dict[str, Any]) -> str:
    for image in record.get("images") or []:
        if isinstance(image, dict) and image.get("coverType") == "poster":
            url = image.get("remoteUrl")
            return url if isinstance(url, str) else ""
    return ""


def _films(records: Iterable[object], start: date, end: date) -> list[Coming]:
    """Each film by the day it can be had at home, digitally or on disc; a cinema date is not
    one."""
    found = []
    for record in records:
        if not isinstance(record, dict) or record.get("hasFile"):
            continue
        tmdb_id, title = _tmdb_id(record.get("tmdbId")), record.get("title")
        days = sorted(
            str(record[key])[:10]
            for key in ("digitalRelease", "physicalRelease")
            if isinstance(record.get(key), str)
            and start.isoformat() <= str(record[key])[:10] <= end.isoformat()
        )
        if tmdb_id and isinstance(title, str) and days:
            found.append(Coming("movie", tmdb_id, title, days[0], _poster(record)))
    return found


def _episodes(records: Iterable[object]) -> list[Coming]:
    found = []
    for record in records:
        if not isinstance(record, dict) or record.get("hasFile"):
            continue
        series = record.get("series")
        aired = record.get("airDateUtc")
        if not isinstance(series, dict) or not isinstance(aired, str):
            continue
        tmdb_id, title = _tmdb_id(series.get("tmdbId")), series.get("title")
        season, number = record.get("seasonNumber"), record.get("episodeNumber")
        if tmdb_id and isinstance(title, str):
            found.append(
                Coming(
                    "tv",
                    tmdb_id,
                    title,
                    aired,
                    _poster(series),
                    season=season if isinstance(season, int) else None,
                    episode=number if isinstance(number, int) else None,
                )
            )
    return found


def _soonest(entries: Iterable[Coming]) -> list[Coming]:
    first: dict[tuple[str, int], Coming] = {}
    for entry in sorted(entries, key=lambda c: c.date):
        first.setdefault((entry.kind, entry.tmdb_id), entry)
    return list(first.values())


def _read(name: str, client: ArrClient | None, start: date, end: date) -> tuple[list[Any], bool]:
    """The calendar's records, and whether it answered; one not set up answers nothing."""
    if client is None:
        return [], True
    try:
        return client.get_calendar(start.isoformat(), end.isoformat()), True
    except (SafeHTTPError, requests.RequestException, ArrError):
        logger.warning("Failed to read the %s calendar", name, exc_info=True)
        return [], False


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
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable:
        found, ok = [], False
    else:
        if engine is not None:
            try:
                found, ok = _soonest(_from_engine(engine, today, end)), True
            except EngineError:
                logger.warning("Failed to read the download engine's calendar", exc_info=True)
                found, ok = [], False
        else:
            films, films_ok = _read("Radarr", build_radarr_from_db(conn, secret_key), today, end)
            shows, shows_ok = _read("Sonarr", build_sonarr_from_db(conn, secret_key), today, end)
            found, ok = (
                _soonest([*_films(films, today, end), *_episodes(shows)]),
                films_ok and shows_ok,
            )
    with _lock:
        _held = (today, now + (HOLD_S if ok else RETRY_S), found)
    return found


def _from_engine(engine: Engine, start: date, end: date) -> list[Coming]:
    """What the engine's calendar has from *start* to *end* that has no file yet. Its posters
    are TMDB's, which the page finds by the title's id."""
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
    """Drop the held answer: the next ask reads the calendars again."""
    global _held
    with _lock:
        _held = None
