from __future__ import annotations

import json
import sqlite3
import statistics
from collections import OrderedDict
from collections.abc import Container, Mapping
from datetime import date

from mediaman.services.openai.recommendations.user_picks import (
    PICKS_LAST,
    POOL,
    fetch_picks,
    pool_of,
)
from mediaman.services.watch_catalog import normalise_title
from mediaman.web.repository.ratings import suggestible

_SUGGESTIONS_COLS = (
    "id, title, year, media_type, category, tmdb_id, description, reason, "
    "poster_url, trailer_url, rating, rt_rating, tagline, runtime, genres, cast_json, "
    "director, trailer_key, imdb_rating, metascore, batch_id, downloaded_at, created_at, "
    "backdrop_url"
)


# rationale: a repository may return ``list[dict]`` at a documented
# boundary. ``mediaman.web.routes.watch.recommended_api`` groups these rows by
# ``batch_id``, adds each pick's download state to the row and shapes the
# Watch page's cards from it with ``.get(...)``; a dataclass would add ceremony
# without removing that column coupling.
def fetch_recommendations(conn: sqlite3.Connection, username: str) -> list[dict[str, object]]:
    """Return **all** of *username*'s own picks, newest batch first, each with ``own`` true.
    The shared picks once made for everyone are never among them.

    Returns ``dict[str, object]`` rather than a dataclass: the caller reads
    rows with ``.get(...)`` and annotates them in place.
    """
    rows: list[dict[str, object]] = [{**row, "own": True} for row in fetch_picks(conn, username)]
    rows.sort(key=_batch_of, reverse=True)
    return rows


def _batch_of(row: dict[str, object]) -> str:
    created = row.get("created_at")
    return str(row.get("batch_id") or (created[:10] if isinstance(created, str) else ""))


def group_into_batches(
    recommendations: list[dict[str, object]],
    today: date,
    levels: Mapping[tuple[str, int], int] | None = None,
    seen: Container[tuple[str, int]] = (),
) -> list[dict[str, object]]:
    """Group the person's picks by batch, newest first, every batch kept.

    A batch is ``{"id", "items"}``. The first holds the pool of picks for the person: up to
    POOL of the newest not yet rated or marked watched, from its own batch and any within
    PICKS_LAST, each title once. The earlier batches keep their picks too. A row without a
    ``batch_id`` falls back to the date of its ``created_at``.

    *levels* are the person's ratings, and *seen* the titles they marked watched. The grouping
    of the earlier batches does not depend on them, so that a row read in parts stays whole when
    a title is rated or marked in between: a batch may be left with no items, and the row starts
    at the first with some.
    """
    groups: OrderedDict[str, list[dict[str, object]]] = OrderedDict()
    for row in recommendations:
        groups.setdefault(_batch_of(row), []).append(row)

    oldest = (today - PICKS_LAST).isoformat()
    for latest in list(groups)[:1]:
        rows = [row for group in groups.values() for row in group]
        groups[latest] = pool_of(rows, latest, oldest, levels or {}, seen)

    return [
        {"id": bid, "items": suggestible(group, levels or {}, seen)}
        for bid, group in groups.items()
    ]


def rated_titles(conn: sqlite3.Connection, username: str) -> dict[str, int]:
    """*username*'s ratings, -2 to 2, by the title rated, as a pick's because_of names it."""
    rows = conn.execute(
        "SELECT r.title, r.level FROM user_ratings r JOIN admin_users u ON u.id = r.user_id"
        " WHERE u.username = ? AND r.title IS NOT NULL",
        (username,),
    )
    return {normalise_title(row["title"]): row["level"] for row in rows}


def scored_median(rows: list[dict[str, object]]) -> float:
    """The middle fit score of the person's own scored *rows*; 0 when none is scored, so that
    all stand level."""
    scores = [score for r in rows if isinstance(score := r.get("fit_score"), int)]
    return float(statistics.median(scores)) if scores else 0.0


def effective_fit(
    row: dict[str, object], *, new: bool, median: float, rated: dict[str, int]
) -> float:
    """How well a pick fits the person now: its fit score, or *median* when it has none; one
    more when they opened it; one more, or one less, when they rated up, or down, a title it was
    picked because of; and one and a half more while it is new to them."""
    score = row.get("fit_score")
    fit = float(score) if isinstance(score, int) else median
    try:
        led = json.loads(str(row.get("because_of") or "[]"))
    except ValueError:
        led = []
    signs = sum(
        (level > 0) - (level < 0)
        for title in led
        if isinstance(title, str) and (level := rated.get(normalise_title(title))) is not None
    )
    return fit + bool(row.get("opened")) + max(-1, min(1, signs)) + (1.5 if new else 0.0)


__all__ = [
    "POOL",
    "effective_fit",
    "fetch_recommendations",
    "group_into_batches",
    "rated_titles",
    "scored_median",
]
