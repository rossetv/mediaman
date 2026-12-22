"""Whether a title could be downloaded again, asked of Radarr or Sonarr before it is evicted,
or of the download engine when it is on.

A title that cannot be found again is not evicted while "Only evict what can be downloaded
again" is on. The answer is kept in ``copy_checks``: ``found``, and where it is not, a
``reason`` of ``none_found``, ``hand_picked``, ``not_in_arr``, ``not_tracked`` (the engine
does not track it) or ``error``. While the engine is not running yet nothing is answered, so
an unknown is never kept. Each search of
the indexers is slow and counts against their limits, so the front of each line is checked
ahead of time, a little at a time, and the title is asked again at the moment it is evicted.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition._transport import ArrError
from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.build import (
    arr_key_unreadable,
    build_radarr_from_db,
    build_sonarr_from_db,
)
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.media_actions.releases import _copy, _takeable
from mediaman.domain.media_actions.swap import UNDER_WAY
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

Reason = Literal["none_found", "hand_picked", "not_in_arr", "not_tracked", "error"]

#: Titles checked ahead, from the front of each line.
AHEAD_PER_LINE = 5
#: Seconds between two searches of the indexers, across the process.
SEARCH_EVERY = 20.0
#: How long an answer holds before the title is asked again.
KEPT_FOR = timedelta(days=7)


def is_fresh(checked_at: datetime, now: datetime) -> bool:
    """Whether an answer given at ``checked_at`` is younger than ``KEPT_FOR``."""
    return now - checked_at < KEPT_FOR


_FAILURES = (SafeHTTPError, requests.RequestException, ArrError, ValueError)

#: When the last search began, by the pace's clock.
_last_search: float | None = None
_pace = threading.Lock()


@dataclass(frozen=True)
class CopyResult:
    found: bool
    reason: Reason | None = None


@dataclass(frozen=True)
class _Title:
    id: str
    movie: bool
    radarr_id: int | None
    sonarr_id: int | None
    season_number: int | None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    file_path: str | None = None


def _title(conn: sqlite3.Connection, media_item_id: str) -> _Title | None:
    row = conn.execute(
        "SELECT id, media_type, radarr_id, sonarr_id, season_number, tmdb_id, tvdb_id, file_path"
        " FROM media_items WHERE id = ?",
        (media_item_id,),
    ).fetchone()
    if row is None:
        return None
    return _Title(
        row["id"],
        row["media_type"] == "movie",
        row["radarr_id"],
        row["sonarr_id"],
        row["season_number"],
        row["tmdb_id"],
        row["tvdb_id"],
        row["file_path"],
    )


def _engine_key(engine: Engine, title: _Title) -> TitleKey | None:
    """The engine's key of *title*; None when the engine does not track it."""
    if not title.movie and title.season_number is None:
        return None
    found = engine.title_for(
        "movie" if title.movie else "tv",
        tmdb_id=title.tmdb_id,
        tvdb_id=title.tvdb_id,
        path=title.file_path,
    )
    return found.key if found is not None else None


def hand_picked_ids(conn: sqlite3.Connection) -> set[str]:
    """The titles that hold a copy someone asked for: one swapped in or on its way, or one of
    another language that is not given up on. Such a file is not one a search would find."""
    marks = ",".join("?" * len(UNDER_WAY))
    # rationale: only "?" placeholders are interpolated; every value is bound
    ids = {
        r[0]
        for r in conn.execute(
            f"SELECT media_id FROM title_swaps WHERE done_count > 0 OR step IN ({marks})",  # nosec B608
            UNDER_WAY,
        )
    }
    for r in conn.execute(
        "SELECT rating_key, season_key FROM language_copies WHERE state != 'gone'"
    ):
        ids.update(k for k in (r[0], r[1]) if k)
    return ids


def lacks_arr_ids(
    movie: bool, radarr_id: int | None, sonarr_id: int | None, season_number: int | None
) -> bool:
    """Whether Radarr or Sonarr cannot be asked for the title: an id it is known by is missing."""
    ids = (radarr_id,) if movie else (sonarr_id, season_number)
    return any(i is None for i in ids)


