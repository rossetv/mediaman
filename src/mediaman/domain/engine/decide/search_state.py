"""The queue of searches waiting to run, and how long a season or movie has been searched for.

A queued search is an engine_search_jobs row not yet started; claiming it stamps started_at.
Each unit (a movie, or one season) has at most one search waiting: asking again raises the
waiting one's priority. A search is claimed by priority, then age, and only while what it is
for is still wanted: an evicted or unwanted one is closed unstarted, with the outcome saying
why, and never counts as a search. Writes commit before they return, as the state store's do.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from mediaman.domain.engine.api import DELETED_BY_HAND, STOPPED
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.library import presence, wanted
from mediaman.domain.engine.state import (
    GAVE_UP_SQL,
    SEARCH_REASONS,
    TRIED_ANOTHER,
    own_transaction,
)
from mediaman.shared.time import parse_iso_utc

#: How a search's job is ranked against others waiting. A person's press goes first.
PRIORITIES = {"press": 100, "new_episode": 50, "retry": 0, "cutoff": -50, "backlog": -50}
#: The longest a sweep's search waits behind the backlog's: only one waits at a time, and a long
#: backlog would else let an upgrade be searched for once in days.
SWEEP_BEHIND_AT_MOST = timedelta(hours=6)
#: Outcomes of a search closed when claimed, without running.
EVICTED = "evicted"
NOT_WANTED = "not_wanted"
#: A sweep's search closed unrun: no upgrade would be sent for its title now, or an older
#: sweep's search still waits.
HELD_BACK = "held_back"
#: Outcome of a search its process stopped part-way through.
INTERRUPTED = "interrupted"
#: Outcome of a search closed after its process stopped part-way through it too many times.
FAILED = "failed"
#: How many times a search may stop its process before it is closed instead of queued again.
MAX_INTERRUPTIONS = 3


#: How a search ends that the indexers' daily limits stopped. It was never made: it counts as no
#: search.
DAILY_LIMIT = "daily_limit"
#: How a search ends whose finds all wait their turn behind others of the title: no try. A search
#: still waiting is marked so while it waits for that turn.
IN_LINE = "in_line"
#: So many downloads of one title are on their way at a time.
AT_ONCE = 4
#: A row of ``engine_grabs`` named g whose import waits for a disk or a viewer: none of its files
#: is on its way in, and one is still to go in or to take an old file's place.
_IMPORT_STANDS_SQL = (
    "g.state = 'importing' AND EXISTS (SELECT 1 FROM engine_import_steps s WHERE s.grab_id = g.id"
    " AND s.step IN ('planned', 'recorded', 'old_removed')) AND NOT EXISTS (SELECT 1"
    " FROM engine_import_steps s WHERE s.grab_id = g.id AND s.step IN ('transferring', 'verified'))"
)
#: How a search ends that found a release only want of room kept out.
NO_SPACE = "no_space"
#: The same of one that may be another title's, which no title goes to make room for.
UNSURE_NO_SPACE = "unsure_no_space"
#: How a search ends that was made as there was room at last, and that an indexer which had the
#: release did not answer.
UNHEARD = "unheard"
#: How a search ends that no indexer answered.
UNAVAILABLE = "unavailable"
#: How a search ends that brought nothing and showed that the release a person chose is gone.
CHOSEN_GONE = "chosen_gone"
#: The same of one that can be taken no more, as what it was for came another way, say.
CHOSEN_OVER = "chosen_over"
#: The ``engine_meta`` key of the turns the indexers owe, as [indexer id, unit, since when].
_OWED_KEY = "owed_searches"
#: What the ``engine_meta`` keys of the backlog's last ask by a name start with, one a unit.
_BY_NAME = "by_name:"
#: The same of a person's last press for a unit: a search it finds waiting keeps its own time.
_PRESSED = "pressed:"
#: How a search ends that found, of what is missing, only packs left out for their videos' names.
UNNAMED_PACKS = "unnamed_packs"
#: A search whose find is all of release groups that are left out, told as one that took none.
ALL_LEFT_OUT = "all_left_out"


@dataclass(frozen=True)
class SearchProgress:
    """How a season or movie has been searched for since it was last grabbed or reset."""

    #: When the first of these searches was asked for; None when none was.
    searching_since: datetime | None = None
    #: The searches that ran.
    searches: int = 0
    #: When the latest of them started.
    last_searched_at: datetime | None = None
    #: One of them waits or runs now; ``retrying`` when it is for another copy.
    looking: bool = False
    retrying: bool = False
    #: How the latest that ran to its end did; "" where none has.
    outcome: str = ""
    #: The latest to finish found a release that only lacked room on the disk.
    no_space: bool = False
    #: The latest to finish found only packs left out for their videos' names.
    unnamed_packs: bool = False
    #: The latest to finish got no answer: from any indexer, or for the release it found.
    unanswered: bool = False
    #: The latest grab or reset of failures, from when these searches count; None before any.
    counted_from: datetime | None = None
    #: What is missing waits its turn behind the title's downloads under way: nothing looks.
    in_line: bool = False
    #: The outcome is ``ALL_LEFT_OUT``, which ``outcome`` tells as "none_taken".
    all_left_out: bool = False


def _season_param(unit: Unit) -> int | None:
    return unit.season if unit.kind == "tv" else None


def enqueue(
    conn: sqlite3.Connection,
    unit: Unit,
    reason: str,
    now: str,
    *,
    requested_by: int | None = None,
) -> int:
    """Queue a search for ``unit`` and return its job id.

    When one is already waiting for the unit, that job is returned instead, taking this
    reason and priority when they rank higher.
    """
    if reason not in SEARCH_REASONS:
        raise ValueError(f"unknown search reason: {reason!r}")
    priority = PRIORITIES[reason]
    season = _season_param(unit)
    with own_transaction(conn):
        row = conn.execute(
            "SELECT id, priority, reason, outcome FROM engine_search_jobs"
            " WHERE kind = ? AND title_id = ?"
            " AND season_number IS ? AND started_at IS NULL AND finished_at IS NULL"
            " ORDER BY id LIMIT 1",
            (unit.kind, unit.title_id, season),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason,"
                " priority, requested_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (unit.kind, unit.title_id, season, reason, priority, requested_by, now),
            )
            return int(cur.lastrowid or 0)
        if reason == "retry":  # what it is for waits for nothing
            conn.execute("UPDATE engine_search_jobs SET outcome = NULL WHERE id = ?", (row["id"],))
        if priority > row["priority"]:
            # When it was last asked for is read from here. A press that waits keeps its place,
            # and a retry its time, as it is no new asking for what a person stopped.
            if reason == "press" and row["reason"] != "retry":
                conn.execute(
                    "UPDATE engine_search_jobs SET created_at = ? WHERE id = ?", (now, row["id"])
                )
            conn.execute(
                "UPDATE engine_search_jobs SET reason = ?, priority = ?,"
                " requested_by = COALESCE(?, requested_by) WHERE id = ?",
                (reason, priority, requested_by, row["id"]),
            )
        return int(row["id"])


def _pressed_key(unit: Unit) -> str:
    return f"{_PRESSED}{unit.kind}:{unit.title_id}:{_season_param(unit)}"


def note_press(conn: sqlite3.Connection, unit: Unit, now: str) -> None:
    """Keep that a person pressed for *unit* at *now*."""
    with own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (_pressed_key(unit), now),
        )


def asked_at(conn: sqlite3.Connection, unit: Unit) -> str:
    """When *unit* was last pressed for or a search of it planned; when its title was added if
    neither is known."""
    table = "engine_movies" if unit.kind == "movie" else "engine_series"
    row = conn.execute(
        "SELECT MAX(at) FROM (SELECT created_at AS at FROM engine_search_jobs WHERE kind = ?"  # nosec B608
        " AND title_id = ? AND (season_number IS ? OR season_number IS NULL)"
        " AND reason NOT IN ('retry', 'chosen')"
        # A download deleted in the client is written down as a search of the backlog.
        " AND COALESCE(outcome, '') != 'deleted_by_hand'"
        " UNION ALL SELECT value FROM engine_meta WHERE key = ?"
        f" UNION ALL SELECT added_at FROM {table} WHERE id = ?)",
        (unit.kind, unit.title_id, _season_param(unit), _pressed_key(unit), unit.title_id),
    ).fetchone()
    return str(row[0] or "")


def gave_up_at(conn: sqlite3.Connection, unit: Unit) -> str | None:
    """When the season, or film, gave up; None where it has not."""
    row = conn.execute(
        "SELECT a.gave_up_at FROM engine_wanted_attempts a WHERE a.kind = ? AND a.title_id = ?"  # nosec B608
        f" AND a.season_number = ? AND {GAVE_UP_SQL}",
        (unit.kind, unit.title_id, -1 if unit.kind == "movie" else unit.season),
    ).fetchone()
    return None if row is None else str(row[0])


def _end_given_up(conn: sqlite3.Connection, now: str) -> None:
    """Close each search that stood in line when its season gave up: nothing more of it is
    fetched from the line. The planner's weekly look for it is asked later, and runs."""
    lined = conn.execute(
        "SELECT id, kind, title_id, season_number, created_at FROM engine_search_jobs"
        " WHERE outcome = ? AND started_at IS NULL AND finished_at IS NULL",
        (IN_LINE,),
    ).fetchall()
    over = [
        (now, HELD_BACK, job["id"])
        for job in lined
        if job["created_at"] <= (gave_up_at(conn, _unit(job)) or "")
    ]
    if over:
        with own_transaction(conn):
            conn.executemany(
                "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE id = ?", over
            )


