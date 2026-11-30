"""Keep each title's Radarr/Sonarr link current on every library sync.

Two list calls (Radarr movies, Sonarr series) and no per-series reads, so
it is cheap enough for the every-minute sync.  A title the folder match
misses is still linked when its TMDB (film) or TVDB (show) id belongs to
exactly one Radarr/Sonarr entry.  An unmatched title, or one whose service
could not be read, keeps what it has.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING

import requests

from mediaman.services.arr.base import ArrError
from mediaman.services.arr.match import build_arr_index, index_match_movie, index_match_season
from mediaman.services.infra import SafeHTTPError

if TYPE_CHECKING:
    from mediaman.services.arr.base import ArrClient

logger = logging.getLogger(__name__)

_READ_ERRORS = (SafeHTTPError, requests.RequestException, ArrError)


def link_arr_ids(
    conn: sqlite3.Connection,
    *,
    radarr_client: ArrClient | None,
    sonarr_client: ArrClient | None,
) -> None:
    """Write ``radarr_id`` / ``sonarr_id`` on the rows the arr lists identify."""
    movies = series = None
    if radarr_client is not None:
        try:
            movies = radarr_client.get_movies()
        except _READ_ERRORS:
            logger.warning("Reading Radarr movies failed — links left as they are", exc_info=True)
    if sonarr_client is not None:
        try:
            series = sonarr_client.get_series()
        except _READ_ERRORS:
            logger.warning("Reading Sonarr series failed — links left as they are", exc_info=True)
    if movies is None and series is None:
        return
    index = build_arr_index(movies or [], series or [])

    rows = conn.execute(
        "SELECT id, media_type, tmdb_id, tvdb_id, season_number, file_path, radarr_id, sonarr_id "
        "FROM media_items"
    ).fetchall()
    for row in rows:
        if row["media_type"] == "movie":
            if movies is None:
                continue
            found = index_match_movie(
                index, tmdb_id=row["tmdb_id"], plex_file_path=row["file_path"]
            )
            if found is None and (ref := index.movies.get(row["tmdb_id"])) is not None:
                found = ref.radarr_id
            column, current = "radarr_id", row["radarr_id"]
        else:
            if series is None or row["season_number"] is None:
                continue
            found = index_match_season(
                index,
                tvdb_id=row["tvdb_id"],
                season_number=row["season_number"],
                plex_file_path=row["file_path"],
            )
            if found is None and (show := index.series.get(row["tvdb_id"])) is not None:
                found = show.sonarr_id
            column, current = "sonarr_id", row["sonarr_id"]
        if found is not None and found != current:
            conn.execute(f"UPDATE media_items SET {column} = ? WHERE id = ?", (found, row["id"]))
    conn.commit()