def _client(conn: sqlite3.Connection, title: _Title, secret_key: str) -> ArrClient | None:
    return (build_radarr_from_db if title.movie else build_sonarr_from_db)(conn, secret_key)


def _can_be_found(client: ArrClient, title: _Title) -> bool:
    if title.movie:
        assert title.radarr_id is not None
        releases = client.find_releases(movieId=title.radarr_id)
    else:
        assert title.sonarr_id is not None
        assert title.season_number is not None
        releases = client.find_releases(seriesId=title.sonarr_id, seasonNumber=title.season_number)
    return any(_takeable(r) and _copy(r) is not None for r in releases)


def _save(conn: sqlite3.Connection, media_item_id: str, result: CopyResult, now: datetime) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO copy_checks (media_item_id, checked_at, found, reason)"
            " VALUES (?, ?, ?, ?)",
            (media_item_id, now.isoformat(), int(result.found), result.reason),
        )


def _without_search(
    conn: sqlite3.Connection, media_item_id: str
) -> tuple[CopyResult | None, _Title | None]:
    """The answer where none is needed from the indexers, else the title to search for."""
    title = _title(conn, media_item_id)
    if title is None:
        return CopyResult(False, "not_in_arr"), None
    if media_item_id in hand_picked_ids(conn):
        return CopyResult(False, "hand_picked"), None
    if not arr_or_engine.engine_on() and lacks_arr_ids(
        title.movie, title.radarr_id, title.sonarr_id, title.season_number
    ):
        return CopyResult(False, "not_in_arr"), None
    return None, title


def stale_misses(conn: sqlite3.Connection, now: datetime) -> set[str]:
    """The titles whose last search found no copy over ``KEPT_FOR`` ago: they stay not
    reclaimable until searched again, so they are checked ahead with the evictable ones."""
    return {
        r["media_item_id"]
        for r in conn.execute(
            "SELECT media_item_id, checked_at FROM copy_checks"
            " WHERE found = 0 AND reason = 'none_found'"
        )
        if (at := parse_iso_utc(r["checked_at"])) is None or not is_fresh(at, now)
    }


def _take_slot(clock: Callable[[], float]) -> float:
    """Take the next place for a search if the pace allows it: 0.0 once taken, else the
    seconds to wait. The place is taken as the search begins, so a search that runs long still
    holds the pace for the others."""
    global _last_search
    with _pace:
        now = clock()
        wait = 0.0 if _last_search is None else SEARCH_EVERY - (now - _last_search)
        if wait <= 0:
            _last_search = now
            return 0.0
        return wait


def _search(
    conn: sqlite3.Connection,
    title: _Title,
    secret_key: str,
    wait_for_slot: Callable[[], bool],
) -> CopyResult | None:
    """Search for the title once ``wait_for_slot`` allows; None where it does not, or where
    the download engine is not running yet."""
    if arr_or_engine.engine_on():
        return _ask_engine(title, wait_for_slot)
    client = _client(conn, title, secret_key)
    if client is None:
        service = "radarr" if title.movie else "sonarr"
        # A key saved but unreadable is a service that is set up, to be tried again.
        unreadable = arr_key_unreadable(conn, service, secret_key)
        return CopyResult(False, "error" if unreadable else "not_in_arr")
    if not wait_for_slot():
        return None
    try:
        found = _can_be_found(client, title)
    except SafeHTTPError as exc:
        if exc.status_code == 404:
            return CopyResult(False, "not_in_arr")
        logger.warning("copies: the copy search failed for %s", title.id, exc_info=True)
        return CopyResult(False, "error")
    except _FAILURES:
        logger.warning("copies: the copy search failed for %s", title.id, exc_info=True)
        return CopyResult(False, "error")
    return CopyResult(True) if found else CopyResult(False, "none_found")


def _ask_engine(title: _Title, wait_for_slot: Callable[[], bool]) -> CopyResult | None:
    try:
        engine = arr_or_engine.engine_or_none()
        assert engine is not None
        key = _engine_key(engine, title)
        if key is None:
            return CopyResult(False, "not_tracked")
        if not wait_for_slot():
            return None
        found = engine.can_redownload(key, None if title.movie else title.season_number)
    except EngineUnavailable:
        return None
    except UnknownTitle:
        return CopyResult(False, "not_tracked")
    except (EngineError, ValueError):
        logger.warning("copies: the engine could not check a copy of %s", title.id, exc_info=True)
        return CopyResult(False, "error")
    return CopyResult(True) if found else CopyResult(False, "none_found")


