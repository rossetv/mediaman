"""What the week held, for the mail: new titles, what is coming, what was evicted, the storage line."""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, timedelta
from urllib.parse import quote

from requests.exceptions import RequestException

from mediaman.core.deleted_media import (
    DeletedMedia,
    fetch_deleted_media,
    redownload_tokens,
    was_redownloaded_after,
)
from mediaman.core.format import format_bytes, format_day_month, normalise_media_type
from mediaman.core.format import rk_from_audit_detail as _extract_rk_from_detail
from mediaman.core.format import title_from_audit_detail as _extract_title_from_detail
from mediaman.core.title_path import title_path
from mediaman.crypto import mail_tmdb_image_url, sign_poster_url
from mediaman.services.eviction.line import Storage, available
from mediaman.services.eviction.playing import PlayingNow
from mediaman.services.infra import SafeHTTPError

from ._time import _parse_days_ago
from ._types import ComingItem, EvictedNewsletterItem, NewTitleItem, StorageLine

logger = logging.getLogger(__name__)

WEEK = timedelta(days=7)
#: How many new titles the mail shows.
NEW_SHOWN = 3
COMING_SHOWN = 5
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_NBSP = " "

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
    subscriber loop mints a download link only when there is a tmdb_id: a title alone could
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


def load_new_titles(
    conn: sqlite3.Connection,
    secret_key: str,
    base_url: str,
    now: datetime,
    since: datetime | None = None,
) -> tuple[list[NewTitleItem], int]:
    """The titles that arrived since *since* (the last 7 days by default), newest first (a show
    once, whatever its seasons), and how many there are beside those listed.
    """
    rows = conn.execute(
        "SELECT title, show_title, media_type, plex_rating_key, show_rating_key, tmdb_id, year "
        "FROM media_items WHERE unlisted = 0 AND added_at >= ? ORDER BY added_at DESC",
        ((since or now - WEEK).isoformat(),),
    ).fetchall()
    seen: set[str] = set()
    items: list[NewTitleItem] = []
    for row in rows:
        is_movie = normalise_media_type(row["media_type"]) == "movie"
        name = row["title"] if is_movie else (row["show_title"] or row["title"])
        key = f"{is_movie}:{name}".lower()
        if key in seen:
            continue
        seen.add(key)
        if len(items) >= NEW_SHOWN:
            continue
        watch_url = ""
        if base_url:
            if row["tmdb_id"]:
                path = title_path(
                    f"tmdb-{'movie' if is_movie else 'tv'}-{row['tmdb_id']}",
                    name,
                    year=row["year"],
                )
            else:
                path = f"/search?q={quote(name, safe='')}"
            watch_url = base_url + path
        items.append(
            {
                "title": name,
                "media_type": "movie" if is_movie else "tv",
                "poster_url": _poster(
                    (row["plex_rating_key"] if is_movie else row["show_rating_key"]) or "",
                    base_url,
                    secret_key,
                ),
                "watch_url": watch_url,
            }
        )
    return items, len(seen) - len(items)


def _due(label: str) -> date | None:
    """The date in a card's release label ("Releases 18 Dec 2026"), None when it has none."""
    verb, _, rest = label.partition(" ")
    day, _, rest = rest.partition(" ")
    month, _, year = rest.partition(" ")
    if verb not in ("Releases", "Premieres") or not day.isdigit() or not year.isdigit():
        return None
    if month not in _MONTHS:
        return None
    try:
        return date(int(year), _MONTHS.index(month) + 1, int(day))
    except ValueError:
        return None


