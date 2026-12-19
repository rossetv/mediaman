"""Tests for the Radarr/Sonarr download-state helper."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from mediaman.domain.acquisition.base import SearchUnanswered
from mediaman.domain.acquisition.state import (
    ExistingMovieError,
    add_or_remonitor_movie,
    compute_download_state,
    download_state,
)
from mediaman.platform.http import SafeHTTPError


def _movie_caches(in_library=False, in_queue=False, tmdb_id=100, monitored=True):
    movie = {"tmdbId": tmdb_id, "hasFile": in_library, "monitored": monitored}
    return {
        "radarr_movies": {tmdb_id: movie},
        "radarr_queue_tmdb_ids": {tmdb_id} if in_queue else set(),
        "sonarr_series": {},
        "sonarr_queue_tmdb_ids": set(),
    }


def _series(tmdb_id, seasons):
    """seasons: list of (season_number, episode_count, episode_file_count, aired)"""
    return {
        "tmdbId": tmdb_id,
        "statistics": {"seasonCount": len(seasons)},
        "seasons": [
            {
                "seasonNumber": n,
                "monitored": True,
                "statistics": {
                    "episodeCount": total,
                    "episodeFileCount": files,
                    "previousAiring": "2020-01-01" if aired else None,
                },
            }
            for (n, total, files, aired) in seasons
        ],
    }


class TestComputeDownloadState:
    def test_movie_not_in_radarr_returns_null(self):
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("movie", 100, caches) is None

    def test_movie_with_file_returns_in_library(self):
        assert compute_download_state("movie", 100, _movie_caches(in_library=True)) == "in_library"

    def test_movie_in_queue_returns_downloading(self):
        caches = _movie_caches(in_library=False, in_queue=True)
        assert compute_download_state("movie", 100, caches) == "downloading"

    def test_movie_tracked_no_file_no_queue_returns_queued(self):
        assert compute_download_state("movie", 100, _movie_caches()) == "queued"

    def test_movie_unmonitored_no_file_returns_null(self):
        """An abandoned (unmonitored) movie should report as untracked.

        Regression: after auto-abandon (or manual abandon) the movie stays
        in Radarr but ``monitored=False``. Reporting it as ``queued``
        wedged the search modal — the button rendered as a disabled
        "Queued" pill, leaving no way to re-download. Treating it as
        untracked here lets the search/download endpoint re-monitor on
        click.
        """
        caches = _movie_caches(monitored=False)
        assert compute_download_state("movie", 100, caches) is None

    def test_movie_unmonitored_in_library_still_in_library(self):
        """An unmonitored movie that already has a file is still ``in_library``.

        ``hasFile`` wins over ``monitored=False`` — the user has the
        copy; the abandon-residue heuristic only matters for entries
        with no file.
        """
        caches = _movie_caches(in_library=True, monitored=False)
        assert compute_download_state("movie", 100, caches) == "in_library"

    def test_tv_not_tracked_returns_null(self):
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("tv", 500, caches) is None

    def test_tv_all_aired_seasons_downloaded_returns_in_library(self):
        series = _series(500, [(1, 10, 10, True), (2, 8, 8, True)])
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {500: series},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("tv", 500, caches) == "in_library"

    def test_tv_some_aired_seasons_missing_returns_partial(self):
        series = _series(500, [(1, 10, 10, True), (2, 8, 0, True)])
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {500: series},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("tv", 500, caches) == "partial"

    def test_tv_partial_ignores_unaired_seasons(self):
        # S1 fully downloaded, S2 not yet aired → still in_library
        series = _series(500, [(1, 10, 10, True), (2, 0, 0, False)])
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {500: series},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("tv", 500, caches) == "in_library"

    def test_tv_in_queue_returns_downloading(self):
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {500: _series(500, [(1, 10, 0, True)])},
            "sonarr_queue_tmdb_ids": {500},
        }
        assert compute_download_state("tv", 500, caches) == "downloading"

    def test_tv_tracked_no_files_no_queue_returns_queued(self):
        series = _series(500, [(1, 10, 0, True)])
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {500: series},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("tv", 500, caches) == "queued"

    def test_tv_aired_season_with_zero_episode_count_does_not_mask_partial(self):
        # S1 fully downloaded, S2 aired but Sonarr reports 0 episodes known
        # yet (can happen right after a season announcement). Must not
        # silently satisfy have_all via 0 >= 0.
        series = _series(500, [(1, 10, 10, True), (2, 0, 0, True)])
        caches = {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {500: series},
            "sonarr_queue_tmdb_ids": set(),
        }
        assert compute_download_state("tv", 500, caches) == "partial"


def test_tv_season_without_statistics_key_is_skipped():
    # Raw season dict with no `statistics` key — defensive reads must
    # not raise and must treat the season as unaired.
    series = {
        "tmdbId": 600,
        "seasons": [{"seasonNumber": 1}],
    }
    caches = {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "sonarr_series": {600: series},
        "sonarr_queue_tmdb_ids": set(),
    }
    # No aired_seasons → falls through to queue/queued logic.
    assert compute_download_state("tv", 600, caches) == "queued"


# Tests for cache builders

from mediaman.domain.acquisition.state import build_radarr_cache, build_sonarr_cache  # noqa: E402


def test_radarr_cache_keyed_by_tmdb_id():
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": 1, "title": "A"}, {"tmdbId": 2, "title": "B"}]
    radarr.get_queue.return_value = [{"movie": {"tmdbId": 2}}]
    cache = build_radarr_cache(radarr)
    assert set(cache["radarr_movies"].keys()) == {1, 2}
    assert cache["radarr_queue_tmdb_ids"] == {2}


def test_build_radarr_cache_handles_none_client():
    cache = build_radarr_cache(None)
    assert cache == {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "radarr_queue_progress": {},
    }


def test_sonarr_cache_keyed_by_tmdb_id():
    sonarr = MagicMock()
    sonarr.get_series.return_value = [{"tmdbId": 10, "title": "X"}, {"tmdbId": 20, "title": "Y"}]
    sonarr.get_queue.return_value = [{"series": {"tmdbId": 20}}]
    cache = build_sonarr_cache(sonarr)
    assert set(cache["sonarr_series"].keys()) == {10, 20}
    assert cache["sonarr_queue_tmdb_ids"] == {20}


def test_build_sonarr_cache_handles_none_client():
    cache = build_sonarr_cache(None)
    assert cache == {
        "sonarr_series": {},
        "sonarr_queue_tmdb_ids": set(),
        "sonarr_queue_progress": {},
    }


def test_build_radarr_cache_filters_null_tmdb_ids_and_handles_none_queue_movie():
    radarr = MagicMock()
    radarr.get_movies.return_value = [
        {"tmdbId": None, "title": "no id"},
        {"title": "missing tmdb key"},
        {"tmdbId": 5, "title": "keep"},
    ]
    radarr.get_queue.return_value = [
        {"movie": None},
        {"movie": {"tmdbId": None}},
        {"movie": {"tmdbId": 5}},
    ]
    cache = build_radarr_cache(radarr)
    assert set(cache["radarr_movies"].keys()) == {5}
    assert cache["radarr_queue_tmdb_ids"] == {5}


def test_build_sonarr_cache_filters_null_tmdb_ids_and_handles_none_queue_series():
    sonarr = MagicMock()
    sonarr.get_series.return_value = [
        {"tmdbId": None, "title": "no id"},
        {"title": "missing tmdb key"},
        {"tmdbId": 7, "title": "keep"},
    ]
    sonarr.get_queue.return_value = [
        {"series": None},
        {"series": {"tmdbId": None}},
        {"series": {"tmdbId": 7}},
    ]
    cache = build_sonarr_cache(sonarr)
    assert set(cache["sonarr_series"].keys()) == {7}
    assert cache["sonarr_queue_tmdb_ids"] == {7}


def test_build_radarr_cache_logs_warning_on_duplicate_tmdb_id(caplog):
    """Two movies sharing a tmdbId is suspicious — the cache logs a warning."""
    radarr = MagicMock()
    radarr.get_movies.return_value = [
        {"tmdbId": 99, "title": "Original"},
        {"tmdbId": 99, "title": "Duplicate"},
    ]
    radarr.get_queue.return_value = []
    with caplog.at_level("WARNING", logger="mediaman"):
        cache = build_radarr_cache(radarr)
    # Last write wins (matches dict-update semantics).
    assert cache["radarr_movies"][99]["title"] == "Duplicate"
    assert any("duplicate tmdbId=99" in r.message for r in caplog.records)


def test_build_sonarr_cache_logs_warning_on_duplicate_tmdb_id(caplog):
    """Two series sharing a tmdbId is suspicious — the cache logs a warning."""
    sonarr = MagicMock()
    sonarr.get_series.return_value = [
        {"tmdbId": 50, "title": "Original"},
        {"tmdbId": 50, "title": "Duplicate"},
    ]
    sonarr.get_queue.return_value = []
    with caplog.at_level("WARNING", logger="mediaman"):
        cache = build_sonarr_cache(sonarr)
    assert cache["sonarr_series"][50]["title"] == "Duplicate"
    assert any("duplicate tmdbId=50" in r.message for r in caplog.records)


def test_tv_previous_airing_date_treated_as_aired_signal():
    """Older Sonarr exposes ``previousAiringDate`` instead of ``previousAiring``.

    The state computation now accepts either field so a freshly-upgraded
    Sonarr (or a downgrade) doesn't silently report every season as
    unaired and collapse to ``queued``.
    """
    series = {
        "tmdbId": 700,
        "seasons": [
            {
                "seasonNumber": 1,
                "monitored": True,
                "statistics": {
                    "episodeCount": 10,
                    "episodeFileCount": 10,
                    # No previousAiring; older field present instead.
                    "previousAiringDate": "2020-01-01",
                },
            }
        ],
    }
    caches = {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "sonarr_series": {700: series},
        "sonarr_queue_tmdb_ids": set(),
    }
    assert compute_download_state("tv", 700, caches) == "in_library"


from mediaman.domain.acquisition.state import _season_has_aired, _season_stats  # noqa: E402


class TestSeasonStats:
    def test_statistics_dict_is_returned_when_present(self):
        season = {"seasonNumber": 1, "statistics": {"episodeFileCount": 3}}
        assert _season_stats(season) == {"episodeFileCount": 3}

    def test_empty_dict_returned_when_statistics_key_absent(self):
        assert _season_stats({"seasonNumber": 1}) == {}

    def test_empty_dict_returned_when_statistics_is_not_a_dict(self):
        # A non-dict ``statistics`` (e.g. None or a list) must not raise.
        assert _season_stats({"statistics": None}) == {}
        assert _season_stats({"statistics": []}) == {}


class TestSeasonHasAired:
    def test_previous_airing_on_statistics_signals_aired(self):
        season = {"statistics": {"previousAiring": "2020-01-01"}}
        assert _season_has_aired(season) is True

    def test_legacy_previous_airing_date_on_season_signals_aired(self):
        # Older Sonarr exposed ``previousAiringDate`` on the season payload.
        assert _season_has_aired({"previousAiringDate": "2019-05-05"}) is True

    def test_legacy_previous_airing_date_on_statistics_signals_aired(self):
        season = {"statistics": {"previousAiringDate": "2019-05-05"}}
        assert _season_has_aired(season) is True

    def test_no_airing_signal_is_unaired(self):
        assert _season_has_aired({"statistics": {"episodeCount": 10}}) is False
        assert _season_has_aired({"seasonNumber": 1}) is False


@pytest.mark.parametrize(
    ("wanted", "state"), [(0, "in_library"), (1, "partial")], ids=["skipped", "one episode wanted"]
)
def test_tv_unmonitored_aired_season_counts_only_by_an_episode_wanted_by_itself(wanted, state):
    """An unmonitored aired season the user explicitly skipped doesn't drag the show into ``partial``."""
    series = {
        "tmdbId": 800,
        "seasons": [
            {
                "seasonNumber": 1,
                "monitored": True,
                "statistics": {
                    "episodeCount": 10,
                    "episodeFileCount": 10,
                    "previousAiring": "2020-01-01",
                },
            },
            {
                "seasonNumber": 2,
                # User explicitly unmonitored this season; it has aired but
                # no files — without the monitored filter the show would
                # report ``partial``.
                "monitored": False,
                "statistics": {
                    "episodeCount": wanted,
                    "totalEpisodeCount": 8,
                    "episodeFileCount": 0,
                    "previousAiring": "2021-01-01",
                },
            },
        ],
    }
    caches = {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "sonarr_series": {800: series},
        "sonarr_queue_tmdb_ids": set(),
    }
    assert compute_download_state("tv", 800, caches) == state


