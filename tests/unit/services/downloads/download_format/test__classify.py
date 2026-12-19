"""Tests for mediaman.services.downloads.download_format._classify."""

from __future__ import annotations

import logging
from datetime import datetime

import pytest

from mediaman.services.downloads.download_format import (
    build_item,
    classify_movie_upcoming,
    classify_series_upcoming,
    compute_movie_released_at,
    extract_poster_url,
    map_arr_status,
    map_episode_state,
    map_queue_state,
    map_state,
)
from mediaman.services.downloads.download_format._classify import not_the_release


class TestExtractPosterUrl:
    def test_returns_remote_url_for_poster(self):
        images = [{"coverType": "poster", "remoteUrl": "https://example.com/poster.jpg"}]
        assert extract_poster_url(images) == "https://example.com/poster.jpg"

    def test_ignores_non_poster_cover_types(self):
        images = [
            {"coverType": "banner", "remoteUrl": "https://example.com/banner.jpg"},
            {"coverType": "poster", "remoteUrl": "https://example.com/poster.jpg"},
        ]
        assert extract_poster_url(images) == "https://example.com/poster.jpg"

    def test_returns_empty_string_when_no_poster(self):
        images = [{"coverType": "fanart", "remoteUrl": "https://example.com/fanart.jpg"}]
        assert extract_poster_url(images) == ""

    def test_returns_empty_string_for_none(self):
        assert extract_poster_url(None) == ""

    def test_returns_empty_string_for_empty_list(self):
        assert extract_poster_url([]) == ""

    def test_skips_poster_with_no_remote_url(self):
        images = [{"coverType": "poster"}]
        assert extract_poster_url(images) == ""


class TestClassifyMovieUpcoming:
    def _movie(self, *, monitored=True, has_file=False, is_available=False, **dates) -> dict:
        m = {
            "monitored": monitored,
            "hasFile": has_file,
            "isAvailable": is_available,
        }
        m.update(dates)
        return m

    def test_available_movie_not_upcoming(self):
        is_up, label = classify_movie_upcoming(self._movie(is_available=True))
        assert is_up is False
        assert label == ""

    def test_unmonitored_movie_not_upcoming(self):
        is_up, _label = classify_movie_upcoming(self._movie(monitored=False))
        assert is_up is False

    def test_movie_with_file_not_upcoming(self):
        is_up, _label = classify_movie_upcoming(self._movie(has_file=True))
        assert is_up is False

    def test_upcoming_with_digital_release(self):
        is_up, label = classify_movie_upcoming(self._movie(digitalRelease="2099-12-25T00:00:00Z"))
        assert is_up is True
        assert "Releases" in label

    def test_upcoming_with_no_date_returns_not_yet_released(self):
        """Monitored, not available, no release date → 'Not yet released'."""
        is_up, label = classify_movie_upcoming(self._movie())
        assert is_up is True
        assert label == "Not yet released"

    @pytest.mark.parametrize(
        ("waits_for", "label"),
        [
            ("released", "Releases 5 Jun 2099"),
            ("inCinemas", "Releases 5 Jan 2099"),
            ("announced", "Releases 5 Jan 2099"),
            (None, "Releases 5 Jan 2099"),
        ],
    )
    def test_the_date_is_of_the_release_radarr_waits_for(self, waits_for, label):
        movie = self._movie(
            minimumAvailability=waits_for,
            inCinemas="2099-01-05T00:00:00Z",
            digitalRelease="2099-06-05T00:00:00Z",
        )
        assert classify_movie_upcoming(movie) == (True, label)

    def test_a_date_in_cinemas_is_not_when_a_film_waiting_to_be_released_arrives(self):
        movie = self._movie(minimumAvailability="released", inCinemas="2099-01-05T00:00:00Z")
        assert classify_movie_upcoming(movie) == (True, "Not yet released")

    @pytest.mark.parametrize("dates", [{}, {"inCinemas": None}])
    def test_a_film_waiting_for_the_cinemas_with_no_date_there_comes_out_at_home(self, dates):
        movie = self._movie(
            minimumAvailability="inCinemas", physicalRelease="2099-06-05T00:00:00Z", **dates
        )
        assert classify_movie_upcoming(movie) == (True, "Releases 5 Jun 2099")

    def test_far_future_date_sentinel_treated_as_no_date(self):
        """A year-9999 sentinel must not produce a 'Releases in 7973 years' label."""
        is_up, label = classify_movie_upcoming(self._movie(physicalRelease="9999-01-01T00:00:00Z"))
        assert is_up is True
        # Should fall back to "Not yet released" because the date exceeds _MAX_FUTURE_YEARS
        assert label == "Not yet released"


