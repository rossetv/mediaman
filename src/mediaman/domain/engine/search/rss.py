"""The RSS poll: take new releases from every indexer's feed as they are posted.

Each poll reads every indexer's feed, page after page, back to the cursor stored for that
indexer, and keeps what is newer than it. The releases of all indexers are pooled, matched to a
title with anything wanted (by its ids, then by its name or an alias), judged, ranked, merged
where two indexers carry the same post, and the best set is grabbed with origin ``rss``. As in a
search, a release that is not a season pack is refused while an episode it holds has not aired.
One whose name does not say which of several titles of that name it is of is left to the next search
of the title, which weighs it against all there are: what is missing is searched for daily at least,
as far as the indexers' limits let it be, and weekly once it gave up. A better copy of a file there
waits for the sweep.

A read goes on until a page holds a post already known or nothing newer, as one old post says
nothing.
A feed read to ``MAX_PAGES`` pages, or stopped by its share of the day, without reaching the
cursor may have missed posts: that is a gap. It is logged, and the missing units it could affect
are queued for a search, bar those still waiting out the backoff of their last search.

Like the other automatic searches, a poll leaves the rest of an indexer's daily queries and
downloads to the ones a person presses for; every page read is a query. A feed with a
daily query limit reads with its own part of it (see ``runner.feed_part``) and no oftener than
that part lasts a day, so the polls never use it up and leave the feed unread until midnight: a read that took several pages,
each of them a query, rests it that many times as long, though never for more pages than an
hour's part covers, so the rest is never over an hour (longer only where that part is under one
query an hour) and a long one cannot bring a backlog that keeps it long. A read takes as many
pages as the hour's part covers, or what the time since the last one has saved up, as far as the
day's even spread has room.
While searches of the backlog wait for the indexer's queries, its feed rests twice as long after
a read of one page; a busier one needs its share to keep up. The thread is built with the loop and
started only by ``start``.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Protocol, cast

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import EngineError, Kind, UnknownTitle
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.rank import best_set, rank
from mediaman.domain.engine.decide.specs import (
    EARLIEST_YEAR,
    a_surer_may_come,
    chosen,
    evaluate,
    names_meant,
    unsure,
)
from mediaman.domain.engine.decide.types import (
    Candidate,
    KnownName,
    TitleContext,
    Unit,
    Verdict,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import Grabber, WaitingFull
from mediaman.domain.engine.indexers.newznab import (
    NewznabCredentialsError,
    NewznabItem,
    NewznabRateLimitedError,
)
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library.wanted import (
    _EPISODES_FROM,
    _EPISODES_WHERE,
    _MOVIES_FROM,
    _MOVIES_WHERE,
)
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.search import few, turned_down
from mediaman.domain.engine.search.context import (
    NoProfile,
    aired_ids,
    holds_unaired,
    load_context,
    name_keys,
    still_wanted,
    titles_known_by,
)
from mediaman.domain.engine.search.runner import (
    fed_today,
    feed_part,
    take_query,
    within_share,
)
from mediaman.domain.engine.search.space import free_bytes_for, has_room
from mediaman.domain.setup.progress import setup_under_way
from mediaman.platform.db import get_db
from mediaman.platform.http.client import SafeHTTPRateLimited, scrub_urls
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_MINUTES = 15.0
MIN_INTERVAL_MINUTES = 2.0
MAX_INTERVAL_MINUTES = 60.0
#: Items asked of a feed in one page, and the most pages one poll reads of it.
PAGE_SIZE = 100
MAX_PAGES = 10
#: A gap longer than this is the feed away, not only busy.
_OUTAGE = timedelta(days=1)
#: Movie (2000s) and TV (5000s, anime 5070 too) categories: the client's own default is TV only.
FEED_CATEGORIES = [
    *(2000, 2010, 2020, 2030, 2040, 2045, 2050, 2060, 2070, 2080),
    *(5000, 5010, 5020, 5030, 5040, 5045, 5050, 5060, 5070, 5080, 5090),
]
_IMDB_PREFIX = re.compile(r"^(?:tt)?0*", re.IGNORECASE)


def clamp_interval(minutes: float) -> float:
    """The poll interval, kept between 2 and 60 minutes."""
    return min(max(minutes, MIN_INTERVAL_MINUTES), MAX_INTERVAL_MINUTES)


class _Feed(Protocol):
    """What ``NewznabClient`` offers beyond a search."""

    def rss(
        self, categories: list[int] | None = None, *, limit: int = 100, offset: int = 0
    ) -> list[NewznabItem]: ...


# === The cursor ===


#: The most posts a cursor keeps by id; the ones dated soonest are kept.
MAX_KEPT_POSTS = 1000


@dataclass(frozen=True)
class _Cursor:
    """The newest post seen on a feed, and the posts seen dated at that moment or later, by id."""

    at: datetime
    posts: Mapping[str, datetime]
    #: The queries the last read of the feed took.
    pages: int = 1

    def covers(self, item: NewznabItem) -> bool:
        if item.pubdate is None:
            return False
        # A post dated after the cursor is one that was dated in the future when it was read.
        return item.pubdate < self.at or item.guid in self.posts

    def reached_by(self, page: list[NewznabItem]) -> bool:
        """Whether *page*, in any order, goes back to what was read: it holds a post kept here,
        or every post with a date is covered. One dated ahead tops every page, so says nothing."""
        dated = [i for i in page if i.pubdate is not None]
        return any(
            i.guid in self.posts and i.pubdate is not None and i.pubdate <= self.at for i in dated
        ) or all(self.covers(i) for i in dated)


def _advance(cursor: _Cursor | None, items: list[NewznabItem], now: datetime) -> _Cursor | None:
    """The cursor moved forward over *items*; a post dated in the future counts as now, and its
    id is kept until its date has passed, so it is not read again before then."""
    dates = [i.pubdate for i in items if i.pubdate is not None]
    if not dates:
        return cursor
    newest = min(max(dates), now)
    if cursor is not None and newest < cursor.at:
        return cursor
    seen = {i.guid: i.pubdate for i in items if i.pubdate is not None and i.pubdate >= newest}
    if cursor is not None:
        seen |= {g: d for g, d in cursor.posts.items() if d >= newest}
    kept = sorted(seen.items(), key=lambda kv: (kv[1], kv[0]))[:MAX_KEPT_POSTS]
    return _Cursor(newest, dict(kept))


def _cursor_key(indexer_id: int) -> str:
    return f"rss_cursor:{indexer_id}"


def _load_cursor(conn: sqlite3.Connection, indexer_id: int) -> _Cursor | None:
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (_cursor_key(indexer_id),)
    ).fetchone()
    if row is None:
        return None
    try:
        stored = json.loads(row["value"])
        at = parse_iso_utc(stored["at"])
        if at is None:
            return None
        posts = (
            stored["posts"] if "posts" in stored else dict.fromkeys(stored["guids"], at.isoformat())
        )
        kept = {g: parse_iso_utc(d) or at for g, d in posts.items()}
        return _Cursor(at, kept, int(stored.get("pages", 1)))
    except (ValueError, KeyError, TypeError, AttributeError):
        logger.warning("the stored RSS cursor of indexer %s cannot be read", indexer_id)
        return None


def _save_cursor(conn: sqlite3.Connection, indexer_id: int, cursor: _Cursor) -> None:
    posts = {g: d.isoformat() for g, d in sorted(cursor.posts.items())}
    value = json.dumps({"at": cursor.at.isoformat(), "posts": posts, "pages": cursor.pages})
    with state.own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (_cursor_key(indexer_id), value),
        )


# === Matching an item to a title ===


@dataclass(frozen=True)
class _Match:
    unit: Unit
    #: The alias, tied to this unit's season, that the match relied on.
    season_alias: str | None = None


_ID_COLUMNS: dict[Kind, tuple[tuple[str, str], ...]] = {
    "tv": (("tvdb", "tvdb_id"), ("tmdb", "tmdb_id"), ("imdb", "imdb_id")),
    "movie": (("tmdb", "tmdb_id"), ("imdb", "imdb_id")),
}
_TABLES: dict[Kind, str] = {"tv": "engine_series", "movie": "engine_movies"}


def _kinds(item: NewznabItem) -> tuple[Kind, ...]:
    movie = any(2000 <= c < 3000 for c in item.categories)
    tv = any(5000 <= c < 6000 for c in item.categories)
    if movie and not tv:
        return ("movie",)
    if tv and not movie:
        return ("tv",)
    return ("tv", "movie")


def _imdb(value: str | None) -> str | None:
    return _IMDB_PREFIX.sub("", (value or "").strip()) or None


class _Titles:
    """The titles with anything wanted, by id and name: a monitored movie, or a show with a
    monitored episode, in a season not evicted, whatever their files and air dates. A proper of
    a file at its cutoff, or an episode posted early, is for the decision to take or refuse.

    Names and aliases are only a way to find the title: the decision judges the match again.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        wanted: dict[Kind, set[int]] = {
            "tv": {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT e.series_id" + _EPISODES_FROM + _EPISODES_WHERE
                )
            },
            "movie": {r[0] for r in conn.execute("SELECT m.id" + _MOVIES_FROM + _MOVIES_WHERE)},
        }
        self._ids: dict[tuple[Kind, str, int | str], set[int]] = {}
        self._names: dict[tuple[Kind, str], set[KnownName]] = {}
        years: dict[tuple[Kind, int], int | None] = {}
        for kind, table in _TABLES.items():
            for row in conn.execute(f"SELECT * FROM {table}"):
                if row["id"] not in wanted[kind]:
                    continue
                years[kind, row["id"]] = row["year"]
                for field, column in _ID_COLUMNS[kind]:
                    value = _imdb(row[column]) if field == "imdb" else row[column]
                    if value:
                        self._ids.setdefault((kind, field, value), set()).add(row["id"])
                self._add(KnownName(kind, row["id"], row["year"]), {*name_keys(kind, row["title"])})
        own = set(self._names)
        for row in conn.execute(
            "SELECT kind, title_id, alias, alias_normalised, season_number, source"
            " FROM engine_title_aliases"
        ):
            kind = "tv" if row["kind"] == "series" else "movie"
            if row["title_id"] in wanted[kind]:
                name = KnownName(
                    kind, row["title_id"], years[kind, row["title_id"]], row["alias"],
                    row["season_number"],
                )  # fmt: skip
                keys = {row["alias_normalised"], *name_keys(kind, row["alias"])}
                if row["source"] == "country":
                    # "Example UK" is the show of that name before it is the British "Example".
                    keys = {k for k in keys if (kind, k) not in own}
                self._add(name, keys)

    def _add(self, name: KnownName, keys: set[str]) -> None:
        for key in keys:
            self._names.setdefault((name.kind, key), set()).add(name)

    def aliases_of(self, kind: Kind, units: Iterable[Unit]) -> set[str]:
        """The keys of the aliases of the *units* of that kind."""
        ids = {u.title_id for u in units if u.kind == kind}
        return {
            key
            for (of, key), names in self._names.items()
            if of == kind and any(n.alias and n.title_id in ids for n in names)
        }

    def match(self, item: NewznabItem) -> _Match | None:
        """The unit the release belongs to, or None when it is no one's or two titles'."""
        for kind in _kinds(item):
            found = self._match(item, kind)
            if found is not None:
                return found
        return None

    def _match(self, item: NewznabItem, kind: Kind) -> _Match | None:
        parsed = parse_release(item.title, kind)
        if parsed.unparsed:
            return None
        season: int | None = None
        if parsed.series is not None:
            if parsed.series.is_multi_season:
                return None
            if len(parsed.series.seasons) == 1:
                season = parsed.series.seasons[0]
            titles: tuple[str, ...] = (parsed.series.title,)
            year = parsed.series.year or 0
        elif parsed.movie is not None:
            titles = (parsed.movie.title, *parsed.movie.alternative_titles)
            year = parsed.movie.year
        else:
            return None
        by_id = self._by_id(item, kind)
        if by_id:
            return _Match(Unit(kind, next(iter(by_id)), season)) if len(by_id) == 1 else None
        lookups = {k for t in titles for k in name_keys(kind, t)}
        if year >= EARLIEST_YEAR:
            lookups |= {f"{k}{year}" for k in lookups}
        found = {n for k in lookups for n in self._names.get((kind, k), ())}
        named = names_meant(found, kind, year, season)
        if len({n.title_id for n in named}) != 1:
            return None
        tied = next((n.alias for n in named if n.season is not None), None)
        return _Match(Unit(kind, next(iter(named)).title_id, season), tied)

    def _by_id(self, item: NewznabItem, kind: Kind) -> set[int]:
        offered: dict[str, int | str | None] = {
            "tvdb": item.tvdbid,
            "tmdb": item.tmdbid,
            "imdb": _imdb(item.imdbid),
        }
        found: set[int] = set()
        for field, _ in _ID_COLUMNS[kind]:
            value = offered[field]
            if value:
                found |= self._ids.get((kind, field, value), set())
        return found


