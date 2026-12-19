"""Deleting a title's files through Radarr or Sonarr for the deletion pass.

Radarr deletes a movie with its folder and adds an import exclusion, as an admin's delete
does; Sonarr deletes a season's episode files and keeps the show. Either is asked only when
its entry holds a file of the title and passes the strict check an admin's delete passes,
so it never lists a file that is gone. A title neither manages is not theirs to delete.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import requests

from mediaman.domain.acquisition._types import RadarrMovie, SonarrSeries
from mediaman.domain.acquisition.base import ArrClient, ArrError
from mediaman.domain.acquisition.match import verify_movie, verify_season
from mediaman.platform.http import SafeHTTPError

_ARR_ERRORS = (SafeHTTPError, requests.RequestException, ArrError, ValueError)

_NOTHING_DELETED = re.compile(r";? nothing was deleted$")


class ArrRefused(Exception):
    """Radarr/Sonarr holds the title but not as mediaman tracks it, so it is not asked to delete."""


@dataclass(frozen=True)
class ArrDelete:
    """What to ask Radarr or Sonarr to delete.

    *folder* is the movie folder Radarr removes whole, as mediaman sees it; *file_ids* the
    season's episode files Sonarr removes.
    """

    service: str
    entry_id: int
    folder: str | None = None
    season: int | None = None
    file_ids: tuple[int, ...] = ()


def lookup_entry(
    stored_id: int | None,
    get_by_id: Callable[[int], Any],
    get_by_external_id: Callable[[int], Any],
    external_id: int,
) -> Any:
    """Return the arr's entry for an item, or None when it has none.

    An entry deleted in the arr and added back has a new id, so a 404 on the
    stored id falls back to the TMDB/TVDB lookup. That lookup answers no match
    with an empty list, so its own 404 is an error, raised like any other.
    """
    if stored_id:
        try:
            return get_by_id(stored_id)
        except _ARR_ERRORS as exc:
            if not _is_not_found(exc):
                raise
    return get_by_external_id(external_id)


def _entry(
    stored_id: int | None,
    get_by_id: Callable[[int], Any],
    get_by_external_id: Callable[[int], Any],
    external_id: int | None,
) -> Mapping[str, Any] | None:
    """Return the arr's entry by its stored id, else by *external_id*; None when it has none."""
    if external_id:
        entry = lookup_entry(stored_id, get_by_id, get_by_external_id, external_id)
    elif stored_id:
        entry = lookup_entry(stored_id, get_by_id, lambda _id: None, 0)
    else:
        return None
    if not isinstance(entry, Mapping) or not isinstance(entry.get("id"), int):
        return None
    return entry


def _is_not_found(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) == 404:
        return True
    return getattr(getattr(exc, "response", None), "status_code", None) == 404


def _name(path: object) -> str:
    return re.split(r"[\\/]", path)[-1] if isinstance(path, str) else ""


def _tracked_names(tracked_files: Sequence[Mapping[str, object]]) -> set[str]:
    return {_name(entry.get("path")) for entry in tracked_files} - {""}


def _refused(reason: str) -> ArrRefused:
    return ArrRefused(_NOTHING_DELETED.sub("", reason))


def plan_movie(
    client: ArrClient,
    *,
    stored_id: int | None,
    tmdb_id: int | None,
    tracked_files: Sequence[Mapping[str, object]],
) -> ArrDelete | None:
    """Return the Radarr delete for the movie, or None when Radarr has no file of it.

    A movie Plex has no TMDB id for is looked up by the Radarr id the scan linked it to, and
    checked as Radarr's entry names it. Raises ArrRefused when Radarr holds the movie but not
    as mediaman tracks it, and lets a failed request raise.
    """
    entry = _entry(stored_id, client.get_movie_by_id, client.get_movie_by_tmdb, tmdb_id)
    if entry is None:
        return None
    if tmdb_id and entry.get("tmdbId") != tmdb_id:
        raise ArrRefused("Radarr’s entry is a different movie (TMDB id differs)")
    movie_file = entry.get("movieFile")
    if not isinstance(movie_file, Mapping):
        if entry.get("hasFile"):
            raise ArrRefused("Radarr did not say which file it has for this movie")
        return None
    if _name(movie_file.get("relativePath") or movie_file.get("path")) not in _tracked_names(
        tracked_files
    ):
        return None
    match = verify_movie(
        cast(RadarrMovie, entry),
        tmdb_id=tmdb_id or entry.get("tmdbId"),
        tracked_files=tracked_files,
    )
    if not match.ok:
        raise _refused(match.reason)
    # The check passed, so every tracked file sits in the one folder Radarr deletes.
    paths = [path for item in tracked_files if isinstance(path := item.get("path"), str)]
    return ArrDelete("Radarr", entry["id"], folder=os.path.dirname(paths[0]))


def plan_season(
    client: ArrClient,
    *,
    stored_id: int | None,
    tvdb_id: int | None,
    season: int | None,
    tracked_files: Sequence[Mapping[str, object]],
) -> ArrDelete | None:
    """Return the Sonarr delete for the season, or None when Sonarr has no file of it.

    A show Plex has no TVDB id for is looked up by the Sonarr id the scan linked it to, and
    checked as Sonarr's entry names it. Raises ArrRefused when Sonarr holds the season but
    not as mediaman tracks it, and lets a failed request raise.
    """
    series = _entry(stored_id, client.get_series_by_id, client.get_series_by_tvdb, tvdb_id)
    if series is None:
        return None
    if season is None:
        raise ArrRefused("mediaman does not know this season’s number")
    if tvdb_id and series.get("tvdbId") != tvdb_id:
        raise ArrRefused("Sonarr’s entry is a different show (TVDB id differs)")
    episode_files = [ef for ef in client.get_episode_files(series["id"]) if isinstance(ef, Mapping)]
    season_files = [ef for ef in episode_files if ef.get("seasonNumber") == season]
    names = _tracked_names(tracked_files)
    if not any(_name(ef.get("relativePath") or ef.get("path")) in names for ef in season_files):
        return None
    match = verify_season(
        cast(SonarrSeries, series),
        episode_files,
        tvdb_id=tvdb_id or series.get("tvdbId"),
        season_number=season,
        tracked_files=tracked_files,
    )
    if not match.ok:
        raise _refused(match.reason)
    ids = tuple(sorted(ef["id"] for ef in season_files if isinstance(ef.get("id"), int)))
    return ArrDelete("Sonarr", series["id"], season=season, file_ids=ids)


def delete(client: ArrClient, target: ArrDelete) -> None:
    """Ask Radarr to delete the movie with its files, or Sonarr to delete the season's files."""
    if target.service == "Radarr":
        client.delete_movie(target.entry_id)
    else:
        client.delete_episode_files(target.file_ids)
