"""Keep each title's Radarr/Sonarr link current on every library sync.

Two list calls (Radarr movies, Sonarr series) and no per-series reads, so
it is cheap enough for the every-minute sync.  An unmatched title, or one
whose service could not be read, keeps what it has.

:func:`movie_link` and :func:`season_link` are the one rule the sync and
the full scan both link by: the folder match first.  A title the folder
match misses is still linked when its TMDB (film) or TVDB (show) id belongs
to exactly one Radarr/Sonarr entry and no other row carries the id, since a
second copy (a 4K library, say) shares the id and only one of them is the
copy the entry manages.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from typing import TYPE_CHECKING

import requests

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.match import (
    ArrIndex,
    build_arr_index,
    index_match_movie,
    index_match_movie_folder,
    index_match_season,
)
from mediaman.platform.http import SafeHTTPError

if TYPE_CHECKING:
    from mediaman.domain.acquisition.base import ArrClient

logger = logging.getLogger(__name__)

_READ_ERRORS = (SafeHTTPError, requests.RequestException, ArrError)


def movie_link(
    conn: sqlite3.Connection, index: ArrIndex, *, row_id: str, tmdb_id: int | None, file_path: str
) -> int | None:
    """The Radarr id the film row *row_id* links to, or ``None``."""
    found = index_match_movie(index, tmdb_id=tmdb_id, plex_file_path=file_path)
    if found is not None:
        return found
    if tmdb_id is None or (ref := index.movies.get(tmdb_id)) is None:
        return _folder_link(conn, index, row_id=row_id, file_path=file_path)
    other = conn.execute(
        "SELECT 1 FROM media_items WHERE media_type = 'movie' AND tmdb_id = ? AND id != ? LIMIT 1",
        (tmdb_id, row_id),
    ).fetchone()
    return None if other else ref.radarr_id


def _folder_link(
    conn: sqlite3.Connection, index: ArrIndex, *, row_id: str, file_path: str
) -> int | None:
    """The Radarr id of the one movie in a folder named as this film's, where no other film row
    sits in a folder of that name: a second copy shares the name, and only one is Radarr's."""
    found = index_match_movie_folder(index, plex_file_path=file_path)
    if found is None:
        return None
    folder = os.path.basename(os.path.dirname(file_path or ""))
    others = conn.execute(
        "SELECT file_path FROM media_items WHERE media_type = 'movie' AND id != ? "
        "AND file_path LIKE ? ESCAPE '\\'",
        (row_id, "%/" + re.sub(r"([\\%_])", r"\\\1", folder) + "/%"),
    ).fetchall()
    if any(os.path.basename(os.path.dirname(r[0] or "")) == folder for r in others):
        return None
    return found


def season_link(
    conn: sqlite3.Connection,
    index: ArrIndex,
    *,
    row_id: str,
    library_id: str | int,
    tvdb_id: int | None,
    season_number: int,
    file_path: str,
) -> int | None:
    """The Sonarr series id the season row *row_id* links to, or ``None``.

    The show's other seasons in the same library carry its TVDB id too, so
    only the same season or a row in another library counts as a copy.
    """
    found = index_match_season(
        index, tvdb_id=tvdb_id, season_number=season_number, plex_file_path=file_path
    )
    if found is not None or tvdb_id is None or (ref := index.series.get(tvdb_id)) is None:
        return found
    other = conn.execute(
        "SELECT 1 FROM media_items WHERE media_type != 'movie' AND tvdb_id = ? AND id != ? "
        "AND (plex_library_id != ? OR season_number = ?) LIMIT 1",
        (tvdb_id, row_id, library_id, season_number),
    ).fetchone()
    return None if other else ref.sonarr_id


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
        "SELECT id, media_type, plex_library_id, tmdb_id, tvdb_id, season_number, file_path, "
        "radarr_id, sonarr_id FROM media_items"
    ).fetchall()
    for row in rows:
        if row["media_type"] == "movie":
            if movies is None:
                continue
            found = movie_link(
                conn,
                index,
                row_id=row["id"],
                tmdb_id=row["tmdb_id"],
                file_path=row["file_path"],
            )
            column, current = "radarr_id", row["radarr_id"]
            listed = (row["tmdb_id"] is not None and row["tmdb_id"] in index.movies) or (
                index_match_movie_folder(index, plex_file_path=row["file_path"]) is not None
            )
        else:
            if series is None or row["season_number"] is None:
                continue
            found = season_link(
                conn,
                index,
                row_id=row["id"],
                library_id=row["plex_library_id"],
                tvdb_id=row["tvdb_id"],
                season_number=row["season_number"],
                file_path=row["file_path"],
            )
            column, current = "sonarr_id", row["sonarr_id"]
            listed = row["tvdb_id"] is not None and row["tvdb_id"] in index.series
        if found is not None and found != current:
            conn.execute(f"UPDATE media_items SET {column} = ? WHERE id = ?", (found, row["id"]))
        elif found is None and current is not None and listed:
            # The entry is listed yet this row no longer links to it: the id was
            # taken by id alone before a sibling copy existed, so it is not ours.
            conn.execute(f"UPDATE media_items SET {column} = NULL WHERE id = ?", (row["id"],))
    conn.commit()
