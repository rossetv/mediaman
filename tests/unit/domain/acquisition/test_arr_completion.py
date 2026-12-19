"""Tests for arr_completion — detect_completed, cleanup_recent_downloads,
and record_verified_completions.

The basic disappear / appear / no-change coverage for detect_completed is
in tests/unit/web/test_downloads_api.py (TestCompletionDetection).
This file extends that with media-type / poster propagation checks and the
DB-backed helpers.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.completion import (
    _batch_insert_completions,
    _reset_unchecked,
    carry_queued_since,
    cleanup_recent_downloads,
    detect_completed,
    fetch_and_sync_recent_downloads,
    record_verified_completions,
)
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
from tests.helpers.factories import insert_recent_download


@pytest.fixture(autouse=True)
def _nothing_unchecked():
    _reset_unchecked()
    yield
    _reset_unchecked()


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    db = init_db(str(tmp_path / "mediaman.db"))
    yield db
    db.close()


class TestDetectCompleted:
    def test_matches_by_dl_id_key(self):
        """An item present in previous but absent from current is returned.

        The dict key is the dl_id — this is the canonical 'name' match
        (equivalent to matching by NZB/arr identifier).
        """
        arr_item = {
            "id": "radarr:Dune",
            "title": "Dune",
            "kind": "movie",
            "poster_url": "http://img/dune.jpg",
        }
        previous = {"radarr:Dune": arr_item}
        current: dict = {}

        result = detect_completed(previous, current)

        assert len(result) == 1
        assert result[0]["dl_id"] == "radarr:Dune"
        assert result[0]["title"] == "Dune"

    def test_propagates_media_type_and_poster(self):
        """Completed entries carry the ArrCard.kind mapped to media_type and poster_url."""
        previous = {
            "sonarr:Severance": {
                "id": "sonarr:Severance",
                "title": "Severance",
                "kind": "series",
                "poster_url": "http://img/sev.jpg",
            }
        }
        current: dict = {}

        result = detect_completed(previous, current)

        assert result[0]["media_type"] == "series"
        assert result[0]["poster_url"] == "http://img/sev.jpg"

    def test_no_match_when_names_differ(self):
        """No completions when the current queue holds a completely different item."""
        previous = {
            "radarr:FilmA": {
                "id": "radarr:FilmA",
                "title": "Film A",
                "kind": "movie",
                "poster_url": "",
            }
        }
        current = {
            "radarr:FilmB": {
                "id": "radarr:FilmB",
                "title": "Film B",
                "kind": "movie",
                "poster_url": "",
            }
        }

        result = detect_completed(previous, current)

        # FilmA vanished → completed; FilmB is new → not a completion
        assert len(result) == 1
        assert result[0]["dl_id"] == "radarr:FilmA"

    def test_empty_previous_yields_no_completions(self):
        """Nothing can complete when previous snapshot is empty."""
        current = {
            "radarr:Dune": {
                "id": "radarr:Dune",
                "title": "Dune",
                "kind": "movie",
                "poster_url": "",
            }
        }
        result = detect_completed({}, current)
        assert result == []


class TestCleanupRecentDownloads:
    def test_skips_when_no_recent_downloads(self, conn):
        """An empty table results in zero rows deleted, no Radarr/Sonarr calls needed."""
        rows_before = conn.execute("SELECT COUNT(*) FROM recent_downloads").fetchone()[0]
        assert rows_before == 0

        deleted = cleanup_recent_downloads(conn)
        assert deleted == 0

    def test_removes_only_expired_rows(self, conn):
        """Only rows older than 7 days are purged; fresh rows survive."""
        ten_days_ago = (datetime.now(UTC) - timedelta(days=10)).isoformat()
        insert_recent_download(
            conn,
            dl_id="radarr:OldFilm",
            title="Old Film",
            media_type="movie",
            completed_at=ten_days_ago,
        )
        insert_recent_download(conn, dl_id="radarr:NewFilm", title="New Film", media_type="movie")

        deleted = cleanup_recent_downloads(conn)

        assert deleted == 1
        remaining = [r[0] for r in conn.execute("SELECT dl_id FROM recent_downloads").fetchall()]
        assert "radarr:OldFilm" not in remaining
        assert "radarr:NewFilm" in remaining


SECRET_KEY = "test-secret-32-chars-XXXXXXXXXX"


class TestRecordVerifiedCompletions:
    def test_records_radarr_item_when_has_file(self, conn, monkeypatch):
        """A Radarr item confirmed to have a file is inserted into recent_downloads."""
        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = [
            {"title": "Dune", "hasFile": True},
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {
                "dl_id": "radarr:Dune",
                "title": "Dune",
                "media_type": "movie",
                "poster_url": "",
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'radarr:Dune'"
        ).fetchall()
        assert len(rows) == 1

    def test_skips_radarr_item_without_file(self, conn, monkeypatch):
        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = [
            {"title": "Dune", "hasFile": False},
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {
                "dl_id": "radarr:Dune",
                "title": "Dune",
                "media_type": "movie",
                "poster_url": "",
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'radarr:Dune'"
        ).fetchall()
        assert len(rows) == 0

    def test_handles_arr_client_none(self, conn, monkeypatch):
        """If build_radarr_from_db returns None, function completes without error."""
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: None,
        )

        completed = [
            {
                "dl_id": "radarr:Interstellar",
                "title": "Interstellar",
                "media_type": "movie",
                "poster_url": "",
            }
        ]
        # Must not raise even with no client
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'radarr:Interstellar'"
        ).fetchall()
        # Not verified → not inserted
        assert len(rows) == 0

    def test_nzbget_only_item_is_verified_without_arr(self, conn):
        """NZBGet-only items (no radarr:/sonarr: prefix) are inserted unconditionally."""
        completed = [
            {
                "dl_id": "nzbget:SomeNzb",
                "title": "Some Nzb Download",
                "media_type": "movie",
                "poster_url": "",
            }
        ]
        # No monkeypatching — build_radarr/sonarr_from_db must not be called
        # for NZBGet-only items (they have no Arr prefix to dispatch on).
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'nzbget:SomeNzb'"
        ).fetchall()
        assert len(rows) == 1

    def test_sonarr_item_recorded_when_has_episode_files(self, conn, monkeypatch):
        """A Sonarr series with episodeFileCount > 0 is inserted into recent_downloads."""
        mock_sonarr = MagicMock()
        mock_sonarr.get_series.return_value = [
            {
                "title": "Severance",
                "statistics": {"episodeFileCount": 3},
            }
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: mock_sonarr,
        )

        completed = [
            {
                "dl_id": "sonarr:Severance",
                "title": "Severance",
                "media_type": "series",
                "poster_url": "",
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'sonarr:Severance'"
        ).fetchall()
        assert len(rows) == 1

    def test_arr_network_error_skips_item_without_false_positive_log(self, conn, monkeypatch):
        """When the arr client raises, the item is skipped — not logged as 'no files confirmed'."""
        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = requests.ConnectionError("network error")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {
                "dl_id": "radarr:Dune",
                "title": "Dune",
                "media_type": "movie",
                "poster_url": "",
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'radarr:Dune'"
        ).fetchall()
        # Network failure → skipped, not inserted
        assert len(rows) == 0

    def test_multiple_items_partial_network_failure(self, conn, monkeypatch):
        """A network error on one item does not prevent other items from being processed."""
        call_count = {"n": 0}

        def mock_get_movies():
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise requests.ConnectionError("transient error")
            return [{"title": "Dune", "hasFile": True}]

        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = mock_get_movies
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {"dl_id": "radarr:Dune1", "title": "Dune1", "media_type": "movie", "poster_url": ""},
            {"dl_id": "radarr:Dune", "title": "Dune", "media_type": "movie", "poster_url": ""},
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute("SELECT dl_id FROM recent_downloads").fetchall()
        dl_ids = {r["dl_id"] for r in rows}
        assert "radarr:Dune1" not in dl_ids  # failed — skipped
        assert "radarr:Dune" in dl_ids  # succeeded

    def test_radarr_match_prefers_tmdb_id_over_title(self, conn, monkeypatch):
        """When ``tmdb_id`` is populated, the match keys on it — even when the title differs.

        Two same-titled releases would otherwise collide in the title
        index. The tmdb_id path disambiguates them.
        """
        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = [
            # Same title, different tmdbId. Without tmdb_id matching, the
            # title-only lookup picks the *last* one inserted into the
            # by-title index — so an item meaning to verify against id=100
            # would be conflated with id=200's hasFile flag.
            {"tmdbId": 100, "title": "Dune", "hasFile": True},
            {"tmdbId": 200, "title": "Dune", "hasFile": False},
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {
                "dl_id": "radarr:Dune-original",
                "title": "Dune",
                "media_type": "movie",
                "poster_url": "",
                "tmdb_id": 100,
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)
        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'radarr:Dune-original'"
        ).fetchall()
        # Verified via tmdb_id=100 -> hasFile=True.
        assert len(rows) == 1

    def test_sonarr_match_prefers_tmdb_id_over_title(self, conn, monkeypatch):
        """The Sonarr branch must also disambiguate by ``tmdb_id`` when present."""
        mock_sonarr = MagicMock()
        mock_sonarr.get_series.return_value = [
            {"tmdbId": 10, "title": "Severance", "statistics": {"episodeFileCount": 5}},
            # Same title, different tmdbId, no files — must NOT verify the
            # tmdb_id=10 caller.
            {"tmdbId": 20, "title": "Severance", "statistics": {"episodeFileCount": 0}},
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: mock_sonarr,
        )

        completed = [
            {
                "dl_id": "sonarr:Severance-2010",
                "title": "Severance",
                "media_type": "series",
                "poster_url": "",
                "tmdb_id": 10,
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)
        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'sonarr:Severance-2010'"
        ).fetchall()
        assert len(rows) == 1

    def test_sonarr_missing_tmdb_id_is_not_matched_by_title(self, conn, monkeypatch):
        """A show removed from Sonarr is not the other show of the same name."""
        mock_sonarr = MagicMock()
        mock_sonarr.get_series.return_value = [
            {"tmdbId": 20, "title": "Severance", "statistics": {"episodeFileCount": 5}},
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: mock_sonarr,
        )

        completed = [
            {
                "dl_id": "sonarr:Severance-removed",
                "title": "Severance",
                "media_type": "series",
                "poster_url": "",
                "tmdb_id": 10,
            }
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute(
            "SELECT dl_id FROM recent_downloads WHERE dl_id = 'sonarr:Severance-removed'"
        ).fetchall()
        assert rows == []

    def test_logs_warning_on_title_only_fallback(self, conn, monkeypatch, caplog):
        """No ``tmdb_id`` on the completed item triggers a WARNING about the title fallback."""
        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = [{"title": "Dune", "hasFile": True}]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {
                "dl_id": "radarr:Dune",
                "title": "Dune",
                "media_type": "movie",
                "poster_url": "",
                # Note: no tmdb_id — fallback path.
            }
        ]
        with caplog.at_level("WARNING", logger="mediaman"):
            record_verified_completions(conn, completed, SECRET_KEY)
        # Item still records (the fallback works) but a warning is logged
        # so operators are aware disambiguation may have failed.
        assert any(
            "title-only match" in r.message and "radarr:Dune" in r.message for r in caplog.records
        )


class TestDetectCompletedTmdbId:
    def test_propagates_tmdb_id_from_previous_snapshot(self):
        previous = {
            "radarr:Dune": {
                "id": "radarr:Dune",
                "title": "Dune",
                "kind": "movie",
                "poster_url": "",
                "tmdb_id": 438631,
            }
        }
        result = detect_completed(previous, {})
        assert result[0]["tmdb_id"] == 438631

    def test_omits_tmdb_id_when_absent(self):
        """When the snapshot had no ``tmdb_id``, the CompletedItem doesn't fabricate one."""
        previous = {
            "radarr:Dune": {
                "id": "radarr:Dune",
                "title": "Dune",
                "kind": "movie",
                "poster_url": "",
            }
        }
        result = detect_completed(previous, {})
        assert "tmdb_id" not in result[0]


