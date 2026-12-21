"""Keeping each tracked series' and movie's metadata current.

``refresh_title`` reads one title's sources (TMDB, then TVmaze, XEM and the anime list where the
title needs them) and writes the answer in one short transaction. The reading is all done before
the write, so a slow or stuck source never holds the database. ``run_due_refreshes`` picks the
titles ``schedule`` says are due, oldest first and at most *limit* of them, and refreshes each in
turn; a ticker calls it. On a first run every title is due, so the cap is what keeps a pass short.

A source that fails is logged and the title is left as it was, with its refresh time untouched,
and tried again an hour later; a stored value is never cleared by a failed read. TMDB is the one
source a refresh cannot go without. TVmaze is optional: a refresh made without it cross-checks
nothing and leaves every flag as it is. XEM is read for an anime series when a client is set and
the series has a TVDB id; a failed read is a failed source like the others, since absolute numbers
settled on without it could differ from XEM's. With no XEM client, no TVDB id or no XEM mapping,
the refresh goes on and takes absolute numbers from TMDB's absolute group, the anime list or a
running count.

A series is always refreshed whole: ``refresh_episodes`` drops the episodes a list leaves out, so
a partial list (the current season only) would delete the rest.

A movie's release date is stored on its row at each refresh, and ``schedule.movie_due`` reads it
back, so it survives a restart. A movie with no stored date counts as announced, and is due once
its last refresh is twelve hours old.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata import schedule
from mediaman.domain.engine.metadata.anime_lists import AnimeEntry, AnimeLists
from mediaman.domain.engine.metadata.numbering import RefreshPlan, plan_refresh
from mediaman.domain.engine.metadata.tmdb import (
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbRateLimitedError,
)
from mediaman.domain.engine.metadata.tvmaze import (
    TvmazeClient,
    TvmazeError,
    TvmazeNotFoundError,
)
from mediaman.domain.engine.metadata.types import (
    AltTitle,
    EpisodeInfo,
    MovieInfo,
    SeasonInfo,
    SeriesInfo,
)
from mediaman.domain.engine.metadata.xem import XemClient, XemError
from mediaman.platform.db import write_transaction

logger = logging.getLogger(__name__)

#: After a failed refresh a title is left alone this long.
RETRY_AFTER = timedelta(hours=1)
#: A title refreshed within this long is not picked again, however the schedule reads.
MIN_GAP = timedelta(hours=1)
_RATE_LIMIT_PAUSE = timedelta(minutes=15)
_AUTH_PAUSE = timedelta(hours=1)
#: Most per-episode TVDB id reads one frozen series' refresh makes; the rest wait for the next.
_TVDB_LOOKUPS = 40
#: TMDB's code for an absolute-order episode group.
_ABSOLUTE_GROUP = 2
#: Episodes older than this are not read for the schedule, which looks 30 days back at most.
_EPISODE_WINDOW = timedelta(days=31)

_KINDS = {"series": "engine_series", "tv": "engine_series", "movie": "engine_movies"}


@dataclass
class RefreshSources:
    """The clients a refresh reads, and what a pass remembers between titles.

    *tmdb* is needed for any refresh; the others are used when given. *anime* is read from
    disk only: fetching its list is a separate job.
    """

    tmdb: TmdbMetadataClient | None
    tvmaze: TvmazeClient | None = None
    xem: XemClient | None = None
    anime: AnimeLists | None = None
    #: No title is refreshed before this (TMDB refused us, or told us to slow down).
    paused_until: datetime | None = None
    #: Titles whose last refresh failed, with when they may be tried again.
    retry_at: dict[tuple[str, int], datetime] = field(default_factory=dict)


def _when(now: datetime | str) -> datetime:
    at = datetime.fromisoformat(now) if isinstance(now, str) else now
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _kind(kind: str) -> str:
    if kind not in _KINDS:
        raise ValueError(f"unknown title kind: {kind!r}")
    return "series" if kind == "tv" else kind


def refresh_title(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    now: datetime | str,
    sources: RefreshSources,
) -> RefreshPlan | None:
    """Refresh one series (*kind* ``series``, or ``tv``) or movie from its sources.

    Returns the plan that was written: a series' numbering, or an empty plan for a movie.
    None when nothing was written: the title is gone, there is no TMDB client, or a source
    failed (logged, and the title is not picked by a due pass for an hour). Never raises
    for a source's failure.
    """
    kind = _kind(kind)
    at = _when(now)
    stamp = at.isoformat()
    row = conn.execute(f"SELECT * FROM {_KINDS[kind]} WHERE id = ?", (title_id,)).fetchone()
    if row is None:
        return None
    if sources.tmdb is None:
        logger.info("no TMDB client is set, so %s %d is not refreshed", kind, title_id)
        return None
    key = (kind, title_id)
    try:
        read = (
            _read_series(conn, row, sources)
            if kind == "series"
            else sources.tmdb.movie(row["tmdb_id"])
        )
    except TmdbAuthError:
        sources.paused_until = at + _AUTH_PAUSE
        _failed(sources, key, at, "TMDB refused the read token")
        return None
    except TmdbRateLimitedError as exc:
        sources.paused_until = at + (
            timedelta(seconds=exc.retry_after) if exc.retry_after else _RATE_LIMIT_PAUSE
        )
        _failed(sources, key, at, "TMDB's request limit is reached")
        return None
    except (TmdbError, TvmazeError, XemError, ValueError) as exc:
        _failed(sources, key, at, f"{type(exc).__name__}: {exc}")
        return None
    try:
        with write_transaction(conn):
            if isinstance(read, _Series):
                _write_series(conn, title_id, read, stamp)
            else:
                _write_movie(conn, title_id, read, stamp)
    except (sqlite3.Error, LookupError, ValueError) as exc:
        _failed(sources, key, at, f"the write failed ({type(exc).__name__}: {exc})")
        return None
    sources.retry_at.pop(key, None)
    if isinstance(read, _Series):
        return read.plan
    return RefreshPlan(episodes=(), disputes=())


def _failed(sources: RefreshSources, key: tuple[str, int], at: datetime, why: str) -> None:
    sources.retry_at[key] = at + RETRY_AFTER
    logger.warning("refresh of %s %d failed, will retry: %s", key[0], key[1], why)


def run_due_refreshes(
    conn: sqlite3.Connection,
    now: datetime | str,
    limit: int,
    sources: RefreshSources,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Refresh up to *limit* due titles, the longest unrefreshed first; how many were.

    Each title is read, then written in a transaction of its own, so no write is held while a
    source answers. The pass ends early when TMDB pauses it or *should_stop* says so.
    """
    at = _when(now)
    if limit < 1 or sources.tmdb is None or _paused(sources, at):
        return 0
    refreshed = 0
    for kind, title_id in _due(conn, at, limit, sources):
        if should_stop() or _paused(sources, at):
            break
        if refresh_title(conn, kind, title_id, at, sources) is not None:
            refreshed += 1
    return refreshed


