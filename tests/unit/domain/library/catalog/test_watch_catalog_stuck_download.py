"""The Watch catalog says a queued download Radarr or Sonarr will not import needs
attention, as the downloads page does, rather than downloading at 100%."""

from __future__ import annotations

from unittest.mock import MagicMock

from mediaman.domain.acquisition.state import build_radarr_cache, build_sonarr_cache
from mediaman.domain.library import catalog as catalog

_BLOCKED = {
    "size": 100,
    "sizeleft": 0,
    "status": "completed",
    "trackedDownloadState": "importBlocked",
    "trackedDownloadStatus": "warning",
    "statusMessages": [{"title": "x", "messages": ["No files found are eligible for import"]}],
}
_COMING = {"size": 100, "sizeleft": 40, "status": "downloading"}


def _view(movies=(), movie_queue=(), series=(), series_queue=()):
    radarr, sonarr = MagicMock(), MagicMock()
    radarr.get_movies.return_value = list(movies)
    radarr.get_queue.return_value = list(movie_queue)
    sonarr.get_series.return_value = list(series)
    sonarr.get_queue.return_value = list(series_queue)
    return catalog.ArrView({**build_radarr_cache(radarr), **build_sonarr_cache(sonarr)})


def test_a_movie_whose_download_will_not_import_needs_attention():
    view = _view(
        movies=[{"tmdbId": 1, "monitored": True}, {"tmdbId": 2, "monitored": True}],
        movie_queue=[{**_BLOCKED, "movie": {"tmdbId": 1}}, {**_COMING, "movie": {"tmdbId": 2}}],
    )

    assert view.state("movie", 1) == ("needs_attention", None)
    assert view.state("movie", 2) == ("downloading", 60)


def test_a_show_needs_attention_only_once_none_of_its_episodes_still_comes_in():
    series = [{"tmdbId": n, "monitored": True, "seasons": []} for n in (7, 8)]
    view = _view(
        series=series,
        series_queue=[
            {**_BLOCKED, "series": {"tmdbId": 7}},
            {**_BLOCKED, "series": {"tmdbId": 8}},
            {**_COMING, "series": {"tmdbId": 8}},
        ],
    )

    assert view.state("tv", 7) == ("needs_attention", None)
    assert view.state("tv", 8) == ("downloading", 80)
