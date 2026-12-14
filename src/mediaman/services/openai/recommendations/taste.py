"""What one person said of titles, and asked for: what their plays alone do not tell.

Every read takes one person and reads only that person's rows.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

_ASKED_MAX = 20
_SEARCHES_MAX = 20
# A search that a longer one it begins followed this soon was that one, half typed.
_HALF_TYPED = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class Rating:
    media_type: str
    tmdb_id: int
    level: int
    title: str | None
    year: int | None


@dataclass(frozen=True, slots=True)
class Seen:
    """A title marked watched, which the AI is never to name."""

    media_type: str
    tmdb_id: int
    title: str | None
    year: int | None


@dataclass(frozen=True, slots=True)
class Taste:
    #: False when the person keeps what is below from the AI.
    may_send: bool
    ratings: tuple[Rating, ...]
    #: (media type, title), newest first.
    asked_for: tuple[tuple[str, str], ...]
    searches: tuple[str, ...]
    seen: tuple[Seen, ...] = ()

    @property
    def levels(self) -> dict[tuple[str, int], int]:
        return {(r.media_type, r.tmdb_id): r.level for r in self.ratings}


def read_taste(conn: sqlite3.Connection, username: str) -> Taste:
    user = conn.execute(
        "SELECT id, ai_history FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    if user is None:
        return Taste(False, (), (), ())
    ratings = conn.execute(
        "SELECT media_type, tmdb_id, level, title, year FROM user_ratings WHERE user_id = ?"
        " ORDER BY ABS(level) DESC, updated_at DESC",
        (user["id"],),
    )
    asked = conn.execute(
        "SELECT media_type, title FROM download_notifications"
        " WHERE username = ? AND title != '' GROUP BY media_type, title"
        " ORDER BY MAX(id) DESC LIMIT ?",
        (username, _ASKED_MAX),
    )
    seen = conn.execute(
        "SELECT media_type, tmdb_id, title, year FROM user_seen_titles WHERE user_id = ?",
        (user["id"],),
    )
    return Taste(
        may_send=bool(user["ai_history"]),
        ratings=tuple(Rating(*row) for row in ratings),
        asked_for=tuple(("movie" if r[0] == "movie" else "tv", r[1]) for r in asked),
        searches=tuple(p for p, _ in recent_searches_at(conn, user["id"], _SEARCHES_MAX)),
        seen=tuple(Seen(*row) for row in seen),
    )


def recent_searches_at(conn: sqlite3.Connection, user_id: int, limit: int) -> list[tuple[str, str]]:
    """(phrase, when it was searched) of the person's latest searches, the latest first.

    A search followed within minutes by a longer one it begins is left out: it was that one,
    half typed. One made after, or long before, the longer one is a search of its own.
    """
    rows = conn.execute(
        "SELECT phrase_key, phrase, searched_at FROM user_searches WHERE user_id = ?"
        " ORDER BY searched_at DESC, rowid DESC",
        (user_id,),
    ).fetchall()
    at = [datetime.fromisoformat(r["searched_at"]) for r in rows]

    def half_typed(i: int) -> bool:
        key = rows[i]["phrase_key"]
        return any(
            other["phrase_key"] != key
            and other["phrase_key"].startswith(key)
            and timedelta(0) <= at[j] - at[i] <= _HALF_TYPED
            for j, other in enumerate(rows)
        )

    whole = [(r["phrase"], r["searched_at"]) for i, r in enumerate(rows) if not half_typed(i)]
    return whole[:limit]


def disliked_titles(conn: sqlite3.Connection, username: str) -> list[str]:
    """The titles *username* rated down, which no reason may give them to like a pick by."""
    rows = conn.execute(
        "SELECT r.title FROM user_ratings r JOIN admin_users u ON u.id = r.user_id"
        " WHERE u.username = ? AND r.level < 0 AND r.title IS NOT NULL",
        (username,),
    ).fetchall()
    return [row[0] for row in rows]