def _paused(sources: RefreshSources, at: datetime) -> bool:
    return sources.paused_until is not None and at < sources.paused_until


def _due(
    conn: sqlite3.Connection, at: datetime, limit: int, sources: RefreshSources
) -> list[tuple[str, int]]:
    """The first *limit* due titles, never-refreshed first, then the longest ago."""
    found: list[tuple[str, str, int]] = []
    recent = _recent_episodes(conn, at)
    for row in conn.execute("SELECT id, last_refreshed_at, status FROM engine_series"):
        if _skip(sources, ("series", row["id"]), row["last_refreshed_at"], at):
            continue
        if schedule.series_due(
            row["last_refreshed_at"], row["status"], recent.get(row["id"], ()), at
        ):
            found.append((row["last_refreshed_at"] or "", "series", row["id"]))
    for row in conn.execute("SELECT id, last_refreshed_at, release_date FROM engine_movies"):
        if _skip(sources, ("movie", row["id"]), row["last_refreshed_at"], at):
            continue
        # The stored date is the home release, so the schedule reads it as the digital date.
        if schedule.movie_due(
            row["last_refreshed_at"],
            cinema_date=None,
            digital_date=row["release_date"],
            physical_date=None,
            now=at,
        ):
            found.append((row["last_refreshed_at"] or "", "movie", row["id"]))
    found.sort()
    return [(kind, title_id) for _, kind, title_id in found[:limit]]


