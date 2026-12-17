"""The titles mediaman evicted in a week, each with what a link to download it again needs."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta

from requests.exceptions import RequestException

from mediaman.core.deleted_media import (
    DeletedMedia,
    fetch_deleted_media,
    redownload_tokens,
    was_redownloaded_after,
)
from mediaman.core.format import format_day_month
from mediaman.core.format import rk_from_audit_detail as _extract_rk_from_detail
from mediaman.core.format import title_from_audit_detail as _extract_title_from_detail
from mediaman.crypto import sign_poster_url
from mediaman.services.infra import SafeHTTPError

from ._time import _parse_days_ago
from ._types import EvictedNewsletterItem

logger = logging.getLogger(__name__)

WEEK = timedelta(days=7)
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

#: How long the mail waits for what Radarr and Sonarr hold, when the catalogue has none at hand.
_ARR_WAIT_S = 30.0


def _poster(rating_key: str, base_url: str, secret_key: str) -> str:
    return f"{base_url}{sign_poster_url(rating_key, secret_key)}" if rating_key and base_url else ""


def _build_redownload_index(conn: sqlite3.Connection, week_ago: str) -> dict[str, str]:
    """Map media_item_id to the most recent re/download timestamp, to leave out titles already
    downloaded again. One query replaces a per-row lookup (N+1).

    Keys are lower-cased media_item_id values: a Plex numeric id, a ``tmdb:<id>`` /
    ``tvdb:<id>[:s<n>]`` token (see redownload_tokens) or, for a Search re-add, the title.
    *week_ago* bounds the scan to the window; an item outside it would not be listed anyway.
    """
    redownload_rows = conn.execute(
        "SELECT media_item_id, created_at FROM audit_log "
        "WHERE action IN ('re_downloaded', 'downloaded') AND created_at >= ?",
        (week_ago,),
    ).fetchall()
    redownload_times: dict[str, str] = {}
    for rd in redownload_rows:
        key = str(rd["media_item_id"]).lower()
        if key not in redownload_times or rd["created_at"] > redownload_times[key]:
            redownload_times[key] = rd["created_at"]
    return redownload_times


def _evicted_on(created_at: str, now: datetime) -> str:
    """ "today", or the weekday it was on; a date once that weekday would be today's again."""
    days_ago = _parse_days_ago(created_at, now)
    if days_ago is None:
        return ""
    if days_ago <= 0:
        return "today"
    if days_ago < 7:
        return f"on {_DAYS[(now - timedelta(days=days_ago)).weekday()]}"
    return f"on {format_day_month(now - timedelta(days=days_ago))}"


def _season_label(number: int | None) -> str:
    return "" if number is None else " · Specials" if number == 0 else f" · Season {number}"


def _evicted_card(
    row: sqlite3.Row,
    stored: DeletedMedia | None,
    title: str,
    now: datetime,
    base_url: str,
    secret_key: str,
) -> EvictedNewsletterItem:
    rating_key = row["plex_rating_key"] or _extract_rk_from_detail(row["detail"]) or ""
    media_type = stored.media_type if stored else row["media_type"]
    season = stored.season_number if stored else None
    movie = media_type == "movie"
    return {
        "title": title,
        "kind": ("Movie" if movie else "TV") + ("" if movie else _season_label(season)),
        "poster_url": _poster(rating_key, base_url, secret_key),
        "evicted_on": _evicted_on(row["created_at"], now),
        "media_type": "movie" if movie else "tv",
        "tmdb_id": stored.tmdb_id if stored else None,
        "audit_id": row["audit_id"],
        "season_number": season,
    }