class TestSeriesWithOtherEpisodesAlreadyOnDisk:
    """A grab that failed also leaves the queue; files of other episodes do not make it done."""

    def _vanish(self, conn, monkeypatch, *, second_episode_has_file):
        sonarr = MagicMock()
        sonarr.get_series.return_value = [
            {"id": 3, "tmdbId": 5, "title": "Show", "statistics": {"episodeFileCount": 10}}
        ]
        sonarr.get_episodes.return_value = [
            {"seasonNumber": 1, "episodeNumber": 1, "hasFile": True},
            {"seasonNumber": 1, "episodeNumber": 2, "hasFile": second_episode_has_file},
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db", lambda *a, **kw: sonarr
        )
        previous = {
            "sonarr:Show": {
                "title": "Show",
                "kind": "series",
                "poster_url": "",
                "tmdb_id": 5,
                "episodes": [{"label": "S01E02", "title": "Two"}],
            }
        }
        record_verified_completions(conn, detect_completed(previous, {}), SECRET_KEY)
        return [r[0] for r in conn.execute("SELECT dl_id FROM recent_downloads")]

    def test_a_failed_grab_is_not_recorded(self, conn, monkeypatch):
        assert self._vanish(conn, monkeypatch, second_episode_has_file=False) == []

    def test_an_imported_episode_is_recorded(self, conn, monkeypatch):
        assert self._vanish(conn, monkeypatch, second_episode_has_file=True) == ["sonarr:Show"]


