"""Simple COUNT / SUM queries for the library stats bar.

Each function issues a single SQL query; the view-model assembler lives in
the library route.
"""

from __future__ import annotations

import sqlite3

from mediaman.shared.format import format_bytes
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


def count_no_size(conn: sqlite3.Connection) -> dict[str, int]:
    """Return how many movies, TV shows and anime shows have no size from Plex yet.

    A show counts when none of its seasons has one.
    """
    tv_marks = ",".join("?" * len(TV_SEASON_TYPES))
    anime_marks = ",".join("?" * len(ANIME_SEASON_TYPES))
    # rationale: placeholders are purely "?" * len(...) — no user value enters the SQL text
    show_sql = (
        "(SELECT COUNT(*) FROM (SELECT 1 FROM media_items WHERE media_type IN ({})"
        " GROUP BY COALESCE(show_rating_key, show_title) HAVING SUM(file_size_bytes) = 0))"
    )
    row = conn.execute(
        "SELECT (SELECT COUNT(*) FROM media_items"
        " WHERE media_type = 'movie' AND file_size_bytes = 0) AS movies,"
        f" {show_sql.format(tv_marks)} AS tv, {show_sql.format(anime_marks)} AS anime",
        (*TV_SEASON_TYPES, *ANIME_SEASON_TYPES),
    ).fetchone()
    return {"movies": int(row["movies"]), "tv": int(row["tv"]), "anime": int(row["anime"])}


def sum_total_size_bytes(conn: sqlite3.Connection) -> int:
    # rationale: NOT_EVICTED is a fixed SQL fragment; no value enters the SQL text
    row = conn.execute(
        f"SELECT SUM(file_size_bytes) AS n FROM media_items WHERE {NOT_EVICTED}"  # nosec B608
    ).fetchone()
    return int(row["n"] or 0)


def sum_size_bytes_by_type(conn: sqlite3.Connection) -> dict[str, int]:
    """Return the total file size of movies, TV and anime, in bytes."""
    result = {"movies": 0, "tv": 0, "anime": 0}
    for row in conn.execute(
        f"SELECT media_type, SUM(file_size_bytes) AS n FROM media_items WHERE {NOT_EVICTED}"  # nosec B608
        " GROUP BY media_type"
    ):
        if row["media_type"] == "movie":
            key = "movies"
        elif row["media_type"] in TV_SEASON_TYPES:
            key = "tv"
        elif row["media_type"] in ANIME_SEASON_TYPES:
            key = "anime"
        else:
            continue
        result[key] += int(row["n"] or 0)
    return result


def fetch_stats(conn: sqlite3.Connection) -> dict[str, object]:
    """Return counts and sizes of the library.

    TV/anime totals group like fetch_library's display_items CTE, by
    COALESCE(show_rating_key, show_title). COUNT(DISTINCT NULL) counts 0 while the CTE's
    GROUP BY NULL collapses such rows into one group, so the count wraps a GROUP BY
    sub-select to make NULL count as 1.
    """
    titles = count_titles(conn)

    sizes = sum_size_bytes_by_type(conn)
    total = sum(titles.values())
    total_size = format_bytes(sum_total_size_bytes(conn))

    return {
        **titles,
        "total": total,
        "total_size": total_size,
        "movies_size": format_bytes(sizes["movies"]),
        "tv_size": format_bytes(sizes["tv"]),
        "anime_size": format_bytes(sizes["anime"]),
        "no_size": count_no_size(conn),
    }