def load_coming_up(
    conn: sqlite3.Connection, secret_key: str, base_url: str, now: datetime
) -> list[ComingItem]:
    """Titles Radarr or Sonarr will download once they are out, due in the next 7 days, the
    soonest first, each with the weekday it is due ("today" for today's).

    Left out are those with no date, and all of them when neither service answers.
    """
    from mediaman.services.arr.fetcher import fetch_arr_queue_result

    try:
        cards = fetch_arr_queue_result(conn, secret_key, steady=False).cards
    except Exception:  # rationale: what the services answer must never cost the weekly mail
        logger.warning("newsletter.coming_up_unavailable", exc_info=True)
        return []
    today = now.date()
    due: list[tuple[date, ComingItem]] = []
    for card in cards:
        when = _due(card.get("release_label") or "") if card.get("is_upcoming") else None
        if when is None or not 0 <= (when - today).days < 7:
            continue
        movie = card.get("kind") != "series"
        due.append(
            (
                when,
                {
                    "title": card.get("title") or "",
                    "line": "Movie" if movie else "TV · premiere",
                    "when": "Today" if when == today else _DAYS[when.weekday()],
                    "poster_url": mail_tmdb_image_url(
                        card.get("poster_url"), "w185", secret_key, base_url
                    )
                    or "",
                },
            )
        )
    due.sort(key=lambda d: d[0])
    return [item for _, item in due[:COMING_SHOWN]]


def _size(n: int) -> str:
    """A size as the app's storage figures say it: format_bytes, ".0" dropped, unit kept to its number."""
    return format_bytes(n).replace(".0 ", " ").replace(" ", _NBSP)


def build_storage_line(storage: Storage, evicted: int, would_have: int = 0) -> StorageLine:
    """The one storage line and the bar of what stays, what is reclaimable and what is free.

    *evicted* is how many titles the week's evictions took, whatever the mode is now;
    *would_have* how many a trial run would have taken, told only while it is one.
    """
    would = storage.would_be
    total = storage.total_bytes or 1
    parts = [
        ("Stays", storage.stays_bytes, "#0071e3", "sty"),
        ("Reclaimable", storage.reclaimable_bytes, "#a8cbf3", "rec"),
        ("Free", storage.free_bytes, "#ffffff", "fre"),
    ]
    note: list[str] = []
    # Some made room for a download, some kept a disk's free space: room covers both.
    if evicted:
        note = [
            f"{evicted} title{' was' if evicted == 1 else 's were'} evicted this week",
            "to make room.",
        ]
    if would and would_have:
        note += [
            f"In this trial run, {would_have} title{'' if would_have == 1 else 's'}",
            "would have been evicted.",
        ]
    return {
        "free": _size(storage.free_bytes),
        "reclaimable": _size(storage.reclaimable_bytes),
        "total": _size(storage.total_bytes),
        "rword": "would be reclaimable" if would else "reclaimable",
        "note": note,
        "parts": [
            (name, round(size / total * 100, 1), colour, cls)
            for name, size, colour, cls in parts
            if size > 0
        ],
    }


def count_evictions(conn: sqlite3.Connection, since: datetime, *, trial: bool = False) -> int:
    """How many titles were evicted since *since*, downloaded again or not; with *trial*, how
    many a trial run would have evicted."""
    row = conn.execute(
        "SELECT COUNT(DISTINCT media_item_id) FROM audit_log "
        "WHERE action = ? AND created_at >= ? "
        "AND media_item_id NOT LIKE '\\_disk:%' ESCAPE '\\'",
        ("evicted_trial" if trial else "evicted", since.isoformat()),
    ).fetchone()
    return int(row[0])


def load_storage_line(
    conn: sqlite3.Connection, evicted: int, would_have: int = 0
) -> StorageLine | None:
    """The storage line, or None when the disks cannot be read: the mail goes without it.

    What plays right now is left out of the figures: the line is a rough account of the week,
    not a plan for an eviction.
    """
    try:
        storage = available(conn, playing=PlayingNow(frozenset(), frozenset(), True))
    except Exception:  # rationale: a disk that will not answer must never cost the weekly mail
        logger.warning("newsletter.storage_unavailable", exc_info=True)
        return None
    if not storage.total_bytes:
        return None
    return build_storage_line(storage, evicted, would_have)