@pytest.mark.parametrize(("days", "recorded"), [(-90, []), (1, ["sonarr:Show"])])
def test_an_episode_counts_only_by_a_file_added_since_it_was_queued(
    conn, monkeypatch, days, recorded
):
    queued = datetime(2026, 5, 1, 12, tzinfo=UTC)
    before = {"sonarr:Show": {"title": "Show", "kind": "series", "episodes": [{"label": "S01E02"}]}}
    carry_queued_since({}, before, queued)
    sonarr = MagicMock()
    sonarr.get_series.return_value = [
        {"id": 3, "title": "Show", "statistics": {"episodeFileCount": 2}}
    ]
    sonarr.get_episodes.return_value = [
        {"seasonNumber": 1, "episodeNumber": n, "hasFile": True, "episodeFileId": 100 + n}
        for n in (1, 2)
    ]
    sonarr.get_episode_files.return_value = [
        {"id": 101, "dateAdded": (queued + timedelta(days=1)).isoformat()},
        {"id": 102, "dateAdded": (queued + timedelta(days=days)).isoformat()},
    ]
    monkeypatch.setattr("mediaman.domain.acquisition.build.build_sonarr_from_db", lambda *a: sonarr)

    record_verified_completions(conn, detect_completed(before, {}), "secret")

    rows = conn.execute("SELECT dl_id FROM recent_downloads")
    assert [r["dl_id"] for r in rows] == recorded


