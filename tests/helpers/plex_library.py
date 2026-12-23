"""A Plex client whose libraries are what its listing mocks return.

The scan reads a library through ``get_movie_items`` / ``get_show_seasons`` and the
two watch history reads; the library sync reads it in pages, by changes and by keys.
This client answers both from the same four mocks, so a test sets a library once,
as before, and either reader sees the same Plex.

Like Plex, which dates every change to a title, it gives as changed a film or show
whose record differs from the one it last gave, or one added or updated since.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from unittest.mock import MagicMock

from mediaman.domain.library.metadata._plex_types import PlexListedSeason


def _show_key(season) -> str:
    return season.get("show_rating_key") or season["plex_rating_key"]


def _changed(item, since: datetime) -> bool:
    return any(
        isinstance(at, datetime) and at >= since
        for at in (item.get("added_at"), item.get("updated_at"))
    )


class PlexLibraryReads:
    """The sync's reads, answered from the scan's four; a library left unsaid is empty."""

    # Nothing is part-watched, unless a test says otherwise.
    server = MagicMock(**{"library.sectionByID.return_value.onDeck.return_value": []})

    def get_movie_items(self, library_id: str) -> list:
        return []

    def get_show_seasons(self, library_id: str) -> list:
        return []

    def get_watch_history(self, key: str) -> list:
        return []

    def get_season_watch_history(self, key: str) -> list:
        return []

    def count_movies(self, library_id: str) -> int:
        return len(self.get_movie_items(library_id))

    def list_movie_keys(self, library_id: str) -> list[str]:
        return [item["plex_rating_key"] for item in self.get_movie_items(library_id)]

    def some_files(self, library_id: str, *, shows: bool) -> list:
        listed = self.get_show_seasons if shows else self.get_movie_items
        return [file for item in listed(library_id) for file in item.get("tracked_files") or ()]

    def list_seasons(self, library_id: str) -> list[PlexListedSeason]:
        return [
            PlexListedSeason(
                key=season["plex_rating_key"],
                show_key=_show_key(season),
                updated_at=season.get("updated_at"),
            )
            for season in self.get_show_seasons(library_id)
        ]

    def list_episode_keys(self, library_id: str) -> list[tuple[str, str]]:
        return [
            (episode["key"], season["plex_rating_key"])
            for season in self.get_show_seasons(library_id)
            for episode in season.get("episodes") or ()
        ]

    def _titles(self, library_id: str, shows: bool) -> dict[str, list]:
        titles: dict[str, list] = {}
        if shows:
            for season in self.get_show_seasons(library_id):
                titles.setdefault(_show_key(season), []).append(season)
        else:
            for movie in self.get_movie_items(library_id):
                titles[movie["plex_rating_key"]] = [movie]
        return titles

    def _gave(self) -> dict[str, str]:
        # Set here, not in __init__: a subclass may define its reads without calling it.
        return self.__dict__.setdefault("_records_given", {})

    def changed_keys(self, library_id: str, *, shows: bool, since: datetime) -> set[str]:
        gave = self._gave()
        return {
            key
            for key, records in self._titles(library_id, shows).items()
            if gave.get(key) != repr(records) or any(_changed(r, since) for r in records)
        }

    def _read(self, library_id: str, keys: Iterable[str], shows: bool) -> list:
        titles = self._titles(library_id, shows)
        records = []
        for key in keys:
            if key in titles:
                self._gave()[key] = repr(titles[key])
                records += titles[key]
        return records

    def read_movies(self, library_id: str, keys: Iterable[str]) -> list:
        return self._read(library_id, keys, shows=False)

    def read_shows(self, library_id: str, keys: Iterable[str]) -> list:
        return self._read(library_id, keys, shows=True)

    def latest_views(
        self, library_id: str, *, since: datetime | None = None
    ) -> tuple[dict[str, datetime], dict[str, str]]:
        latest: dict[str, datetime] = {}
        show_of: dict[str, str] = {}
        reads = [(m, self.get_watch_history) for m in self.get_movie_items(library_id)]
        reads += [(s, self.get_season_watch_history) for s in self.get_show_seasons(library_id)]
        for item, history in reads:
            key = item["plex_rating_key"]
            for entry in history(key):
                at = entry.get("viewed_at")
                if isinstance(at, datetime) and (since is None or at >= since):
                    latest[key] = max(at, latest.get(key, at))
                    if "season_number" in item:
                        show_of[key] = _show_key(item)
        return latest, show_of


class PlexLibrary(PlexLibraryReads):
    """The scan's four reads as mocks, to set and to check as a test likes."""

    def __init__(self) -> None:
        self.get_movie_items = MagicMock(return_value=[])
        self.get_show_seasons = MagicMock(return_value=[])
        self.get_watch_history = MagicMock(return_value=[])
        self.get_season_watch_history = MagicMock(return_value=[])
        self.get_libraries = MagicMock(return_value=[])
        self.server = MagicMock()
