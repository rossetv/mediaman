"""Tests for mediaman.domain.library.scanner.arr_dates.

Covers: path matching across roots, ArrDateCache (lazy loading, Radarr/Sonarr build,
error tolerance).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.library.scanner.arr_dates import ArrDateCache
from mediaman.platform.http import SafeHTTPError


def _radarr_with(movies):
    client = MagicMock()
    client.get_movies.return_value = movies
    return client


def _film(folder, *, date="2024-01-15T10:00:00Z", file="F.mkv"):
    return {"path": folder, "movieFile": {"path": f"{folder}/{file}", "dateAdded": date}}


class TestPlexAndArrPathsUnderDifferentRoots:
    """Plex and Radarr/Sonarr mount one library under different roots."""

    def test_a_season_under_a_deeper_plex_root_gets_sonarrs_date(self):
        sonarr = _sonarr_with([{"id": 1, "path": "/tv/Show"}], {1: _files("Show")})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.get("/Volumes/HDD14/media/tv/Show/Season 01") == "2026-11-25T00:00:00Z"

    def test_a_season_under_a_deeper_sonarr_root_gets_its_date(self):
        files = [{"path": "/data/media/tv/Show/Season 01/e1.mkv", "dateAdded": "2026-11-25"}]
        sonarr = _sonarr_with([{"id": 1, "path": "/data/media/tv/Show"}], {1: files})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.get("/tv/Show/Season 01") == "2026-11-25"

    def test_a_series_without_season_folders_gets_its_date(self):
        files = [{"path": "/data/media/tv/Show/e1.mkv", "dateAdded": "2026-11-25"}]
        sonarr = _sonarr_with([{"id": 1, "path": "/data/media/tv/Show"}], {1: files})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.get("/Volumes/HDD14/media/tv/Show") == "2026-11-25"

    def test_a_film_under_a_deeper_plex_root_gets_radarrs_date(self):
        cache = ArrDateCache(radarr_client=_radarr_with([_film("/movies/Film (2020)")]))
        assert cache.get("/data/media/movies/Film (2020)/F.mkv") == "2024-01-15T10:00:00Z"

    def test_a_show_of_the_same_name_in_another_library_is_not_taken_for_it(self):
        sonarr = _sonarr_with(
            [{"id": 1, "path": "/tv/Show"}, {"id": 2, "path": "/tv/Gone"}],
            {1: _files("Show"), 2: _SERVER_ERROR},
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.get("/media/anime/Show/Season 01") is None
        assert cache.date_unknown("/media/tv/Gone/Season 01", movie=False) is True
        assert cache.date_unknown("/media/anime/Gone/Season 01", movie=False) is False

    def test_a_date_without_a_zone_is_compared_with_one_that_has_it(self):
        radarr = _radarr_with(
            [
                _film("/movies/Film (2020)", date="2026-06-01T00:00:00"),
                _film("/data/movies/Film (2020)", date="2024-01-01T00:00:00Z"),
            ]
        )
        cache = ArrDateCache(radarr_client=radarr)
        assert cache.get("/media/movies/Film (2020)/F.mkv") == "2026-06-01T00:00:00"

    def test_two_films_at_the_same_place_keep_the_newer_date(self):
        radarr = _radarr_with(
            [
                _film("/movies/Film (2020)", date="2026-06-01T00:00:00Z"),
                _film("/data/movies/Film (2020)", date="2024-01-01T00:00:00Z"),
            ]
        )
        cache = ArrDateCache(radarr_client=radarr)
        assert cache.get("/media/movies/Film (2020)/F.mkv") == "2026-06-01T00:00:00Z"

    def test_a_bare_file_name_is_not_matched(self):
        radarr = _radarr_with([{"movieFile": {"path": "/F.mkv", "dateAdded": "2024-01-01"}}])
        cache = ArrDateCache(radarr_client=radarr)
        assert cache.get("/movies/Other/F.mkv") is None


class TestPairsMatchedByStrippingAGenericRoot:
    """Libraries with no folder between a generic root (data, media, share) and the titles."""

    @pytest.mark.parametrize(
        ("radarr_file", "plex_path"),
        [
            ("/data/F (2020)/F.mkv", "/media/F (2020)/F.mkv"),
            ("/share/F (2020)/F.mkv", "/data/F (2020)/F.mkv"),
            ("/data/movies/F (2020)/F.mkv", "/movies/F (2020)/F.mkv"),
            ("/data/F.mkv", "/media/F.mkv"),
        ],
    )
    def test_a_film_keeps_radarrs_date(self, radarr_file, plex_path):
        folder = radarr_file.rsplit("/", 1)[0]
        movie = {"path": folder, "movieFile": {"path": radarr_file, "dateAdded": "2026-11-25"}}
        cache = ArrDateCache(radarr_client=_radarr_with([movie]))
        assert cache.get(plex_path) == "2026-11-25"

    @pytest.mark.parametrize(
        ("series", "episode", "plex_path"),
        [
            ("/data/Show", "/data/Show/Season 1/e1.mkv", "/media/Show/Season 1"),
            ("/data/Show", "/data/Show/e1.mkv", "/media/Show"),
        ],
    )
    def test_a_season_keeps_sonarrs_date(self, series, episode, plex_path):
        files = [{"path": episode, "dateAdded": "2026-11-25"}]
        cache = ArrDateCache(sonarr_client=_sonarr_with([{"id": 1, "path": series}], {1: files}))
        assert cache.get(plex_path) == "2026-11-25"

    def test_a_series_sonarr_failed_for_holds_its_seasons(self):
        sonarr = _sonarr_with([{"id": 1, "path": "/data/Show"}], {1: _SERVER_ERROR})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.date_unknown("/media/Show/Season 1", movie=False) is True

    def test_a_series_at_a_one_part_path_sonarr_failed_for_holds_its_seasons(self):
        sonarr = _sonarr_with([{"id": 1, "path": "/Show"}], {1: _SERVER_ERROR})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.date_unknown("/Show", movie=False) is True
        assert cache.date_unknown("/Show/Season 1", movie=False) is True

    def test_a_film_radarr_has_no_file_for_is_held(self):
        cache = ArrDateCache(radarr_client=_radarr_with([{"path": "/data/F (2020)"}]))
        assert cache.date_unknown("/media/F (2020)/F.mkv", movie=True) is True

    def test_of_two_dates_for_one_path_the_newer_is_given(self):
        radarr = _radarr_with(
            [
                _film("/data/F (2020)", date="2024-01-01T00:00:00Z"),
                _film("/media/F (2020)", date="2026-06-01T00:00:00Z"),
            ]
        )
        cache = ArrDateCache(radarr_client=radarr)
        assert cache.get("/data/F (2020)/F.mkv") == "2026-06-01T00:00:00Z"


class TestAFilmRadarrDoesNotDate:
    """Plex's date for a film whose file Radarr does not date may be that of an older file."""

    @pytest.mark.parametrize(
        "movie",
        [
            {"path": "/movies/Film (2020)", "hasFile": False},
            {"path": "/movies/Film (2020)", "movieFile": {"path": "/movies/Film (2020)/F.mkv"}},
            _film("/movies/Film (2020)", date="not a date"),
        ],
        ids=["no file", "no date", "bad date"],
    )
    def test_waits_while_every_other_film_does_not(self, movie):
        cache = ArrDateCache(radarr_client=_radarr_with([movie, _film("/movies/Other (2021)")]))
        assert cache.date_unknown("/data/media/movies/Film (2020)/F.mkv", movie=True) is True
        assert cache.date_unknown("/data/media/movies/Other (2021)/F.mkv", movie=True) is False
        assert cache.date_unknown("/data/media/movies/Film (2020) 2/F.mkv", movie=True) is False