def _skip(sources: RefreshSources, key: tuple[str, int], last: str | None, at: datetime) -> bool:
    """Whether a title is left alone this pass: it failed lately, or was refreshed just now."""
    retry = sources.retry_at.get(key)
    if retry is not None:
        if at < retry:
            return True
        del sources.retry_at[key]
    if last:
        try:
            return _when(last) > at - MIN_GAP
        except ValueError:
            return False
    return False


def _recent_episodes(conn: sqlite3.Connection, at: datetime) -> dict[int, list[dict[str, Any]]]:
    """Each series' episodes aired in the last month or later, which is all the schedule reads."""
    since = (at - _EPISODE_WINDOW).date().isoformat()
    found: dict[int, list[dict[str, Any]]] = {}
    for ep in conn.execute(
        "SELECT series_id, season_number, air_date_utc, title FROM engine_episodes"
        " WHERE air_date_utc >= ?",
        (since,),
    ):
        found.setdefault(ep["series_id"], []).append(dict(ep))
    return found


# --- Reading ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Series:
    info: SeriesInfo
    plan: RefreshPlan
    tvmaze_id: int | None


def _read_series(conn: sqlite3.Connection, row: sqlite3.Row, sources: RefreshSources) -> _Series:
    tmdb = sources.tmdb
    assert tmdb is not None
    info = tmdb.series(row["tmdb_id"])
    tvdb_id = info.tvdb_id or row["tvdb_id"]
    tvmaze_id, listing = _read_tvmaze(row, tvdb_id, info.imdb_id or row["imdb_id"], sources)
    anime = row["series_type"] == "anime"
    source = row["numbering_source"]
    group = (
        tmdb.episode_group(source.partition(":")[2]) if source.startswith("tmdb_group:") else None
    )
    xem: tuple[EpisodeInfo, ...] = ()
    if anime and sources.xem is not None and tvdb_id is not None:
        xem = sources.xem.mapping(tvdb_id)
    absolute_group = None
    if anime and not any(x.absolute_number for x in xem):
        for summary in tmdb.episode_groups(row["tmdb_id"]):
            if summary.type == _ABSOLUTE_GROUP and summary.episode_count:
                absolute_group = tmdb.episode_group(summary.id)
                break
    stored = store.list_episodes(conn, row["id"]) if source == "frozen" else ()
    tvdb_ids = _read_tvdb_ids(tmdb, row["tmdb_id"], info.seasons, stored) if stored else None
    plan = plan_refresh(
        info,
        source,
        series_type=row["series_type"],
        group=group,
        tvmaze=listing,
        xem=xem,
        absolute_group=absolute_group,
        stored=stored,
        tvdb_ids=tvdb_ids,
        anime_entries=_anime_entries(sources, row["tmdb_id"]) if anime else (),
    )
    return _Series(info, plan, tvmaze_id)


def _read_tvmaze(
    row: sqlite3.Row, tvdb_id: int | None, imdb_id: str | None, sources: RefreshSources
) -> tuple[int | None, tuple[SeasonInfo, ...] | None]:
    """TVmaze's id for the series and its seasons; None for what it does not have or cannot say."""
    tvmaze_id = row["tvmaze_id"]
    if sources.tvmaze is None:
        return tvmaze_id, None
    try:
        if tvmaze_id is None and tvdb_id is not None:
            tvmaze_id = sources.tvmaze.lookup(tvdb_id=tvdb_id).tvmaze_id
        elif tvmaze_id is None and imdb_id is not None:
            tvmaze_id = sources.tvmaze.lookup(imdb_id=imdb_id).tvmaze_id
        return tvmaze_id, None if tvmaze_id is None else sources.tvmaze.episodes(tvmaze_id)
    except TvmazeNotFoundError:
        return tvmaze_id, None
    except TvmazeError as exc:
        logger.warning("TVmaze could not be read for series %d: %s", row["id"], exc)
        return tvmaze_id, None