def mark_in_line(conn: sqlite3.Connection, job_ids: Collection[int]) -> None:
    """Keep that the waiting searches *job_ids* wait their turn."""
    with own_transaction(conn):
        conn.executemany(
            "UPDATE engine_search_jobs SET outcome = ? WHERE id = ? AND started_at IS NULL"
            " AND finished_at IS NULL",
            [(IN_LINE, job_id) for job_id in job_ids],
        )


def end_wait(conn: sqlite3.Connection, unit: Unit, outcome: str) -> None:
    """The last search of the unit, which found something that waited for room, ended as *outcome*
    after all."""
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_search_jobs SET outcome = ? WHERE outcome = ? AND id = (SELECT MAX(id)"
            " FROM engine_search_jobs WHERE kind = ? AND title_id = ? AND season_number IS ?"
            # A copy a person chose, kept beside the searches, never ran.
            " AND started_at IS NOT NULL AND finished_at IS NOT NULL)",
            (outcome, NO_SPACE, unit.kind, unit.title_id, _season_param(unit)),
        )


def is_wanted(conn: sqlite3.Connection, unit: Unit) -> bool:
    """Whether the unit is still to be searched for."""
    job = {"kind": unit.kind, "title_id": unit.title_id, "season_number": unit.season}
    return _unwanted(conn, job) is None