class TestClassifySeriesUpcoming:
    def _series(self, *, monitored=True, episode_file_count=0, status="upcoming") -> dict:
        return {
            "monitored": monitored,
            "status": status,
            "statistics": {"episodeFileCount": episode_file_count},
        }

    def test_unmonitored_series_not_upcoming(self):
        is_up, _label = classify_series_upcoming(self._series(monitored=False), [])
        assert is_up is False

    def test_series_with_files_not_upcoming(self):
        is_up, _label = classify_series_upcoming(self._series(episode_file_count=3), [])
        assert is_up is False

    def test_upcoming_series_no_episodes_returns_not_yet_aired(self):
        is_up, label = classify_series_upcoming(self._series(status="upcoming"), [])
        assert is_up is True
        assert label == "Not yet aired"

    def test_upcoming_series_future_episode_has_premieres_label(self):
        eps = [{"airDateUtc": "2099-06-01T00:00:00Z"}]
        is_up, label = classify_series_upcoming(self._series(status="upcoming"), eps)
        assert is_up is True
        assert "Premieres" in label

    def test_series_with_aired_episodes_not_upcoming(self):
        eps = [{"airDateUtc": "2000-01-01T00:00:00Z"}]
        is_up, _label = classify_series_upcoming(self._series(status="continuing"), eps)
        assert is_up is False

    def test_unparseable_airdateutc_does_not_drop_episode(self):
        """A malformed airDateUtc goes into the unknown bucket; the parseable
        episodes still decide the classification."""
        eps = [{"airDateUtc": "not-a-date"}, {"airDateUtc": "2099-01-01T00:00:00Z"}]
        is_up, label = classify_series_upcoming(self._series(status="upcoming"), eps)
        assert is_up is True
        assert "Premieres" in label

    def test_all_unparseable_airdates_fallback_to_status(self):
        eps = [{"airDateUtc": "garbage"}, {"airDateUtc": ""}]
        is_up, label = classify_series_upcoming(self._series(status="upcoming"), eps)
        assert is_up is True
        assert label == "Not yet aired"

    def test_missing_airdateutc_key_counted_as_unknown(self):
        eps = [{}, {"airDateUtc": "2099-01-01T00:00:00Z"}]
        is_up, _label = classify_series_upcoming(self._series(status="upcoming"), eps)
        assert is_up is True

    def test_not_upcoming_when_has_aired_episodes_beside_unknown_ones(self):
        eps = [{"airDateUtc": "2020-01-01T00:00:00Z"}, {"airDateUtc": "not-a-date"}]
        is_up, _label = classify_series_upcoming(self._series(status="continuing"), eps)
        assert is_up is False

    def test_unparseable_airdateutc_logged(self, caplog):
        eps = [{"airDateUtc": "not-a-valid-date"}]
        with caplog.at_level(logging.DEBUG, logger="mediaman"):
            classify_series_upcoming(self._series(status="continuing"), eps)
        assert "unknown_airdate_count" in caplog.text

    def test_no_log_when_all_dates_valid(self, caplog):
        eps = [{"airDateUtc": "2099-06-01T00:00:00Z"}]
        with caplog.at_level(logging.DEBUG, logger="mediaman"):
            classify_series_upcoming(self._series(status="continuing"), eps)
        assert "unknown_airdate_count" not in caplog.text