def test_radarr_cache_queue_progress_from_size_and_sizeleft():
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": 2}, {"tmdbId": 3}]
    radarr.get_queue.return_value = [
        {"movie": {"tmdbId": 2}, "size": 1000, "sizeleft": 580},
        {"movie": {"tmdbId": 3}, "size": 100, "sizeleft": 150},  # over-reported: clamps to 0
    ]
    cache = build_radarr_cache(radarr)
    assert cache["radarr_queue_progress"] == {2: 42, 3: 0}


def test_a_movie_whose_only_download_brings_nothing_is_not_downloading():
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": n, "monitored": True} for n in (1, 2, 3, 4)]
    radarr.get_queue.return_value = [
        {"movie": {"tmdbId": 1}, "size": 100, "sizeleft": 0, "status": "failed"},
        {
            "movie": {"tmdbId": 2},
            "size": 100,
            "sizeleft": 60,
            "status": "downloadClientUnavailable",
        },
        {"movie": {"tmdbId": 3}, "size": 100, "sizeleft": 100, "status": "warning"},
        {"movie": {"tmdbId": 4}, "size": 100, "sizeleft": 60, "status": "warning"},
    ]
    caches = {**build_radarr_cache(radarr), **build_sonarr_cache(None)}
    states = [compute_download_state("movie", n, caches) for n in (1, 2, 3, 4)]
    assert states == ["queued", "queued", "queued", "downloading"]
    assert caches["radarr_queue_progress"] == {4: 40}