def _unwanted(conn: sqlite3.Connection, job: sqlite3.Row | Mapping[str, Any]) -> str | None:
    """Why the job's unit is no longer to be searched for, or None while it is."""
    if job["kind"] == "movie":
        movie = conn.execute(
            "SELECT monitored, evicted_at FROM engine_movies WHERE id = ?", (job["title_id"],)
        ).fetchone()
        if movie is not None and movie["evicted_at"] is not None:
            return EVICTED
        return None if movie is not None and movie["monitored"] else NOT_WANTED
    season = job["season_number"]
    seasons = conn.execute(
        "SELECT n.monitored, n.evicted_at, s.monitored AS series_monitored"
        " FROM engine_seasons n JOIN engine_series s ON s.id = n.series_id"
        " WHERE n.series_id = ? AND (? IS NULL OR n.season_number = ?)",
        (job["title_id"], season, season),
    ).fetchall()
    if season is not None and any(n["evicted_at"] is not None for n in seasons):
        return EVICTED
    if not any(n["series_monitored"] for n in seasons):
        return NOT_WANTED
    episode = conn.execute(
        "SELECT 1 FROM engine_episodes e JOIN engine_seasons n"
        " ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " WHERE e.series_id = ? AND (? IS NULL OR e.season_number = ?)"
        " AND n.monitored = 1 AND n.evicted_at IS NULL AND e.monitored = 1"
        " AND e.numbering_review = 0 LIMIT 1",
        (job["title_id"], season, season),
    ).fetchone()
    if episode is not None:
        return None
    if season is None and seasons and all(n["evicted_at"] is not None for n in seasons):
        return EVICTED
    return NOT_WANTED


def _unit(job: sqlite3.Row) -> Unit:
    return Unit(job["kind"], job["title_id"], job["season_number"])


def _passed_over(conn: sqlite3.Connection, now: datetime) -> set[Unit]:
    """The units with a sweep's search waiting that the sweep is now to leave be."""
    waiting = conn.execute(
        "SELECT kind, title_id, season_number FROM engine_search_jobs"
        " WHERE reason = 'cutoff' AND started_at IS NULL AND finished_at IS NULL"
    ).fetchall()
    if not waiting:
        return set()
    passes_over = allowance.sweep_passes_over(conn, now)
    return {unit for unit in map(_unit, waiting) if passes_over(unit)}


