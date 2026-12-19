"""Each person's visits to their picks: which picks are new to them, the day's order of the
rest, and the one shown large at the top, which changes from one visit to the next."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from mediaman.platform.db import write_transaction

# Visits closer together than this are one sitting: a pick new at its start stays new to its end.
VISIT_GAP = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class Visit:
    since: datetime | None  # picks made after this are new; None before a second visit
    spotlight: str | None  # the title key of the pick shown at the top


def title_key(media_type: object, tmdb_id: object, pick_ref: str) -> str:
    """What a pick is known by from one batch to the next: its TMDB title, or its own ref."""
    if media_type in ("movie", "tv") and isinstance(tmdb_id, int) and tmdb_id > 0:
        return f"{media_type}:{tmdb_id}"
    return pick_ref


def _when(text: object) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def is_new(created_at: object, since: datetime | None) -> bool:
    made = _when(created_at)
    return since is not None and made is not None and made > since


def day_place(username: str, day: date, key: str) -> str:
    """Where a pick stands among the rest on *day*: the same all day, another the next, and
    unmoved by any other pick coming or going."""
    return hashlib.sha256(f"{username}\n{day.isoformat()}\n{key}".encode()).hexdigest()


def choose_spotlight(
    candidates: Sequence[str], last: str | None, shown: Mapping[str, str]
) -> str | None:
    """The next pick to show at the top, of *candidates* in the order they are preferred:
    not *last* unless it is the only one, one never shown before any shown, then the one shown
    longest ago."""
    pool = [key for key in candidates if key != last] or list(candidates)
    if not pool:
        return None
    return min(pool, key=lambda key: (shown.get(key, ""), candidates.index(key)))


def read_visit(conn: sqlite3.Connection, username: str) -> Visit:
    """The visit going on, as it stands, for a reader that marks nothing seen."""
    row = conn.execute(
        "SELECT previous_at, spotlight FROM recommended_visits WHERE username = ?", (username,)
    ).fetchone()
    return Visit(_when(row["previous_at"]), row["spotlight"]) if row else Visit(None, None)


def continue_visit(conn: sqlite3.Connection, username: str, now: datetime) -> Visit:
    """The visit going on, read again at *now*: what it shows stays, and the picks it shows
    now are not new on the next visit. Whether the next load is the same sitting is still
    judged from when this visit's page loaded."""
    with write_transaction(conn):
        row = conn.execute(
            "SELECT previous_at, spotlight FROM recommended_visits WHERE username = ?",
            (username,),
        ).fetchone()
        if row is None:
            return Visit(None, None)
        conn.execute(
            "UPDATE recommended_visits SET seen_at = ? WHERE username = ?",
            (now.isoformat(), username),
        )
    return Visit(_when(row["previous_at"]), row["spotlight"])


def start_visit(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    candidates: Callable[[datetime | None], Sequence[str]],
) -> Visit:
    """Begin a visit at *now*: picks made since the last one was last seen are new, unless that
    was within the same sitting, and the next of *candidates*, given since when picks are new,
    is put at the top."""
    with write_transaction(conn):
        row = conn.execute(
            "SELECT visited_at, seen_at, previous_at, spotlight FROM recommended_visits"
            " WHERE username = ?",
            (username,),
        ).fetchone()
        last_visit = _when(row["visited_at"]) if row else None
        if last_visit is not None and now - last_visit < VISIT_GAP:
            since = _when(row["previous_at"])
        else:
            # A screen left open reads the picks long after its page loaded: they were seen then.
            since = (_when(row["seen_at"]) or last_visit) if row else None
        shown = {
            r["title_key"]: r["shown_at"]
            for r in conn.execute(
                "SELECT title_key, shown_at FROM recommended_spotlights WHERE username = ?",
                (username,),
            )
        }
        spotlight = choose_spotlight(candidates(since), row["spotlight"] if row else None, shown)
        conn.execute(
            "INSERT INTO recommended_visits"
            " (username, visited_at, seen_at, previous_at, spotlight) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (username) DO UPDATE SET visited_at = excluded.visited_at,"
            " seen_at = excluded.seen_at, previous_at = excluded.previous_at,"
            " spotlight = excluded.spotlight",
            (
                username,
                now.isoformat(),
                now.isoformat(),
                since.isoformat() if since else None,
                spotlight,
            ),
        )
        if spotlight is not None:
            conn.execute(
                "INSERT INTO recommended_spotlights (username, title_key, shown_at)"
                " VALUES (?, ?, ?) ON CONFLICT (username, title_key) DO UPDATE SET"
                " shown_at = excluded.shown_at",
                (username, spotlight, now.isoformat()),
            )
    return Visit(since, spotlight)


__all__ = [
    "VISIT_GAP",
    "Visit",
    "choose_spotlight",
    "continue_visit",
    "day_place",
    "is_new",
    "read_visit",
    "start_visit",
    "title_key",
]
