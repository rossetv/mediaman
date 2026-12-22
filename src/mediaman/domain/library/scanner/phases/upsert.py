"""Upsert phase — write fetched Plex items into ``media_items``.

Owns all DB mutation that occurs during the per-item scan loop:

1. ``upsert_media_item`` — insert or update the ``media_items`` row.
2. ``update_last_watched`` — advance the ``last_watched_at`` column.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection

from mediaman.domain.library.scanner import repository
from mediaman.domain.library.scanner.arr_dates import ArrDateCache
from mediaman.domain.library.scanner.fetch import PlexItemFetch
from mediaman.domain.library.scanner.repository._protection import fetch_replaced_keep
from mediaman.domain.library.scanner.repository.rekeyed import mark_listed_copies


def upsert_item(
    conn: sqlite3.Connection,
    fetch: PlexItemFetch,
    arr_cache: ArrDateCache,
    media_type: str,
    listed: Collection[str] = (),
) -> None:
    """Upsert a single media item and advance its watch timestamp.

    Gives back a keep the item had when Plex stopped listing it, or the keep of
    the key it replaces. The last watch of that key is carried over too.

    Delegates to repository.upsert_media_item and
    repository.update_last_watched.  *arr_cache* is loaded by the caller before
    opening a write transaction; when its dates could not be read a stored date
    is kept, so Plex's alone never takes its place.

    Args:
        conn: Open SQLite connection.
        fetch: The network-layer record to persist.
        arr_cache: The engine's file dates, already loaded.
        media_type: Canonical media-type string (``"movie"`` or ``"season"``).
        listed: The keys Plex lists in this run, as far as it has been read.
    """
    item = fetch.item
    file_path = item.get("file_path") or ""
    if not isinstance(file_path, str):
        file_path = ""
    media_id = item["plex_rating_key"]
    season = item.get("season_number")
    keeps = repository.take_pruned_keeps(conn, media_id, file_path, season) or fetch_replaced_keep(
        conn, media_id, file_path, season, listed
    )
    repository.refresh_progress_keys(conn, media_id, item)
    repository.upsert_media_item(
        conn,
        item=item,
        library_id=fetch.library_id,
        media_type=media_type,
        arr_date=arr_cache.get(file_path),
        keep_added_at=arr_cache.date_unknown(file_path, movie=media_type == "movie"),
    )
    repository.restore_keeps(conn, media_id, keeps)
    repository.forget_pruned_show_season(conn, media_id, file_path, season)
    repository.update_last_watched(conn, media_id, fetch.watch_history)
    mark_listed_copies(conn, media_id, listed)
    repository.carry_last_watched(conn, media_id, every_library_read=False)
