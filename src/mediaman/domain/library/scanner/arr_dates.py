"""Arr-date cache — cross-container download-date lookup for media files.

Radarr and Sonarr track the date a file landed on disk, which Plex's
``addedAt`` does not follow when a file is upgraded or imported again.
This module keeps a lazily-built lookup of path keys (see arr_key) to
ISO download-date strings, queried during scan-time eligibility checks.

Kept apart from mediaman.domain.library.scanner.engine so that constructing the
scan engine doesn't trigger Radarr/Sonarr I/O and so the cache logic
has a single clear home.
"""

from __future__ import annotations

import json
import logging
import posixpath
import sqlite3
from collections import defaultdict
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING, cast

import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.match import ArrIndex, build_arr_index
from mediaman.domain.engine.api import EngineError
from mediaman.domain.library.scanner.deletions import ArrTurn
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.time import now_iso, parse_iso_utc

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from mediaman.domain.acquisition._types import RadarrMovie, SonarrSeries
    from mediaman.domain.acquisition.base import ArrClient

logger = logging.getLogger(__name__)

UNREACHABLE_KEY = "arr_unreachable"
UNPLACED_KEY = "arr_unplaced"
UNREADABLE_KEY = "arr_key_unreadable"
HELD_KEY = "arr_held"
_SERVICES = ("Radarr", "Sonarr")


def write_unreachable(
    conn: sqlite3.Connection,
    services: list[str],
    *,
    unplaced: bool = False,
    unreadable: list[str] | None = None,
) -> None:
    """Record the services the last scan could not read, and whether it held every TV season
    for a series Sonarr has no folder for; none of either removes its row.

    *unreadable* are those of *services* whose saved key cannot be decrypted,
    which only entering it again mends.

    Three ``settings`` rows, so the storage panel can say why deletions wait
    without asking Radarr/Sonarr itself. Nothing here commits.
    """
    _write_or_clear(conn, UNREADABLE_KEY, json.dumps(unreadable) if unreadable else None)
    _write_or_clear(conn, UNREACHABLE_KEY, json.dumps(services) if services else None)
    _write_or_clear(conn, UNPLACED_KEY, "true" if unplaced else None)


def _write_or_clear(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        return
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def read_unreachable(conn: sqlite3.Connection, key: str = UNREACHABLE_KEY) -> list[str]:
    """Return the services recorded under *key*, or ``[]`` when the row is missing or malformed."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    try:
        services = json.loads(row[0]) if row else []
    except (TypeError, ValueError):
        return []
    return [s for s in _SERVICES if isinstance(services, list) and s in services]


def read_unreadable(conn: sqlite3.Connection) -> list[str]:
    """Return the services whose saved key the last scan could not read."""
    return read_unreachable(conn, UNREADABLE_KEY)


def read_unplaced(conn: sqlite3.Connection) -> bool:
    """Return True when the last scan held every TV season for a series with no folder."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (UNPLACED_KEY,)).fetchone()
    return bool(row) and row[0] == "true"


def write_held(conn: sqlite3.Connection, held: dict[str, list[str]]) -> None:
    """Record, by service, the media items the last scan held for want of their own date.

    That is a film Radarr dates no file of, or a season of a series whose
    files Sonarr did not list. Nothing here commits.
    """
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (HELD_KEY, json.dumps({s: sorted(held.get(s, [])) for s in _SERVICES}), now_iso()),
    )