class TestACompletionWhoseCheckGotNoAnswer:
    START = datetime(2026, 5, 1, 12, tzinfo=UTC)
    ITEM = {"dl_id": "radarr:Dune", "title": "Dune", "media_type": "movie", "poster_url": ""}

    @pytest.fixture
    def radarr(self, monkeypatch):
        radarr = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db", lambda *a: radarr
        )
        return radarr

    def _call(self, conn, monkeypatch, after, completed=()):
        monkeypatch.setattr(
            "mediaman.domain.acquisition.completion._verification.now_utc",
            lambda: self.START + after,
        )
        record_verified_completions(conn, list(completed), SECRET_KEY)
        return [r["dl_id"] for r in conn.execute("SELECT dl_id FROM recent_downloads")]

    @pytest.mark.parametrize(("has_file", "recorded"), [(True, ["radarr:Dune"]), (False, [])])
    def test_it_is_checked_again_and_recorded_only_if_the_file_is_there(
        self, conn, monkeypatch, radarr, has_file, recorded
    ):
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        assert self._call(conn, monkeypatch, timedelta(), [self.ITEM]) == []
        radarr.get_movies.side_effect = None
        radarr.get_movies.return_value = [{"title": "Dune", "hasFile": has_file}]

        assert self._call(conn, monkeypatch, timedelta(minutes=2)) == recorded

        radarr.get_movies.reset_mock()
        self._call(conn, monkeypatch, timedelta(minutes=4))
        radarr.get_movies.assert_not_called()

    def test_it_is_not_asked_about_at_every_poll_and_is_given_up_after_an_hour(
        self, conn, monkeypatch, radarr
    ):
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        self._call(conn, monkeypatch, timedelta(), [self.ITEM])
        self._call(conn, monkeypatch, timedelta(seconds=2))
        assert radarr.get_movies.call_count == 1

        self._call(conn, monkeypatch, timedelta(minutes=61))
        radarr.get_movies.side_effect = None
        radarr.get_movies.return_value = [{"title": "Dune", "hasFile": True}]
        assert self._call(conn, monkeypatch, timedelta(minutes=63)) == []

    def test_a_silent_service_is_asked_once_for_all_that_wait(self, conn, monkeypatch, radarr):
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        waiting = [{**self.ITEM, "dl_id": f"radarr:{n}"} for n in range(3)]
        self._call(conn, monkeypatch, timedelta(), waiting)
        radarr.get_movies.reset_mock()

        self._call(conn, monkeypatch, timedelta(minutes=2))

        assert radarr.get_movies.call_count == 1