def test_a_download_still_waiting_its_turn_reads_queued_not_downloading_at_nought():
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": n, "monitored": True} for n in (1, 2)]
    radarr.get_queue.return_value = [
        {"movie": {"tmdbId": 1}, "size": 100, "sizeleft": 100, "status": "queued"},
        {"movie": {"tmdbId": 2}, "size": 100, "sizeleft": 60, "status": "downloading"},
    ]
    caches = {**build_radarr_cache(radarr), **build_sonarr_cache(None)}
    assert download_state("movie", 1, caches) == ("queued", 0)
    assert download_state("movie", 2, caches) == ("downloading", 40)


def test_a_finished_download_that_reports_no_size_is_downloading():
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": 1, "monitored": True}]
    radarr.get_queue.return_value = [
        {"movie": {"tmdbId": 1}, "size": 0, "sizeleft": 0, "status": "completed"}
    ]
    caches = {**build_radarr_cache(radarr), **build_sonarr_cache(None)}
    assert compute_download_state("movie", 1, caches) == "downloading"


def test_sonarr_cache_queue_progress_sums_episodes_per_series():
    sonarr = MagicMock()
    sonarr.get_series.return_value = [{"tmdbId": 9}]
    sonarr.get_queue.return_value = [
        {"series": {"tmdbId": 9}, "size": 100, "sizeleft": 100},
        {"series": {"tmdbId": 9}, "size": 100, "sizeleft": 0},
        {"series": None, "size": 5, "sizeleft": 0},
    ]
    cache = build_sonarr_cache(sonarr)
    assert cache["sonarr_queue_progress"] == {9: 50}
    assert cache["sonarr_queue_tmdb_ids"] == {9}