def read_held(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Return write_held's record, each service's set empty when missing or malformed."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (HELD_KEY,)).fetchone()
    try:
        held = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        held = {}
    record: dict[str, set[str]] = {}
    for service in _SERVICES:
        ids = held.get(service) if isinstance(held, dict) else None
        record[service] = {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()
    return record


def _parts(path: str) -> list[str]:
    return [part for part in path.split("/") if part]


def arr_key(path: str, owner: str = "") -> str:
    """Return the key of a Radarr/Sonarr *path*: from its library folder's name on.

    Plex and Radarr/Sonarr mount the same folders under different roots
    (``/Volumes/HDD14/media/tv/Show`` and ``/tv/Show``), so a path is matched
    on its tail. The tail starts at the name of the library folder, so a show
    of the same name in another library (``anime/Show``) is not taken for it.
    *owner* is the film or series folder *path* lies in; without it the
    library folder is taken to be the third part from the end.
    """
    parts = _parts(path)
    start = len(_parts(owner)) - 2 if owner else len(parts) - 3
    key = parts[max(start, 0) :]
    # A one-part key would match any file or folder of that name.
    return "/".join(key) if len(key) >= 2 else ""


def normalise_path(path: str) -> str:
    """Return *path* without its first part when that is a generic root (data, media, share).

    The older key, kept beside arr_key's so that libraries with no folder
    between such a root and their titles (``/data/Film/f.mkv`` and
    ``/media/Film/f.mkv``) still match.
    """
    parts = path.strip("/").split("/", 1)
    if len(parts) < 2:
        return path
    if parts[0] in ("data", "media", "share"):
        return parts[1]
    return path.strip("/")


def _arr_keys(path: str, owner: str) -> set[str]:
    """Return the keys a Radarr/Sonarr *path* is held under."""
    return {key for key in (arr_key(path, owner), normalise_path(path)) if key}


def _folder_keys(folder: str) -> set[str]:
    """Return the keys of a Radarr/Sonarr *folder* whose titles wait, as runs of whole parts."""
    return {key.strip("/") for key in _arr_keys(folder, folder)} - {""}


def _tails(path: str) -> list[str]:
    """Return the keys a Plex *path* may hold."""
    parts = _parts(path)
    return ["/".join(parts[i:]) for i in range(len(parts) - 1)] + [normalise_path(path)]


def _within(path: str, folders: set[str]) -> bool:
    """Return True when one of the keyed *folders* is a run of whole parts of *path*."""
    joined = "/" + "/".join(_parts(path)) + "/"
    return any("/" + folder + "/" in joined for folder in folders)


def _without_shared_stamps(imported: Mapping[str, datetime]) -> dict[str, datetime]:
    """*imported* without the files stamped with an instant that files of other folders carry.

    The engine's first-run import from Plex stamps every file with the one moment it ran, which
    says nothing of when the file arrived: kept, it would make a whole library look new and
    stop its deletions for the inactivity window. Plex's own date stands for those files.
    """
    folders: dict[datetime, set[str]] = defaultdict(set)
    for path, at in imported.items():
        folders[at].add(posixpath.dirname(path))
    return {path: at for path, at in imported.items() if len(folders[at]) < 2}


class ArrDateCache:
    """Lazily-built lookup of file and folder paths to Arr download dates.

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
    So is every date of a service of *unusable*, set up but with no client
    to ask (its saved key cannot be read): it counts as one that is down.

    With the engine on the dates are the ones it holds for its files instead, and the clients
    are not asked: no list is loaded, so stored Radarr/Sonarr ids stay as they were.
    """

    def __init__(
        self,
        *,
        radarr_client: ArrClient | None = None,
        sonarr_client: ArrClient | None = None,
        unusable: Collection[str] = (),
    ) -> None:
        self._radarr = radarr_client
        self._sonarr = sonarr_client
        self._unusable = frozenset(unusable)
        self._dates: dict[str, str] = {}
        # The dates by normalise_path's key alone: all a Plex item without a date may take.
        self._plain_dates: dict[str, str] = {}
        self._loaded = False
        self.index = ArrIndex({}, {})
        self.radarr_loaded = False
        self.sonarr_loaded = False
        self._sonarr_files_missed = False
        # With the engine on, its dates stand in for the services', and it may not be readable.
        self._engine_on = False
        self._engine_down = False
        # A series with no folder of its own failed: any season may be its, so all are held.
        self._sonarr_unplaced = False
        # The keyed folders of the series whose files Sonarr did not list.
        self._missed_series: set[str] = set()
        # The keyed folders of the films Radarr lists without a dated file.
        self._missed_films: set[str] = set()

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self._build()
            self._loaded = True

    def get(self, file_path: str, *, plain: bool = False) -> str | None:
        """Return the newest date *file_path* matches; with *plain*, by normalise_path alone.

        A Plex item with no date of its own takes *plain*: it ages from the
        Radarr/Sonarr date, so a match on its path's tail alone must not date it.
        """
        self.ensure_loaded()
        if plain:
            return self._plain_dates.get(normalise_path(file_path))
        dates = [self._dates[key] for key in _tails(file_path) if key in self._dates]
        # The newest, so that no key's date brings a deletion forward. Only parsed dates are kept.
        return max(dates, key=lambda date: cast(datetime, parse_iso_utc(date)), default=None)

    def date_unknown(self, file_path: str, *, movie: bool) -> bool:
        """Return True when the date of *file_path* may be one Radarr/Sonarr did not give.

        That is every film when Radarr's list failed, every season when
        Sonarr's did or its pass was stopped, and the seasons of each series
        whose files Sonarr did not list. And each film Radarr lists without
        a file it dates: Plex's date for it may be that of an older file.
        """
        self.ensure_loaded()
        if self._engine_on:
            return self._engine_down
        if ("Radarr" if movie else "Sonarr") in self._unusable:
            return True
        if movie:
            if self._radarr is None:
                return False
            return not self.radarr_loaded or self.held(file_path, movie=True)
        if self._sonarr is None:
            return False
        if not self.sonarr_loaded or self._sonarr_files_missed or self._sonarr_unplaced:
            return True
        return self.held(file_path, movie=False)

    def held(self, file_path: str, *, movie: bool) -> bool:
        """Return True when the date of *file_path* alone is missing, not its service's list.

        That is a film Radarr lists without a file it dates, or a season of
        a series whose files Sonarr did not list.
        """
        self.ensure_loaded()
        if not movie and self._sonarr_unplaced:
            return True
        return _within(file_path, self._missed_films if movie else self._missed_series)

    def unreachable(self) -> list[str]:
        """Return the services whose lists this pass could not read: their deletions wait."""
        self.ensure_loaded()
        if self._engine_on:
            return ["engine"] if self._engine_down else []
        down = []
        if "Radarr" in self._unusable or (self._radarr is not None and not self.radarr_loaded):
            down.append("Radarr")
        if "Sonarr" in self._unusable or (
            self._sonarr is not None and (not self.sonarr_loaded or self._sonarr_files_missed)
        ):
            down.append("Sonarr")
        return down

    def unreadable(self) -> list[str]:
        """Return the services set up whose saved key cannot be read."""
        return [] if self._engine_on else [s for s in _SERVICES if s in self._unusable]

    def unplaced(self) -> bool:
        """Return True when a series Sonarr has no folder for failed, so every season waits."""
        self.ensure_loaded()
        return self._sonarr_unplaced

    def _keep_newest(self, path: str, owner: str, date_added: str) -> None:
        """Key *date_added* under each key of *path* a newer date does not already hold."""
        new_dt = parse_iso_utc(date_added)
        if new_dt is None:
            return
        keyed = [(self._dates, key) for key in _arr_keys(path, owner)]
        for dates, key in [*keyed, (self._plain_dates, normalise_path(path))]:
            existing = dates.get(key)
            existing_dt = parse_iso_utc(existing) if existing else None
            # Compared as datetimes: "...Z" and "...+00:00" sort wrongly as strings.
            if existing_dt is None or new_dt > existing_dt:
                dates[key] = date_added

    def _build_from_engine(self) -> None:
        """Key the date each file the engine tracks was imported, by the file and by its folder
        (a season is dated by its newest episode, as Sonarr's are)."""
        try:
            engine = arr_or_engine.engine_or_none()
            imported = engine.imported_at() if engine is not None else {}
        except (EngineError, sqlite3.Error):
            logger.warning(
                "Could not read the engine's file dates — no title is scheduled for deletion "
                "in this scan",
                exc_info=True,
            )
            self._engine_down = True
            return
        for path, at in _without_shared_stamps(imported).items():
            self._keep_newest(path, "", at.isoformat())
            self._keep_newest(posixpath.dirname(path), "", at.isoformat())

    def _build(self) -> None:
        self._engine_down = False
        self._engine_on = arr_or_engine.engine_on()
        if self._engine_on:
            self._build_from_engine()
            return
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
                    self._read_film_date(movie)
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
                folder = series.get("path") or ""
                if keys := _folder_keys(folder):
                    self._missed_series |= keys
                else:
                    self._sonarr_unplaced = True
                continue
            for ef in files:
                path = ef.get("path", "")
                date_added = ef.get("dateAdded", "")
                if path and date_added:
                    folder = path.rsplit("/", 1)[0]
                    self._keep_newest(folder, series.get("path") or "", date_added)

    def _read_film_date(self, movie: RadarrMovie) -> None:
        """Key the date of *movie*'s file, or note its folder when Radarr dates no file in it."""
        folder = movie.get("path") or ""
        mf = movie.get("movieFile") or {}
        path, date_added = mf.get("path"), mf.get("dateAdded")
        if path and date_added and parse_iso_utc(date_added) is not None:
            self._keep_newest(path, folder, date_added)
        else:
            self._missed_films |= _folder_keys(folder)