def _fill_show_tmdb_ids(
    conn: sqlite3.Connection,
    secret_key: str,
    cards: list[EvictedNewsletterItem],
    stored_by_audit: dict[int, DeletedMedia],
) -> None:
    """Give each card of a show recorded with only its TVDB id a TMDB id: the one Sonarr holds
    the show under, as the catalogue does, else the one TMDB has for it.

    The id is stored with the eviction too: a season's link is matched against it.
    """
    from mediaman.services import watch_catalog as catalog
    from mediaman.services.media_meta.tmdb import TmdbClient

    lacking: list[tuple[EvictedNewsletterItem, int]] = []
    for card in cards:
        stored = stored_by_audit.get(card["audit_id"])
        if stored and stored.tvdb_id and not stored.tmdb_id and card["media_type"] != "movie":
            lacking.append((card, stored.tvdb_id))
    if not lacking:
        return
    arr = catalog.arr_view(conn, secret_key, wait_s=_ARR_WAIT_S)
    found: dict[int, int | None] = {t: arr.tmdb_id_for_tvdb(t) for _, t in lacking}
    unknown = [t for t, tmdb_id in found.items() if tmdb_id is None]
    client = TmdbClient.from_db(conn, secret_key) if unknown else None
    if client is not None:
        try:
            for tvdb_id in unknown:
                found[tvdb_id] = client.find_by_tvdb(tvdb_id)
        except (SafeHTTPError, RequestException, ValueError):
            logger.warning("newsletter.show_ids_unavailable", exc_info=True)
    named = [(card, tmdb_id) for card, tvdb_id in lacking if (tmdb_id := found.get(tvdb_id))]
    try:
        with conn:
            conn.executemany(
                "UPDATE deleted_media SET tmdb_id = ? WHERE audit_id = ?",
                [(tmdb_id, card["audit_id"]) for card, tmdb_id in named],
            )
    except sqlite3.Error:
        logger.warning("newsletter.show_ids_not_stored", exc_info=True)
        return
    for card, tmdb_id in named:
        card["tmdb_id"] = tmdb_id


def load_evicted_items(
    conn: sqlite3.Connection,
    secret_key: str,
    base_url: str,
    now: datetime,
    since: datetime | None = None,
) -> list[EvictedNewsletterItem]:
    """The titles mediaman evicted since *since* (the last 7 days by default), newest first,
    but those downloaded again since.

    An admin's deletion is not an eviction and is not listed, nor is a disk-level row, which
    names a disk and no title. The type and ids are the ones recorded with the eviction. The
    recipient loop mints a download link only when there is a tmdb_id: a title alone could
    fetch another title of the same name.
    """
    week_ago = (since or now - WEEK).isoformat()
    rows = conn.execute(
        "SELECT al.id AS audit_id, al.created_at, al.media_item_id, "
        "mi.title, al.detail, mi.plex_rating_key, mi.media_type "
        "FROM audit_log al "
        "LEFT JOIN media_items mi ON al.media_item_id = mi.id "
        "WHERE al.action = 'evicted' AND al.created_at >= ? "
        "AND al.media_item_id NOT LIKE '\\_disk:%' ESCAPE '\\' "
        "ORDER BY al.created_at DESC, al.id DESC",
        (week_ago,),
    ).fetchall()

    redownload_times = _build_redownload_index(conn, week_ago)
    stored_by_audit = fetch_deleted_media(conn, [r["audit_id"] for r in rows])

    cards: list[EvictedNewsletterItem] = []
    for row in rows:
        stored = stored_by_audit.get(row["audit_id"])
        title = (
            row["title"]
            or (stored.title if stored else None)
            or _extract_title_from_detail(row["detail"])
        )
        plex_key = row["plex_rating_key"] or str(row["media_item_id"] or "")
        keys = [plex_key] if plex_key else []
        keys += redownload_tokens(stored)
        keys.append(title)
        if was_redownloaded_after(row["created_at"], [k.lower() for k in keys], redownload_times):
            continue
        cards.append(_evicted_card(row, stored, title, now, base_url, secret_key))

    _fill_show_tmdb_ids(conn, secret_key, cards, stored_by_audit)
    return cards