class TestMapState:
    def test_no_nzbget_match_returns_searching(self):
        assert map_state(None, has_nzbget_match=False) == "searching"

    def test_downloading_with_match(self):
        assert map_state("DOWNLOADING", has_nzbget_match=True) == "downloading"

    def test_unpacking_returns_almost_ready(self):
        assert map_state("UNPACKING", has_nzbget_match=True) == "almost_ready"

    def test_fetching_returns_downloading(self):
        assert map_state("FETCHING", has_nzbget_match=True) == "downloading"

    @pytest.mark.parametrize(
        "status",
        [
            "LOADING_PARS",
            "VERIFYING_SOURCES",
            "REPAIRING",
            "VERIFYING_REPAIRED",
            "RENAMING",
            "MOVING",
            "POST_UNPACK_RENAMING",
            "EXECUTING_SCRIPT",
        ],
    )
    def test_post_processing_returns_almost_ready(self, status):
        assert map_state(status, has_nzbget_match=True) == "almost_ready"

    def test_pp_state_returns_almost_ready(self):
        assert map_state("PP_PROCESS", has_nzbget_match=True) == "almost_ready"


class TestMapArrStatus:
    def test_downloading_status(self):
        assert map_arr_status("downloading") == "downloading"

    def test_completed_status(self):
        assert map_arr_status("completed") == "almost_ready"

    def test_queued_status(self):
        assert map_arr_status("queued") == "queued"

    def test_importing_tracked_state(self):
        assert map_arr_status("queued", "importing") == "almost_ready"

    def test_unknown_status_returns_searching(self):
        assert map_arr_status("weird_state") == "searching"

    def test_empty_strings_return_searching(self):
        assert map_arr_status("") == "searching"


class TestMapEpisodeState:
    def test_a_completed_episode_still_in_the_queue_is_importing_not_ready(self):
        ep = {"progress": 100, "sizeleft": 0, "size": 500_000_000, "status": "completed"}
        assert map_episode_state(ep) == "almost_ready"

    def test_zero_sizeleft_nonzero_size_is_importing(self):
        ep = {"progress": 99, "sizeleft": 0, "size": 500_000_000, "status": "downloading"}
        assert map_episode_state(ep) == "almost_ready"

    def test_downloading_status_returns_downloading(self):
        ep = {"progress": 40, "sizeleft": 300, "size": 500_000_000, "status": "downloading"}
        assert map_episode_state(ep) == "downloading"

    def test_paused_status_returns_queued(self):
        ep = {"progress": 0, "sizeleft": 500, "size": 500_000_000, "status": "paused"}
        assert map_episode_state(ep) == "queued"

    @pytest.mark.parametrize("status", ["failed", "downloadClientUnavailable"])
    @pytest.mark.parametrize(("progress", "left"), [(0, 100), (40, 60), (100, 0)])
    def test_a_dead_download_is_searching_whatever_it_reports(self, status, progress, left):
        ep = {"progress": progress, "sizeleft": left, "size": 100, "status": status}
        assert map_episode_state(ep) == "searching"

    @pytest.mark.parametrize(("progress", "state"), [(0, "searching"), (40, "queued")])
    def test_a_warning_is_searching_until_something_has_come(self, progress, state):
        ep = {"progress": progress, "sizeleft": 100 - progress, "size": 100, "status": "warning"}
        assert map_episode_state(ep) == state

    def test_no_progress_no_status_returns_searching(self):
        ep = {"progress": 0, "sizeleft": 500, "size": 500_000_000, "status": ""}
        assert map_episode_state(ep) == "searching"


