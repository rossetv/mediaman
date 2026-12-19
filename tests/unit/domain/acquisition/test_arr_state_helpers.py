"""Tests for is_series_already_tracked and annotate_download_states.

Covers:
  - is_series_already_tracked: returns True when tvdbId matches, False otherwise
  - annotate_download_states: stamps download_state on each result dict
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.spec import RADARR_SPEC, SONARR_SPEC
from mediaman.domain.acquisition.state import (
    annotate_download_states,
    is_series_already_tracked,
    sonarr_fetches_series,
)


class TestIsSeriesAlreadyTracked:
    def test_returns_true_when_tvdb_id_found(self):
        client = MagicMock()
        client.get_series_by_tvdb.return_value = {"tvdbId": 111}
        assert is_series_already_tracked(client, 111) is True
        client.get_series_by_tvdb.assert_called_once_with(111)

    def test_returns_false_when_tvdb_id_not_found(self):
        client = MagicMock()
        client.get_series_by_tvdb.return_value = None
        assert is_series_already_tracked(client, 999) is False

    def test_propagates_safe_http_error(self):
        from mediaman.platform.http import SafeHTTPError

        client = MagicMock()
        client.get_series_by_tvdb.side_effect = SafeHTTPError(503, "Service Unavailable", b"")
        with __import__("pytest").raises(SafeHTTPError):
            is_series_already_tracked(client, 123)

    def test_asks_sonarr_for_the_one_series_and_not_its_library(self, fake_http, fake_response):
        fake_http.default(fake_response(json_data=[{"tvdbId": 111, "monitored": True}]))
        client = ArrClient(SONARR_SPEC, "http://sonarr", "k")

        assert is_series_already_tracked(client, 111) is True
        assert sonarr_fetches_series(client, 111) is True

        urls = [c[1] for c in fake_http.calls]
        assert len(urls) == 2
        assert all(u.endswith("/api/v3/series?tvdbId=111") for u in urls)


class TestAnnotateDownloadStates:
    def _make_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        return conn

    def test_stamps_queued_for_tracked_movie(self):
        """A movie tracked in Radarr with no file gets download_state='queued'."""
        result = {"tmdb_id": 42, "media_type": "movie", "download_state": None}
        radarr_caches = {
            "radarr_movies": {42: {"tmdbId": 42, "hasFile": False, "monitored": True}},
            "radarr_queue_tmdb_ids": set(),
        }
        sonarr_caches = {"sonarr_series": {}, "sonarr_queue_tmdb_ids": set()}

        conn = self._make_conn()
        # annotate_download_states imports build_radarr_from_db / build_sonarr_from_db
        # lazily inside the function body, so the patch must target the source module
        # (mediaman.domain.acquisition.build) rather than the state module namespace.
        # build_radarr_cache / build_sonarr_cache are defined at module level in state.py
        # so those can be patched directly on the state module.
        with (
            patch(
                "mediaman.domain.acquisition.build.build_radarr_from_db",
                return_value=MagicMock(),
            ),
            patch(
                "mediaman.domain.acquisition.build.build_sonarr_from_db",
                return_value=MagicMock(),
            ),
            patch(
                "mediaman.domain.acquisition.state.build_radarr_cache", return_value=radarr_caches
            ),
            patch(
                "mediaman.domain.acquisition.state.build_sonarr_cache", return_value=sonarr_caches
            ),
        ):
            annotate_download_states([result], conn, "secret")

        assert result["download_state"] == "queued"

    def test_stamps_none_for_untracked_movie(self):
        """A movie not in Radarr gets download_state=None."""
        result = {"tmdb_id": 99, "media_type": "movie", "download_state": None}
        radarr_caches = {"radarr_movies": {}, "radarr_queue_tmdb_ids": set()}
        sonarr_caches = {"sonarr_series": {}, "sonarr_queue_tmdb_ids": set()}

        conn = self._make_conn()
        with (
            patch("mediaman.domain.acquisition.build.build_radarr_from_db", return_value=None),
            patch("mediaman.domain.acquisition.build.build_sonarr_from_db", return_value=None),
            patch(
                "mediaman.domain.acquisition.state.build_radarr_cache", return_value=radarr_caches
            ),
            patch(
                "mediaman.domain.acquisition.state.build_sonarr_cache", return_value=sonarr_caches
            ),
        ):
            annotate_download_states([result], conn, "secret")

        assert result["download_state"] is None

    def test_a_service_that_answers_with_the_wrong_shape_hides_only_its_own_states(
        self, fake_http, fake_response
    ):
        fake_http.default(fake_response(json_data={"error": "x"}))
        broken = ArrClient(RADARR_SPEC, "http://radarr", "k")
        sonarr = MagicMock()
        sonarr.get_series.return_value = [{"tmdbId": 2, "monitored": True}]
        sonarr.get_queue.return_value = []
        results = [
            {"tmdb_id": 1, "media_type": "movie", "download_state": None},
            {"tmdb_id": 2, "media_type": "tv", "download_state": None},
        ]
        with (
            patch("mediaman.domain.acquisition.build.build_radarr_from_db", return_value=broken),
            patch("mediaman.domain.acquisition.build.build_sonarr_from_db", return_value=sonarr),
        ):
            annotate_download_states(results, self._make_conn(), "secret")
        assert [r["download_state"] for r in results] == [None, "queued"]

        broken = ArrClient(SONARR_SPEC, "http://sonarr", "k")
        with (
            patch("mediaman.domain.acquisition.build.build_radarr_from_db", return_value=None),
            patch("mediaman.domain.acquisition.build.build_sonarr_from_db", return_value=broken),
        ):
            annotate_download_states(results, self._make_conn(), "secret")
        assert [r["download_state"] for r in results] == [None, None]

    def test_radarr_error_leaves_state_none(self):
        """A Radarr cache build failure leaves download_state untouched (=None)."""
        import requests

        result = {"tmdb_id": 1, "media_type": "movie", "download_state": None}
        sonarr_caches = {"sonarr_series": {}, "sonarr_queue_tmdb_ids": set()}

        conn = self._make_conn()
        with (
            patch(
                "mediaman.domain.acquisition.build.build_radarr_from_db",
                side_effect=requests.ConnectionError("down"),
            ),
            patch("mediaman.domain.acquisition.build.build_sonarr_from_db", return_value=None),
            patch(
                "mediaman.domain.acquisition.state.build_sonarr_cache", return_value=sonarr_caches
            ),
        ):
            annotate_download_states([result], conn, "secret")

        assert result["download_state"] is None

    def test_skips_items_without_tmdb_id(self):
        """Items with no tmdb_id are left with their original download_state."""
        result = {"tmdb_id": None, "media_type": "movie", "download_state": "sentinel"}
        radarr_caches = {"radarr_movies": {}, "radarr_queue_tmdb_ids": set()}
        sonarr_caches = {"sonarr_series": {}, "sonarr_queue_tmdb_ids": set()}

        conn = self._make_conn()
        with (
            patch("mediaman.domain.acquisition.build.build_radarr_from_db", return_value=None),
            patch("mediaman.domain.acquisition.build.build_sonarr_from_db", return_value=None),
            patch(
                "mediaman.domain.acquisition.state.build_radarr_cache", return_value=radarr_caches
            ),
            patch(
                "mediaman.domain.acquisition.state.build_sonarr_cache", return_value=sonarr_caches
            ),
        ):
            annotate_download_states([result], conn, "secret")

        assert result["download_state"] == "sentinel"
