"""Save a person's own picks, and what making them needs of what is stored."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta

from mediaman.core.time import now_utc
from mediaman.services.openai.recommendations import user_picks
from mediaman.services.openai.recommendations._types import RecommendationItem
from mediaman.services.openai.recommendations.fit_review import (
    Scored,
    new_fit_columns,
    store_fits,
)
from mediaman.services.openai.recommendations.prompts import strip_season_suffix
from mediaman.services.plex_link.repository import get_link
from mediaman.services.watch_catalog import SeenTitles

logger = logging.getLogger(__name__)


#: The newest picks of a person that a new run never repeats, whatever their age.
POOL_SIZE = 40


def pool_rows(conn: sqlite3.Connection, now: datetime, username: str) -> list[sqlite3.Row]:
    """*username*'s picks of the last 30 days, and their POOL_SIZE newest of any age, newest
    first: none of these is picked for them again."""
    cutoff_30d = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    return conn.execute(
        "SELECT title, year, media_type, tmdb_id FROM user_picks WHERE username = :username"
        " AND (batch_id >= :cutoff OR id IN (SELECT id FROM user_picks WHERE username = :username"
        "  ORDER BY batch_id DESC, id DESC LIMIT :size))"
        " ORDER BY batch_id DESC, id DESC",
        {"username": username, "cutoff": cutoff_30d, "size": POOL_SIZE},
    ).fetchall()


Title = tuple[str, int | None, str, int | None]

_TRAILING_YEAR_RE = re.compile(r"\s*\((\d{4})\)\s*$")


def held_titles(conn: sqlite3.Connection) -> list[Title]:
    """(media type, TMDB id, title, year) of what the library holds or mediaman deleted."""
    rows = conn.execute(
        "SELECT media_type, tmdb_id, COALESCE(show_title, title) AS title FROM media_items"
        " UNION SELECT media_type, tmdb_id, title FROM deleted_media"
    )
    found: list[Title] = []
    for row in rows:
        title = row["title"] or ""
        year = _TRAILING_YEAR_RE.search(title)
        found.append(
            (
                "movie" if row["media_type"] == "movie" else "tv",
                row["tmdb_id"],
                title[: year.start()] if year else title,
                int(year.group(1)) if year else None,
            )
        )
    return found


def row_titles(rows: Iterable[sqlite3.Row]) -> list[Title]:
    return [(r["media_type"], r["tmdb_id"], r["title"], r["year"]) for r in rows]


def new_titles(known: Iterable[Title]) -> Callable[[RecommendationItem], bool]:
    """A test that a pick is none of *known*, nor one it was asked about before."""
    seen = SeenTitles()
    # Those with an id first: one without would otherwise keep the id of its namesake out.
    for kind, tmdb_id, title, year in sorted(known, key=lambda t: t[1] is None):
        seen.add(kind, tmdb_id, _whole_title(kind, title), year)

    def is_new(item: RecommendationItem) -> bool:
        kind = item["media_type"]
        title = _whole_title(kind, item["title"])
        return seen.add(kind, item.get("tmdb_id"), title, item.get("year"))

    return is_new


def _whole_title(kind: str, title: str) -> str:
    return (strip_season_suffix(title) or title) if kind == "tv" else title


_STORED = (
    "title, media_type, year, tmdb_id, imdb_id, description, reason, poster_url, trailer_url, "
    "rating, rt_rating, tagline, runtime, genres, cast_json, director, trailer_key, imdb_rating, "
    "metascore, backdrop_url, adult_checked"
)


def store_batch(
    conn: sqlite3.Connection,
    items: list[RecommendationItem],
    now: datetime,
    *,
    username: str,
    run_id: int | None,
    uses_plex: bool = False,
    linked_at: str | None = None,
    intro: str | None = None,
    scored: Scored | None = None,
) -> int:
    """Add *items* to *username*'s picks in one transaction, those without a reason left out;
    returns how many were stored. *intro*, the line that opens their weekly email, is kept with
    run *run_id*, as are the fits *scored* gave their new picks and those kept from earlier
    runs. Rolls back on any exception, so the caller must not wrap it in another.

    The picks are stored only while *run_id*, which made them, is their unfinished run: not for
    someone made anew under the name of a person deleted since.

    Picks made from plays in Plex's apps (*uses_plex*) are stored only while the person's Plex
    link is the one made at *linked_at*, when the plays were read: not once they unlinked, nor
    when they linked another account since.
    """
    today = now.strftime("%Y-%m-%d")
    inserted = 0
    with conn:  # rolls back any partial INSERTs on exception
        conn.execute("BEGIN IMMEDIATE")
        if not user_picks.is_unfinished(conn, username, run_id):
            return 0
        if uses_plex:
            link = get_link(conn, username)
            if link is None or link.linked_at != linked_at:
                return 0
        # A pick is never shown without a reason.
        items = [s for s in items if str(s.get("reason") or "").strip()]
        conn.execute("UPDATE user_pick_runs SET intro = ? WHERE id = ?", (intro, run_id))
        if scored is not None:
            store_fits(conn, username, scored)
        for s in items:
            values: dict[str, object] = {c: s.get(c) for c in _STORED.split(", ")}
            values |= {
                "title": str(s.get("title") or ""),
                "media_type": s["media_type"],
                "reason": str(s.get("reason") or ""),
                "batch_id": today,
                "created_at": now.isoformat(),
                "username": username,
                "because_of": json.dumps(s.get("because_of") or [], ensure_ascii=False),
                "uses_plex": int(uses_plex),
            }
            if scored is not None:
                values |= new_fit_columns(scored, s)
            # rationale: the column names are the fixed ones above; every value is bound
            cursor = conn.execute(  # nosec B608
                f"INSERT INTO user_picks ({', '.join(values)}) "
                f"VALUES ({', '.join('?' * len(values))}) ON CONFLICT DO NOTHING",
                tuple(values.values()),
            )
            inserted += cursor.rowcount
    return inserted


def prune_old_picks(conn: sqlite3.Connection) -> None:
    """Delete everyone's picks and runs, and the stored shared picks, older than 90 days."""
    cutoff = now_utc() - timedelta(days=90)
    with conn:
        for table in ("suggestions", "user_picks"):
            # rationale: the table names are the two above; the value is bound
            conn.execute(  # nosec B608
                f"DELETE FROM {table} WHERE batch_id < ?", (cutoff.strftime("%Y-%m-%d"),)
            )
        conn.execute("DELETE FROM user_pick_runs WHERE started_at < ?", (cutoff.isoformat(),))
