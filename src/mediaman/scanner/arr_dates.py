"""Arr-date cache — cross-container download-date lookup for media files.

Radarr and Sonarr track the exact date a file landed on disk, which is
more accurate than Plex's ``addedAt`` (Plex records the scan time, not
the download time). This module keeps a lazily-built lookup of
normalised-path to ISO download-date strings, queried during scan-time
eligibility checks.

Kept apart from mediaman.scanner.engine so that constructing the
scan engine doesn't trigger Radarr/Sonarr I/O and so the cache logic
has a single clear home.
"""

from __future__ import annotations

import logging
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING

import requests

from mediaman.scanner.deletions import ArrTurn
from mediaman.services.arr.base import ArrError
from mediaman.services.arr.match import ArrIndex, build_arr_index
from mediaman.services.infra import SafeHTTPError

if TYPE_CHECKING:
    from mediaman.services.arr._types import RadarrMovie, SonarrSeries
    from mediaman.services.arr.base import ArrClient

logger = logging.getLogger(__name__)


def _parse_arr_iso(value: str) -> datetime | None:
    """Best-effort ISO-8601 parse of a Radarr/Sonarr date string.

    Both APIs sometimes return ``...Z`` (UTC indicator) and sometimes
    ``+00:00`` (offset form); ``datetime.fromisoformat`` reads both. Returns
    ``None`` if the value is unparseable so the caller can fall back to a
    "keep whatever's already cached" path rather than substituting the wrong
    most-recent date.

    Kept bespoke rather than delegating to
    mediaman.core.time.parse_iso_utc because Arr APIs
    sometimes emit naive timestamps that the caller wants to keep naive
    for date-comparison logic — the canonical parser always attaches UTC.
    """
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def normalise_path(path: str) -> str:
    """Strip container-specific root prefixes for cross-container matching.

    Plex, Radarr, and Sonarr each mount the same directories under
    different roots (e.g. ``/data/movies/...``, ``/movies/...``).
    This strips the first path component so matching works regardless
    of container mount point.
    """
    # "/data/movies/Film (2020)/Film.mkv" -> "movies/Film (2020)/Film.mkv"
    # "/movies/Film (2020)/Film.mkv"      -> "movies/Film (2020)/Film.mkv"
    parts = path.strip("/").split("/", 1)
    if len(parts) < 2:
        return path
    # If first component is a generic root like "data", strip it too.
    if parts[0] in ("data", "media", "share"):
        return parts[1]
    return path.strip("/")


class ArrDateCache:
    """Lazily-built lookup of normalised file paths to Arr download dates.

    The cache is built at most once per instance. Constructing the
    cache does not fire any network calls; the first call to
    get (or explicit ensure_loaded) triggers the
    Radarr/Sonarr reads.

    The same reads also build :attr:`index`, the Radarr/Sonarr entries by
    TMDB/TVDB id. :attr:`radarr_loaded` / :attr:`sonarr_loaded` say whether
    that side's list was fetched this time; when not (client missing or
    down) the index holds nothing for it and stored arr ids must be kept.

    A date Radarr/Sonarr was asked for and did not give is reported by
    date_unknown: the Plex date that stands in for it may be far older.
    """

    def __init__(
        self, *, radarr_client: ArrClient | None = None, sonarr_client: ArrClient | None = None
    ) -> None:
        self._radarr = radarr_client
        self._sonarr = sonarr_client
        self._dates: dict[str, str] = {}
        self._loaded = False
        self.index = ArrIndex({}, {})
        self.radarr_loaded = False
        self.sonarr_loaded = False
        self._sonarr_files_missed = False
        # The normalised folders of the series whose files Sonarr did not list.
        self._missed_series: set[str] = set()

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self._build()
            self._loaded = True

    def get(self, file_path: str) -> str | None:
        self.ensure_loaded()
        return self._dates.get(normalise_path(file_path))

    def date_unknown(self, file_path: str, *, movie: bool) -> bool:
        """Return True when the date of *file_path* may be one Radarr/Sonarr did not give.

        That is every film when Radarr's list failed, every season when
        Sonarr's did or its pass was stopped, and the seasons of each series
        whose files Sonarr did not list.
        """
        self.ensure_loaded()
        if movie:
            return self._radarr is not None and not self.radarr_loaded
        if self._sonarr is None:
            return False
        if not self.sonarr_loaded or self._sonarr_files_missed:
            return True
        key = normalise_path(file_path)
        return any(key == folder or key.startswith(folder + "/") for folder in self._missed_series)

    def _build(self) -> None:
        movies: list[RadarrMovie] = []
        series_list: list[SonarrSeries] = []
        self.radarr_loaded = False
        self.sonarr_loaded = False
        # Radarr: movieFile.dateAdded keyed by movie file path.
        if self._radarr:
            try:
                movies = self._radarr.get_movies()
                self.radarr_loaded = True
                for movie in movies:
                    mf = movie.get("movieFile")
                    if mf and mf.get("path") and mf.get("dateAdded"):
                        key = normalise_path(mf["path"])
                        self._dates[key] = mf["dateAdded"]
            except (SafeHTTPError, requests.RequestException, ArrError):
                logger.warning(
                    "Failed to fetch Radarr dates — no film is scheduled for deletion in this scan",
                    exc_info=True,
                )

        if self._sonarr:
            try:
                series_list = self._sonarr.get_series()
                self.sonarr_loaded = True
            except (SafeHTTPError, requests.RequestException, ArrError):
                logger.warning(
                    "Failed to fetch Sonarr dates — no season is scheduled for deletion "
                    "in this scan",
                    exc_info=True,
                )
            else:
                self._read_episode_dates(self._sonarr, series_list)

        self.index = build_arr_index(movies, series_list)
        if self._dates:
            logger.info("Cached %d download dates from Radarr/Sonarr", len(self._dates))

    def _read_episode_dates(self, sonarr: ArrClient, series_list: list[SonarrSeries]) -> None:
        """Key the newest episode file date of each season by the season's folder.

        Stops at the first sign Sonarr would answer nothing more, or once its
        failures have cost too long, rather than wait out every series.
        """
        turn = ArrTurn()
        for series in series_list:
            if (series.get("statistics") or {}).get("episodeFileCount") == 0:
                continue
            began = monotonic()
            try:
                files = sonarr.get_episode_files(series["id"])
            except (SafeHTTPError, requests.RequestException, ArrError) as exc:
                turn.note_no_answer("sonarr", exc, began)
                if "sonarr" in turn.unusable:
                    logger.warning(
                        "Sonarr stopped answering for episode files — no season is "
                        "scheduled for deletion in this scan",
                        exc_info=True,
                    )
                    self._sonarr_files_missed = True
                    return
                logger.warning(
                    "Failed to fetch episode files for series %s — none of its seasons "
                    "is scheduled for deletion in this scan",
                    series.get("id"),
                    exc_info=True,
                )
                folder = series.get("path")
                if folder:
                    self._missed_series.add(normalise_path(folder))
                else:
                    self._sonarr_files_missed = True
                continue
            for ef in files:
                path = ef.get("path", "")
                date_added = ef.get("dateAdded", "")
                if not path or not date_added:
                    continue
                key = normalise_path(path.rsplit("/", 1)[0])
                # Compared as datetimes: "...Z" and "...+00:00" sort wrongly as strings.
                new_dt = _parse_arr_iso(date_added)
                if new_dt is None:
                    continue
                existing = self._dates.get(key)
                existing_dt = _parse_arr_iso(existing) if existing else None
                if existing_dt is None or new_dt > existing_dt:
                    self._dates[key] = date_added