class TestAFilmThatAlreadyHadAFile:
    QUEUED = datetime(2026, 5, 1, 12, tzinfo=UTC)

    def _vanish(self, conn, monkeypatch, *, file_added):
        """A film seen queued on two polls a minute apart is gone at the third."""
        first = {"radarr:Dune": {"title": "Dune", "kind": "movie", "tmdb_id": 42}}
        carry_queued_since({}, first, self.QUEUED)
        second = {"radarr:Dune": {"title": "Dune", "kind": "movie", "tmdb_id": 42}}
        carry_queued_since(first, second, self.QUEUED + timedelta(minutes=1))
        radarr = MagicMock()
        radarr.get_movies.return_value = [
            {
                "tmdbId": 42,
                "title": "Dune",
                "hasFile": True,
                "movieFile": {"dateAdded": file_added.isoformat()},
            }
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db", lambda *a: radarr
        )
        record_verified_completions(conn, detect_completed(second, {}), "secret")
        return [r["dl_id"] for r in conn.execute("SELECT dl_id FROM recent_downloads")]

    def test_a_failed_upgrade_is_not_recorded(self, conn, monkeypatch):
        added = self.QUEUED - timedelta(days=90)
        assert self._vanish(conn, monkeypatch, file_added=added) == []

    def test_a_file_dated_while_its_download_was_still_queued_is_recorded(self, conn, monkeypatch):
        added = self.QUEUED + timedelta(seconds=30)
        assert self._vanish(conn, monkeypatch, file_added=added) == ["radarr:Dune"]


class TestBatchInsertCompletionsExceptNarrowing:
    """_batch_insert_completions catches only sqlite3.Error, not broad Exception."""

    def test_sqlite_error_is_caught_and_logged(self, caplog):
        """A sqlite3.Error during executemany is caught — insertion failure is non-fatal."""
        # Use a plain MagicMock — _batch_insert_completions only calls
        # conn.executemany and conn.commit, so a real sqlite3.Connection is
        # not required here.
        mock_conn = MagicMock(spec=sqlite3.Connection)
        mock_conn.executemany.side_effect = sqlite3.OperationalError("disk full")

        with caplog.at_level("WARNING", logger="mediaman"):
            # Must not raise
            _batch_insert_completions(mock_conn, [("radarr:X", "Film", "movie", "")])

        assert any("Failed to record" in r.message for r in caplog.records)

    def test_unexpected_exception_propagates(self):
        """A non-sqlite3 error (programming mistake) is NOT swallowed."""
        mock_conn = MagicMock(spec=sqlite3.Connection)
        mock_conn.executemany.side_effect = TypeError("tuple shape wrong")

        with pytest.raises(TypeError, match="tuple shape wrong"):
            _batch_insert_completions(mock_conn, [("radarr:X", "Film", "movie", "")])


class TestRecordVerifiedCompletionsExceptNarrowing:
    """record_verified_completions catches only network/arr errors, not broad Exception."""

    def test_safe_http_error_is_caught(self, conn, monkeypatch):
        """SafeHTTPError from the arr client is caught — item is skipped, not raised."""
        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = SafeHTTPError(503, "gateway error", "http://arr/")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {"dl_id": "radarr:Dune", "title": "Dune", "media_type": "movie", "poster_url": ""}
        ]
        # Must not raise
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute("SELECT dl_id FROM recent_downloads").fetchall()
        assert len(rows) == 0

    def test_arr_error_is_caught(self, conn, monkeypatch):
        """ArrError from the arr client is caught — item is skipped, not raised."""
        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = ArrError("upstream error")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {"dl_id": "radarr:Dune", "title": "Dune", "media_type": "movie", "poster_url": ""}
        ]
        record_verified_completions(conn, completed, SECRET_KEY)

        rows = conn.execute("SELECT dl_id FROM recent_downloads").fetchall()
        assert len(rows) == 0

    def test_unexpected_exception_propagates(self, conn, monkeypatch):
        """A non-network/arr error (e.g. RuntimeError) propagates — it is not swallowed."""
        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = RuntimeError("unexpected bug")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )

        completed = [
            {"dl_id": "radarr:Dune", "title": "Dune", "media_type": "movie", "poster_url": ""}
        ]
        with pytest.raises(RuntimeError, match="unexpected bug"):
            record_verified_completions(conn, completed, SECRET_KEY)


