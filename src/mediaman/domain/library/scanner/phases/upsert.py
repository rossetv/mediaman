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
from mediaman.domain.library.scanner.arr_link import movie_link, season_link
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
    repository.update_last_watched.  The Radarr/Sonarr id is linked from
    *arr_cache*'s index, which the caller loads before opening a write
    transaction, by the rule the library sync links by; when that arr's list
    was not loaded the stored id is kept.

    Args:
        conn: Open SQLite connection.
        fetch: The network-layer record to persist.
        arr_cache: Radarr/Sonarr date cache and index, already loaded.
        media_type: Canonical media-type string (``"movie"`` or ``"season"``).
        listed: The keys Plex lists in this run, as far as it has been read.
    """
    item = fetch.item
    file_path = item.get("file_path") or ""
    if not isinstance(file_path, str):
        file_path = ""
    arr_date = arr_cache.get(file_path)
    media_id = item["plex_rating_key"]
    radarr_id = sonarr_id = None
    set_radarr_id = set_sonarr_id = False
    if media_type == "movie":
        set_radarr_id = arr_cache.radarr_loaded
        tmdb_id = item.get("tmdb_id")
        if set_radarr_id and isinstance(tmdb_id, int):
            radarr_id = movie_link(
                conn, arr_cache.index, row_id=media_id, tmdb_id=tmdb_id, file_path=file_path
            )
    else:
        set_sonarr_id = arr_cache.sonarr_loaded
        tvdb_id = item.get("tvdb_id")
        season_number = item.get("season_number")
        if set_sonarr_id and isinstance(tvdb_id, int) and isinstance(season_number, int):
            sonarr_id = season_link(
                conn,
                arr_cache.index,
                row_id=media_id,
                library_id=fetch.library_id,
                tvdb_id=tvdb_id,
                season_number=season_number,
                file_path=file_path,
            )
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
        arr_date=arr_date,
        radarr_id=radarr_id,
        sonarr_id=sonarr_id,
        set_radarr_id=set_radarr_id,
        set_sonarr_id=set_sonarr_id,
    )
    repository.restore_keeps(conn, media_id, keeps)
    repository.forget_pruned_show_season(conn, media_id, file_path, season)
    repository.update_last_watched(conn, media_id, fetch.watch_history)
    mark_listed_copies(conn, media_id, listed)
    repository.carry_last_watched(conn, media_id, every_library_read=False)