def held_for_library(conn: sqlite3.Connection) -> list[int]:
    """The waiting searches for titles whose library's disk is away: they wait for it. Not the
    sweep's, which is closed unrun then."""
    waiting = conn.execute(
        "SELECT id, kind, title_id FROM engine_search_jobs"
        " WHERE started_at IS NULL AND finished_at IS NULL AND reason != 'cutoff'"
    ).fetchall()
    away = presence.titles_away(conn) if waiting else set()
    return [job["id"] for job in waiting if (job["kind"], job["title_id"]) in away]


def full_titles(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The titles so many of whose downloads are on their way, or not yet judged, that the rest
    waits. Not one held, nor one whose import waits: a disk or a viewer it waits for must not stop
    the others. Nor one that may stand for days, as those before it ended with nothing blamed."""
    # Imported here: it queues searches through this module.
    from mediaman.domain.engine.failures import may_stand

    return {
        (kind, title_id)
        for kind, title_id, ids in conn.execute(
            "SELECT kind, title_id, json_group_array(g.id) FROM engine_grabs g"  # nosec B608
            " WHERE state IN ('sending', 'queued', 'downloading', 'completed', 'importing')"
            f" AND NOT ({_IMPORT_STANDS_SQL}) GROUP BY kind, title_id HAVING COUNT(*) >= ?",
            (AT_ONCE,),
        ).fetchall()
        if sum(not may_stand(conn, grab_id) for grab_id in json.loads(ids)) >= AT_ONCE
    }


def held(conn: sqlite3.Connection, now: str, ahead: Collection[int] = ()) -> list[int]:
    """The waiting searches not to run yet: ``held_for_library``, and those of titles enough of
    which is on its way, which are marked as in line. Not those for a next or another copy, nor
    those of *ahead*. The sweep's is closed unrun by ``claim_next``, and one in line for a season
    that gave up is closed here."""
    _end_given_up(conn, now)
    full = full_titles(conn)
    in_line = []
    if full:
        in_line = [
            job
            for job in conn.execute(
                "SELECT id, kind, title_id, outcome FROM engine_search_jobs WHERE started_at IS NULL"
                " AND finished_at IS NULL AND reason NOT IN ('cutoff', 'retry')"
            ).fetchall()
            if (job["kind"], job["title_id"]) in full and job["id"] not in ahead
        ]
    if unmarked := [job["id"] for job in in_line if job["outcome"] != IN_LINE]:
        mark_in_line(conn, unmarked)
    return [*held_for_library(conn), *(job["id"] for job in in_line)]


def claim_next(
    conn: sqlite3.Connection,
    now: str,
    *,
    backlog: bool = True,
    first: Unit | None = None,
    ahead: Collection[int] = (),
    unpaced: Collection[int] = (),
) -> sqlite3.Row | None:
    """Start the waiting search that ranks first and return its job row; None when none waits.

    Searches for what is evicted or no longer wanted are closed on the way, unstarted, as is
    the sweep's for a title no upgrade would be sent for now: one closed unrun does not count
    as a search, so the sweep comes back to it.

    Without *backlog* the searches of its rank wait, as the day has yet to come to their turn,
    but for those of *unpaced*, which ask no indexer. With it, one left waiting from before
    today (UTC) goes next after each search of a higher rank, a person's aside: new episodes
    would else keep it waiting day after day. Of those of its rank a sweep's search that has
    waited ``SWEEP_BEHIND_AT_MOST`` goes ahead, then the search for the unit *first*. One for a library whose disk is away waits, and one of a title
    enough of which is on its way (``held``).
    """
    at = datetime.fromisoformat(now)
    # Before the transaction: they read disks.
    passed_over = _passed_over(conn, at)
    waits = held(conn, now, ahead)
    full = full_titles(conn)
    with own_transaction(conn):
        while True:
            job: sqlite3.Row | None = conn.execute(
                "SELECT *, (priority = :backlog AND created_at < :today AND (SELECT priority"
                " FROM engine_search_jobs WHERE started_at IS NOT NULL"
                " ORDER BY started_at DESC, id DESC LIMIT 1) > :backlog) AS left_behind"
                " FROM engine_search_jobs WHERE started_at IS NULL AND finished_at IS NULL"
                " AND (:open OR priority > :backlog"
                " OR id IN (SELECT value FROM json_each(:unpaced)))"
                " AND id NOT IN (SELECT value FROM json_each(:held))"
                " ORDER BY priority >= :press DESC, left_behind DESC, priority DESC,"
                " (reason = 'cutoff' AND created_at < :overdue) DESC,"
                " (kind = :kind AND title_id = :title AND season_number IS :season) DESC,"
                " created_at, id LIMIT 1",
                {
                    "kind": first and first.kind,
                    "title": first and first.title_id,
                    "season": first and _season_param(first),
                    "open": backlog,
                    "held": json.dumps(waits),
                    "unpaced": json.dumps(list(unpaced)),
                    "today": now[: len("YYYY-MM-DD")],
                    "overdue": (at - SWEEP_BEHIND_AT_MOST).isoformat(),
                    "press": PRIORITIES["press"],
                    "backlog": PRIORITIES["backlog"],
                },
            ).fetchone()
            if job is None:
                return None
            why = _unwanted(conn, job)
            # A better copy never stands in line: it would stop the sweep for every title.
            if job["reason"] == "cutoff" and (
                _unit(job) in passed_over or (job["kind"], job["title_id"]) in full
            ):
                why = why or HELD_BACK
            if why is None:
                conn.execute(
                    "UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (now, job["id"])
                )
                started: sqlite3.Row | None = conn.execute(
                    "SELECT * FROM engine_search_jobs WHERE id = ?", (job["id"],)
                ).fetchone()
                return started
            conn.execute(
                "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE id = ?",
                (now, why, job["id"]),
            )


def sweep_waits(conn: sqlite3.Connection, now: str) -> bool:
    """Whether a sweep's search waits to run. Only the oldest is left waiting: any beside it are
    closed unrun, as they would all run at once when the daily limits let them."""
    with own_transaction(conn):
        waiting = conn.execute(
            "SELECT id FROM engine_search_jobs WHERE reason = 'cutoff' AND started_at IS NULL"
            " AND finished_at IS NULL ORDER BY created_at, id"
        ).fetchall()
        conn.executemany(
            "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE id = ?",
            [(now, HELD_BACK, job["id"]) for job in waiting[1:]],
        )
    return bool(waiting)


def end_retries(conn: sqlite3.Connection, kind: str, tmdb_id: int, now: str) -> None:
    """Close the title's searches for another copy still waiting, unrun: a person stopped
    them. Nothing takes the place of the files they were for by itself until they are wanted
    again."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE kind = ?"  # nosec B608
            " AND reason = 'retry' AND started_at IS NULL AND finished_at IS NULL"
            f" AND title_id IN (SELECT id FROM {table} WHERE tmdb_id = ?)",
            (now, NOT_WANTED, kind, tmdb_id),
        )
        grabs = conn.execute(
            f"SELECT g.id FROM engine_grabs g WHERE g.kind = ? AND g.state = 'cancelled'"  # nosec B608
            " AND g.origin = 'upgrade' AND g.last_error = ?"
            f" AND g.title_id IN (SELECT id FROM {table} WHERE tmdb_id = ?)"
            # Not one whose file a later download took the place of.
            " AND NOT EXISTS (SELECT 1 FROM engine_grab_items i"
            " JOIN engine_grab_items j ON j.episode_id = i.episode_id OR j.movie_id = i.movie_id"
            " JOIN engine_grabs n ON n.id = j.grab_id"
            " WHERE i.grab_id = g.id AND n.id > g.id AND n.state != 'failed')",
            (kind, TRIED_ANOTHER, tmdb_id),
        ).fetchall()
    for grab in grabs:
        wanted.stop_upgrades(conn, grab["id"])