class TestFetchAndSyncPosterExceptNarrowing:
    """fetch_and_sync_recent_downloads poster-fetch and poster-backfill except narrowing."""

    def test_poster_fetch_arr_error_is_caught(self, conn, monkeypatch):
        """ArrError during poster-map fetch is caught — item still appears without a poster."""
        insert_recent_download(conn, dl_id="radarr:Dune", title="Dune", media_type="movie")

        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = ArrError("radarr down")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: None,
        )

        result = fetch_and_sync_recent_downloads(
            conn, active_ids=set(), active_titles=set(), secret_key=SECRET_KEY
        )
        assert len(result) == 1
        assert result[0]["poster_url"] == ""

    def test_poster_fetch_unexpected_error_propagates(self, conn, monkeypatch):
        """A non-arr error during poster-map fetch propagates — it is not swallowed."""
        insert_recent_download(conn, dl_id="radarr:Dune", title="Dune", media_type="movie")

        mock_radarr = MagicMock()
        mock_radarr.get_movies.side_effect = RuntimeError("unexpected bug")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: None,
        )

        with pytest.raises(RuntimeError, match="unexpected bug"):
            fetch_and_sync_recent_downloads(
                conn, active_ids=set(), active_titles=set(), secret_key=SECRET_KEY
            )

    def test_poster_backfill_sqlite_error_is_caught(self, conn, monkeypatch, tmp_path):
        """sqlite3.Error during the poster-backfill UPDATE is caught — row still returned.

        Uses a Python subclass of sqlite3.Connection to intercept execute()
        without patching the immutable C type.
        """
        # Use a fresh DB backed by the same file so we can create a subclassed
        # connection that wraps it.
        db_path = str(tmp_path / "sub.db")
        from mediaman.platform.db import init_db as _init_db

        real_conn = _init_db(db_path)
        insert_recent_download(real_conn, dl_id="radarr:Dune", title="Dune", media_type="movie")
        real_conn.close()

        class _FailUpdateConn(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):  # type: ignore[override]
                if sql.strip().upper().startswith("UPDATE"):
                    raise sqlite3.OperationalError("disk full")
                return super().execute(sql, *args, **kwargs)

        subconn = sqlite3.connect(db_path, factory=_FailUpdateConn)
        subconn.row_factory = sqlite3.Row

        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = [
            {
                "title": "Dune",
                "images": [{"coverType": "poster", "remoteUrl": "http://img/dune.jpg"}],
            }
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: None,
        )

        try:
            # Must not raise — poster backfill is best-effort
            result = fetch_and_sync_recent_downloads(
                subconn, active_ids=set(), active_titles=set(), secret_key=SECRET_KEY
            )
            assert len(result) == 1
        finally:
            subconn.close()

    def test_poster_backfill_unexpected_error_propagates(self, conn, monkeypatch, tmp_path):
        """A non-sqlite3 error during poster-backfill UPDATE propagates."""
        db_path = str(tmp_path / "sub.db")
        from mediaman.platform.db import init_db as _init_db

        real_conn = _init_db(db_path)
        insert_recent_download(real_conn, dl_id="radarr:Dune", title="Dune", media_type="movie")
        real_conn.close()

        class _FailUpdateConn(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):  # type: ignore[override]
                if sql.strip().upper().startswith("UPDATE"):
                    raise RuntimeError("filesystem gone")
                return super().execute(sql, *args, **kwargs)

        subconn = sqlite3.connect(db_path, factory=_FailUpdateConn)
        subconn.row_factory = sqlite3.Row

        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = [
            {
                "title": "Dune",
                "images": [{"coverType": "poster", "remoteUrl": "http://img/dune.jpg"}],
            }
        ]
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_radarr_from_db",
            lambda *a, **kw: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.build.build_sonarr_from_db",
            lambda *a, **kw: None,
        )

        try:
            with pytest.raises(RuntimeError, match="filesystem gone"):
                fetch_and_sync_recent_downloads(
                    subconn, active_ids=set(), active_titles=set(), secret_key=SECRET_KEY
                )
        finally:
            subconn.close()
