"""Tests for the Plex fetch phase of the scan engine (run_scan / sync_library)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.platform.db import init_db


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def mock_plex():
    client = MagicMock()
    client.get_movie_items.return_value = []
    client.get_show_seasons.return_value = []
    client.get_watch_history.return_value = []
    client.get_season_watch_history.return_value = []
    return client


class TestScanEngine:
    def test_scan_creates_media_item_record(self, conn, mock_plex, freezer):
        now = datetime.now(UTC)
        mock_plex.get_movie_items.return_value = [
            {
                "plex_rating_key": "200",
                "title": "New Movie",
                "added_at": now - timedelta(days=5),
                "file_path": "/media/movies/New Movie",
                "file_size_bytes": 3_000_000_000,
                "poster_path": "/library/metadata/200/thumb/1",
            }
        ]

        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="test-key",
        )
        engine.run_scan()

        row = conn.execute("SELECT * FROM media_items WHERE id='200'").fetchone()
        assert row is not None
        assert row["title"] == "New Movie"

    def test_scan_returns_summary_counts(self, conn, mock_plex):
        """run_scan returns a dict with the counts of what it stored, removed and failed on."""
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="test-key",
        )
        result = engine.run_scan()
        assert result["scanned"] == 0
        assert result["errors"] == 0
        assert result["removed"] == 0
        assert not {"scheduled", "skipped", "deleted", "reclaimed_bytes"} & result.keys()

    def test_scan_tv_season(self, conn, mock_plex, freezer):
        """A stale TV season is stored and not scheduled for deletion."""
        now = datetime.now(UTC)
        mock_plex.get_show_seasons.return_value = [
            {
                "plex_rating_key": "500",
                "title": "Breaking Bad",
                "show_title": "Breaking Bad",
                "season_number": 1,
                "added_at": now - timedelta(days=90),
                "file_path": "/media/tv/Breaking Bad/Season 01",
                "file_size_bytes": 10_000_000_000,
                "poster_path": "/library/metadata/500/thumb/1",
                "episode_count": 7,
                "show_rating_key": "501",
            }
        ]
        mock_plex.get_season_watch_history.return_value = []

        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["2"],
            library_types={"2": "show"},
            secret_key="test-key",
        )
        result = engine.run_scan()
        assert result["scanned"] == 1
        assert conn.execute("SELECT 1 FROM media_items WHERE id = '500'").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0

    def test_plex_datetime_stored_as_correct_utc(self, conn, mock_plex):
        """Plex datetimes must round-trip to UTC without offset drift.

        The Plex client (`media_meta/plex.py:_to_utc`) now promotes
        plexapi's naive local-time datetimes to tz-aware UTC at the
        boundary, so by the time `engine._resolve_added_at` sees them
        they are already aware. This test verifies the engine stores
        the aware UTC value unchanged (no `.replace(tzinfo=UTC)`
        mislabelling, no double-conversion).
        """
        posix_ts = 1744400000  # 2025-04-11 ~19:33 UTC
        aware_utc = datetime.fromtimestamp(posix_ts, tz=UTC)

        mock_plex.get_movie_items.return_value = [
            {
                "plex_rating_key": "9999",
                "title": "Timezone Test",
                "added_at": aware_utc,
                "file_path": "/media/movies/Timezone Test (2025)",
                "file_size_bytes": 1_500_000_000,
                "poster_path": None,
            }
        ]

        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="test-key",
        )
        engine.sync_library()

        row = conn.execute("SELECT added_at FROM media_items WHERE id='9999'").fetchone()
        stored = datetime.fromisoformat(row["added_at"])
        expected_utc = datetime.fromtimestamp(posix_ts, tz=UTC)

        assert abs((stored - expected_utc).total_seconds()) < 2


class TestSyncWriteIsolation:
    def test_one_bad_item_does_not_stop_the_rest_of_the_sync(self, conn, mock_plex):
        from mediaman.domain.library.scanner.fetch import FetchedLibrary, PlexItemFetch

        def fetch(key, file_path):
            return PlexItemFetch(
                item={
                    "plex_rating_key": key,
                    "title": f"Movie {key}",
                    "added_at": datetime(2024, 1, 1, tzinfo=UTC),
                    "file_path": file_path,
                    "file_size_bytes": 1,
                    "poster_path": "",
                },
                library_id="1",
                media_type="movie",
                watch_history=[],
            )

        # file_path None violates NOT NULL on media_items.
        items = [fetch("1", "/m/a"), fetch("2", None), fetch("3", "/m/c")]
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="test-key",
        )
        summary = {"synced": 0, "errors": 0, "removed": 0}
        engine._sync_phase_write(
            {"1": FetchedLibrary(items=items, skipped_keys=frozenset())}, summary
        )

        ids = {r["id"] for r in conn.execute("SELECT id FROM media_items")}
        assert ids == {"1", "3"}
        assert summary["synced"] == 2
        assert summary["errors"] == 1
        assert not conn.in_transaction

    def test_item_failure_that_ends_the_transaction_counts_as_an_error(self, conn, mock_plex):
        """A fatal SQLite error ends the transaction, so the savepoint is gone."""
        import sqlite3
        from unittest.mock import patch

        from mediaman.domain.library.scanner.fetch import PlexItemFetch

        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="test-key",
        )
        f = PlexItemFetch(
            item={"plex_rating_key": "1"}, library_id="1", media_type="movie", watch_history=[]
        )

        def fatal(*_a, **_k):
            conn.rollback()
            raise sqlite3.OperationalError("disk I/O error")

        with patch("mediaman.domain.library.scanner.engine._phase_upsert_item", side_effect=fatal):
            assert engine._upsert_item_isolated(f) is False
        assert not conn.in_transaction