def other_copy(conn: sqlite3.Connection, kind: str, tmdb_id: int) -> str | None:
    """How a try for another copy of the title stands: ``looking`` while its retry search
    waits or runs, the search's outcome when that is the last search of the title to have
    finished, and None otherwise."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    row = conn.execute(
        "SELECT j.reason, j.finished_at, j.outcome FROM engine_search_jobs j"
        f" JOIN {table} t ON t.id = j.title_id WHERE j.kind = ? AND t.tmdb_id = ?"
        " AND (j.finished_at IS NOT NULL OR j.reason = 'retry')"
        # A copy a person chose waits by itself: it is no search.
        " AND j.reason != 'chosen'"
        " ORDER BY j.finished_at IS NOT NULL, j.finished_at DESC, j.id DESC LIMIT 1",
        (kind, tmdb_id),
    ).fetchone()
    if row is None or row["reason"] != "retry":
        return None
    return "looking" if row["finished_at"] is None else str(row["outcome"])


def requeue_interrupted(conn: sqlite3.Connection, now: str) -> int:
    """Close each search a stopped process had started and never finished, and queue it again
    in its old place; returns how many. Only safe before any search runs in this process: a
    running one looks the same.

    The closed job keeps what it found, so a second run never doubles its candidates. When a
    search already waits for the unit, that one takes the higher priority instead. A search
    stopped ``MAX_INTERRUPTIONS`` times (each queued copy keeps the first one's creation time,
    which links them) is closed as failed and not queued again, so one that kills the process
    does not do so on every restart; the planner asks for it again later.
    """
    with own_transaction(conn):
        orphans = conn.execute(
            "SELECT * FROM engine_search_jobs WHERE started_at IS NOT NULL"
            " AND finished_at IS NULL ORDER BY id"
        ).fetchall()
        for job in orphans:
            conn.execute(
                "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE id = ?",
                (now, INTERRUPTED, job["id"]),
            )
            stopped = conn.execute(
                "SELECT COUNT(*) FROM engine_search_jobs WHERE kind = ? AND title_id = ?"
                " AND season_number IS ? AND created_at = ? AND outcome = ?",
                (
                    job["kind"],
                    job["title_id"],
                    job["season_number"],
                    job["created_at"],
                    INTERRUPTED,
                ),
            ).fetchone()[0]
            if stopped >= MAX_INTERRUPTIONS:
                conn.execute(
                    "UPDATE engine_search_jobs SET outcome = ? WHERE id = ?", (FAILED, job["id"])
                )
                continue
            waiting = conn.execute(
                "SELECT id, priority FROM engine_search_jobs WHERE kind = ? AND title_id = ?"
                " AND season_number IS ? AND started_at IS NULL AND finished_at IS NULL"
                " ORDER BY id LIMIT 1",
                (job["kind"], job["title_id"], job["season_number"]),
            ).fetchone()
            if waiting is None:
                conn.execute(
                    "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason,"
                    " priority, requested_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        job["kind"],
                        job["title_id"],
                        job["season_number"],
                        job["reason"],
                        job["priority"],
                        job["requested_by"],
                        job["created_at"],
                    ),
                )
            elif job["priority"] > waiting["priority"]:
                conn.execute(
                    "UPDATE engine_search_jobs SET reason = ?, priority = ?,"
                    " requested_by = COALESCE(?, requested_by) WHERE id = ?",
                    (job["reason"], job["priority"], job["requested_by"], waiting["id"]),
                )
    return len(orphans)


def prune_finished(conn: sqlite3.Connection, before: str) -> int:
    """Delete the searches that finished and were created before *before*; returns how many.

    Their candidates go with them. Waiting and running searches are never touched.
    """
    with own_transaction(conn):
        cur = conn.execute(
            "DELETE FROM engine_search_jobs WHERE finished_at IS NOT NULL AND created_at < ?",
            (before,),
        )
    return cur.rowcount


def waiting_units(conn: sqlite3.Connection, ranked_from: str = "backlog") -> set[Unit]:
    """The units that have a search queued and not yet started, one that ranks at least as high
    as a search of the reason *ranked_from*."""
    rows = conn.execute(
        "SELECT kind, title_id, season_number FROM engine_search_jobs"
        " WHERE started_at IS NULL AND finished_at IS NULL AND priority >= ?",
        (PRIORITIES[ranked_from],),
    ).fetchall()
    return {_unit(r) for r in rows}


# --- Turns an indexer owes -----------------------------------------------


def _owed(conn: sqlite3.Connection) -> list[tuple[int, Unit, str]]:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_OWED_KEY,)).fetchone()
    return [(i, Unit(*unit), since) for i, unit, since in json.loads(row[0])] if row else []


def _keep_owed(conn: sqlite3.Connection, owed: list[tuple[int, Unit, str]]) -> None:
    rows = [(i, (u.kind, u.title_id, u.season), since) for i, u, since in owed]
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (_OWED_KEY, json.dumps(rows)),
    )


def note_turns(
    conn: sqlite3.Connection,
    unit: Unit,
    now: str,
    *,
    asked: Collection[int],
    missed: Collection[int],
) -> None:
    """Keep that a search for *unit* asked the indexers *asked*, and that the daily limits of
    those *missed* kept it from them: each then owes the unit a turn, the longest owed first."""
    with own_transaction(conn):
        before = _owed(conn)
        owed = [o for o in before if not (o[1] == unit and o[0] in asked)]
        there = {i for i, u, _ in owed if u == unit}
        owed += [(i, unit, now) for i in sorted(missed) if i not in there]
        if owed != before:
            _keep_owed(conn, owed)


def owes_turns(conn: sqlite3.Connection) -> set[int]:
    """The indexers that owe any unit a turn."""
    return {i for i, _, _ in _owed(conn)}


def queue_owed(
    conn: sqlite3.Connection, indexers: Collection[int], missing: set[Unit]
) -> Unit | None:
    """Queue the backlog's search any of *indexers* has owed the longest and return its unit;
    None when they owe none. What is no longer *missing* is owed nothing. One for a library whose
    disk is away, or a title enough of which is on its way, stays owed until it is not."""
    away = presence.titles_away(conn) | full_titles(conn)  # before the transaction: it reads disks
    with own_transaction(conn):
        before = _owed(conn)
        owed = [o for o in before if o[1] in missing]
        if owed != before:
            _keep_owed(conn, owed)
    first = next(
        (
            (unit, since)
            for i, unit, since in owed
            if i in indexers and (unit.kind, unit.title_id) not in away
        ),
        None,
    )
    if first is None:
        return None
    unit, since = first
    enqueue(conn, unit, "backlog", since)
    return unit


# --- Turns of a title's names ---------------------------------------------


def _by_name_key(unit: Unit) -> str:
    return f"{_BY_NAME}{unit.kind}:{unit.title_id}:{_season_param(unit)}"


def last_by_name(conn: sqlite3.Connection, unit: Unit) -> tuple[datetime, bool] | None:
    """When the backlog last asked for *unit* by a name alone, and whether by its other name, so
    that its own is next; its first search counts as such a one."""
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (_by_name_key(unit),)
    ).fetchone()
    if row is None:
        return None
    at, other = json.loads(row[0])
    return datetime.fromisoformat(at), other


def note_by_name(conn: sqlite3.Connection, unit: Unit, now: str, *, other: bool) -> None:
    with own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (_by_name_key(unit), json.dumps([now, other])),
        )


def backlog_waits(conn: sqlite3.Connection, indexer_id: int) -> bool:
    """Whether a search of the backlog waits for the indexer's turn, and not for the disk of its
    library or for room among its title's downloads."""
    waiting = conn.execute(
        "SELECT kind, title_id FROM engine_search_jobs WHERE reason = 'backlog'"
        " AND started_at IS NULL AND finished_at IS NULL"
    ).fetchall()
    titles = {(job["kind"], job["title_id"]) for job in waiting}
    titles |= {(unit.kind, unit.title_id) for i, unit, _ in _owed(conn) if i == indexer_id}
    return bool(titles and titles - presence.titles_away(conn) - full_titles(conn))


