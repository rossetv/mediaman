"""A person's own picks, as cards for the mail."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from mediaman.domain.ai.options import option
from mediaman.domain.ai.picks.reasons import names_any
from mediaman.domain.ai.picks.taste import disliked_titles
from mediaman.domain.ai.picks.user_picks import PICKS_LAST, pool_picks
from mediaman.platform.crypto import mail_tmdb_image_url

from ._types import NewsletterRecItem

#: The most own picks one email shows: a longer run of cards is clipped by mail clients.
MAIL_PICKS_MOST = 20


def load_own_picks(
    conn: sqlite3.Connection,
    emails: Iterable[str],
    now: datetime,
    *,
    base_url: str = "",
    secret_key: str = "",
    mailed: Mapping[str, Collection[tuple[str, int]]] | None = None,
    username: str = "",
) -> dict[str, list[NewsletterRecItem]]:
    """The best own picks with a TMDB id, not over 28 days old, of each address that is
    exactly one person's, by address.

    They come from the person's pool, as Recommended shows it, less any title the library
    holds: none they rated or marked watched, and none already in a mail to that address
    (*mailed*, by lowercase address). As many as the admin's "Picks for each person" are
    drawn, never more than MAIL_PICKS_MOST, newest first; picks with a poster come before any
    without, which only fill what the others leave. A reason that names a title they
    rated down is left out, since it would give that as why.
    An address of nobody, or of more than one person, has none; with *username* the picks are
    that account's, for one with no address. A card holds neither the
    pick's id nor the titles that led to it: the email and its links can be passed on.
    """
    found: dict[str, list[NewsletterRecItem]] = {}
    oldest = (now - PICKS_LAST).strftime("%Y-%m-%d")
    shown = min(option(conn, "ai_picks_per_person"), MAIL_PICKS_MOST)
    for email in emails:
        where, value = (
            ("username = ?", username) if username else ("email = ? COLLATE NOCASE", email.strip())
        )
        # rationale: only the fixed fragments above are interpolated; the value is bound
        people = conn.execute(  # nosec B608
            f"SELECT id, username FROM admin_users WHERE {where}", (value,)
        ).fetchall()
        if len(people) == 1:
            pool = [
                p
                for p in pool_picks(conn, people[0]["username"], oldest)
                if p["tmdb_id"] and str(p["batch_id"]) >= oldest
            ]
            had = set((mailed or {}).get(email.lower(), ()))
            pool = [p for p in pool if (p["media_type"], p["tmdb_id"]) not in had]
            disliked = disliked_titles(conn, people[0]["username"])
            items = [_rec_item(p, base_url, secret_key) for p in pool]
            # A grey tile only fills a place no pick with a poster can.
            drawn = [i for i in items if i["poster_url"]] + [
                i for i in items if not i["poster_url"]
            ]
            found[email] = drawn[:shown]
            for item in found[email]:
                if item["reason"] and names_any(item["reason"], disliked):
                    item["reason"] = None
    return found


def _rec_item(
    row: Mapping[str, Any] | sqlite3.Row, base_url: str, secret_key: str
) -> NewsletterRecItem:
    return {
        "title": row["title"],
        "media_type": row["media_type"],
        "reason": row["reason"],
        # From this site where it can be, so TMDB never learns who opens the mail.
        "poster_url": mail_tmdb_image_url(row["poster_url"], "w342", secret_key, base_url) or "",
        "tmdb_id": row["tmdb_id"],
        "year": dict(row).get("year"),
        "runtime": dict(row).get("runtime") or None,
    }
