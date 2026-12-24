"""How many titles of each kind the library holds."""

from __future__ import annotations

import sqlite3

from mediaman.web.repository.library_query._query import (
    ANIME_SEASON_TYPES,
    NOT_EVICTED,
    TV_SEASON_TYPES,
)


def count_movies(conn: sqlite3.Connection) -> int:
    # rationale: NOT_EVICTED is a fixed SQL fragment; no value enters the SQL text
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM media_items WHERE media_type = 'movie' AND {NOT_EVICTED}"  # nosec B608
    ).fetchone()
    return int(row["n"])


def count_tv_shows(conn: sqlite3.Connection) -> int:
    # rationale: placeholders is purely "?" * len(TV_SEASON_TYPES) — no user value ever enters the SQL text
    placeholders = ",".join("?" * len(TV_SEASON_TYPES))
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM ("
        f"  SELECT 1 FROM media_items "
        f"  WHERE media_type IN ({placeholders}) AND {NOT_EVICTED} "
        f"  GROUP BY COALESCE(show_rating_key, show_title)"
        f")",
        TV_SEASON_TYPES,
    ).fetchone()
    return int(row["n"])


def count_anime_shows(conn: sqlite3.Connection) -> int:
    # rationale: placeholders is purely "?" * len(ANIME_SEASON_TYPES) — no user value ever enters the SQL text
    placeholders = ",".join("?" * len(ANIME_SEASON_TYPES))
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM ("
        f"  SELECT 1 FROM media_items "
        f"  WHERE media_type IN ({placeholders}) AND {NOT_EVICTED} "
        f"  GROUP BY COALESCE(show_rating_key, show_title)"
        f")",
        ANIME_SEASON_TYPES,
    ).fetchone()
    return int(row["n"])


def count_titles(conn: sqlite3.Connection) -> dict[str, int]:
    """Return how many movies, TV shows and anime shows the library holds."""
    return {
        "movies": count_movies(conn),
        "tv": count_tv_shows(conn),
        "anime": count_anime_shows(conn),
    }