def failed_items(conn: sqlite3.Connection, unit: Unit) -> frozenset[int]:
    """The episodes (or the film) of the unit's title whose last download failed, by a fault of
    its own."""
    return _last_ended(conn, unit, "g.state = 'failed' AND NOT g.our_fault")


def stopped_items(conn: sqlite3.Connection, unit: Unit) -> frozenset[int]:
    """The episodes (or the film) of the unit's title whose last download a person stopped, here
    or by deleting it in the download client, since the unit was last pressed or planned for."""
    by_them = (STOPPED, DELETED_BY_HAND, "cancelled by request")
    marks = ", ".join("?" for _ in by_them)
    so = f"g.state = 'cancelled' AND g.last_error IN ({marks}) AND g.state_since >= ?"
    return _last_ended(conn, unit, so, (*by_them, asked_at(conn, unit)))


def _last_ended(
    conn: sqlite3.Connection, unit: Unit, so: str, params: tuple[str, ...] = ()
) -> frozenset[int]:
    """The episodes (or the film) of the unit's title whose latest download ended *so*, a
    condition on ``engine_grabs g`` with *params*."""
    return frozenset(
        row[0]
        for row in conn.execute(
            "SELECT COALESCE(i.episode_id, i.movie_id) AS slot FROM engine_grab_items i"
            " JOIN engine_grabs g ON g.id = i.grab_id WHERE g.kind = ? AND g.title_id = ?"
            f" GROUP BY slot HAVING MAX(g.id) = MAX(CASE WHEN {so} THEN g.id END)",  # nosec B608
            (unit.kind, unit.title_id, *params),
        )
    )