def test_annotate_download_states_sets_pct_on_queued_and_downloading(monkeypatch):
    from mediaman.domain.acquisition import build, state

    monkeypatch.setattr(build, "build_radarr_from_db", lambda conn, key: None)
    monkeypatch.setattr(build, "build_sonarr_from_db", lambda conn, key: None)
    monkeypatch.setattr(
        state,
        "build_radarr_cache",
        lambda client: {
            "radarr_movies": {1: {"tmdbId": 1, "monitored": True}, 2: {"tmdbId": 2}},
            "radarr_queue_tmdb_ids": {1},
            "radarr_queue_progress": {1: 42},
        },
    )
    monkeypatch.setattr(
        state,
        "build_sonarr_cache",
        lambda client: {
            "sonarr_series": {},
            "sonarr_queue_tmdb_ids": set(),
            "sonarr_queue_progress": {},
        },
    )
    results = [
        {"tmdb_id": 1, "media_type": "movie"},  # downloading
        {"tmdb_id": 2, "media_type": "movie"},  # queued, not in the queue yet
        {"tmdb_id": 3, "media_type": "movie"},  # untracked
    ]
    state.annotate_download_states(results, None, "k")
    assert results[0]["download_state"] == "downloading" and results[0]["download_pct"] == 42
    assert results[1]["download_state"] == "queued" and results[1]["download_pct"] == 0
    assert results[2]["download_state"] is None and "download_pct" not in results[2]