def _read_tvdb_ids(
    tmdb: TmdbMetadataClient,
    tmdb_id: int,
    seasons: tuple[SeasonInfo, ...],
    stored: list[sqlite3.Row],
) -> dict[tuple[int, int], int | None]:
    """The TVDB ids a frozen series' refresh needs: those of the episodes no stored row holds
    by TMDB id, a few at a time (each is a call). One left unread is only matched by title and
    air date, and is not added."""
    held = {r["tmdb_episode_id"] for r in stored if r["tmdb_episode_id"] is not None}
    wanted = [
        (e.season_number, e.episode_number)
        for s in seasons
        for e in s.episodes
        if e.tmdb_episode_id not in held and e.tvdb_episode_id is None
    ]
    return tmdb.tvdb_episode_ids(tmdb_id, wanted[:_TVDB_LOOKUPS])


def _anime_entries(sources: RefreshSources, tmdb_id: int) -> tuple[AnimeEntry, ...]:
    """The list's entries for the series by its TMDB id. A TVDB id is not used: one TVDB series
    can hold a sequel TMDB lists on its own, and the entry's offset puts that sequel's episodes
    past the first part's, which this refresh does not apply."""
    return () if sources.anime is None else sources.anime.lookup().for_tmdb(tmdb_id)


# --- Writing ---------------------------------------------------------------------------


def _write_series(conn: sqlite3.Connection, series_id: int, read: _Series, stamp: str) -> None:
    info = read.info
    if store.get_series(conn, series_id) is None:
        raise LookupError(f"no series {series_id}")
    store.refresh_episodes(conn, series_id, read.plan.episodes, stamp)
    conn.execute(
        "UPDATE engine_series SET status = COALESCE(?, status),"
        " tvdb_id = COALESCE(tvdb_id, ?), imdb_id = COALESCE(imdb_id, ?),"
        " tvmaze_id = COALESCE(?, tvmaze_id), year = COALESCE(year, ?),"
        " original_language = COALESCE(original_language, ?), last_refreshed_at = ?"
        " WHERE id = ?",
        (
            info.status,
            info.tvdb_id,
            info.imdb_id,
            read.tvmaze_id,
            info.year,
            info.original_language,
            stamp,
            series_id,
        ),
    )
    store.set_title_runtime(conn, "series", series_id, read.plan.runtime_minutes)
    _add_aliases(conn, "series", series_id, info.alt_titles)


def _release_date(info: MovieInfo) -> str | None:
    # The date the film can be had at home; the theatrical date only when TMDB has no other.
    return info.digital_date or info.physical_date or info.cinema_date


def _write_movie(conn: sqlite3.Connection, movie_id: int, info: MovieInfo, stamp: str) -> None:
    if store.get_movie(conn, movie_id) is None:
        raise LookupError(f"no movie {movie_id}")
    conn.execute(
        "UPDATE engine_movies SET imdb_id = COALESCE(imdb_id, ?), year = COALESCE(year, ?),"
        " original_language = COALESCE(original_language, ?), last_refreshed_at = ?,"
        " release_date = COALESCE(?, release_date) WHERE id = ?",
        (info.imdb_id, info.year, info.original_language, stamp, _release_date(info), movie_id),
    )
    store.set_title_runtime(conn, "movie", movie_id, info.runtime_minutes)
    _add_aliases(conn, "movie", movie_id, info.alt_titles)


def _add_aliases(
    conn: sqlite3.Connection, kind: str, title_id: int, alts: tuple[AltTitle, ...]
) -> None:
    for alt in alts:
        try:
            store.add_alias(conn, kind, title_id, alt.title, "tmdb", alt.season_number)
        except ValueError:
            continue  # a name with nothing to match on
