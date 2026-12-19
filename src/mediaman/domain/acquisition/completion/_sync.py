"""Completion detection and recent-downloads sync/persistence.

Owns:

* ``detect_completed`` — pure diff of two queue snapshots.
* ``cleanup_recent_downloads`` — TTL-based row purge.
* ``_PosterLookup`` — lazy, call-scoped poster-map for backfill.
* ``_sync_recent_row`` — per-row reappearance check + poster backfill.
* ``fetch_and_sync_recent_downloads`` — the public read path.

The verification helpers (``_ArrLibraryIndex``,
``record_verified_completions``, etc.) live in
``_verification``.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from typing import cast

import requests

from mediaman.domain.acquisition import ArrError
from mediaman.domain.acquisition.completion._types import CompletedItem, RecentDownloadItem
from mediaman.domain.acquisition.fetcher import ArrCard
from mediaman.domain.acquisition.fetcher._base import is_film_id
from mediaman.domain.downloads.format import extract_poster_url
from mediaman.platform.http import SafeHTTPError

logger = logging.getLogger(__name__)


def detect_completed(
    previous: Mapping[str, ArrCard] | Mapping[str, Mapping[str, object]],
    current: Mapping[str, ArrCard] | Mapping[str, Mapping[str, object]],
) -> list[CompletedItem]:
    """Find items that disappeared from the queue (i.e. completed).

    Returns a list of dicts with dl_id, title, media_type, poster_url,
    and (when present on the previous-snapshot entry) tmdb_id and the
    labels of its episodes, ready for insertion into recent_downloads.

    The ``tmdb_id`` field on each ``CompletedItem`` is what
    ``record_verified_completions`` uses to disambiguate two
    same-titled releases.  Callers that build the snapshot map should
    therefore enrich each entry with ``tmdb_id`` before stashing it —
    see ``mediaman/domain/downloads/queue/__init__.py`` for the canonical enrichment.
    The ``ArrCard`` payload accepted here is duck-typed, so any
    dict carrying ``title``, ``kind``, ``poster_url`` and (optionally)
    ``tmdb_id`` works.
    """
    completed: list[CompletedItem] = []
    for dl_id, item in previous.items():
        if dl_id not in current:
            entry: CompletedItem = cast(
                CompletedItem,
                {
                    "dl_id": dl_id,
                    "title": item.get("title", ""),
                    "media_type": item.get("kind", "movie"),
                    "poster_url": item.get("poster_url", ""),
                },
            )
            queued_since = item.get("queued_since")
            if isinstance(queued_since, str):
                entry["queued_since"] = queued_since
            tmdb_id = item.get("tmdb_id")
            if isinstance(tmdb_id, int) and tmdb_id:
                entry["tmdb_id"] = tmdb_id
            episodes = item.get("episodes")
            if isinstance(episodes, list) and (
                labels := [ep["label"] for ep in episodes if ep.get("label")]
            ):
                entry["episodes"] = labels
            completed.append(entry)
    return completed


def carry_queued_since(
    previous: Mapping[str, Mapping[str, object]],
    current: Mapping[str, dict[str, object]],
    now: datetime,
) -> None:
    """Stamp each entry of *current* with when it was first seen: its time in *previous*, or
    *now* when it was not there.
    """
    for dl_id, item in current.items():
        since = previous.get(dl_id, {}).get("queued_since")
        item["queued_since"] = since if isinstance(since, str) else now.isoformat()


def cleanup_recent_downloads(conn: sqlite3.Connection) -> int:
    """Delete recent_downloads rows older than 7 days. Returns count deleted."""
    with conn:
        cursor = conn.execute(
            "DELETE FROM recent_downloads WHERE completed_at < datetime('now', '-7 days')"
        )
    return cursor.rowcount


class _PosterLookup:
    """Lazy, call-scoped Radarr/Sonarr poster maps for recent-downloads backfill.

    Each service's library is fetched at most once per
    ``fetch_and_sync_recent_downloads`` call and indexed
    ``{title: poster_url}``. ``None`` signals "not yet fetched"; an empty
    dict means "fetched, nothing usable found".
    """

    def __init__(self, conn: sqlite3.Connection, secret_key: str) -> None:
        self._conn = conn
        self._secret_key = secret_key
        self._radarr_posters: dict[str, str] | None = None
        self._sonarr_posters: dict[str, str] | None = None

    def poster_for(self, service: str, title: str) -> str:
        from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db

        cache = self._radarr_posters if service == "radarr" else self._sonarr_posters
        if cache is None:
            cache = {}
            try:
                client = (
                    build_radarr_from_db(self._conn, self._secret_key)
                    if service == "radarr"
                    else build_sonarr_from_db(self._conn, self._secret_key)
                )
                if client:
                    entries = client.get_movies() if service == "radarr" else client.get_series()
                    for e in entries:
                        t = e.get("title") or ""
                        url = extract_poster_url(e.get("images"))
                        if url:
                            cache[t] = url
            except (SafeHTTPError, requests.RequestException, ArrError):
                logger.warning(
                    "Failed to fetch %s posters for backfill",
                    service,
                    exc_info=True,
                )
            if service == "radarr":
                self._radarr_posters = cache
            else:
                self._sonarr_posters = cache
        return cache.get(title, "")


def _sync_recent_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    active_ids: set[str],
    active_titles: set[str],
    poster_lookup: _PosterLookup,
) -> RecentDownloadItem | None:
    """Process one ``recent_downloads`` row; return its item, or ``None`` if dropped.

    Per-row side effects:

    * If the item has reappeared in the active queue, ``DELETE`` the row,
      commit, and return ``None`` (the caller skips it).
    * Otherwise, when the stored poster is missing, look it up via
      *poster_lookup* and, on a hit, ``UPDATE`` the row and commit.
    """
    dl_id, title = row["dl_id"], row["title"]
    # One recorded before films had ids of their own may be any film of its title.
    by_title = not is_film_id(dl_id, title) and any(is_film_id(i, title) for i in active_ids)
    if dl_id in active_ids or title in active_titles or by_title:
        # Item is back in the download queue — remove from recent
        with conn:
            conn.execute("DELETE FROM recent_downloads WHERE id = ?", (row["id"],))
        return None

    poster_url = row["poster_url"] or ""
    if not poster_url:
        service = (
            "radarr"
            if dl_id.startswith("radarr:")
            else ("sonarr" if dl_id.startswith("sonarr:") else "")
        )
        if not service:
            service = "radarr" if row["media_type"] == "movie" else "sonarr"
        poster_url = poster_lookup.poster_for(service, row["title"])
        if poster_url:
            try:
                with conn:
                    conn.execute(
                        "UPDATE recent_downloads SET poster_url = ? WHERE id = ?",
                        (poster_url, row["id"]),
                    )
            except sqlite3.Error:
                logger.warning(
                    "Failed to backfill poster for %s",
                    row["title"],
                    exc_info=True,
                )

    return {
        "id": row["dl_id"],
        "title": row["title"],
        "media_type": row["media_type"],
        "poster_url": poster_url,
        "completed_at": row["completed_at"],
    }


def fetch_and_sync_recent_downloads(
    conn: sqlite3.Connection,
    active_ids: set[str],
    active_titles: set[str],
    secret_key: str,
) -> list[RecentDownloadItem]:
    """Return recent downloads (last 7 days), excluding anything active: a film by its id, and
    anything else by its title too, of *active_titles*.

    Side effects: deletes rows whose item has reappeared in the active queue
    (e.g. Radarr re-grabbed after a bad release) and backfills missing poster
    URLs via Radarr/Sonarr. The per-row work — including the DELETE/UPDATE
    and their commits — lives in ``_sync_recent_row``.
    """
    recent_rows = conn.execute(
        "SELECT id, dl_id, title, media_type, poster_url, completed_at"
        " FROM recent_downloads"
        " WHERE completed_at >= datetime('now', '-7 days')"
        " ORDER BY completed_at DESC"
    ).fetchall()
    poster_lookup = _PosterLookup(conn, secret_key)

    recent: list[RecentDownloadItem] = []
    for r in recent_rows:
        item = _sync_recent_row(conn, r, active_ids, active_titles, poster_lookup)
        if item is not None:
            recent.append(item)
    return recent