def _tv_caches(series, queued=False):
    return {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "sonarr_series": {500: series},
        "sonarr_queue_tmdb_ids": {500} if queued else set(),
    }


def _season(number, monitored=True, total=8, files=0, next_airing=None):
    stats = {"episodeCount": total, "episodeFileCount": files}
    if next_airing:
        stats["nextAiring"] = next_airing
    return {"seasonNumber": number, "monitored": monitored, "statistics": stats}


class TestSonarrQueuedOnlyWhenItWillFetch:
    def test_an_unmonitored_series_is_not_queued(self):
        series = {"tmdbId": 500, "monitored": False, "seasons": [_season(1)]}

        assert compute_download_state("tv", 500, _tv_caches(series)) is None

    def test_a_series_whose_every_season_is_unmonitored_is_not_queued(self):
        series = {
            "tmdbId": 500,
            "monitored": True,
            # Sonarr counts monitored episodes only, so an unmonitored season counts none.
            "seasons": [
                _season(1, monitored=False, total=0),
                _season(2, monitored=False, total=0),
            ],
        }

        assert compute_download_state("tv", 500, _tv_caches(series)) is None

    def test_a_monitored_season_that_lacks_files_keeps_it_queued(self):
        series = {
            "tmdbId": 500,
            "monitored": True,
            "seasons": [_season(1, monitored=False), _season(2, total=8, files=3)],
        }

        assert compute_download_state("tv", 500, _tv_caches(series)) == "queued"

    def test_monitored_seasons_that_are_complete_leave_nothing_to_fetch(self):
        series = {"tmdbId": 500, "monitored": True, "seasons": [_season(1, total=8, files=8)]}

        assert compute_download_state("tv", 500, _tv_caches(series)) is None

    def test_an_unmonitored_series_in_the_queue_is_still_downloading(self):
        series = {"tmdbId": 500, "monitored": False, "seasons": [_season(1)]}

        assert compute_download_state("tv", 500, _tv_caches(series, queued=True)) == "downloading"

    def test_an_entry_with_no_seasons_or_monitored_flag_stays_queued(self):
        assert compute_download_state("tv", 500, _tv_caches({"tmdbId": 500})) == "queued"

    def test_a_monitored_season_with_no_counts_stays_queued(self):
        series = {"tmdbId": 500, "seasons": [{"seasonNumber": 1, "monitored": True}]}

        assert compute_download_state("tv", 500, _tv_caches(series)) == "queued"

    def test_an_unmonitored_season_with_single_monitored_episodes_stays_queued(self):
        series = {"tmdbId": 500, "monitored": True, "seasons": [_season(1, False, total=1)]}

        assert compute_download_state("tv", 500, _tv_caches(series)) == "queued"

    def test_an_unmonitored_season_with_a_monitored_episode_still_to_air_stays_queued(self):
        series = {
            "tmdbId": 500,
            "monitored": True,
            "seasons": [_season(1, False, total=0, next_airing="2099-01-01T00:00:00Z")],
        }

        assert compute_download_state("tv", 500, _tv_caches(series)) == "queued"

    def test_one_early_file_with_the_rest_unaired_stays_queued(self):
        series = {
            "tmdbId": 500,
            "monitored": True,
            "seasons": [_season(1, True, total=1, files=1, next_airing="2099-01-01T00:00:00Z")],
        }

        assert compute_download_state("tv", 500, _tv_caches(series)) == "queued"

    def test_complete_specials_alone_are_not_queued(self):
        series = {"tmdbId": 500, "monitored": True, "seasons": [_season(0, True, total=3, files=3)]}

        assert compute_download_state("tv", 500, _tv_caches(series)) is None

    def test_missing_specials_stay_queued(self):
        series = {"tmdbId": 500, "monitored": True, "seasons": [_season(0, True, total=3, files=1)]}

        assert compute_download_state("tv", 500, _tv_caches(series)) == "queued"

    def test_an_unmonitored_series_with_an_episode_to_air_is_still_none(self):
        series = {
            "tmdbId": 500,
            "monitored": False,
            "seasons": [_season(1, True, total=1, next_airing="2099-01-01T00:00:00Z")],
        }

        assert compute_download_state("tv", 500, _tv_caches(series)) is None


