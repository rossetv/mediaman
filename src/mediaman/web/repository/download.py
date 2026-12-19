"""Repository functions for the download routes.

Covers the per-route SQL that backs:

* ``used_download_tokens`` — the persistent single-use store backing
  `mediaman.web.routes.download._tokens` (the in-memory LRU cache
  itself stays in the route module — it is process state, not SQL).
* ``suggestions`` — the per-suggestion enrichment fields fetched when the
  confirm page renders a previously-suggested item.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from mediaman.shared.time import now_utc


@dataclass(frozen=True)
class SuggestionEnrichment:
    poster_url: str | None
    year: int | None
    description: str | None
    reason: str | None
    rating: float | None
    rt_rating: str | None
    tagline: str | None
    runtime: int | None
    genres: str | None
    cast_json: str | None
    director: str | None
    trailer_key: str | None
    imdb_rating: str | None
    metascore: str | None


def claim_download_token(conn: sqlite3.Connection, *, digest: str, exp: int) -> bool:
    """Insert *digest* into ``used_download_tokens``.

    Returns ``True`` when the row was inserted (this caller wins the
    race) and ``False`` when a sibling worker or earlier request had
    already claimed the slot.  ``INSERT OR IGNORE`` plus the unique
    constraint on ``token_hash`` give us atomic claim semantics.
    """
    expires_at = datetime.fromtimestamp(exp, tz=UTC).isoformat()
    used_at = now_utc().isoformat()
    with conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO used_download_tokens "
            "(token_hash, expires_at, used_at) VALUES (?, ?, ?)",
            (digest, expires_at, used_at),
        )
    return cursor.rowcount == 1


def download_token_claimed(conn: sqlite3.Connection, digest: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM used_download_tokens WHERE token_hash = ?", (digest,)
    ).fetchone()
    return row is not None


def release_download_token(conn: sqlite3.Connection, digest: str) -> None:
    with conn:
        conn.execute("DELETE FROM used_download_tokens WHERE token_hash = ?", (digest,))


def purge_expired_download_tokens(conn: sqlite3.Connection, *, now_iso: str) -> None:
    with conn:
        conn.execute("DELETE FROM used_download_tokens WHERE expires_at < ?", (now_iso,))


def fetch_suggestion_enrichment(
    conn: sqlite3.Connection, suggestion_id: int
) -> SuggestionEnrichment | None:
    row = conn.execute(
        # An older "personal" reason was made from what everyone here watched.
        "SELECT poster_url, year, description, "
        "CASE WHEN category = 'trending' THEN reason END AS reason, rating, rt_rating, "
        "tagline, runtime, genres, cast_json, director, trailer_key, "
        "imdb_rating, metascore "
        "FROM suggestions WHERE id = ?",
        (suggestion_id,),
    ).fetchone()
    if row is None:
        return None
    return SuggestionEnrichment(
        poster_url=row["poster_url"],
        year=row["year"],
        description=row["description"],
        reason=row["reason"],
        rating=row["rating"],
        rt_rating=row["rt_rating"],
        tagline=row["tagline"],
        runtime=row["runtime"],
        genres=row["genres"],
        cast_json=row["cast_json"],
        director=row["director"],
        trailer_key=row["trailer_key"],
        imdb_rating=row["imdb_rating"],
        metascore=row["metascore"],
    )


__all__ = [
    "SuggestionEnrichment",
    "claim_download_token",
    "download_token_claimed",
    "fetch_suggestion_enrichment",
    "purge_expired_download_tokens",
    "release_download_token",
]
