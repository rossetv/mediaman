"""Reads and writes of ``user_picks`` and ``user_pick_runs``: each person's own picks.

Every read and write of a pick names the username it belongs to: another person's pick
does not exist here, whatever the role of who asks.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from mediaman.core.time import parse_iso_strict_utc
from mediaman.services.ai.options import option
from mediaman.services.openai.recommendations.repository import SuggestionDetail
from mediaman.services.openai.recommendations.taste import read_taste

#: How long a person's picks are new enough to come first, and to be emailed.
PICKS_LAST = timedelta(days=28)
#: The most picks of a person shown at once: the newest still fresh, of any batch.
POOL = 40
#: Refreshes one person may start in 24 hours, failed ones included; everyone's together are
#: an admin's setting, as are the days a person waits after one that made picks.
TRIES_PER_DAY = 3
# A run left unfinished this long ago died with its process.
_RUN_STALE = timedelta(minutes=30)
#: The longest a run may go on, well inside the stale mark, so a stalled read or a slow write at
#: its end still finishes before another run may start on top of it.
RUN_MOST = _RUN_STALE - timedelta(minutes=5)

_COLS = (
    "id, title, year, media_type, 'personal' AS category, tmdb_id, description, reason, "
    "poster_url, trailer_url, rating, rt_rating, tagline, runtime, genres, cast_json, "
    "director, trailer_key, imdb_rating, metascore, batch_id, downloaded_at, created_at, "
    "backdrop_url, fit_score, because_of, "
    "EXISTS (SELECT 1 FROM user_pick_opens o WHERE o.pick_id = user_picks.id) AS opened"
)


def fetch_picks(
    conn: sqlite3.Connection, username: str, *, latest_only: bool = False
) -> list[dict[str, object]]:
    """*username*'s picks, newest batch first, in the columns of the shared ones."""
    latest = (
        " AND batch_id = (SELECT MAX(batch_id) FROM user_picks WHERE username = :username)"
        if latest_only
        else ""
    )
    # rationale: only the fixed fragments above are interpolated; the username is bound
    rows = conn.execute(  # nosec B608
        f"SELECT {_COLS} FROM user_picks WHERE username = :username{latest}"
        " ORDER BY batch_id DESC, id",
        {"username": username},
    ).fetchall()
    return [dict(r) for r in rows]


def pool_of(
    picks: Iterable[Mapping[str, object]],
    newest: str,
    oldest: str,
    levels: Container[tuple[str, int]],
    seen: Container[tuple[str, int]],
) -> list[dict[str, object]]:
    """A person's pool of *picks*, newest batch first: those of batch *newest* and of any since
    *oldest*, none they rated (*levels*) or marked watched (*seen*), each title once, at most
    POOL."""
    pool: list[dict[str, object]] = []
    titles: set[tuple[object, str]] = set()
    for row in picks:
        batch = str(row.get("batch_id") or "")
        if batch != newest and batch < oldest:
            continue
        key = (row.get("media_type"), row.get("tmdb_id"))
        title = (row.get("media_type"), str(row.get("title") or "").casefold())
        if key in seen or key in levels or title in titles:
            continue
        titles.add(title)
        pool.append(dict(row))
        if len(pool) == POOL:
            break
    return pool


def pool_picks(conn: sqlite3.Connection, username: str, oldest: str) -> list[dict[str, object]]:
    """*username*'s pool of picks, as Recommended shows it (see pool_of), and none of a title
    the library holds."""
    picks = fetch_picks(conn, username)
    taste = read_taste(conn, username)
    known = set(taste.levels) | {(s.media_type, s.tmdb_id) for s in taste.seen}
    held = {
        ("movie" if r["media_type"] == "movie" else "tv", r["tmdb_id"])
        for r in conn.execute(
            "SELECT media_type, tmdb_id FROM media_items WHERE tmdb_id IS NOT NULL"
        )
    }
    newest = str(picks[0]["batch_id"]) if picks else ""
    return pool_of(picks, newest, oldest, known, known | held)


def fetch_pick(conn: sqlite3.Connection, username: str, pick_id: int) -> SuggestionDetail | None:
    row = conn.execute(
        "SELECT id, title, media_type, tmdb_id, year, description, reason, poster_url, "
        "rating, rt_rating, batch_id, downloaded_at, created_at, because_of "
        "FROM user_picks WHERE id = ? AND username = ?",
        (pick_id, username),
    ).fetchone()
    if row is None:
        return None
    fields = dict(row)
    fields["because_of"] = tuple(json.loads(row["because_of"] or "[]"))
    return SuggestionDetail(**fields)


def mark_downloaded(
    conn: sqlite3.Connection, username: str, pick_id: int, downloaded_at: str
) -> None:
    conn.execute(
        "UPDATE user_picks SET downloaded_at = ? WHERE id = ? AND username = ?",
        (downloaded_at, pick_id, username),
    )