class TestUnreachable:
    """The services whose lists a scan could not read, so the admin is told."""

    def test_radarr_down_is_named(self):
        radarr = MagicMock()
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        sonarr = _sonarr_with([{"id": 1, "path": "/tv/A"}], {1: _files("A")})
        assert ArrDateCache(radarr_client=radarr, sonarr_client=sonarr).unreachable() == ["Radarr"]

    def test_sonarr_down_is_named(self):
        sonarr = MagicMock()
        sonarr.get_series.side_effect = requests.ConnectionError("down")
        assert ArrDateCache(sonarr_client=sonarr).unreachable() == ["Sonarr"]

    def test_one_series_sonarr_failed_for_does_not_name_sonarr(self):
        sonarr = _sonarr_with([{"id": 1, "path": "/tv/A"}], {1: _SERVER_ERROR})
        assert ArrDateCache(sonarr_client=sonarr).unreachable() == []

    def test_a_series_with_no_folder_sonarr_failed_for_holds_every_season_without_naming_sonarr(
        self,
    ):
        # Its seasons cannot be told from the rest, so none is released; Sonarr itself answered.
        sonarr = _sonarr_with([{"id": 1, "path": ""}], {1: _SERVER_ERROR})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.date_unknown("/tv/Other/Season 1", movie=False) is True
        assert cache.held("/tv/Other/Season 1", movie=False) is True
        assert cache.unreachable() == []
        assert cache.unplaced() is True

    def test_a_series_with_a_folder_sonarr_failed_for_is_not_the_unplaced_kind(self):
        sonarr = _sonarr_with([{"id": 1, "path": "/tv/A"}], {1: _SERVER_ERROR})
        assert ArrDateCache(sonarr_client=sonarr).unplaced() is False

    def test_a_service_not_set_up_is_not_named(self):
        assert ArrDateCache().unreachable() == []

    def test_a_service_whose_saved_key_cannot_be_read_is_named_apart_from_one_that_is_down(self):
        cache = ArrDateCache(unusable={"Sonarr", "Radarr"})
        assert cache.unreachable() == ["Radarr", "Sonarr"]
        assert cache.unreadable() == ["Radarr", "Sonarr"]

        down = MagicMock()
        down.get_movies.side_effect = requests.ConnectionError("down")
        assert ArrDateCache(radarr_client=down).unreadable() == []


