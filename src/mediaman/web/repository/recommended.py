from __future__ import annotations

import json
import sqlite3
import statistics
from collections import OrderedDict
from collections.abc import Container, Mapping
from datetime import date, datetime

from mediaman.services.openai.recommendations.repository import SHARED_ONLY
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
    """Return **all** cached recommendations *username* may see, newest batch first: their
    own, with ``own`` true, and the shared ones.

    Returns ``dict[str, object]`` rather than a dataclass: the caller reads
    rows with ``.get(...)`` and annotates them in place. Callers that need
    pagination should use `fetch_recommendations_page` instead.
    """
    shared = conn.execute(
        f"SELECT {_SUGGESTIONS_COLS} FROM suggestions WHERE {SHARED_ONLY}"
        " ORDER BY batch_id DESC, id ASC"
    ).fetchall()
    rows = [{**row, "own": True} for row in fetch_picks(conn, username)]
    rows += [{**dict(r), "own": False} for r in shared]
    rows.sort(key=_batch_of, reverse=True)
    return rows


def _batch_of(row: dict[str, object]) -> str:
    created = row.get("created_at")
    return str(row.get("batch_id") or (created[:10] if isinstance(created, str) else ""))


def fetch_recommendations_page(
    conn: sqlite3.Connection,
    *,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, object]], int]:
    """Return a paginated page of the shared recommendations plus the total row count.

    Pushes ``LIMIT``/``OFFSET`` into SQL so the full table is never loaded
    into memory for a single API request.

    Returns ``(rows, total)`` where *rows* is at most *limit* dicts and
    *total* is the count of all rows matching the query.
    """
    total: int = conn.execute(f"SELECT COUNT(*) FROM suggestions WHERE {SHARED_ONLY}").fetchone()[0]
    rows = conn.execute(
        f"SELECT {_SUGGESTIONS_COLS} FROM suggestions WHERE {SHARED_ONLY} "
        "ORDER BY batch_id DESC, id ASC "
        "LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    return [dict(r) for r in rows], total


def _pool(
    groups: Mapping[str, Mapping[str, list[dict[str, object]]]],
    oldest: str,
    levels: Mapping[tuple[str, int], int],
    seen: Container[tuple[str, int]],
) -> list[dict[str, object]]:
    """The newest picks for the person, newest batch first, of the first batch and those since
    *oldest*: none rated or marked watched, each title once, at most POOL."""
    rows = [row for group in groups.values() for row in group["personal"]]
    return pool_of(rows, next(iter(groups), ""), oldest, levels, seen)


def _relative_label(batch_date: date | None, index: int, today: date) -> str:
    if index == 0:
        return "Latest picks"
    if batch_date is None:
        return "Earlier picks"
    days = (today - batch_date).days
    if days <= 0:
        return "Earlier today"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return f"{days} days ago"
    if days < 14:
        return "Last week"
    weeks = days // 7
    if weeks < 5:
        return f"{weeks} weeks ago"
    months = max(1, days // 30)
    return "A month ago" if months == 1 else f"{months} months ago"


def _date_label(batch_id: str) -> str:
    if not batch_id:
        return ""
    try:
        return datetime.strptime(batch_id, "%Y-%m-%d").strftime("%-d %b")
    except ValueError:
        return batch_id


def group_into_batches(
    recommendations: list[dict[str, object]],
    today: date,
    levels: Mapping[tuple[str, int], int] | None = None,
    seen: Container[tuple[str, int]] = (),
) -> list[dict[str, object]]:
    """Group recommendations by batch, newest first, every batch kept.

    A batch is ``{"id", "label", "date_label", "items"}``; its items are the
    person's own picks followed by the shared ones. The first holds the pool of picks for
    the person: up to POOL of the newest not yet rated or marked watched, from its own batch
    and any within PICKS_LAST, each title once; and the latest shared ones, unless old, also
    where those are from an earlier batch. The earlier batches keep their picks too.
    The first batch's date is that of its picks, or empty when its own and shared picks
    are from different days. A row without a ``batch_id`` falls back to the date of its ``created_at``.

    *levels* are the person's ratings, and *seen* the titles they marked watched. The grouping
    of the earlier batches does not depend on them, so that a row read in parts stays whole when
    a title is rated or marked in between: a batch may be left with no items, and the first with
    some is named as the latest.
    """
    groups: OrderedDict[str, dict[str, list[dict[str, object]]]] = OrderedDict()
    for row in recommendations:
        group = groups.setdefault(_batch_of(row), {"personal": [], "trending": []})
        group["trending" if row.get("category") == "trending" else "personal"].append(row)

    oldest = (today - PICKS_LAST).isoformat()
    for latest in list(groups.values())[:1]:
        if not latest["trending"]:
            latest["trending"] = next(
                (g["trending"] for bid, g in groups.items() if bid >= oldest and g["trending"]), []
            )
        latest["personal"] = _pool(groups, oldest, levels or {}, seen)

    batches: list[dict[str, object]] = []
    place = 0
    for index, (bid, group) in enumerate(groups.items()):
        try:
            batch_date: date | None = datetime.strptime(bid, "%Y-%m-%d").date()
        except ValueError:
            batch_date = None
        items = suggestible(group["personal"] + group["trending"], levels or {}, seen)
        # The first batch may hold picks of two dates: then it names none.
        dates = {_batch_of(row) for row in items} if index == 0 else {bid}
        batches.append(
            {
                "id": bid,
                "label": _relative_label(batch_date, place, today),
                "date_label": _date_label(next(iter(dates)) if len(dates) == 1 else ""),
                "items": items,
            }
        )
        place += bool(items)
    return batches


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
    "fetch_recommendations_page",
    "group_into_batches",
    "rated_titles",
    "scored_median",
]