def _latest(values: list[str | None]) -> datetime | None:
    times = [t for t in map(parse_iso_utc, values) if t is not None]
    return max(times) if times else None


def _window_start(conn: sqlite3.Connection, unit: Unit) -> datetime | None:
    """Since when searches count: the latest grab for the unit, or reset of its failures."""
    if unit.kind == "movie":
        grabs = conn.execute(
            "SELECT g.created_at FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " WHERE i.movie_id = ?",
            (unit.title_id,),
        ).fetchall()
    else:
        grabs = conn.execute(
            "SELECT g.created_at FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " JOIN engine_episodes e ON e.id = i.episode_id"
            " WHERE e.series_id = ? AND (? IS NULL OR e.season_number = ?)",
            (unit.title_id, unit.season, unit.season),
        ).fetchall()
    resets = conn.execute(
        "SELECT reset_at FROM engine_wanted_attempts WHERE kind = ? AND title_id = ?"
        " AND (? IS NULL OR season_number = ?)",
        (unit.kind, unit.title_id, *(2 * [-1 if unit.kind == "movie" else unit.season])),
    ).fetchall()
    return _latest([r[0] for r in grabs] + [r[0] for r in resets])


def search_progress(conn: sqlite3.Connection, unit: Unit) -> SearchProgress:
    """The searches for a movie, or a season (with those for the whole show), since the unit
    was last grabbed or its failures reset. A search closed unstarted does not count, nor one
    the daily limits stopped."""
    season = _season_param(unit)
    start = _window_start(conn, unit)
    jobs = conn.execute(
        "SELECT id, reason, created_at, started_at, finished_at, outcome FROM engine_search_jobs"
        " WHERE kind = ? AND title_id = ?"
        " AND (season_number IS ? OR season_number IS NULL)"
        " AND NOT (started_at IS NULL AND finished_at IS NOT NULL)"
        " AND (? IS NULL OR created_at > ? OR started_at IS NULL)",
        (unit.kind, unit.title_id, season, *(2 * [None if start is None else start.isoformat()])),
    ).fetchall()
    return progress_of_jobs(jobs, start)


