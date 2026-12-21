"""Plex fetch layer — pulls library items and watch history.

Keeps all network I/O against Plex out of mediaman.domain.library.scanner.engine
so the engine's write-path never overlaps an open Plex HTTP round-trip
with a SQLite write transaction.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

import requests
from plexapi.exceptions import PlexApiException

from mediaman.domain.library.metadata._plex_types import (
    PlexMovieItem,
    PlexSeasonItem,
    PlexWatchEntry,
)
from mediaman.platform.http import SafeHTTPError

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

from mediaman.domain.library.metadata.plex import PlexResponseTooLarge

logger = logging.getLogger(__name__)

_HISTORY_ERRORS = (
    PlexApiException,
    requests.RequestException,
    SafeHTTPError,
    PlexResponseTooLarge,
    ParseError,
)


@dataclass(frozen=True, slots=True)
class PlexItemFetch:
    """Network-read handoff between the scanner's fetch and write phases.

    The scanner fetches a library's full contents (items + watch history)
    from Plex into a list of these in phase 1, then phase 2 consumes the
    list with no further network calls. Keeps the SQLite write lock off
    the critical path of any HTTP round-trip.
    """

    item: PlexMovieItem | PlexSeasonItem
    library_id: str
    media_type: str
    watch_history: list[PlexWatchEntry]


@dataclass(frozen=True, slots=True)
class FetchedLibrary:
    """Result of a single library fetch — usable items plus skipped keys.

    *items* are the fully-fetched items (item + watch history) that the
    write phase may evaluate. *skipped_keys* are the ``plex_rating_key``
    values that exist in Plex this scan but whose watch history could NOT
    be fetched (a transient Plex history-fetch failure).

    The distinction is load-bearing for data integrity: an item whose
    history fetch failed is still *present* in Plex, so it must never be
    treated as an orphan and pruned. The engine unions *skipped_keys* into
    its ``seen_keys`` set before orphan removal so a history-fetch failure
    is "seen, just not evaluated this scan", never "gone from Plex".

    *skipped_items* are those items: their path still tells which show a
    season belongs to, and which files nobody knows the last watch of.
    """

    items: list[PlexItemFetch]
    skipped_keys: frozenset[str]
    skipped_items: list[PlexMovieItem | PlexSeasonItem] = field(default_factory=list)

    @property
    def listed_keys(self) -> set[str]:
        """Every key Plex lists in the library, skipped or not."""
        return {f.item["plex_rating_key"] for f in self.items} | self.skipped_keys

    @property
    def seasons(self) -> list[Mapping[str, object]]:
        """Every item Plex lists in the library, skipped or not."""
        return [*(f.item for f in self.items), *self.skipped_items]


def season_media_type(season: Mapping[str, object], library_title: str) -> str:
    """Return whether *season*, of the library titled *library_title* (lower case), is anime."""
    return "anime_season" if "anime" in library_title or season.get("is_anime") else "tv_season"


class PlexFetcher:
    """Wraps the Plex client for the scanner's two-phase fetch.

    A thin adapter around the existing Plex client that knows how to
    produce PlexItemFetch records for both movie and show
    libraries, swallowing watch-history errors so one flaky item can't
    derail an entire library sync.
    """

    def __init__(
        self,
        *,
        plex_client: PlexClient,
        library_types: dict[str, str],
        library_titles: dict[str, str] | None = None,
    ) -> None:
        self._plex = plex_client
        self._library_types = library_types
        self._library_titles = library_titles or {}

    def fetch_library_items(self, library_id: str) -> FetchedLibrary:
        """Fetch items + watch history for a library from Plex.

        Pure network-read helper; touches no DB. Returns a
        FetchedLibrary carrying one PlexItemFetch per
        successfully-fetched movie or season, plus the set of
        ``plex_rating_key`` values that were SKIPPED because their watch
        history could not be fetched.

        **Fails closed on watch-history errors**. Substituting an empty
        list for a failed per-item history fetch would, via
        ``check_inactivity([], …) == True``, let a transient Plex 500
        reclassify the item as "never watched" and make it eligible for
        deletion the next run. The offending item is excluded from ``items`` AND its key is
        recorded in ``skipped_keys`` so the engine can protect it from
        orphan pruning — a history-fetch failure means the item is still
        in Plex, just not evaluable this scan. A retry on the next scan
        picks up the item once Plex is healthy again.
        """
        lib_type = self._library_types.get(library_id, "movie")
        out: list[PlexItemFetch] = []
        skipped: list[PlexMovieItem | PlexSeasonItem] = []
        if lib_type == "show":
            self._fetch_show_seasons(library_id, out, skipped)
        else:
            self._fetch_movies(library_id, out, skipped)
        played = self._part_watched(library_id)
        out = [
            replace(f, watch_history=[*f.watch_history, {"viewed_at": at}])
            if (at := played.get(f.item["plex_rating_key"]))
            else f
            for f in out
        ]
        return FetchedLibrary(
            items=out,
            skipped_keys=frozenset(item["plex_rating_key"] for item in skipped),
            skipped_items=skipped,
        )

    def _part_watched(self, library_id: str) -> dict[str, datetime]:
        """When each title of the library part-watched on Plex was last played, by its key (a
        season's for an episode); empty when Plex cannot list them.

        A title someone is halfway through is not one nobody touches.
        """
        try:
            deck = list(self._plex.server.library.sectionByID(int(library_id)).onDeck())
        except (*_HISTORY_ERRORS, ValueError):
            logger.warning("Plex could not list what is part-watched in library %s", library_id)
            return {}
        out: dict[str, datetime] = {}
        for item in deck:
            at = getattr(item, "lastViewedAt", None)
            if not isinstance(at, datetime) or not (getattr(item, "viewOffset", 0) or 0) > 0:
                continue
            key = getattr(item, "parentRatingKey" if item.type == "episode" else "ratingKey", None)
            if key is None:
                continue
            # plexapi gives a naive local time.
            at = at.astimezone(UTC)
            out[str(key)] = max(at, out.get(str(key), at))
        return out

    def _fetch_show_seasons(
        self,
        library_id: str,
        out: list[PlexItemFetch],
        skipped: list[PlexMovieItem | PlexSeasonItem],
    ) -> None:
        """Fetch each season's watch history; record skips on failure."""
        seasons = self._plex.get_show_seasons(library_id)
        lib_title = self._library_titles.get(library_id, "")
        for season in seasons:
            media_type = season_media_type(season, lib_title)
            rating_key = season["plex_rating_key"]
            try:
                watch_history = self._plex.get_season_watch_history(rating_key)
            except _HISTORY_ERRORS:
                logger.warning(
                    "Failed to fetch watch history for season %s — "
                    "excluding from evaluation this scan but protecting "
                    "it from orphan removal (still present in Plex)",
                    rating_key,
                    exc_info=True,
                )
                skipped.append(season)
                continue
            out.append(
                PlexItemFetch(
                    item=season,
                    library_id=library_id,
                    media_type=media_type,
                    watch_history=watch_history,
                )
            )

    def _fetch_movies(
        self,
        library_id: str,
        out: list[PlexItemFetch],
        skipped: list[PlexMovieItem | PlexSeasonItem],
    ) -> None:
        """Fetch each movie's watch history; record skips on failure."""
        items = self._plex.get_movie_items(library_id)
        for item in items:
            rating_key = item["plex_rating_key"]
            try:
                watch_history = self._plex.get_watch_history(rating_key)
            except _HISTORY_ERRORS:
                logger.warning(
                    "Failed to fetch watch history for item %s — "
                    "excluding from evaluation this scan but protecting "
                    "it from orphan removal (still present in Plex)",
                    rating_key,
                    exc_info=True,
                )
                skipped.append(item)
                continue
            out.append(
                PlexItemFetch(
                    item=item,
                    library_id=library_id,
                    media_type="movie",
                    watch_history=watch_history,
                )
            )