class TestArrDateCacheLazyLoad:
    def test_cache_loads_lazily_on_first_get(self):
        """The cache does not fetch from Arr until get() or ensure_loaded() is called."""
        cache = ArrDateCache()
        assert cache._loaded is False

    def test_cache_is_populated_after_get(self):
        """Calling get() triggers a load so subsequent lookups are served from cache."""
        cache = ArrDateCache()
        cache.get("/nonexistent/path")
        assert cache._loaded is True

    def test_cache_is_populated_after_ensure_loaded(self):
        """ensure_loaded() forces a load even without a lookup."""
        cache = ArrDateCache()
        cache.ensure_loaded()
        assert cache._loaded is True

    def test_duplicate_load_is_idempotent(self):
        """Calling ensure_loaded() twice must not reset the cache — data is preserved."""
        cache = ArrDateCache()
        cache.ensure_loaded()
        # Manually mark something in the dict to confirm _build only ran once.
        cache._dates["marker"] = "2026-01-01"
        cache.ensure_loaded()  # second call — must not clear the dict.
        assert "marker" in cache._dates


class TestArrDateCacheRadarr:
    def _make_radarr(self, movies):
        client = MagicMock()
        client.get_movies.return_value = movies
        return client

    def test_indexes_radarr_movie_file_path(self):
        radarr = self._make_radarr(
            [
                {
                    "movieFile": {
                        "path": "/data/movies/Film (2020)/Film.mkv",
                        "dateAdded": "2024-01-15T10:00:00Z",
                    }
                }
            ]
        )
        cache = ArrDateCache(radarr_client=radarr)
        result = cache.get("/movies/Film (2020)/Film.mkv")
        assert result == "2024-01-15T10:00:00Z"

    def test_skips_movie_with_no_file(self):
        radarr = self._make_radarr([{"movieFile": None}])
        cache = ArrDateCache(radarr_client=radarr)
        cache.ensure_loaded()
        assert cache._dates == {}

    def test_radarr_exception_does_not_raise(self):
        radarr = MagicMock()
        radarr.get_movies.side_effect = requests.ConnectionError("network error")
        cache = ArrDateCache(radarr_client=radarr)
        # Must not propagate — logs a warning and falls back to empty.
        cache.ensure_loaded()
        assert cache._dates == {}

    def test_returns_none_for_unknown_path(self):
        cache = ArrDateCache()
        assert cache.get("/movies/Unknown/Unknown.mkv") is None