class TestComputeMovieReleasedAt:
    @pytest.mark.parametrize(
        ("waits_for", "dates", "released"),
        [
            ("released", {"inCinemas": "2020-01-01", "digitalRelease": "2020-05-01"}, "2020-05-01"),
            ("released", {"inCinemas": "2020-01-01"}, "2020-03-31"),
            (
                "inCinemas",
                {"inCinemas": "2020-01-01", "digitalRelease": "2019-05-01"},
                "2020-01-01",
            ),
            ("inCinemas", {"physicalRelease": "2020-05-01"}, "2020-05-01"),
            (
                "announced",
                {"inCinemas": "2020-01-01", "digitalRelease": "2020-05-01"},
                "2020-01-01",
            ),
        ],
    )
    def test_a_film_is_released_on_the_day_radarr_waits_for(self, waits_for, dates, released):
        movie = {"minimumAvailability": waits_for} | {k: f"{v}T00:00:00Z" for k, v in dates.items()}
        assert (
            compute_movie_released_at(movie)
            == datetime.fromisoformat(f"{released}T00:00:00+00:00").timestamp()
        )

    def test_a_film_with_no_date_has_no_release(self):
        assert compute_movie_released_at({"minimumAvailability": "released"}) == 0.0


_HELD = {"status": "completed", "tracked_state": "importPending", "tracked_status": "warning"}


class TestPassingHold:
    def test_a_hold_sonarr_imports_by_itself_is_not_a_fault(self):
        entry = {**_HELD, "attention": "Episode was recently aired, waiting to import"}
        assert map_queue_state([entry]) == "almost_ready"
        item = build_item(
            dl_id="sonarr:x",
            title="x",
            media_type="series",
            poster_url="",
            state="almost_ready",
            progress=100,
            eta="",
            size_done="",
            size_total="",
            attention=entry["attention"],
            arr_source="Sonarr",
        )
        assert item["state_label"] == "Waiting to import"
        assert item["attention_hint"] == ""

    @pytest.mark.parametrize(
        "said", ["Not enough free space on /tv", "No files found are eligible"]
    )
    def test_a_setup_fault_or_a_bad_release_still_needs_attention(self, said):
        assert map_queue_state([{**_HELD, "attention": said}]) == "needs_attention"


class TestMapQueueStateOrder:
    @staticmethod
    def _both_orders(entries, expected):
        for ordered in (entries, list(reversed(entries))):
            assert map_queue_state(ordered) == expected

    def test_a_pack_with_an_episode_still_downloading_reads_as_downloading_whichever_order(self):
        downloading = {
            "status": "downloading",
            "tracked_state": "downloading",
            "tracked_status": "ok",
        }
        importing = {
            "status": "completed",
            "tracked_state": "importPending",
            "tracked_status": "ok",
        }

        self._both_orders([downloading, importing], "downloading")

    def test_a_pack_with_a_held_episode_reads_as_needing_attention_whichever_order(self):
        held = {**_HELD, "attention": "No files found are eligible for import"}
        done = {"status": "completed", "tracked_state": "imported", "tracked_status": "ok"}

        self._both_orders([held, done], "needs_attention")

    def test_status_and_tracked_state_of_one_row_are_not_mixed(self):
        downloading = {
            "status": "downloading",
            "tracked_state": "downloading",
            "tracked_status": "ok",
        }
        importing = {"status": "completed", "tracked_state": "importing", "tracked_status": "ok"}
        queued = {"status": "queued", "tracked_state": "queued", "tracked_status": "ok"}
        failed = {"status": "failed", "tracked_state": "failed", "tracked_status": "ok"}

        self._both_orders([downloading, importing], "downloading")
        self._both_orders([queued, failed], "queued")


def test_a_whole_season_file_is_another_copy_away_and_told_to_an_admin_to_import_by_hand():
    said = (
        "Single episode file contains all episodes in seasons. Review file name or manually import"
    )
    entry = {**_HELD, "attention": said}
    assert map_queue_state([entry]) == "needs_attention"
    assert not not_the_release(said)
    item = build_item(
        dl_id="sonarr:x",
        title="x",
        media_type="series",
        poster_url="",
        state="needs_attention",
        progress=100,
        eta="",
        size_done="",
        size_total="",
        attention=said,
        arr_source="Sonarr",
    )
    assert item["attention_hint"] == "Import it by hand in Sonarr: Activity → Queue → Manual Import"