def check_now(
    conn: sqlite3.Connection,
    media_item_id: str,
    *,
    secret_key: str,
    now: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> CopyResult:
    """Ask afresh, at the moment of eviction, whether the title could be downloaded again.

    The stored answer is not read. A hand-picked title, or one Radarr or Sonarr (or the
    download engine) do not know, is answered without a search; an error counts as not found,
    and so does a download engine not running yet, without keeping that answer. A search waits for its place
    in the pace, so a pass that evicts many titles does not search for them all at once. With
    the setting off nothing is asked and nothing is written: the title counts as found.
    """
    if not read_eviction_config(conn).evict_only_recoverable:
        return CopyResult(True)

    def wait_for_slot() -> bool:
        while (wait := _take_slot(clock)) > 0:
            sleep(wait)
        return True

    result, title = _without_search(conn, media_item_id)
    if result is None:
        assert title is not None
        result = _search(conn, title, secret_key, wait_for_slot)
        if result is None:
            return CopyResult(False, "error")
    _save(conn, media_item_id, result, now or now_utc())
    return result


def _due(
    conn: sqlite3.Connection, line: Iterable[str], now: datetime
) -> list[tuple[bool, int, str]]:
    """The titles at the front of a line with no answer kept, one older than ``KEPT_FOR``, or
    one still answered without a search, or not tracked by the download engine (so it is asked
    again on every pass), as (last try failed, place in the line, id). An answer a search gave,
    a 404 included, holds its week."""
    due = []
    for place, media_item_id in enumerate(list(dict.fromkeys(line))[:AHEAD_PER_LINE]):
        row = conn.execute(
            "SELECT checked_at, reason FROM copy_checks WHERE media_item_id = ?", (media_item_id,)
        ).fetchone()
        checked = parse_iso_utc(row["checked_at"]) if row else None
        failed = bool(row) and row["reason"] == "error"
        again = bool(row) and (
            row["reason"] == "not_tracked" or _without_search(conn, media_item_id)[0] is not None
        )
        if checked is None or failed or again or not is_fresh(checked, now):
            due.append((failed, place, media_item_id))
    return due


def check_ahead(
    conn: sqlite3.Connection,
    lines: Iterable[Iterable[str]],
    *,
    secret_key: str,
    now: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, CopyResult]:
    """Check the first ``AHEAD_PER_LINE`` titles of each line (media item ids, the one to evict
    first leading) that have no fresh answer, and keep what is found out in ``copy_checks``.

    The titles nearest the front of any line go first, those whose last try failed last, so
    that a service that is down does not hold up the rest. A title answered without a search is
    checked whatever the pace; searches are at least ``SEARCH_EVERY`` seconds apart across the
    process, and a title that needs one the pace does not allow is left for the next call. With
    the setting off nothing is checked. Answers older than ``KEPT_FOR`` and those of titles no
    longer in the library are dropped. Returns the answers made by this call.
    """
    if not read_eviction_config(conn).evict_only_recoverable:
        return {}
    now = now or now_utc()
    with conn:
        conn.execute(
            "DELETE FROM copy_checks WHERE (checked_at <= ? AND reason IS NOT 'none_found')"
            " OR media_item_id NOT IN (SELECT id FROM media_items)",
            ((now - KEPT_FOR).isoformat(),),
        )
    due = sorted(d for line in lines for d in _due(conn, line, now))
    answered: dict[str, CopyResult] = {}
    for _, _, media_item_id in due:
        if media_item_id in answered:
            continue
        result, title = _without_search(conn, media_item_id)
        if result is None:
            assert title is not None
            result = _search(conn, title, secret_key, lambda: _take_slot(clock) == 0.0)
            if result is None:
                continue
        _save(conn, media_item_id, result, now)
        answered[media_item_id] = result
    return answered