class TestAddOrRemonitorMovieWhenTheSearchFails:
    def _radarr(self):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = {"id": 7, "monitored": False}
        radarr.remonitor_movie.side_effect = SafeHTTPError(400, "search refused", "radarr/command")
        return radarr

    def test_the_movie_is_put_back_to_unmonitored_and_the_error_still_raised(self):
        radarr = self._radarr()

        with pytest.raises(ExistingMovieError):
            add_or_remonitor_movie(radarr, 603, "The Matrix")

        radarr.unmonitor_movie.assert_called_once_with(7, max_retries=1)

    def test_a_movie_whose_search_may_be_running_stays_monitored_and_counts_as_re_monitored(self):
        radarr = self._radarr()
        radarr.remonitor_movie.side_effect = SearchUnanswered("no answer")

        assert add_or_remonitor_movie(radarr, 603, "The Matrix") == "remonitored"

        radarr.unmonitor_movie.assert_not_called()

    def test_a_failing_put_back_is_logged_and_does_not_hide_the_error(self, caplog):
        radarr = self._radarr()
        radarr.unmonitor_movie.side_effect = SafeHTTPError(500, "down", "radarr/movie")

        with pytest.raises(ExistingMovieError):
            add_or_remonitor_movie(radarr, 603, "The Matrix")

        assert "back to unmonitored" in caplog.text

    def test_a_movie_that_re_monitored_cleanly_is_left_monitored(self):
        radarr = self._radarr()
        radarr.remonitor_movie.side_effect = None

        assert add_or_remonitor_movie(radarr, 603, "The Matrix") == "remonitored"
        radarr.unmonitor_movie.assert_not_called()
