"""The shared suggestions and a person's own picks, as cards for the mail."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from mediaman.crypto import mail_tmdb_image_url
from mediaman.services.openai.recommendations.reasons import names_any
from mediaman.services.openai.recommendations.repository import SHARED_ONLY
from mediaman.services.openai.recommendations.taste import disliked_titles
from mediaman.services.openai.recommendations.user_picks import PICKS_LAST, fetch_picks

from ._types import NewsletterRecItem

#: How many of a person's newest fresh picks the mail chooses from.
POOL = 40


def _load_recommendations(
    conn: sqlite3.Connection,
    *,
    check_enabled: bool = True,
    base_url: str = "",
    secret_key: str = "",
) -> list[NewsletterRecItem]:
    """Load the most recent batch of the shared suggestions if the feature is enabled, else [].
    One with no TMDB id is left out: nothing vouches for what it is.

    Builds explicit dicts to avoid leaking internal columns via **dict(row).
    check_enabled=False skips the suggestions_enabled query when the caller already
    checked it.
    """
    if check_enabled:
        rec_enabled_row = conn.execute(
            "SELECT value FROM settings WHERE key='suggestions_enabled'"
        ).fetchone()
        if rec_enabled_row and rec_enabled_row["value"] == "false":
            return []

    batch_row = conn.execute(
        "SELECT DISTINCT batch_id FROM suggestions "
        f"WHERE batch_id IS NOT NULL AND {SHARED_ONLY} "
        "ORDER BY batch_id DESC LIMIT 1"
    ).fetchone()
    if not batch_row:
        return []

    rows = conn.execute(
        "SELECT id, title, media_type, category, description, reason, "
        "poster_url, tmdb_id, rating, rt_rating "
        f"FROM suggestions WHERE batch_id = ? AND {SHARED_ONLY}"
        " AND tmdb_id IS NOT NULL ORDER BY id",
        (batch_row["batch_id"],),
    ).fetchall()
    return [_rec_item(r, r["id"], base_url, secret_key) for r in rows]


def load_own_picks(
    conn: sqlite3.Connection,
    emails: Iterable[str],
    now: datetime,
    *,
    base_url: str = "",
    secret_key: str = "",
    mailed: Mapping[str, Collection[tuple[str, int]]] | None = None,
) -> dict[str, list[NewsletterRecItem]]:
    """The best own picks with a TMDB id, not over 28 days old, of each address that is
    exactly one person's, by address.

    They come from the newest ``POOL`` picks across batches, as many as the latest batch
    holds, those not yet in a mail to that address (*mailed*, by lowercase address) first,
    each group newest first.

    A title they rated a strong no is left out, and one they rated down comes last. A reason
    that names a title they rated down is left out, since it would give that as why.
    An address of nobody, or of more than one person, has none. A card holds neither the
    pick's id nor the titles that led to it: the email and its links can be passed on.
    """
    found: dict[str, list[NewsletterRecItem]] = {}
    oldest = (now - PICKS_LAST).strftime("%Y-%m-%d")
    for email in emails:
        people = conn.execute(
            "SELECT id, username FROM admin_users WHERE email = ? COLLATE NOCASE", (email.strip(),)
        ).fetchall()
        if len(people) == 1:
            picks = fetch_picks(conn, people[0]["username"])
            levels = {
                (r["media_type"], r["tmdb_id"]): r["level"]
                for r in conn.execute(
                    "SELECT media_type, tmdb_id, level FROM user_ratings"
                    " WHERE user_id = ? AND level < 0",
                    (people[0]["id"],),
                )
            }
            pool = [
                p
                for p in picks
                if p["tmdb_id"]
                and str(p["batch_id"]) >= oldest
                and levels.get((p["media_type"], p["tmdb_id"])) != -2
            ][:POOL]
            shown = sum(1 for p in pool if p["batch_id"] == pool[0]["batch_id"]) if pool else 0
            had = set((mailed or {}).get(email.lower(), ()))
            pool.sort(
                key=lambda p: (
                    (p["media_type"], p["tmdb_id"]) in levels,
                    (p["media_type"], p["tmdb_id"]) in had,
                )
            )
            disliked = disliked_titles(conn, people[0]["username"])
            found[email] = [_rec_item(p, None, base_url, secret_key) for p in pool[:shown]]
            for item in found[email]:
                if item["reason"] and names_any(item["reason"], disliked):
                    item["reason"] = None
    return found


def load_own_intros(conn: sqlite3.Connection, emails: Iterable[str]) -> dict[str, str]:
    """The intro line of the latest finished run of each address that is exactly one person's,
    by address; none for one without. The column may not exist yet, then there are none."""
    found: dict[str, str] = {}
    for email in emails:
        people = conn.execute(
            "SELECT username FROM admin_users WHERE email = ? COLLATE NOCASE", (email.strip(),)
        ).fetchall()
        if len(people) != 1:
            continue
        try:
            row = conn.execute(
                "SELECT intro FROM user_pick_runs WHERE username = ? AND status = 'done'"
                " ORDER BY started_at DESC, id DESC LIMIT 1",
                (people[0]["username"],),
            ).fetchone()
        except sqlite3.OperationalError:
            return {}
        if row and row["intro"] and row["intro"].strip():
            found[email] = row["intro"].strip()
    return found


def _rec_item(
    row: Mapping[str, Any] | sqlite3.Row, rec_id: int | None, base_url: str, secret_key: str
) -> NewsletterRecItem:
    return {
        "id": rec_id,
        "title": row["title"],
        "media_type": row["media_type"],
        "category": row["category"],
        "description": row["description"],
        "reason": row["reason"],
        # From this site where it can be, so TMDB never learns who opens the mail.
        "poster_url": mail_tmdb_image_url(row["poster_url"], "w342", secret_key, base_url) or "",
        "tmdb_id": row["tmdb_id"],
        "rating": row["rating"],
        "rt_rating": row["rt_rating"],
    }
