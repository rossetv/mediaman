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
the series has a TVDB id. With no XEM mapping, absolute numbers come from TMDB's absolute group,
the anime list or a running count. While XEM fails, and unless it last had no mapping for the
series, it is the one to number it, so nothing is given a number that would stay: a frozen series
takes no new episode, another gets no absolute or scene number written over or in, and both are
refreshed again in an hour. XEM's scene names, for every series at once, are read once a day and
kept as aliases.

A show tracked as any other, that is an anime by the one rule for all (``series_type_of``), becomes
one with a refresh that proves each of its files still the episode it is held as when read so
(``anime_fit``), and that puts no episode in doubt; else it stays as it is, with none of XEM's
numbers, and the next refresh looks again. One that may be an anime is looked at within hours, and
again after as many while only a source that is silent or a download holds it up. Only its type and
the numbers it lacked change: what is wanted, its files and its folder stay.

A series is always refreshed whole: ``refresh_episodes`` drops the episodes a list leaves out, so
a partial list (the current season only) would delete the rest.

A title takes TMDB's name when TMDB renames it, and keeps the old one as an alias; no folder or
file is renamed. A series moved in with its numbering (``frozen``) carries another source's name,
which is kept until TMDB's own name changes.

What a refresh must remember and has no column for is kept in ``engine_meta``.