def progress_of_jobs(
    jobs: Iterable[sqlite3.Row], start: datetime | None, waited: Collection[int] = ()
) -> SearchProgress:
    """``SearchProgress`` of a unit's search jobs, those closed unstarted left out, counting
    those created after *start* and those not yet started, which are for what the latest grab
    did not bring. One the daily limits stopped counts as no search, but is told as how the
    latest ended. One still waiting looks only where a person waits for it: a press, or a job of
    *waited*; none does while it is in line."""
    asked, started = [], []
    ended: list[tuple[str, str]] = []
    finished: list[tuple[str, str]] = []
    looking = retrying = in_line = False
    for job in jobs:
        created = parse_iso_utc(job["created_at"])
        waits = job["started_at"] is None and job["finished_at"] is None
        if created is None or (start is not None and created <= start and not waits):
            continue
        if job["outcome"] == DAILY_LIMIT:
            ended.append((job["finished_at"], DAILY_LIMIT))
            continue
        if job["outcome"] == IN_LINE and job["finished_at"] is not None:
            continue  # what it found waits: the search for that is the one that counts
        asked.append(created)
        ran = parse_iso_utc(job["started_at"])
        if ran is not None:
            started.append(ran)
        if waits and job["outcome"] == IN_LINE:
            in_line = True
        elif job["finished_at"] is None:
            # Else it may wait hours for its turn, or for the daily limit to start again.
            looking = looking or ran is not None or job["reason"] == "press" or job["id"] in waited
            retrying = retrying or job["reason"] == "retry"
        else:
            finished.append((job["finished_at"], str(job["outcome"] or "")))
            if job["outcome"] != INTERRUPTED:
                ended.append(finished[-1])
    last = max(finished, default=("", ""))[1]
    in_line = in_line and not looking
    told = max(ended)[1] if ended else ""
    all_left_out = not in_line and told == ALL_LEFT_OUT
    if told == ALL_LEFT_OUT:
        told = "none_taken"
    return SearchProgress(
        searching_since=min(asked) if asked else None,
        searches=len(started),
        last_searched_at=max(started) if started else None,
        looking=looking,
        retrying=retrying,
        outcome=IN_LINE if in_line else told,
        no_space=last == NO_SPACE,
        unnamed_packs=last == UNNAMED_PACKS,
        unanswered=last in (UNAVAILABLE, "not_fetched"),
        counted_from=start,
        in_line=in_line,
        all_left_out=all_left_out,
    )