def clear_downloaded(conn: sqlite3.Connection, username: str, ids: Sequence[object]) -> None:
    """Clear ``downloaded_at`` on *username*'s picks that Radarr/Sonarr no longer track."""
    if not ids:
        return
    with conn:
        conn.executemany(
            "UPDATE user_picks SET downloaded_at = NULL WHERE id = ? AND username = ?",
            [(pick_id, username) for pick_id in ids],
        )


# --- Runs ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RefreshState:
    """Whether a person may have their picks made now. *reason* says why not: "running",
    "wait" (their own cooldown), "daily_limit" (theirs or everyone's for the day) or "off" (an
    admin allows no refreshes)."""

    reason: str | None
    next_available_at: str | None = None


def refresh_state(conn: sqlite3.Connection, username: str, now: datetime) -> RefreshState:
    if _is_running(conn, username, now):
        return RefreshState("running")
    everyones = option(conn, "ai_refreshes_per_day")
    if everyones == 0:
        return RefreshState("off")
    last = conn.execute(
        "SELECT MAX(started_at) FROM user_pick_runs"
        " WHERE username = ? AND requested_by = 'person' AND status = 'done'",
        (username,),
    ).fetchone()[0]
    last_at = parse_iso_strict_utc(last) if last else None
    if last_at is not None:
        free_at = last_at + timedelta(days=option(conn, "ai_refresh_every_days"))
        if now < free_at:
            return RefreshState("wait", free_at.isoformat())
    day_ago = (now - timedelta(days=1)).isoformat()
    for everyone, limit in ((True, everyones), (False, TRIES_PER_DAY)):
        # The run that must leave the window before there is room again.
        blocking = conn.execute(
            "SELECT started_at FROM user_pick_runs WHERE requested_by = 'person'"
            " AND started_at > :since AND (:everyone OR username = :username)"
            " ORDER BY started_at DESC LIMIT 1 OFFSET :limit - 1",
            {"since": day_ago, "everyone": everyone, "username": username, "limit": limit},
        ).fetchone()
        started = parse_iso_strict_utc(blocking["started_at"]) if blocking else None
        if started is not None:
            return RefreshState("daily_limit", (started + timedelta(days=1)).isoformat())
    return RefreshState(None)


def _is_running(conn: sqlite3.Connection, username: str, now: datetime) -> bool:
    row = conn.execute(
        "SELECT 1 FROM user_pick_runs WHERE username = ? AND finished_at IS NULL"
        " AND started_at > ?",
        (username, (now - _RUN_STALE).isoformat()),
    ).fetchone()
    return row is not None


def start_run(
    conn: sqlite3.Connection, username: str, requested_by: str, now: datetime
) -> int | RefreshState:
    """Record a run by "scan" or "person" and return its id, or why there can be none now.

    Checked and recorded under the write lock, so two requests at once start one run.
    """
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if requested_by == "person":
            state = refresh_state(conn, username, now)
            if state.reason is not None:
                return state
        elif _is_running(conn, username, now):
            return RefreshState("running")
        cursor = conn.execute(
            "INSERT INTO user_pick_runs (username, requested_by, started_at) VALUES (?, ?, ?)",
            (username, requested_by, now.isoformat()),
        )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def is_unfinished(conn: sqlite3.Connection, username: str, run_id: int | None) -> bool:
    """True while *run_id* is a run of *username* that has not ended."""
    row = conn.execute(
        "SELECT 1 FROM user_pick_runs WHERE id = ? AND username = ? AND finished_at IS NULL",
        (run_id, username),
    ).fetchone()
    return row is not None


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, now: datetime) -> None:
    with conn:
        conn.execute(
            "UPDATE user_pick_runs SET status = ?, finished_at = ? WHERE id = ?",
            (status, now.isoformat(), run_id),
        )


def last_status(conn: sqlite3.Connection, username: str) -> str | None:
    """How *username*'s last refresh they started themselves ended: done, failed, or
    unavailable when OpenAI refused the key."""
    row = conn.execute(
        "SELECT status FROM user_pick_runs WHERE username = ? AND requested_by = 'person'"
        " AND finished_at IS NOT NULL ORDER BY started_at DESC, id DESC LIMIT 1",
        (username,),
    ).fetchone()
    return row["status"] if row else None


def failed_since(conn: sqlite3.Connection, username: str, since: datetime) -> bool:
    """True when *username*'s last run, whoever began it, failed and began after *since*."""
    row = conn.execute(
        "SELECT status, started_at FROM user_pick_runs WHERE username = ?"
        " ORDER BY started_at DESC, id DESC LIMIT 1",
        (username,),
    ).fetchone()
    return row is not None and row["status"] == "failed" and row["started_at"] > since.isoformat()


def last_started(conn: sqlite3.Connection, username: str, *, done_only: bool) -> str:
    """When *username*'s last run began; with *done_only* the last that made picks. Empty
    when there was none."""
    row = conn.execute(
        "SELECT MAX(started_at) FROM user_pick_runs WHERE username = ?"
        " AND (status = 'done' OR NOT ?)",
        (username, done_only),
    ).fetchone()
    return row[0] or ""
