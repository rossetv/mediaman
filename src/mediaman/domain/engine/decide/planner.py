"""What to search for, and when: the missing and cutoff-unmet lists, and the searches due now.

A unit is a movie or one season. It is missing when a wanted movie, or a wanted episode that
has aired, has no file; it is cutoff-unmet when nothing in it is missing but a wanted file is
below its profile's cutoff. Slots an active grab covers are left out, so nothing downloading
is searched for again, and evicted media is never in either list. A search for an episode
aired within the last day ranks as a new episode's, any other as the backlog's.

When a missing unit is searched:

- a new episode at 15 and 30 minutes and 1, 2, 4, 6, 9, 12, 18, 24, 27, 30 and 36 hours after
  it airs, which for an air date with no time is from the start of that day in UTC;
- otherwise after each search that found nothing, waiting twice as long each time, from 15
  minutes up to a day (a movie with no release date is searched this way from when it is
  wanted);
- weekly, a week after it aired, came out, was asked for (added, pressed, or another copy
  asked of it), a download of it failed, or it was last grabbed or had its failures reset,
  on a weekday and hour of the title's own;
- weekly, once its failed downloads have reached the cap and it gave up;
- weekly while a movie's release date is still to come, and again on that date.

A season is searched at most ``namesakes.SEARCHES_A_DAY`` times a day unasked (``spent_until``).

Cutoff-unmet units are searched by a sweep that takes at most one an hour, and none while its
last one still waits to run, the ones searched longest ago first, and none searched within the
last week. Indexers allow few queries a day, and a better copy posted from now on arrives by
their feeds: the sweep only finds what was there before.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import islice

from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.profiles import below_cutoff
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.library import namesakes, wanted
from mediaman.domain.engine.state import (
    GAVE_UP_SQL,
    TRIED_ANOTHER,
    asked_anew,
    waiting_choices,
)
from mediaman.shared.time import parse_iso_utc

# Past the first day too: an evening show airs after its date has ended in UTC.
NEW_EPISODE_STEPS = tuple(
    timedelta(hours=h) for h in (0.25, 0.5, 1, 2, 4, 6, 9, 12, 18, 24, 27, 30, 36)
)
#: How long after airing a search for an episode ranks as a new episode's, not the backlog's.
NEW_EPISODE_FOR = timedelta(days=1)
BACKOFF_FIRST = timedelta(minutes=15)
BACKOFF_MAX = timedelta(hours=24)
GAVE_UP_EVERY = timedelta(days=7)
NOT_OUT_EVERY = timedelta(days=7)
DAILY_FOR = timedelta(days=7)
WEEKLY_EVERY = timedelta(days=7)
_A_MONDAY = datetime(1970, 1, 5, tzinfo=UTC)
CUTOFF_PER_HOUR = 1
CUTOFF_AGAIN_AFTER = timedelta(days=7)
#: How long a finished search is kept; longer than the give-up wait, so no backoff is lost.
JOB_KEPT_FOR = timedelta(days=30)
_NEVER = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class WantedUnit:
    unit: Unit
    #: The episode ids, or the movie's id, the unit is wanted for.
    slots: tuple[int, ...]
    #: When the latest of its missing episodes aired; None for a movie and for cutoff-unmet.
    last_aired: datetime | None = None
    #: A missing movie's release date; None when it has none, and for a season.
    out_at: datetime | None = None


@dataclass(frozen=True)
class WantedLists:
    missing: tuple[WantedUnit, ...]
    cutoff_unmet: tuple[WantedUnit, ...]


@dataclass(frozen=True)
class DueSearch:
    unit: Unit
    #: One of the state store's search reasons: new_episode, backlog or cutoff.
    reason: str


def _active_slots(conn: sqlite3.Connection, now: datetime) -> tuple[set[int], set[int]]:
    """The episodes and films on their way, or waiting for room as a person chose a copy."""
    rows = conn.execute(
        "SELECT episode_id, movie_id FROM engine_grab_items WHERE active = 1"
    ).fetchall()
    episodes = {r["episode_id"] for r in rows if r["episode_id"] is not None}
    movies = {r["movie_id"] for r in rows if r["movie_id"] is not None}
    for one in waiting_choices(conn, now).values():
        if one.picked:
            (episodes if one.kind == "tv" else movies).update(one.slots)
    return episodes, movies


def aired_at(value: str | None) -> datetime | None:
    """When an episode has aired, as the pages count it. A bare date gives no hour, so it
    counts from the end of that day in UTC."""
    if value and len(value.strip()) == len("YYYY-MM-DD"):
        try:
            day = date.fromisoformat(value.strip())
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)
    return parse_iso_utc(value)


def may_air_at(value: str | None) -> datetime | None:
    """From when an episode is searched for and a release of it taken: its air time, or the
    start of a bare date in UTC, as it may be posted at any hour of that day."""
    at = aired_at(value)
    if at is not None and value and len(value.strip()) == len("YYYY-MM-DD"):
        at -= timedelta(days=1)
    return at


def wanted_lists(conn: sqlite3.Connection, now: datetime) -> WantedLists:
    """The missing and cutoff-unmet units, a unit with anything missing in the first only.

    An episode, or a film, whose file a person has replaced as another title's is missing; one whose
    file may be another's, or that a person keeps, is in neither.
    An episode that has not aired by ``now``, or has no air date, is not missing yet.
    """
    episodes_active, movies_active = _active_slots(conn, now)
    missing: dict[Unit, list[int]] = {}
    aired: dict[Unit, datetime] = {}
    out: dict[Unit, datetime | None] = {}
    cutoff: dict[Unit, list[int]] = {}
    marked = namesakes.marked(conn)
    for row in wanted.wanted_episodes(conn, below_cutoff):
        if row["id"] in episodes_active:
            continue
        unit = Unit("tv", row["series_id"], row["season_number"])
        if row["file_id"] is not None and marked.get(row["file_id"]) not in namesakes.NOT_THERE:
            if marked.get(row["file_id"]) != namesakes.KEPT:
                cutoff.setdefault(unit, []).append(row["id"])
            continue
        air = may_air_at(row["air_date_utc"])
        if air is None or air > now:
            continue
        missing.setdefault(unit, []).append(row["id"])
        aired[unit] = max(air, aired.get(unit, air))
    marked = namesakes.marked(conn, films=True)
    for row in wanted.wanted_movies(conn, below_cutoff):
        if row["id"] in movies_active:
            continue
        unit = Unit("movie", row["id"])
        out[unit] = parse_iso_utc(row["release_date"])
        mark = marked.get(row["file_id"])
        if row["file_id"] is None or mark in namesakes.NOT_THERE:
            missing.setdefault(unit, []).append(row["id"])
        elif mark != namesakes.KEPT:
            cutoff.setdefault(unit, []).append(row["id"])
    return WantedLists(
        missing=tuple(
            WantedUnit(u, tuple(s), aired.get(u), out.get(u)) for u, s in missing.items()
        ),
        cutoff_unmet=tuple(WantedUnit(u, tuple(s)) for u, s in cutoff.items() if u not in missing),
    )


def backoff(searches: int) -> timedelta:
    """The wait after the ``searches``-th search that found nothing."""
    if searches <= 0:
        return timedelta(0)
    # Past this the doubling is well over the cap; stopping here keeps the number small.
    return min(BACKOFF_FIRST * 2 ** min(searches - 1, 16), BACKOFF_MAX)


def next_search_at(
    now: datetime,
    *,
    pressed: bool = False,
    last_aired: datetime | None = None,
    last_searched_at: datetime | None = None,
    searches: int = 0,
    gave_up_at: datetime | None = None,
    not_before: datetime | None = None,
    out_at: datetime | None = None,
    unit: Unit | None = None,
    asked_at: datetime | None = None,
    unanswered: bool = False,
    counted_from: datetime | None = None,
) -> datetime:
    """When a missing unit is next due; a time at or before ``now`` means it is due now.

    ``searches`` and ``last_searched_at`` are its searches since it was last grabbed or
    reset, which was at ``counted_from``; ``not_before`` is a time its failure record holds it back until, and ``out_at``
    a movie's release date. Without ``unit`` it never turns weekly for its age, nor while
    its latest search is ``unanswered``: that one has not looked.
    """
    if pressed:
        return now
    if gave_up_at is not None:
        since = max(gave_up_at, last_searched_at or gave_up_at)
        return since + GAVE_UP_EVERY
    due = None
    if last_aired is not None:
        due = next(
            (
                last_aired + step
                for step in NEW_EPISODE_STEPS
                if last_searched_at is None or last_aired + step > last_searched_at
            ),
            None,
        )
    if due is None:
        due = now if last_searched_at is None else last_searched_at + backoff(searches)
    to_come = out_at is not None and out_at > now
    if unit is not None and last_searched_at is not None and not (to_come or unanswered):
        starts = (last_aired, out_at, asked_at, counted_from)
        started = max((t for t in starts if t is not None), default=None)
        # By when it is due, not by now, so that the time shown ahead is the one that comes.
        if started is not None and due - started >= DAILY_FOR:
            due = _weekly_slot(unit, last_searched_at + BACKOFF_MAX)
    if out_at is not None and out_at > now and last_searched_at is not None:
        due = max(due, min(last_searched_at + NOT_OUT_EVERY, out_at))
    if not_before is not None and not_before > due:
        return not_before
    return due


def spent_until(conn: sqlite3.Connection, unit: Unit, now: datetime) -> datetime | None:
    """Until when a season is not searched unless a person asks: it has had
    ``namesakes.SEARCHES_A_DAY`` searches in a day that an indexer answered, since an episode of it
    last came in or a person asked anew. None while it may be, for a film, and while an episode of
    it is new, as its post may come at any hour."""
    if unit.kind != "tv" or unit.season is None:
        return None
    for (value,) in conn.execute(
        "SELECT air_date_utc FROM engine_episodes WHERE series_id = ? AND season_number = ?",
        (unit.title_id, unit.season),
    ):
        air = may_air_at(value)
        if air is not None and timedelta(0) <= now - air <= NEW_EPISODE_STEPS[-1]:
            return None
    (arrived,) = conn.execute(
        "SELECT MAX(g.state_since) FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE g.kind = 'tv' AND g.title_id = ? AND e.season_number = ? AND g.state = 'imported'",
        (unit.title_id, unit.season),
    ).fetchone()
    since = max(
        (now - timedelta(days=1)).isoformat(),
        arrived or "",
        asked_anew(conn, unit.title_id).get(unit.season, ""),
    )
    heard = ("grabbed", "none_found", "none_taken", search_state.UNNAMED_PACKS)
    searches = conn.execute(
        "SELECT started_at FROM engine_search_jobs WHERE kind = 'tv' AND title_id = ?"
        " AND season_number = ? AND reason NOT IN ('press', 'chosen') AND started_at > ?"
        " AND outcome IN (SELECT value FROM json_each(?)) ORDER BY started_at DESC LIMIT ?",
        (
            unit.title_id,
            unit.season,
            since,
            json.dumps([*heard, search_state.ALL_LEFT_OUT]),
            namesakes.SEARCHES_A_DAY,
        ),
    ).fetchall()
    if len(searches) < namesakes.SEARCHES_A_DAY:
        return None
    return datetime.fromisoformat(searches[-1][0]) + timedelta(days=1)


def _weekly_slot(unit: Unit, earliest: datetime) -> datetime:
    """The first of the unit's weekly times from *earliest*; they differ between titles, so
    that a library taken in on one day is not all searched on one weekday."""
    first = _A_MONDAY + timedelta(hours=(unit.title_id * 31 + (unit.season or 0) * 53) % 168)
    return first - (first - earliest) // WEEKLY_EVERY * WEEKLY_EVERY


def asked_times(
    conn: sqlite3.Connection, units: Iterable[Unit]
) -> Callable[[Unit], datetime | None]:
    """When each of *units* last came to be wanted: its title added, pressed for, another copy asked
    of one of its downloads, or one of them failed. Automatic searches do not count, and a title
    whose every copy fails still settles, as it gives up."""
    times: dict[tuple[str, int, int | None], datetime] = {}
    ids: dict[str, set[int]] = {"movie": set(), "tv": set()}
    for unit in units:
        ids[unit.kind].add(unit.title_id)
    films, shows = (json.dumps(sorted(ids[kind])) for kind in ("movie", "tv"))
    for kind, title_id, season, at in conn.execute(
        "WITH films(id) AS (SELECT value FROM json_each(?)),"
        " shows(id) AS (SELECT value FROM json_each(?))"
        " SELECT 'movie', id, NULL, added_at FROM engine_movies WHERE id IN films"
        " UNION ALL SELECT 'tv', id, NULL, added_at FROM engine_series WHERE id IN shows"
        " UNION ALL SELECT kind, title_id, season_number, created_at FROM engine_search_jobs"
        " WHERE reason = 'press'"
        " AND (kind = 'movie' AND title_id IN films OR kind = 'tv' AND title_id IN shows)"
        " UNION ALL SELECT g.kind, g.title_id, e.season_number, g.state_since FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE (g.state = 'failed' OR g.state = 'cancelled' AND g.last_error LIKE ?)"
        " AND (g.kind = 'movie' AND g.title_id IN films OR g.kind = 'tv' AND g.title_id IN shows)",
        (films, shows, f"{TRIED_ANOTHER}%"),
    ):
        if (when := parse_iso_utc(at)) is not None:
            key = (kind, title_id, season)
            times[key] = max(when, times.get(key, when))

    def asked(unit: Unit) -> datetime | None:
        # A press for the whole show has no season and counts for each.
        keys = ((unit.kind, unit.title_id, s) for s in (None, unit.season))
        return max((times[k] for k in keys if k in times), default=None)

    return asked


def attempts(conn: sqlite3.Connection) -> dict[Unit, sqlite3.Row]:
    rows = conn.execute(
        "SELECT kind, title_id, season_number, failures, next_search_at,"
        f" CASE WHEN {GAVE_UP_SQL} THEN gave_up_at END AS gave_up_at FROM engine_wanted_attempts a"
    ).fetchall()
    return {
        Unit(r["kind"], r["title_id"], None if r["kind"] == "movie" else r["season_number"]): r
        for r in rows
    }


def held_until(
    conn: sqlite3.Connection, unit: Unit, record: sqlite3.Row | None, now: datetime
) -> datetime | None:
    """The time before which *unit* is not searched unasked, by its failure *record* and by the
    searches it has had (``spent_until``)."""
    failed = parse_iso_utc(record["next_search_at"]) if record else None
    return max(filter(None, (failed, spent_until(conn, unit, now))), default=None)


def _missing_due(
    conn: sqlite3.Connection, items: Iterable[WantedUnit], now: datetime
) -> list[DueSearch]:
    records = attempts(conn)
    items = list(items)
    asked_at = asked_times(conn, (i.unit for i in items))
    due: list[DueSearch] = []
    for item in items:
        progress = search_state.search_progress(conn, item.unit)
        record = records.get(item.unit)
        when = next_search_at(
            now,
            last_aired=item.last_aired,
            last_searched_at=progress.last_searched_at,
            searches=progress.searches,
            gave_up_at=parse_iso_utc(record["gave_up_at"]) if record else None,
            not_before=held_until(conn, item.unit, record, now),
            out_at=item.out_at,
            unit=item.unit,
            asked_at=asked_at(item.unit),
            unanswered=progress.unanswered,
            counted_from=progress.counted_from,
        )
        if when <= now:
            gave_up = record is not None and record["gave_up_at"] is not None
            new = (
                not gave_up
                and item.last_aired is not None
                and now - item.last_aired < NEW_EPISODE_FOR
            )
            due.append(DueSearch(item.unit, "new_episode" if new else "backlog"))
    return due


def _cutoff_due(
    conn: sqlite3.Connection, items: Iterable[WantedUnit], now: datetime
) -> list[DueSearch]:
    if search_state.sweep_waits(conn, now.isoformat()):
        return []
    since = now - timedelta(hours=1)
    recent = sum(
        1
        for (created,) in conn.execute(
            # One closed unstarted asked no indexer.
            "SELECT created_at FROM engine_search_jobs WHERE reason = 'cutoff' AND created_at > ?"
            " AND started_at IS NOT NULL",
            (since.isoformat(),),
        )
        if (t := parse_iso_utc(created)) is not None and t > since
    )
    room = CUTOFF_PER_HOUR - recent
    if room <= 0:
        return []
    ready: list[tuple[datetime | None, Unit]] = []
    for item in items:
        last = search_state.search_progress(conn, item.unit).last_searched_at
        if last is None or last <= now - CUTOFF_AGAIN_AFTER:
            ready.append((last, item.unit))
    ready.sort(key=_oldest_first)
    passes_over = allowance.sweep_passes_over(conn, now)
    full = search_state.full_titles(conn)
    due = (
        DueSearch(unit, "cutoff")
        for _, unit in ready
        if (unit.kind, unit.title_id) not in full and not passes_over(unit)
    )
    return list(islice(due, room))


def _oldest_first(entry: tuple[datetime | None, Unit]) -> tuple[datetime, int, int]:
    last, unit = entry
    return (last or _NEVER, unit.title_id, unit.season or 0)


def due_searches(conn: sqlite3.Connection, now: datetime) -> list[DueSearch]:
    """The searches to queue now: missing units that are due, then the cutoff sweep's share.

    A unit with a search already waiting is left out, unless a new episode of it is to go ahead
    of the backlog. Old finished searches are deleted first.
    """
    search_state.prune_finished(conn, (now - JOB_KEPT_FOR).isoformat())
    found = wanted_lists(conn, now)
    waiting = search_state.waiting_units(conn)
    ahead = search_state.waiting_units(conn, ranked_from="retry")
    missing = [i for i in found.missing if i.unit not in ahead]
    return [
        *(
            d
            for d in _missing_due(conn, missing, now)
            if d.reason == "new_episode" or d.unit not in waiting
        ),
        *_cutoff_due(conn, (i for i in found.cutoff_unmet if i.unit not in waiting), now),
    ]