class TestArrDateCacheSonarr:
    def _make_sonarr(self, series, episode_files_by_id):
        client = MagicMock()
        client.get_series.return_value = series

        def get_episode_files(series_id):
            return episode_files_by_id.get(series_id, [])

        client.get_episode_files.side_effect = get_episode_files
        return client

    def test_indexes_sonarr_season_directory(self):
        sonarr = self._make_sonarr(
            series=[{"id": 1}],
            episode_files_by_id={
                1: [
                    {
                        "path": "/data/tv/Show/Season 01/S01E01.mkv",
                        "dateAdded": "2024-03-01T00:00:00Z",
                    }
                ]
            },
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        # Season dir is "/data/tv/Show/Season 01" → normalised to "tv/Show/Season 01"
        result = cache.get("/tv/Show/Season 01")
        assert result == "2024-03-01T00:00:00Z"

    def test_sonarr_keeps_most_recent_date_per_season(self):
        sonarr = self._make_sonarr(
            series=[{"id": 1}],
            episode_files_by_id={
                1: [
                    {"path": "/tv/S1/S01E01.mkv", "dateAdded": "2024-01-01T00:00:00Z"},
                    {"path": "/tv/S1/S01E02.mkv", "dateAdded": "2024-06-01T00:00:00Z"},
                ]
            },
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        result = cache.get("/tv/S1")
        assert result == "2024-06-01T00:00:00Z"

    def test_sonarr_exception_does_not_raise(self):
        sonarr = MagicMock()
        sonarr.get_series.side_effect = requests.ConnectionError("API down")
        cache = ArrDateCache(sonarr_client=sonarr)
        cache.ensure_loaded()  # must not propagate
        assert cache._dates == {}

    def test_sonarr_compares_z_and_offset_forms_correctly(self):
        """Comparing ISO strings as plain strings was wrong.

        ``"2024-06-01T00:00:00Z"`` (UTC) and
        ``"2024-06-01T00:00:00+00:00"`` (offset form) describe the same
        instant but compare unequal as strings — ``"+"`` (0x2B) sorts
        before ``"Z"`` (0x5A) in ASCII, so a later episode using the
        offset form would silently lose to an older Z-form date and
        the season's "latest download" would be wrong.
        """
        sonarr = self._make_sonarr(
            series=[{"id": 1}],
            episode_files_by_id={
                1: [
                    # The first file uses the Z form; the second is later in
                    # absolute time but written in offset form. As plain
                    # strings the second compares LESS than the first, so
                    # the old code would have kept the older Z-form date.
                    {"path": "/tv/S1/S01E01.mkv", "dateAdded": "2024-01-01T00:00:00Z"},
                    {"path": "/tv/S1/S01E02.mkv", "dateAdded": "2024-06-01T00:00:00+00:00"},
                ]
            },
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        result = cache.get("/tv/S1")
        # The newer date (June) must win regardless of the suffix form.
        assert result == "2024-06-01T00:00:00+00:00"

    def test_sonarr_skips_unparseable_date(self):
        """An unparseable ``dateAdded`` must not corrupt the cached value."""
        sonarr = self._make_sonarr(
            series=[{"id": 1}],
            episode_files_by_id={
                1: [
                    {"path": "/tv/S1/S01E01.mkv", "dateAdded": "2024-01-01T00:00:00Z"},
                    {"path": "/tv/S1/S01E02.mkv", "dateAdded": "not a date"},
                ]
            },
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        result = cache.get("/tv/S1")
        # The garbage date is skipped; the parseable one remains cached.
        assert result == "2024-01-01T00:00:00Z"


class TestArrIndex:
    """The Radarr/Sonarr index comes from the same reads as the dates."""

    def _radarr(self):
        client = MagicMock()
        client.get_movies.return_value = [
            {
                "id": 7,
                "tmdbId": 603,
                "path": "/movies/The Matrix (1999)",
                "movieFile": {"path": "/movies/The Matrix (1999)/m.mkv", "dateAdded": "2024-01-01"},
            }
        ]
        return client

    def _sonarr(self):
        client = MagicMock()
        client.get_series.return_value = [
            {"id": 3, "tvdbId": 121361, "path": "/tv/Show", "seasons": [{"seasonNumber": 1}]}
        ]
        client.get_episode_files.return_value = []
        return client

    def test_index_built_once_from_the_lists_the_dates_use(self):
        radarr, sonarr = self._radarr(), self._sonarr()
        cache = ArrDateCache(radarr_client=radarr, sonarr_client=sonarr)
        cache.ensure_loaded()
        cache.get("/movies/The Matrix (1999)/m.mkv")

        assert cache.index.movies[603].radarr_id == 7
        assert cache.index.series[121361].sonarr_id == 3
        assert (cache.radarr_loaded, cache.sonarr_loaded) == (True, True)
        assert radarr.get_movies.call_count == 1
        assert sonarr.get_series.call_count == 1

    def test_radarr_down_is_not_loaded_while_sonarr_is(self):
        radarr = MagicMock()
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        cache = ArrDateCache(radarr_client=radarr, sonarr_client=self._sonarr())
        cache.ensure_loaded()
        assert cache.radarr_loaded is False
        assert cache.index.movies == {}
        assert cache.sonarr_loaded is True

    def test_missing_clients_are_not_loaded(self):
        cache = ArrDateCache()
        cache.ensure_loaded()
        assert (cache.radarr_loaded, cache.sonarr_loaded) == (False, False)


def _sonarr_with(series, files_by_id):
    """A Sonarr whose /episodefile answers from *files_by_id*; an exception value is raised."""
    client = MagicMock()
    client.get_series.return_value = series

    def get_episode_files(series_id):
        answer = files_by_id.get(series_id, [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    client.get_episode_files.side_effect = get_episode_files
    return client


def _files(show):
    return [{"path": f"/tv/{show}/Season 01/e1.mkv", "dateAdded": "2026-11-25T00:00:00Z"}]


_SERVER_ERROR = SafeHTTPError(status_code=500, body_snippet="boom", url="http://sonarr")


class TestDateUnknown:
    """A date Radarr/Sonarr should have given in this pass and did not is known to be missing."""

    def test_dates_that_loaded_are_not_unknown(self):
        radarr = MagicMock()
        radarr.get_movies.return_value = []
        sonarr = _sonarr_with([{"id": 1, "path": "/tv/A"}], {1: _files("A")})
        cache = ArrDateCache(radarr_client=radarr, sonarr_client=sonarr)
        assert cache.date_unknown("/data/movies/F/F.mkv", movie=True) is False
        assert cache.date_unknown("/data/tv/A/Season 01", movie=False) is False

    def test_no_client_means_no_date_is_expected(self):
        cache = ArrDateCache()
        assert cache.date_unknown("/data/movies/F/F.mkv", movie=True) is False
        assert cache.date_unknown("/data/tv/A/Season 01", movie=False) is False

    def test_radarr_list_failing_leaves_every_film_unknown(self):
        radarr = MagicMock()
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        cache = ArrDateCache(radarr_client=radarr)
        assert cache.date_unknown("/data/movies/F/F.mkv", movie=True) is True

    def test_sonarr_list_failing_leaves_every_season_unknown(self):
        sonarr = MagicMock()
        sonarr.get_series.side_effect = requests.ConnectionError("down")
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.date_unknown("/data/tv/A/Season 01", movie=False) is True

    def test_one_series_failing_leaves_only_its_seasons_unknown(self):
        sonarr = _sonarr_with(
            [{"id": 1, "path": "/tv/A"}, {"id": 2, "path": "/tv/B"}],
            {1: _SERVER_ERROR, 2: _files("B")},
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.date_unknown("/data/tv/A/Season 01", movie=False) is True
        assert cache.date_unknown("/data/tv/AB/Season 01", movie=False) is False
        assert cache.get("/data/tv/B/Season 01") == "2026-11-25T00:00:00Z"

    def test_a_failing_series_without_a_path_leaves_every_season_unknown(self):
        sonarr = _sonarr_with([{"id": 1}, {"id": 2, "path": "/tv/B"}], {1: _SERVER_ERROR})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.date_unknown("/data/tv/B/Season 01", movie=False) is True


class TestSonarrEpisodeFileCalls:
    """One /episodefile call per series must not cost a timeout for each when Sonarr is down."""

    def test_sonarr_going_down_stops_the_pass_and_leaves_every_season_unknown(self):
        series = [{"id": i, "path": f"/tv/S{i}"} for i in range(1, 6)]
        sonarr = _sonarr_with(series, {1: requests.ConnectionError("gone")})
        cache = ArrDateCache(sonarr_client=sonarr)
        cache.ensure_loaded()
        assert sonarr.get_episode_files.call_count == 1
        assert cache.date_unknown("/data/tv/S4/Season 01", movie=False) is True
        assert cache.unreachable() == ["Sonarr"]

    def test_a_series_with_no_files_is_not_asked_for_them(self):
        sonarr = _sonarr_with(
            [
                {"id": 1, "path": "/tv/A", "statistics": {"episodeFileCount": 0}},
                {"id": 2, "path": "/tv/B", "statistics": {"episodeFileCount": 3}},
            ],
            {2: _files("B")},
        )
        cache = ArrDateCache(sonarr_client=sonarr)
        cache.ensure_loaded()
        assert [c.args[0] for c in sonarr.get_episode_files.call_args_list] == [2]
        assert cache.date_unknown("/data/tv/A/Season 01", movie=False) is False

    def test_a_series_whose_statistics_are_null_is_still_asked_for_its_files(self):
        sonarr = _sonarr_with([{"id": 2, "path": "/tv/B", "statistics": None}], {2: _files("B")})
        cache = ArrDateCache(sonarr_client=sonarr)
        assert cache.get("/data/tv/B/Season 01") == "2026-11-25T00:00:00Z"