A movie's release date is stored on its row at each refresh, and ``schedule.movie_due`` reads it
back, so it survives a restart. A movie with no stored date counts as announced, and is due once
its last refresh is twelve hours old. One whose stored date may be only the cinema date is due
once a day for a year after it, until a home release date is known.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from mediaman.domain.engine.config_store import get_library_settings, list_library_settings
from mediaman.domain.engine.decide.whose import Show, Told, film_name_of, name_of, plain_name
from mediaman.domain.engine.library import anime_fit, namesakes, store
from mediaman.domain.engine.metadata import schedule
from mediaman.domain.engine.metadata.anime_lists import AnimeEntry, AnimeLists
from mediaman.domain.engine.metadata.numbering import RefreshPlan, plan_refresh
from mediaman.domain.engine.metadata.tmdb import (
    NamedTitle,
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbRateLimitedError,
    TmdbUnreachableError,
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
from mediaman.domain.engine.release.series_type import library_type, series_type_of
from mediaman.platform.db import write_transaction

logger = logging.getLogger(__name__)

#: After a failed refresh a title is left alone this long.
RETRY_AFTER = timedelta(hours=1)
#: A title refreshed within this long is not picked again, however the schedule reads.
MIN_GAP = timedelta(hours=1)
_RATE_LIMIT_PAUSE = timedelta(minutes=15)
_AUTH_PAUSE = timedelta(hours=1)
#: A show that may be an anime and is not tracked as one is looked at this long after its refresh.
_ANIME_AGAIN = timedelta(hours=6)
#: One wait for an answer is enough for a pass, as searches wait for its thread.
_UNREACHABLE_PAUSE = timedelta(minutes=4)
#: Most per-episode TVDB id reads one frozen series' refresh makes; the rest wait for the next.
_TVDB_LOOKUPS = 40
#: An episode TMDB had no TVDB id for is asked about again after this long: it may have one by then.
_ASK_AGAIN = timedelta(days=7)
#: XEM's scene names are one list for every series.
_NAMES_EVERY = timedelta(days=1)
#: How often, and for how long after cinemas, a film with no known home release date is asked.
_HOME_DATE_EVERY = timedelta(days=1)
_HOME_DATE_AWAITED = timedelta(days=365)
#: How often TMDB is asked for the titles of a title's name.
_NAMESAKES_EVERY = timedelta(days=30)
#: How many of a title's other names are asked for beside its own: the shortest are the likeliest
#: to be another title's too, and each is a call.
_OTHER_NAMES = 3
#: The most of them kept, and the share of the series' own popularity one has at least: many a
#: known show shares its name with shows nobody posts.
_NAMESAKES = 4
_POPULAR = 0.05
_XEM_NUMBERS = ("absolute_number", "scene_season", "scene_episode", "scene_absolute")
# engine_meta keys, each followed by an id.
_HOME_DATE_KNOWN = "home_release:"  # movie id
_TMDB_NAME = "tmdb_name:"  # frozen series id
_TVDB_IDS = "tvdb_ids:"  # series' TMDB id
_BY_DATE = "posted_by_date:"  # series id: news or a talk show
_XEM_UNMAPPED = "xem_unmapped:"  # series id: XEM last had no mapping for it
_XEM_AWAITED = "xem_awaited:"  # series id: its numbers wait for XEM to answer
_ANIME_LOOKED = "anime_looked:"  # series id: "1", or "waits" while something only holds it up
_UNPLACED = "unplaced:"  # frozen series id: the new episodes already logged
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
    #: No title is refreshed before this (TMDB refused us, told us to slow down, or was silent).
    paused_until: datetime | None = None
    #: Titles whose last refresh failed, with when they may be tried again.
    retry_at: dict[tuple[str, int], datetime] = field(default_factory=dict)
    #: XEM's scene names by TVDB id, and when they are read again.
    scene_names: dict[int, tuple[AltTitle, ...]] = field(default_factory=dict)
    scene_names_due: datetime | None = None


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
            _read_series(conn, row, sources, at)
            if kind == "series"
            else sources.tmdb.movie(row["tmdb_id"])
        )
        films = (
            _read_films(conn, title_id, read, sources.tmdb, at)
            if isinstance(read, MovieInfo)
            else None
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
    except (TmdbError, TvmazeError, ValueError) as exc:
        if isinstance(exc, TmdbUnreachableError):
            sources.paused_until = at + _UNREACHABLE_PAUSE
        _failed(sources, key, at, f"{type(exc).__name__}: {exc}")
        return None
    try:
        with write_transaction(conn):
            if isinstance(read, _Series):
                # The files of a download are read by the type the show has as they land.
                held_up = read.as_anime is not None and bool(store.held_episodes(conn, title_id))
                if (
                    read.as_anime
                    and not held_up
                    and _becomes_anime(conn, title_id, read.as_anime, stamp)
                ):
                    read = read.as_anime
                else:
                    _write_series(conn, title_id, read, stamp)
                waits = held_up or read.anime_waits
                _remember(conn, f"{_ANIME_LOOKED}{title_id}", "waits" if waits else "1")
            else:
                _write_movie(conn, title_id, read, stamp)
                if films is not None:
                    namesakes.learn_films(conn, title_id, films, stamp)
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
    """The first *limit* due titles, never-refreshed first, then the longest ago; a slot left
    over goes to a film that is due only for its release years, or to have the films of its name
    asked for, once."""
    found: list[tuple[str, str, int]] = []
    unread: list[tuple[str, str, int]] = []
    asked = namesakes.films_asked(conn)
    recent = _recent_episodes(conn, at)
    awaited = _keys(conn, _XEM_AWAITED)
    looked = {
        r["key"]: r["value"]
        for r in conn.execute(
            "SELECT key, value FROM engine_meta WHERE key LIKE ?", (f"{_ANIME_LOOKED}%",)
        )
    }
    of_anime = {
        lib["plex_library_id"]
        for lib in list_library_settings(conn)
        if library_type(lib) == "anime"
    }
    for row in conn.execute(
        "SELECT id, last_refreshed_at, status, series_type, original_language, plex_library_id"
        " FROM engine_series"
    ):
        if _skip(sources, ("series", row["id"]), row["last_refreshed_at"], at):
            continue
        seen = looked.get(f"{_ANIME_LOOKED}{row['id']}")
        to_look_at = row["series_type"] != "anime" and (
            seen == "waits"
            or (
                seen is None
                and (row["original_language"] == "ja" or row["plex_library_id"] in of_anime)
            )
        )
        if (
            f"{_XEM_AWAITED}{row['id']}" in awaited
            or schedule.series_due(
                row["last_refreshed_at"], row["status"], recent.get(row["id"], ()), at
            )
            # That says yes to one whose time cannot be read.
            or (to_look_at and _when(row["last_refreshed_at"]) <= at - _ANIME_AGAIN)
        ):
            found.append((row["last_refreshed_at"] or "", "series", row["id"]))
    dated = _keys(conn, _HOME_DATE_KNOWN)
    for row in conn.execute("SELECT * FROM engine_movies"):
        if _skip(sources, ("movie", row["id"]), row["last_refreshed_at"], at):
            continue
        # The stored date is the home release where one is known, so the schedule reads it as
        # the digital date.
        if schedule.movie_due(
            row["last_refreshed_at"],
            cinema_date=None,
            digital_date=row["release_date"],
            physical_date=None,
            now=at,
        ) or (
            f"{_HOME_DATE_KNOWN}{row['id']}" not in dated
            and _awaits_home_date(row["last_refreshed_at"], row["release_date"], at)
        ):
            found.append((row["last_refreshed_at"] or "", "movie", row["id"]))
        elif (
            row["monitored"]
            and row["evicted_at"] is None
            # A release a year off is refused for a missing film until its years are kept, and one
            # that may be another film of the name is taken for this one until those are known.
            and (
                row["id"] not in asked or (row["release_years"] is None and row["file_id"] is None)
            )
        ):
            unread.append((row["last_refreshed_at"] or "", "movie", row["id"]))
    due = [*sorted(found), *sorted(unread)]
    return [(kind, title_id) for _, kind, title_id in due[:limit]]


def home_dated_films(conn: sqlite3.Connection) -> set[int]:
    """The TMDB id of each film whose stored release date is the one it can be had at home,
    not only its cinema date."""
    rows = conn.execute(
        "SELECT m.tmdb_id FROM engine_movies m JOIN engine_meta e ON e.key = ? || m.id",
        (_HOME_DATE_KNOWN,),
    )
    return {tmdb_id for (tmdb_id,) in rows}


def awaits_xem(conn: sqlite3.Connection, series_id: int) -> bool:
    """Whether the series' numbers wait for XEM to answer."""
    return _recall(conn, f"{_XEM_AWAITED}{series_id}") is not None


def airs_by_date(conn: sqlite3.Connection, series_id: int) -> bool:
    """Whether the series is news or a talk show, whose posts are named by the day they aired."""
    return _recall(conn, f"{_BY_DATE}{series_id}") is not None


def _keys(conn: sqlite3.Connection, prefix: str) -> set[str]:
    rows = conn.execute("SELECT key FROM engine_meta WHERE key LIKE ?", (f"{prefix}%",))
    return {key for (key,) in rows}


def _awaits_home_date(last: str | None, cinema: str | None, at: datetime) -> bool:
    if not last or not cinema:
        return False  # the schedule asks for these anyway
    try:
        return _when(last) <= at - _HOME_DATE_EVERY and _when(cinema) >= at - _HOME_DATE_AWAITED
    except ValueError:
        return False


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
    scene_names: tuple[AltTitle, ...] = ()
    #: What to remember of a frozen series' TVDB id reads; None when none was needed.
    tvdb_reads: dict[str, list[Any]] | None = None
    #: Whether XEM had a mapping; None when it was not asked or did not answer.
    xem_mapped: bool | None = None
    #: Numbers were held back until XEM answers.
    awaits_xem: bool = False
    #: The shows of its name outside the library; None when TMDB was not asked.
    namesakes: tuple[dict[str, Any], ...] | None = None
    #: As ``store.refresh_episodes`` takes it.
    untied: frozenset[tuple[int, int]] | None = None
    #: The same read as an anime's, for a show that is one and is not tracked so; None where that
    #: would put in doubt an episode that is not.
    as_anime: _Series | None = None
    #: The show is an anime not tracked as one, and a source is silent that is to number it.
    anime_waits: bool = False


def _read_series(
    conn: sqlite3.Connection, row: sqlite3.Row, sources: RefreshSources, at: datetime
) -> _Series:
    tmdb = sources.tmdb
    assert tmdb is not None
    info = tmdb.series(row["tmdb_id"])
    tvdb_id = info.tvdb_id or row["tvdb_id"]
    tvmaze_id, listing = _read_tvmaze(row, tvdb_id, info.imdb_id or row["imdb_id"], sources)
    library = get_library_settings(conn, row["plex_library_id"] or "")
    tracked_so = row["series_type"] == "anime"
    anime = tracked_so or series_type_of(info, library) == "anime"
    source = row["numbering_source"]
    group = (
        tmdb.episode_group(source.partition(":")[2]) if source.startswith("tmdb_group:") else None
    )
    xem: tuple[EpisodeInfo, ...] = ()
    xem_mapped = None
    awaits_xem = False
    scene_names: tuple[AltTitle, ...] = ()
    if sources.xem is not None and tvdb_id is not None:
        scene_names = _scene_names(sources, sources.xem, at).get(tvdb_id, ())
        if anime:
            try:
                xem = sources.xem.mapping(tvdb_id)
                xem_mapped = bool(xem)
            except XemError as exc:
                awaits_xem = _recall(conn, f"{_XEM_UNMAPPED}{row['id']}") is None
                logger.warning("XEM could not be read for series %d: %s", row["id"], exc)
    absolute_group = None
    if anime and not any(x.absolute_number for x in xem):
        for summary in tmdb.episode_groups(row["tmdb_id"]):
            if summary.type == _ABSOLUTE_GROUP and summary.episode_count:
                absolute_group = tmdb.episode_group(summary.id)
                break
    stored = store.list_episodes(conn, row["id"]) if source == "frozen" else ()
    tvdb_ids = reads = None
    if stored:
        known = json.loads(_recall(conn, f"{_TVDB_IDS}{row['tmdb_id']}") or "{}")
        tvdb_ids, reads = _read_tvdb_ids(tmdb, row["tmdb_id"], info.seasons, stored, known, at)
    numbered = partial(
        plan_refresh,
        info,
        source,
        group=group,
        tvmaze=listing,
        absolute_group=absolute_group,
        stored=stored,
        downloading=store.held_episodes(conn, row["id"]) if stored else (),
        tvdb_ids=tvdb_ids,
        anime_entries=_anime_entries(sources, row["tmdb_id"]) if anime else (),
    )
    # Releases of one that stays as it is are read by the source's own seasons, not by XEM's.
    plan = numbered(series_type=row["series_type"], xem=xem if tracked_so else ())
    # Those it can only not place are added one by one.
    left_out = [e for e in plan.unmatched if e not in plan.new_unplaced]
    if source == "frozen" and left_out:
        first = left_out[0]
        logger.info(
            "%s: %d episodes TMDB lists match nothing stored and are left out, such as S%02dE%02d",
            info.title, len(left_out), first.season_number, first.episode_number,
        )  # fmt: skip
    if awaits_xem and tracked_so:
        plan = _without_numbers(plan, frozen=source == "frozen")
    others = _read_namesakes(conn, row["id"], info, tmdb, at)

    def written(
        plan: RefreshPlan, as_anime: _Series | None = None, *, waits: bool = False
    ) -> _Series:
        # Of a frozen series, one whose TVDB id is not read yet may be any stored episode.
        untied = {(e.season_number, e.episode_number) for e in plan.unmatched} if stored else set()
        whole = info.whole and untied <= (tvdb_ids or {}).keys()
        return _Series(
            info, plan, tvmaze_id, scene_names, reads, xem_mapped, awaits_xem and tracked_so,
            others, frozenset(untied) if whole else None, as_anime, waits,
        )  # fmt: skip

    if not anime or tracked_so:
        return written(plan)
    # Without either answer the numbers its files are to be proven by are not all known. One that
    # does not list the show has answered.
    xem_silent = sources.xem is not None and tvdb_id is not None and xem_mapped is None
    if xem_silent or (sources.tvmaze is not None and listing is None):
        return written(plan, waits=True)
    renumbered = numbered(series_type="anime", xem=xem)
    if not _doubted(renumbered) <= _doubted(plan):
        return written(plan)
    return written(plan, written(renumbered))


def _doubted(plan: RefreshPlan) -> set[tuple[int, int]]:
    return {(e["season_number"], e["episode_number"]) for e in plan.episodes if e.get("disputed")}


def _read_namesakes(
    conn: sqlite3.Connection,
    series_id: int,
    info: SeriesInfo,
    tmdb: TmdbMetadataClient,
    at: datetime,
) -> tuple[dict[str, Any], ...] | None:
    """The other shows of the series' name the library lacks, with what tells their episodes from
    its own. Asked for with the refresh of a new series and then once a month: a call, and one for
    each show not known yet or still running. None when they were asked for lately, or TMDB failed,
    which the refresh can go without."""
    asked, known = namesakes.learned(conn, series_id)
    if asked is not None and _when(asked) > at - _NAMESAKES_EVERY:
        return None
    try:
        same = {s.tmdb_id: s.names for s in _of_one_name(info, tmdb.named, name_of)}
        held = {r[0] for r in conn.execute("SELECT tmdb_id FROM engine_series")} if same else set()
        seasons = [s.season_number for s in info.seasons]
        return tuple(
            {**known[i], "names": list(names)}
            if known.get(i, {}).get("ended")
            else _namesake(tmdb.some_seasons(i, seasons), names)
            for i, names in same.items()
            if i not in held
        )
    except TmdbError as exc:
        logger.warning("the shows named as series %d could not be read: %s", series_id, exc)
        return None


def _of_one_name(
    info: SeriesInfo | MovieInfo,
    ask: Callable[[str], Iterable[NamedTitle]],
    fold: Callable[[str], str],
) -> list[NamedTitle]:
    """The other titles known by a name of *info*'s, the most popular first: its own name and a few
    of its others are asked for, a call each."""
    others = {
        fold(t.title): plain_name(t.title)
        for t in info.alt_titles
        if t.title.isascii() and t.source != "country"
    }
    others = {k: n for k, n in others.items() if k not in ("", fold(info.title))}
    names = [plain_name(info.title), *sorted(others.values(), key=len)[:_OTHER_NAMES]]
    found = {title.tmdb_id: title for name in names for title in ask(name)}
    own = found.pop(info.tmdb_id, None)
    least = _POPULAR * own.popularity if own else 0.0
    wanted = set(map(fold, names))
    same = [
        title
        for title in sorted(found.values(), key=lambda t: -t.popularity)
        # One with no date is not out yet, so nothing is posted of it.
        if title.year is not None
        and title.popularity >= least
        and not wanted.isdisjoint(map(fold, title.names))
    ]
    return same[:_NAMESAKES]


def _read_films(
    conn: sqlite3.Connection, movie_id: int, info: MovieInfo, tmdb: TmdbMetadataClient, at: datetime
) -> tuple[dict[str, Any], ...] | None:
    """The other films of the film's name and about its year, with how long each runs. Asked for
    with a refresh, as a series' are, and None as for those."""
    asked, known = namesakes.learned(conn, movie_id, film=True)
    if asked is not None and _when(asked) > at - _NAMESAKES_EVERY:
        return None
    year = info.year
    if year is None:
        return ()
    try:
        same = _of_one_name(info, lambda name: tmdb.named_films(name, year), film_name_of)
        return tuple(
            known[film.tmdb_id]
            if known.get(film.tmdb_id, {}).get("minutes")
            else _film(tmdb.movie(film.tmdb_id), film.names)
            for film in same
        )
    except TmdbError as exc:
        logger.warning("the films named as movie %d could not be read: %s", movie_id, exc)
        return None


def _film(info: MovieInfo, names: tuple[str, ...]) -> dict[str, Any]:
    film = Show(
        info.title, info.year, info.runtime_minutes, tmdb_id=info.tmdb_id, imdb_id=info.imdb_id,
        names=(*names, *(t.title for t in info.alt_titles)), film=True,
    )  # fmt: skip
    return namesakes.as_kept(film, ended=True)


def _namesake(info: SeriesInfo, names: tuple[str, ...]) -> dict[str, Any]:
    episodes = {
        (e.season_number, e.episode_number): Told(e.title, e.air_date_utc, e.runtime_minutes)
        for season in info.seasons
        for e in season.episodes
    }
    show = Show(
        info.title, info.year, info.runtime_minutes, episodes,
        info.tmdb_id, info.tvdb_id, info.imdb_id, names=names,
    )  # fmt: skip
    return namesakes.as_kept(show, ended=(info.status or "").lower() in schedule.ENDED)


def _without_numbers(plan: RefreshPlan, *, frozen: bool) -> RefreshPlan:
    """*plan* with nothing that gives a number for good: a frozen series' numbers never change,
    so it takes no new episode; another writes no absolute or scene number, which leaves the
    stored ones."""
    if frozen:
        kept = tuple(e for e in plan.episodes if not e.get("frozen_new"))
        return replace(plan, episodes=kept, new_unplaced=())
    else:
        kept = tuple({k: v for k, v in e.items() if k not in _XEM_NUMBERS} for e in plan.episodes)
    return replace(plan, episodes=kept)


def _scene_names(
    sources: RefreshSources, xem: XemClient, at: datetime
) -> dict[int, tuple[AltTitle, ...]]:
    if sources.scene_names_due is None or at >= sources.scene_names_due:
        try:
            sources.scene_names = xem.all_names()
            sources.scene_names_due = at + _NAMES_EVERY
        except XemError as exc:
            sources.scene_names_due = at + RETRY_AFTER
            logger.warning("XEM's scene names could not be read: %s", exc)
    return sources.scene_names


def _read_tvmaze(
    row: sqlite3.Row, tvdb_id: int | None, imdb_id: str | None, sources: RefreshSources
) -> tuple[int | None, tuple[SeasonInfo, ...] | None]:
    """TVmaze's id for the series, None for one it does not have, and its seasons, None where it was
    not asked or did not answer."""
    tvmaze_id = row["tvmaze_id"]
    if sources.tvmaze is None:
        return tvmaze_id, None
    try:
        if tvmaze_id is None and tvdb_id is not None:
            tvmaze_id = sources.tvmaze.lookup(tvdb_id=tvdb_id).tvmaze_id
        elif tvmaze_id is None and imdb_id is not None:
            tvmaze_id = sources.tvmaze.lookup(imdb_id=imdb_id).tvmaze_id
        return tvmaze_id, () if tvmaze_id is None else sources.tvmaze.episodes(tvmaze_id)
    except TvmazeNotFoundError:
        return tvmaze_id, ()
    except TvmazeError as exc:
        logger.warning("TVmaze could not be read for series %d: %s", row["id"], exc)
        return tvmaze_id, None


def _read_tvdb_ids(
    tmdb: TmdbMetadataClient,
    tmdb_id: int,
    seasons: tuple[SeasonInfo, ...],
    stored: list[sqlite3.Row],
    known: dict[str, list[Any]],
    at: datetime,
) -> tuple[dict[tuple[int, int], int | None], dict[str, list[Any]]]:
    """The TVDB ids a frozen series' refresh needs, those of the episodes no stored row holds
    by TMDB id, and what to remember of them: by TMDB episode id, the TVDB id and the day read.

    Each read is a call, so only what was never read, or had no id a while ago, is asked, a few
    at a time: regular episodes before specials, the latest first. One not read yet is only
    matched by title and air date, and is not added."""
    held = {r["tmdb_episode_id"] for r in stored if r["tmdb_episode_id"] is not None}
    unheld = sorted(
        (
            e
            for s in seasons
            for e in s.episodes
            if e.tmdb_episode_id not in held and e.tvdb_episode_id is None
        ),
        key=lambda e: (e.season_number > 0, e.season_number, e.episode_number),
        reverse=True,
    )
    stale = (at - _ASK_AGAIN).date().isoformat()
    never = [e for e in unheld if str(e.tmdb_episode_id) not in known]
    again = [
        e
        for e in unheld
        if (last := known.get(str(e.tmdb_episode_id))) and last[0] is None and last[1] <= stale
    ]
    wanted = [(e.season_number, e.episode_number) for e in (never + again)[:_TVDB_LOOKUPS]]
    read = tmdb.tvdb_episode_ids(tmdb_id, wanted)
    today = at.date().isoformat()
    ids: dict[tuple[int, int], int | None] = {}
    remember: dict[str, list[Any]] = {}
    for e in unheld:
        place = (e.season_number, e.episode_number)
        key = str(e.tmdb_episode_id)
        entry: list[Any] | None = [read[place], today] if place in read else known.get(key)
        if entry is None:
            continue
        ids[place] = entry[0]
        if e.tmdb_episode_id is not None:
            remember[key] = entry
    return ids, remember


def _anime_entries(sources: RefreshSources, tmdb_id: int) -> tuple[AnimeEntry, ...]:
    """The list's entries for the series by its TMDB id. A TVDB id is not used: one TVDB series
    can hold a sequel TMDB lists on its own, and the entry's offset puts that sequel's episodes
    past the first part's, which this refresh does not apply."""
    return () if sources.anime is None else sources.anime.lookup().for_tmdb(tmdb_id)


# --- Writing ---------------------------------------------------------------------------


def _becomes_anime(conn: sqlite3.Connection, series_id: int, read: _Series, stamp: str) -> bool:
    """Write a show as the anime it is *read* as, and keep that only where its files fit it."""
    conn.execute("SAVEPOINT becomes_anime")
    conn.execute("UPDATE engine_series SET series_type = 'anime' WHERE id = ?", (series_id,))
    _write_series(conn, series_id, read, stamp)
    why = anime_fit.misfit(conn, series_id)
    if why is not None:
        conn.execute("ROLLBACK TO becomes_anime")
    conn.execute("RELEASE becomes_anime")
    if why is None:
        logger.info("%s is an anime and is searched for as one from now on", read.info.title)
    else:
        logger.info("%s is an anime, but stays searched for as before: %s", read.info.title, why)
    return why is None


def _write_series(conn: sqlite3.Connection, series_id: int, read: _Series, stamp: str) -> None:
    info = read.info
    row = store.get_series(conn, series_id)
    if row is None:
        raise LookupError(f"no series {series_id}")
    guide = namesakes.load_show(conn, series_id)
    store.refresh_episodes(conn, series_id, read.plan.episodes, stamp, untied=read.untied)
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
    _take_name(conn, "series", row, info.title)
    _add_aliases(conn, "series", series_id, (*info.alt_titles, *read.scene_names))
    if read.namesakes is not None:
        namesakes.learn(conn, series_id, read.namesakes, stamp)
    if namesakes.load_show(conn, series_id) != guide:  # which its files are judged by
        namesakes.judge_soon(conn, series_id)
    if read.tvdb_reads is not None:
        _remember(conn, f"{_TVDB_IDS}{info.tmdb_id}", json.dumps(read.tvdb_reads))
    _remember(conn, f"{_BY_DATE}{series_id}", "1" if info.by_date else None)
    if read.xem_mapped is not None:
        _remember(conn, f"{_XEM_UNMAPPED}{series_id}", None if read.xem_mapped else "1")
    _remember(conn, f"{_XEM_AWAITED}{series_id}", "1" if read.awaits_xem else None)
    if row["monitored"] and row["monitor_new"] != "none":
        _show_unplaced(conn, row, read.plan.new_unplaced, stamp)


def _show_unplaced(
    conn: sqlite3.Connection, row: sqlite3.Row, episodes: tuple[EpisodeInfo, ...], stamp: str
) -> None:
    """Log each new episode the series cannot place and add it, once."""
    if not episodes:
        return
    key = f"{_UNPLACED}{row['id']}"
    told = set(json.loads(_recall(conn, key) or "[]"))
    for ep in episodes:
        ident = ep.tmdb_episode_id or -(ep.tvdb_episode_id or 0)
        if ident in told:
            continue
        told.add(ident)
        logger.warning(
            "%s: the source lists S%02dE%02d, which the stored numbering cannot place",
            row["title"],
            ep.season_number,
            ep.episode_number,
        )
        store.show_unplaced(
            conn,
            row["id"],
            ep.season_number,
            ep.episode_number,
            stamp,
            tmdb_episode_id=ep.tmdb_episode_id,
            tvdb_episode_id=ep.tvdb_episode_id,
            title=ep.title,
            air_date_utc=ep.air_date_utc,
        )
    _remember(conn, key, json.dumps(sorted(told)))


def _release_date(info: MovieInfo) -> str | None:
    # The date the film can be had at home; the theatrical date only when TMDB has no other.
    return info.digital_date or info.physical_date or info.cinema_date


def _write_movie(conn: sqlite3.Connection, movie_id: int, info: MovieInfo, stamp: str) -> None:
    row = store.get_movie(conn, movie_id)
    if row is None:
        raise LookupError(f"no movie {movie_id}")
    conn.execute(
        "UPDATE engine_movies SET imdb_id = COALESCE(imdb_id, ?), year = COALESCE(year, ?),"
        " original_language = COALESCE(original_language, ?), last_refreshed_at = ?,"
        " release_date = COALESCE(?, release_date), release_years = ? WHERE id = ?",
        (
            info.imdb_id,
            info.year,
            info.original_language,
            stamp,
            _release_date(info),
            ",".join(map(str, info.release_years)),
            movie_id,
        ),
    )
    store.set_title_runtime(conn, "movie", movie_id, info.runtime_minutes)
    _take_name(conn, "movie", row, info.title)
    _add_aliases(conn, "movie", movie_id, info.alt_titles)
    home_known = info.digital_date or info.physical_date
    _remember(conn, f"{_HOME_DATE_KNOWN}{movie_id}", "1" if home_known else None)


def _take_name(conn: sqlite3.Connection, kind: str, row: sqlite3.Row, name: str) -> None:
    """Give the title TMDB's *name*, keeping the one it had as an alias. A frozen series takes
    it only once TMDB's name has changed; until then it is an alias."""
    frozen = kind == "series" and row["numbering_source"] == "frozen"
    renamed = True
    if frozen:
        key = f"{_TMDB_NAME}{row['id']}"
        renamed = _recall(conn, key) not in (None, name)
        _remember(conn, key, name)
    if name == row["title"]:
        return
    if renamed:
        conn.execute(f"UPDATE {_KINDS[kind]} SET title = ? WHERE id = ?", (name, row["id"]))
    alias = row["title"] if renamed else name
    if alias.strip():
        _add_aliases(conn, kind, row["id"], (AltTitle(alias, "tmdb"),))


def _recall(conn: sqlite3.Connection, key: str) -> str | None:
    found = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return None if found is None else str(found[0])


def _remember(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (key,))
    else:
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def _add_aliases(
    conn: sqlite3.Connection, kind: str, title_id: int, alts: tuple[AltTitle, ...]
) -> None:
    for alt in alts:
        try:
            store.add_alias(conn, kind, title_id, alt.title, alt.source, alt.season_number)
        except ValueError:
            continue  # a name with nothing to match on