# === The loop ===


@dataclass(frozen=True)
class _Fetched:
    slot: IndexerSlot
    #: Items newer than the cursor.
    items: list[NewznabItem]
    #: The cursor to keep once they are dealt with.
    cursor: _Cursor | None
    #: The cursor the feed was read against, when the page shows posts may have been missed.
    gap_since: _Cursor | None = None


class RssLoop:
    def __init__(
        self,
        indexers: Mapping[int, IndexerSlot],
        status: IndexerStatusService,
        grabber: Grabber,
        *,
        interval_minutes: float = DEFAULT_INTERVAL_MINUTES,
        connect: Callable[[], sqlite3.Connection] = get_db,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._indexers = indexers
        self._status = status
        self._grabber = grabber
        self._interval_s = clamp_interval(interval_minutes) * 60
        # Called on the thread that uses it: get_db gives each thread its own connection.
        self._connect = connect
        self._clock = clock
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the poll thread, unless it already runs; it can be started again after
        ``stop``. Raises ``RuntimeError`` while a thread told to stop has not ended yet, so
        two never run at once."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stopping.is_set():
                    raise RuntimeError("the RSS thread has not stopped yet")
                return
            self._stopping.clear()
            self._thread = threading.Thread(target=self._loop, name="engine-rss", daemon=True)
            self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        self._stopping.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stopping.wait(self._interval_s):
            try:
                self.poll()
            except Exception:
                logger.exception("the RSS poll failed")

    def poll(self) -> int:
        """Read every feed once and grab what is wanted; returns the grabs made. No feed is
        read while setup is under way."""
        if engine_mode() == "off":
            return 0
        conn = self._connect()
        if setup_under_way(conn):
            return 0
        now = self._clock()
        fetched = [
            f
            for slot in self._slots()
            if self._rested(conn, slot, now) and (f := self._fetch(conn, slot, now))
        ]
        gaps = [f.gap_since for f in fetched if f.gap_since is not None]
        if gaps:
            lists = planner.wanted_lists(conn, now)
            for since in gaps:
                self._requeue(conn, lists, since, now)
        grabs = self._take(conn, fetched, now)
        for f in fetched:
            if f.cursor is not None:
                _save_cursor(conn, f.slot.id, f.cursor)
        return grabs

    def _slots(self) -> list[IndexerSlot]:
        # A settings reload changes the dict in place, so walk a copy taken in one step.
        return [s for s in tuple(self._indexers.values()) if s.enabled and s.rss_enabled]

    def _most_pages(self, slot: IndexerSlot) -> int:
        """The most pages a read is charged for when it rests: with a daily query limit, what an
        hour of the feed's part of it covers."""
        if not slot.daily_query_limit:
            return MAX_PAGES
        return min(MAX_PAGES, max(1, feed_part(slot.daily_query_limit) // 24))

    def _rested(self, conn: sqlite3.Connection, slot: IndexerSlot, now: datetime) -> bool:
        """Whether the feed was last read long enough ago for its daily query limit: over
        time the polls take no more than the feed's part of it, and leave more of it while a
        backlog waits."""
        if not slot.daily_query_limit:
            return True
        part = feed_part(slot.daily_query_limit)
        if not part:
            return False
        last = self._status.get(slot.id).last_rss_at
        if last is None:
            return True
        cursor = _load_cursor(conn, slot.id)
        pages = 1 if cursor is None else min(cursor.pages, self._most_pages(slot))
        rest = timedelta(days=1) * pages / part
        if pages == 1 and search_state.backlog_waits(conn, slot.id):
            rest *= 2
        return now - last >= rest

    def _fetch(self, conn: sqlite3.Connection, slot: IndexerSlot, now: datetime) -> _Fetched | None:
        """The feed read page by page back to the cursor; a feed with no cursor yet is read one
        page deep. None when not even its first page could be read."""
        most = self._most_pages(slot)
        last = self._status.get(slot.id).last_rss_at
        if slot.daily_query_limit and last is not None:
            part = feed_part(slot.daily_query_limit)
            day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            saved = (now - last) / timedelta(days=1) * part
            # Not ahead of the day's even spread, or catching up stops the feed before midnight.
            spare = (now - day) / timedelta(days=1) * part - fed_today(conn, slot, self._status)
            most = max(most, min(MAX_PAGES, int(min(saved, spare))))
        cursor = _load_cursor(conn, slot.id)
        # Posts shift down the feed while it is paged, so one can come twice.
        items: dict[str, NewznabItem] = {}
        reached = failed = False
        offset = queries = 0
        for page in range(most):
            if not take_query(conn, self._status, slot, pressed=False, feed=True):
                logger.info("RSS: %s is backing off or at its share of the daily limit", slot.name)
                if page == 0:
                    return None
                break
            queries += 1
            try:
                got = cast(_Feed, slot.client).rss(FEED_CATEGORIES, limit=PAGE_SIZE, offset=offset)
            except Exception as exc:
                self._failed(slot, exc)
                if page == 0:
                    return None
                failed = True
                break
            # Some indexers give fewer posts a page than asked: only an empty page ends the feed.
            offset += len(got)
            seen = len(items)
            for item in got:
                if item.guid:
                    items.setdefault(item.guid, item)
            if cursor is None or not got or cursor.reached_by(got):
                reached = True
                break
            if len(items) == seen:  # the offset is ignored: more pages hold nothing more
                break
        if not failed:
            self._status.record_success(slot.id)
        self._status.record_rss(slot.id)
        fresh = [i for i in items.values() if cursor is None or not cursor.covers(i)]
        # Stopped short of the cursor by the cap, the budget or a failure: posts may be lost.
        gap = cursor if not reached else None
        kept = _advance(cursor, fresh, now)
        return _Fetched(slot, fresh, None if kept is None else replace(kept, pages=queries), gap)

    def _failed(self, slot: IndexerSlot, exc: Exception) -> None:
        if isinstance(exc, SafeHTTPRateLimited):
            self._status.record_rate_limited(slot.id, exc.retry_after)
            why = "rate limited"
        elif isinstance(exc, NewznabRateLimitedError):
            self._status.record_rate_limited(slot.id, None)
            why = "request limit reached"
        else:
            why = (
                "credentials refused"
                if isinstance(exc, NewznabCredentialsError)
                else scrub_urls(f"{type(exc).__name__}: {exc}")[:200]
            )
            self._status.record_failure(slot.id, why)
        logger.warning("RSS: %s failed: %s", slot.name, why)

    def _requeue(
        self, conn: sqlite3.Connection, lists: planner.WantedLists, since: _Cursor, now: datetime
    ) -> None:
        """Queue a search for each missing unit a lost post could have been for: a movie, or a
        show that aired about when the cursor was left. A unit still in the backoff of its last
        search is left to the planner, so a busy feed cannot spend the day's queries on it.
        After a short gap so is one on the weekly rhythm; after a long one anything may have been
        posted unseen."""
        logger.warning(
            "RSS: posts since %s may have been missed; searching for what is missing", since.at
        )
        outage = now - since.at > _OUTAGE
        asked_at = planner.asked_times(conn, (w.unit for w in lists.missing))
        for w in lists.missing:
            aired = w.last_aired
            if w.unit.kind == "tv" and (
                aired is None or aired < since.at - planner.NEW_EPISODE_FOR
            ):
                continue
            progress = search_state.search_progress(conn, w.unit)
            due = planner.next_search_at(
                now,
                last_searched_at=progress.last_searched_at,
                searches=progress.searches,
                out_at=w.out_at,
                unit=None if outage else w.unit,
                asked_at=asked_at(w.unit),
                counted_from=progress.counted_from,
            )
            if due > now:
                continue
            new = aired is not None and now - aired < planner.NEW_EPISODE_FOR
            search_state.enqueue(conn, w.unit, "new_episode" if new else "backlog", now.isoformat())

    def _take(self, conn: sqlite3.Connection, fetched: list[_Fetched], now: datetime) -> int:
        """The grabs made. A post or a title that fails in an unforeseen way is logged by the
        error's type alone, which carries no link, and the rest are dealt with."""
        slots = {f.slot.id: f.slot for f in fetched}
        titles = _Titles(conn)
        groups: dict[Unit, list[tuple[NewznabItem, IndexerSlot, str | None]]] = {}
        for f in fetched:
            for item in f.items:
                slot = slots.get(item.indexer_id)
                if slot is None:
                    continue
                try:
                    match = titles.match(item)
                except Exception as exc:
                    logger.warning(
                        "RSS: %s could not be matched: %s", item.title, type(exc).__name__
                    )
                    continue
                if match is not None:
                    groups.setdefault(match.unit, []).append((item, slot, match.season_alias))
        grabs = 0
        library = {
            kind: titles_known_by(conn, kind, titles.aliases_of(kind, groups)) for kind in _TABLES
        }
        for unit, members in groups.items():
            try:
                ctx = load_context(conn, unit, now, library[unit.kind])
            except (NoProfile, UnknownTitle, ValueError) as exc:
                logger.info("RSS: %s %s is skipped: %s", unit.kind, unit.title_id, exc)
                continue
            except Exception as exc:
                logger.warning(
                    "RSS: %s %s could not be read: %s", unit.kind, unit.title_id, type(exc).__name__
                )
                continue
            extra = tuple(dict.fromkeys(a for *_, a in members if a and a not in ctx.aliases))
            ctx = replace(ctx, aliases=ctx.aliases + extra)
            try:
                grabs += self._grab_for(conn, ctx, members, now)
            except Exception as exc:
                logger.warning(
                    "RSS: %s %s could not be judged: %s",
                    unit.kind,
                    unit.title_id,
                    type(exc).__name__,
                )
        return grabs

    def _grab_for(
        self,
        conn: sqlite3.Connection,
        ctx: TitleContext,
        members: list[tuple[NewznabItem, IndexerSlot, str | None]],
        now: datetime,
    ) -> int:
        free = free_bytes_for(conn, ctx.unit)
        room = allowance.room_for(conn, ctx, free)
        aired = aired_ids(conn, ctx.unit, now)
        accepted: list[Candidate] = []
        verdicts: list[Verdict] = []
        bad = failures.bad_uploads(conn, ctx.unit.kind, ctx.unit.title_id)
        for item, slot, _ in members:
            try:
                candidate = build_candidate(item, ctx, indexer_priority=slot.priority)
                blocklisted = failures.is_blocked(conn, ctx, candidate, bad)
                verdict = evaluate(
                    candidate, ctx, blocklisted=blocklisted, free_bytes=room(candidate)
                )
                verdicts.append(verdict)
                if verdict.accepted and a_surer_may_come(candidate, ctx):
                    logger.info(
                        "RSS: %s is left to a search: its name does not say whose it is", item.title
                    )
                    continue
                # While one a person chose waits, none as much in doubt comes before it.
                overtakes = bool(ctx.chosen) and unsure(candidate, ctx)
                if (
                    verdict.accepted
                    and not overtakes
                    and not holds_unaired(ctx.unit, candidate, aired)
                ):
                    accepted.append(candidate)
            except sqlite3.Error:
                raise
            except Exception as exc:
                logger.warning("RSS: %s could not be judged: %s", item.title, type(exc).__name__)
        turned_down.note(conn, verdicts, ctx, now)
        grabs = 0
        ranked = rank(accepted, ctx, now=now)
        for candidate in best_set(ranked, ctx):
            offered = within_share(conn, candidate, ctx, self._indexers, self._status.today())
            if offered is None:
                logger.info(
                    "RSS: %s waits: every indexer offering it is at its share", candidate.name
                )
                continue
            if not has_room(free, offered.size_bytes):
                logger.info("RSS: %s waits: the picks before it leave no room", offered.name)
                continue
            slots = offered.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)
            try:
                self._grabber.grab(
                    Verdict(offered),
                    ctx,
                    origin="rss",
                    replace_existing=any(s in ctx.standings for s in slots),
                    still_wanted=few.gate(
                        ctx.unit,
                        partial(still_wanted, ctx=ctx, slots=slots, now=self._clock()),
                        ahead=chosen(candidate, ctx),
                    ),
                )
            except few.FewFirst:
                # What is missing is searched for when the title has room; a better copy is
                # left to the sweep.
                missing = set(slots) - ctx.standings.keys()
                for season in {e.season for e in ctx.episodes if e.id in missing}:
                    job_id = search_state.enqueue(
                        conn, Unit("tv", ctx.unit.title_id, season), "new_episode", now.isoformat()
                    )
                    search_state.mark_in_line(conn, [job_id])
                continue
            except WaitingFull as exc:
                logger.warning("RSS: %s: %s", offered.name, type(exc).__name__)
                break
            except EngineError as exc:
                logger.info("RSS: %s was not grabbed: %s", offered.name, type(exc).__name__)
                continue
            except Exception as exc:
                logger.warning("RSS: %s failed to grab: %s", offered.name, type(exc).__name__)
                continue
            grabs += 1
            if free is not None:
                free -= offered.size_bytes
        return grabs
