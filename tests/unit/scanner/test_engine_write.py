"""Tests for scan engine write-phase behaviour (dry_run suppression, added_at resolution)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.db import init_db
from mediaman.scanner import _scan_library, engine, repository
from mediaman.scanner.arr_link import link_arr_ids
from mediaman.scanner.deletions import DeletionExecutor
from mediaman.scanner.engine import ScanEngine
from mediaman.services.infra import SafeHTTPError
from mediaman.services.mail.newsletter import NewsletterConfigError
from tests.helpers.factories import insert_media_item, insert_scheduled_action
from tests.helpers.library_index import library_movies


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


class TestRunScanDryRun:
    """``dry_run`` must skip *every* mutating side-effect of a
    full scan, not just the on-disk rm.
    """

    def _stale_movie(self, key="100", days_old=60):
        now = datetime.now(UTC)
        return {
            "plex_rating_key": key,
            "title": f"Stale Movie {key}",
            "added_at": now - timedelta(days=days_old),
            "file_path": f"/media/movies/Stale {key}",
            "file_size_bytes": 1_000_000_000,
            "poster_path": None,
        }

    def test_dry_run_does_not_write_schedule_deletion(self, conn, mock_plex, freezer):
        """A stale movie that would normally schedule deletion must NOT
        write a ``scheduled_actions`` row when ``dry_run=True``.
        """
        mock_plex.get_movie_items.return_value = [self._stale_movie("100")]
        mock_plex.get_watch_history.return_value = []

        with (
            patch("mediaman.scanner.engine._send_newsletter") as mock_news,
            patch("mediaman.scanner.engine._refresh_recommendations") as mock_recs,
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
                min_age_days=30,
                inactivity_days=30,
                dry_run=True,
            )
            result = engine.run_scan()

        assert result["scheduled"] == 1, "summary still reports the would-be schedule"
        # No scheduled_actions row written.
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM scheduled_actions WHERE action='scheduled_deletion'"
            ).fetchone()[0]
            == 0
        )
        # No audit_log entry from schedule_deletion either.
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action='scheduled_deletion'"
            ).fetchone()[0]
            == 0
        )
        # Newsletter and recommendations refresh must be skipped.
        mock_news.assert_not_called()
        mock_recs.assert_not_called()

    def test_dry_run_does_not_remove_orphans(self, conn, mock_plex, freezer):
        """Pre-existing media_items that are no longer in Plex must NOT
        be deleted in dry_run mode.
        """
        # Seed 50 prior items so the orphan-guard ratio check would
        # otherwise pass once Plex returns nothing.
        for i in range(50):
            insert_media_item(
                conn,
                id=f"orphan-{i}",
                title=f"Title {i}",
                plex_rating_key=f"orphan-{i}",
                added_at="2026-01-01",
                file_path=f"/media/{i}",
                file_size_bytes=1,
            )

        # Plex returns one current item — without the dry_run guard,
        # the other 49 would be eligible for orphan removal.
        mock_plex.get_movie_items.return_value = [self._stale_movie("orphan-0", days_old=5)]
        mock_plex.get_watch_history.return_value = []

        with (
            patch("mediaman.scanner.engine._send_newsletter"),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
                dry_run=True,
            )
            result = engine.run_scan()

        assert result["removed"] == 0
        # Original 50 items still present (the upsert may have updated
        # one row to match the Plex item, but no DELETE ran).
        assert conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0] == 50

    def test_dry_run_does_not_send_newsletter(self, conn, mock_plex):
        """The mailer must not be invoked in dry_run mode."""
        with (
            patch("mediaman.scanner.engine._send_newsletter") as mock_news,
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=[],
                library_types={},
                secret_key="k",
                dry_run=True,
            )
            engine.run_scan()

        mock_news.assert_not_called()

    def test_dry_run_does_not_clean_up_expired_snoozes(self, conn, mock_plex, freezer):
        """An expired snooze must not be deleted in dry_run mode —
        cleanup is a write that ``run_scan`` (via ``execute_deletions``)
        would normally perform but must be suppressed under a true
        preview.
        """
        now = datetime.now(UTC)
        past = (now - timedelta(seconds=1)).isoformat()
        # Seed a media item + expired snooze.
        insert_media_item(
            conn,
            id="m1",
            title="Snoozed",
            plex_rating_key="m1",
            added_at=now,
            file_path="/m1",
            file_size_bytes=0,
        )
        insert_scheduled_action(
            conn, media_item_id="m1", action="snoozed", execute_at=past, token="tok-snz"
        )

        with (
            patch("mediaman.scanner.engine._send_newsletter"),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=[],
                library_types={},
                secret_key="k",
                dry_run=True,
            )
            engine.run_scan()

        # The expired snooze row must still exist.
        row = conn.execute(
            "SELECT id FROM scheduled_actions WHERE media_item_id='m1' AND action='snoozed'"
        ).fetchone()
        assert row is not None


class TestResolveAddedAt:
    """``_resolve_added_at`` must prefer Arr date,
    then Plex ``added_at``, and otherwise fall straight to ``now`` — it must
    NOT consult ``updated_at`` (a metadata-refresh marker), so the eligibility
    clock agrees with the stored ``media_items.added_at``. An unparseable Arr
    date must fall through, not be substituted with ``now()``.
    """

    def test_prefers_added_at_over_updated_at(self, conn, mock_plex, freezer):
        """When Plex ``updated_at`` was reset (e.g. subtitle download)
        but ``added_at`` is from years ago, eligibility must be measured
        against ``added_at``, not the recent metadata-refresh marker.
        """
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=[],
            library_types={},
            secret_key="k",
        )
        old_added = datetime.now(UTC) - timedelta(days=400)
        recent_updated = datetime.now(UTC) - timedelta(hours=1)
        item = {
            "file_path": "/media/movies/Foo",
            "added_at": old_added,
            "updated_at": recent_updated,
        }
        resolved = engine._resolve_added_at(item)
        # Should be old_added (not recent_updated)
        assert abs((resolved - old_added).total_seconds()) < 2

    def test_unparseable_arr_date_falls_through_to_added_at(self, conn, mock_plex, freezer):
        """A bad Arr cache value used to be silently replaced by
        ``datetime.now(UTC)`` and gave the item permanent protection.
        It must now fall through to ``added_at`` so eligibility is
        evaluated normally.
        """
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=[],
            library_types={},
            secret_key="k",
        )
        # Pre-populate the cache so ensure_loaded() is a no-op and
        # never fires Radarr/Sonarr fetches.
        bad_path = "/media/movies/Bar"
        engine._arr_cache._dates = {"media/movies/Bar": "not-a-date"}  # type: ignore[attr-defined]
        engine._arr_cache._loaded = True  # type: ignore[attr-defined]
        old_added = datetime.now(UTC) - timedelta(days=400)
        item = {"file_path": bad_path, "added_at": old_added}
        resolved = engine._resolve_added_at(item)
        assert abs((resolved - old_added).total_seconds()) < 2

    def test_missing_added_at_does_not_fall_back_to_updated_at(self, conn, mock_plex, freezer):
        """With no Arr date and no ``added_at``, ``updated_at`` must be
        ignored entirely and the clock falls straight to ``now`` — so a
        subtitle/poster refresh can never keep an item permanently young, and
        the eligibility clock matches the ``now``-stored ``media_items.added_at``.
        """
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=[],
            library_types={},
            secret_key="k",
        )
        recent_updated = datetime.now(UTC) - timedelta(hours=1)
        item = {
            "file_path": "/media/movies/NoAdded",
            "updated_at": recent_updated,
        }
        resolved = engine._resolve_added_at(item)
        # Falls to now (frozen), NOT to the recent updated_at marker. If
        # updated_at were still wired in, resolved would equal recent_updated.
        assert abs((resolved - datetime.now(UTC)).total_seconds()) < 2
        assert abs((resolved - recent_updated).total_seconds()) > 3000


class TestTheArrDateNeverBringsADeletionForward:
    """A Radarr/Sonarr date counts only when it is later than Plex's: never sooner."""

    def _resolve(
        self, conn, mock_plex, arr_date, plex_added, plex_path="/data/movies/F (2020)/F.mkv"
    ):
        radarr = MagicMock()
        radarr.get_movies.return_value = [
            {
                "path": "/movies/F (2020)",
                "movieFile": {"path": "/movies/F (2020)/F.mkv", "dateAdded": arr_date},
            }
        ]
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=[],
            library_types={},
            secret_key="k",
            radarr_client=radarr,
        )
        item = {"file_path": plex_path, "added_at": plex_added}
        return engine._resolve_added_at(item)

    def test_an_arr_date_older_than_plexs_is_not_taken(self, conn, mock_plex):
        plex_added = datetime(2026, 11, 1, tzinfo=UTC)
        assert self._resolve(conn, mock_plex, "2025-01-01T00:00:00Z", plex_added) == plex_added

    def test_an_arr_date_newer_than_plexs_is_taken(self, conn, mock_plex):
        plex_added = datetime(2025, 1, 1, tzinfo=UTC)
        resolved = self._resolve(conn, mock_plex, "2026-11-01T00:00:00Z", plex_added)
        assert resolved == datetime(2026, 11, 1, tzinfo=UTC)

    def test_without_a_plex_date_the_arr_date_stands(self, conn, mock_plex, freezer):
        resolved = self._resolve(conn, mock_plex, "2025-01-01T00:00:00Z", None)
        assert resolved == datetime(2025, 1, 1, tzinfo=UTC)

    def test_without_a_plex_date_a_date_matched_only_on_the_path_tail_is_not_taken(
        self, conn, mock_plex, freezer
    ):
        plex_path = "/Volumes/HDD14/media/movies/F (2020)/F.mkv"
        resolved = self._resolve(conn, mock_plex, "2020-01-01T00:00:00Z", None, plex_path)
        assert resolved == datetime.now(UTC)


class TestAnUnreachableServiceIsRecorded:
    def _scan(self, conn, plex, radarr):
        with (
            patch("mediaman.scanner.engine._send_newsletter"),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            ScanEngine(
                conn=conn,
                plex_client=plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
                radarr_client=radarr,
            ).run_scan()

    def test_a_scan_records_radarr_down_and_the_next_that_reaches_it_clears_it(
        self, conn, mock_plex
    ):
        from mediaman.scanner.arr_dates import read_unreachable

        down = MagicMock()
        down.get_movies.side_effect = requests.ConnectionError("down")
        self._scan(conn, mock_plex, down)
        assert read_unreachable(conn) == ["Radarr"]

        up = MagicMock()
        up.get_movies.return_value = []
        self._scan(conn, mock_plex, up)
        assert read_unreachable(conn) == []


class TestATitleHeldForItsArrDate:
    """A title held for want of its own Radarr/Sonarr date is named, and only a held one."""

    def _scan(self, conn, plex, radarr):
        now = datetime.now(UTC)
        plex.get_movie_items.return_value = [
            {
                "plex_rating_key": "100",
                "title": "Held Film",
                "added_at": now - timedelta(days=60),
                "file_path": "/media/movies/Held (2020)/F.mkv",
                "file_size_bytes": 1,
                "poster_path": None,
            }
        ]
        with (
            patch("mediaman.scanner.engine._send_newsletter"),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            ScanEngine(
                conn=conn,
                plex_client=plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
                min_age_days=30,
                inactivity_days=30,
                radarr_client=radarr,
            ).run_scan()

    def test_only_a_film_plex_has_is_logged_and_recorded(self, conn, mock_plex, caplog):
        from mediaman.scanner.arr_dates import read_held

        radarr = MagicMock()
        radarr.get_movies.return_value = [
            {"title": "Held Film", "path": "/movies/Held (2020)", "hasFile": False},
            {"title": "Wanted Film", "path": "/movies/Wanted (2026)", "hasFile": False},
        ]
        with caplog.at_level("INFO", logger="mediaman.scanner"):
            self._scan(conn, mock_plex, radarr)

        lines = [r.getMessage() for r in caplog.records if "held from deletion" in r.getMessage()]
        assert len(lines) == 1
        assert "Held Film" in lines[0] and "Wanted Film" not in lines[0]
        assert read_held(conn) == {"Radarr": {"100"}, "Sonarr": set()}

    def test_a_film_radarr_dates_is_not_recorded(self, conn, mock_plex):
        from mediaman.scanner.arr_dates import read_held

        radarr = MagicMock()
        radarr.get_movies.return_value = [
            {
                "path": "/movies/Held (2020)",
                "movieFile": {"path": "/movies/Held (2020)/F.mkv", "dateAdded": "2020-01-01"},
            }
        ]
        self._scan(conn, mock_plex, radarr)
        assert read_held(conn) == {"Radarr": set(), "Sonarr": set()}


class TestArrIdsAndTrackedFiles:
    """The scan stores TMDB/TVDB ids, tracked files and Radarr/Sonarr ids."""

    def _movie(self, tmdb_id=603):
        return {
            "plex_rating_key": "100",
            "title": "The Matrix",
            "added_at": datetime.now(UTC),
            "file_path": "/data/movies/The Matrix (1999)/matrix.mkv",
            "file_size_bytes": 5,
            "poster_path": None,
            "tmdb_id": tmdb_id,
            "tracked_files": [{"path": "/data/movies/The Matrix (1999)/matrix.mkv", "size": 5}],
        }

    def _season(self, rk, folder):
        return {
            "plex_rating_key": rk,
            "title": "Show",
            "show_title": "Show",
            "season_number": 1,
            "added_at": datetime.now(UTC),
            "file_path": folder,
            "file_size_bytes": 5,
            "poster_path": None,
            "episode_count": 1,
            "show_rating_key": "s",
            "is_anime": False,
            "tvdb_id": 121361,
            "tracked_files": [{"path": f"{folder}/S01E01.mkv", "size": 5}],
        }

    def _radarr(self):
        client = MagicMock()
        client.get_movies.return_value = [
            {"id": 7, "tmdbId": 603, "path": "/movies/The Matrix (1999)", "movieFile": None}
        ]
        return client

    def _sonarr(self, conn, seen_in_transaction):
        client = MagicMock()

        def get_series():
            seen_in_transaction.append(conn.in_transaction)
            return [
                {"id": 3, "tvdbId": 121361, "path": "/tv/Show", "seasons": [{"seasonNumber": 1}]}
            ]

        client.get_series.side_effect = get_series
        client.get_episode_files.return_value = []
        return client

    def _scan(self, conn, plex, lib_type, **clients):
        with (
            patch("mediaman.scanner.engine._send_newsletter"),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            ScanEngine(
                conn=conn,
                plex_client=plex,
                library_ids=["1"],
                library_types={"1": lib_type},
                secret_key="k",
                **clients,
            ).run_scan()

    def _row(self, conn, rk):
        return conn.execute(
            "SELECT radarr_id, sonarr_id, tmdb_id, tracked_files FROM media_items WHERE id=?",
            (rk,),
        ).fetchone()

    def test_scan_stores_radarr_id_of_the_matching_movie(self, conn, mock_plex):
        mock_plex.get_movie_items.return_value = [self._movie()]
        radarr = self._radarr()
        self._scan(conn, mock_plex, "movie", radarr_client=radarr)
        assert self._row(conn, "100")["radarr_id"] == 7
        assert radarr.get_movies.call_count == 1

    def test_a_full_scan_keeps_the_link_the_sync_made_by_id(self, conn, mock_plex):
        mock_plex.get_movie_items.return_value = [self._movie()]
        radarr = MagicMock()
        radarr.get_movies.return_value = [{"id": 7, "tmdbId": 603, "path": "/movies/Matrix"}]
        ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="k",
            dry_run=True,
        ).sync_library()
        link_arr_ids(conn, radarr_client=radarr, sonarr_client=None)
        assert self._row(conn, "100")["radarr_id"] == 7
        self._scan(conn, mock_plex, "movie", radarr_client=radarr)
        assert self._row(conn, "100")["radarr_id"] == 7

    def test_a_full_scan_links_no_second_copy_by_id(self, conn, mock_plex):
        insert_media_item(conn, id="200", plex_rating_key="200", plex_library_id=2)
        conn.execute("UPDATE media_items SET tmdb_id = 603 WHERE id = '200'")
        mock_plex.get_movie_items.return_value = [self._movie()]
        radarr = MagicMock()
        radarr.get_movies.return_value = [{"id": 7, "tmdbId": 603, "path": "/movies/Matrix"}]
        self._scan(conn, mock_plex, "movie", radarr_client=radarr)
        assert self._row(conn, "100")["radarr_id"] is None

    def test_radarr_down_keeps_the_stored_radarr_id(self, conn, mock_plex):
        insert_media_item(conn, id="100", plex_rating_key="100", radarr_id=7)
        mock_plex.get_movie_items.return_value = [self._movie(tmdb_id=999)]
        radarr = MagicMock()
        radarr.get_movies.side_effect = requests.ConnectionError("down")
        self._scan(conn, mock_plex, "movie", radarr_client=radarr)
        row = self._row(conn, "100")
        assert row["radarr_id"] == 7
        assert row["tmdb_id"] == 999

    def test_library_sync_without_clients_keeps_arr_ids_and_updates_the_rest(self, conn, mock_plex):
        insert_media_item(
            conn, id="100", plex_rating_key="100", radarr_id=7, sonarr_id=3, file_path="/old"
        )
        mock_plex.get_movie_items.return_value = [self._movie()]
        ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="k",
            dry_run=True,
        ).sync_library()
        row = self._row(conn, "100")
        assert (row["radarr_id"], row["sonarr_id"]) == (7, 3)
        assert row["tmdb_id"] == 603
        assert json.loads(row["tracked_files"]) == self._movie()["tracked_files"]

    def test_a_library_sync_shows_a_new_title_in_the_held_library_index_at_once(
        self, conn, mock_plex
    ):
        assert library_movies(conn) == {}
        mock_plex.get_movie_items.return_value = [self._movie()]

        ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="k",
            dry_run=True,
        ).sync_library()

        assert library_movies(conn) == {603: "movie-100"}

    def test_a_scan_shows_a_new_title_in_the_held_library_index_at_once(self, conn, mock_plex):
        assert library_movies(conn) == {}
        mock_plex.get_movie_items.return_value = [self._movie()]

        self._scan(conn, mock_plex, "movie")

        assert library_movies(conn) == {603: "movie-100"}

    def test_a_scan_that_fails_partway_still_drops_the_held_library_index(self, conn, mock_plex):
        assert library_movies(conn) == {}
        mock_plex.get_movie_items.return_value = [self._movie()]

        with (
            patch.object(ScanEngine, "_record_deletion_outcome", side_effect=RuntimeError("boom")),
            pytest.raises(RuntimeError, match="boom"),
        ):
            self._scan(conn, mock_plex, "movie")

        assert library_movies(conn) == {603: "movie-100"}

    def test_a_library_sync_that_fails_partway_still_drops_the_held_library_index(
        self, conn, mock_plex
    ):
        assert library_movies(conn) == {}
        mock_plex.get_movie_items.return_value = [self._movie()]
        write = ScanEngine._sync_phase_write

        def write_then_fail(engine, *args, **kwargs):
            write(engine, *args, **kwargs)
            raise RuntimeError("boom")

        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="k",
            dry_run=True,
        )
        with (
            patch.object(ScanEngine, "_sync_phase_write", write_then_fail),
            pytest.raises(RuntimeError, match="boom"),
        ):
            engine.sync_library()

        assert library_movies(conn) == {603: "movie-100"}

    @staticmethod
    def _half_write_then_fail(conn):
        """A step that writes a movie into the open transaction and then raises."""

        def step(*args, **kwargs):
            conn.execute(
                "INSERT INTO media_items (id, title, media_type, plex_library_id, "
                "plex_rating_key, added_at, file_path, file_size_bytes, last_scanned_at, "
                "tmdb_id) VALUES ('half', 'Half', 'movie', '1', 'half', "
                "'2026-01-01T00:00:00+00:00', '/x', 1, '2026-01-01T00:00:00+00:00', 777)"
            )
            raise RuntimeError("boom")

        return step

    def _after_the_callers_next_write(self, conn, db_path):
        """What a second connection sees once the caller commits its own next write."""
        conn.execute("UPDATE settings SET value = value WHERE key = 'none'")
        conn.commit()
        other = sqlite3.connect(db_path)
        try:
            return other.execute("SELECT id FROM media_items").fetchall()
        finally:
            other.close()

    def test_a_scan_that_fails_mid_library_leaves_no_half_written_rows(
        self, conn, mock_plex, db_path
    ):
        assert library_movies(conn) == {}
        mock_plex.get_movie_items.return_value = [self._movie()]
        failing = self._half_write_then_fail(conn)

        with (
            patch.object(ScanEngine, "_cleanup_orphans_per_library", failing),
            pytest.raises(RuntimeError, match="boom"),
        ):
            self._scan(conn, mock_plex, "movie")

        assert self._after_the_callers_next_write(conn, db_path) == [("100",)]
        assert library_movies(conn) == {603: "movie-100"}

    def test_a_library_sync_that_fails_mid_library_leaves_no_half_written_rows(
        self, conn, mock_plex, db_path
    ):
        assert library_movies(conn) == {}
        failing = self._half_write_then_fail(conn)
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="k",
            dry_run=True,
        )

        with (
            patch.object(ScanEngine, "_sync_phase_write", failing),
            pytest.raises(RuntimeError, match="boom"),
        ):
            engine.sync_library()

        assert self._after_the_callers_next_write(conn, db_path) == []
        assert library_movies(conn) == {}

    def test_a_failing_rollback_does_not_hide_the_original_error(self, conn, mock_plex):
        failing = self._half_write_then_fail(conn)
        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1"],
            library_types={"1": "movie"},
            secret_key="k",
            dry_run=True,
        )
        broken = MagicMock(wraps=conn)
        broken.rollback.side_effect = sqlite3.OperationalError("disk I/O error")
        engine._conn = broken

        with (
            patch.object(ScanEngine, "_sync_phase_write", failing),
            pytest.raises(RuntimeError, match="boom"),
        ):
            engine.sync_library()

    def test_season_folder_mismatch_gets_no_sonarr_id(self, conn, mock_plex):
        insert_media_item(conn, id="s2", plex_rating_key="s2", media_type="tv_season", sonarr_id=3)
        mock_plex.get_show_seasons.return_value = [
            self._season("s1", "/data/tv/Show/Season 01"),
            self._season("s2", "/data/tv-4k/Show (2011)/Season 01"),
        ]
        in_transaction: list[bool] = []
        self._scan(conn, mock_plex, "show", sonarr_client=self._sonarr(conn, in_transaction))
        assert self._row(conn, "s1")["sonarr_id"] == 3
        assert self._row(conn, "s2")["sonarr_id"] is None
        assert in_transaction == [False], "Sonarr read inside a write transaction"


class TestPostScanFollowupsAreBestEffort:
    @pytest.mark.parametrize(
        "error",
        [
            NewsletterConfigError("mailgun_base_url missing"),
            ValueError("CR/LF in from address"),
            SafeHTTPError(401, "unauthorized", "https://api.mailgun.net/v3/x"),
        ],
        ids=["config", "value", "http"],
    )
    def test_newsletter_failure_does_not_fail_the_scan(self, conn, mock_plex, error):
        with (
            patch("mediaman.scanner.engine._send_newsletter", side_effect=error),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
                min_age_days=30,
                inactivity_days=30,
            )
            result = engine.run_scan()

        assert "scanned" in result

    def test_recommendation_http_failure_does_not_skip_newsletter(self, conn, mock_plex):
        with (
            patch("mediaman.scanner.engine._send_newsletter") as mock_news,
            patch(
                "mediaman.scanner.engine._refresh_recommendations",
                side_effect=SafeHTTPError(500, "boom", "https://api.openai.com/v1/x"),
            ),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
                min_age_days=30,
                inactivity_days=30,
            )
            engine.run_scan()

        mock_news.assert_called_once()


class TestAScanKeepsTheRecordOfADeletionThatFailsMidway:
    """Once the deletion phase has begun a failure rolls nothing back: the file is gone
    from disk and recovery books it only from the record the deletion wrote."""

    @staticmethod
    def _scan(conn, items):
        plex = MagicMock()
        plex.get_movie_items.return_value = items
        plex.get_watch_history.return_value = []
        with (
            patch("mediaman.scanner.engine._send_newsletter"),
            patch("mediaman.scanner.engine._refresh_recommendations"),
        ):
            return ScanEngine(
                conn=conn,
                plex_client=plex,
                library_ids=["1"],
                library_types={"1": "movie"},
                secret_key="k",
            ).run_scan()

    @staticmethod
    def _item(key, path, size):
        return {
            "plex_rating_key": key,
            "title": f"T{key}",
            "added_at": datetime.now(UTC) - timedelta(days=60),
            "file_path": path,
            "file_size_bytes": size,
            "poster_path": None,
            "tmdb_id": 600,
            "tracked_files": [{"path": path, "size": size}],
        }

    def _fail_a_deletion_at(self, conn, tmp_path, monkeypatch, step, plex_lists_it):
        root = tmp_path / "media"
        (root / "Film").mkdir(parents=True)
        (root / "Other").mkdir()
        film = root / "Film" / "film.mkv"
        film.write_bytes(b"data" * 10)
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        others = []
        for i in range(20):
            (root / "Other" / f"{i}.mkv").write_bytes(b"x")
            others.append(self._item(f"x{i}", str(root / "Other" / f"{i}.mkv"), 1))
        movie = self._item("m1", str(film), 40)
        insert_media_item(
            conn,
            id="m1",
            title="Tm1",
            plex_rating_key="m1",
            plex_library_id=1,
            file_path=str(film),
            file_size_bytes=40,
        )
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = 'm1'",
            (json.dumps(movie["tracked_files"]),),
        )
        conn.commit()
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="scheduled_deletion",
            token="t",
            execute_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            token_used=False,
        )
        real = getattr(DeletionExecutor, step)

        def then_fail(executor, *args, **kwargs):
            real(executor, *args, **kwargs)
            raise sqlite3.OperationalError("database or disk is full")

        with (
            patch.object(DeletionExecutor, step, then_fail),
            pytest.raises(sqlite3.OperationalError),
        ):
            self._scan(conn, [movie, *others])
        assert not film.exists()
        # What the manual scan does next on the same connection.
        conn.execute("UPDATE settings SET value = value WHERE key = 'none'")
        conn.commit()
        return [movie, *others] if plex_lists_it else others

    @staticmethod
    def _deleted_audits(conn):
        return conn.execute("SELECT 1 FROM audit_log WHERE action = 'deleted'").fetchall()

    def test_the_removal_record_survives_a_failure_right_after_it_is_written(
        self, conn, tmp_path, monkeypatch
    ):
        items = self._fail_a_deletion_at(conn, tmp_path, monkeypatch, "_record_removal", True)

        row = conn.execute(
            "SELECT removed_files FROM scheduled_actions WHERE media_item_id = 'm1'"
        ).fetchone()
        assert row is not None and row["removed_files"] is not None
        for _ in range(2):
            self._scan(conn, items)
        assert self._deleted_audits(conn)

    def test_the_deleted_booking_survives_a_failure_right_after_the_deletion_settles(
        self, conn, tmp_path, monkeypatch
    ):
        items = self._fail_a_deletion_at(conn, tmp_path, monkeypatch, "_settle", False)

        assert self._deleted_audits(conn)
        for _ in range(2):
            self._scan(conn, items)
        assert self._deleted_audits(conn)


class TestAWriteByAnotherConnection:
    """Someone else writes after the run began to read and before it writes."""

    @staticmethod
    def _engine(conn, mock_plex, types=None):
        mock_plex.get_movie_items.return_value = [
            {
                "plex_rating_key": "1",
                "title": "Film",
                "added_at": datetime(2020, 1, 1, tzinfo=UTC),
                "file_path": "/media/film.mkv",
                "file_size_bytes": 1,
            }
        ]
        return ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=list(types or ["1"]),
            library_types=types or {"1": "movie"},
            secret_key="test-key",
            dry_run=True,
        )

    @staticmethod
    def _interrupt(monkeypatch, db_path, target, outcomes):
        """Have another connection write inside *target*, once it has read the library."""
        module, name = target
        real = getattr(module, name)

        def interrupted(conn, *args, **kwargs):
            conn.execute("SELECT COUNT(*) FROM media_items").fetchone()
            other = sqlite3.connect(db_path, timeout=0)
            try:
                other.execute("INSERT OR REPLACE INTO settings VALUES ('k', 'v', 0, '2026')")
                other.commit()
                outcomes.append("written")
            except sqlite3.OperationalError as exc:
                outcomes.append(str(exc))
            finally:
                other.close()
            return real(conn, *args, **kwargs)

        monkeypatch.setattr(module, name, interrupted)

    @pytest.mark.parametrize("run", ["sync_library", "run_scan"])
    def test_costs_no_item(self, conn, db_path, mock_plex, monkeypatch, run):
        module = engine if run == "sync_library" else _scan_library
        self._interrupt(monkeypatch, db_path, (module, "_phase_upsert_item"), outcomes := [])

        summary = getattr(self._engine(conn, mock_plex), run)()

        assert summary["errors"] == 0
        assert [r[0] for r in conn.execute("SELECT id FROM media_items")] == ["1"]
        assert len(outcomes) == 1

    def test_cannot_change_the_keeps_while_they_are_settled(
        self, conn, db_path, mock_plex, monkeypatch
    ):
        self._interrupt(monkeypatch, db_path, (repository, "carry_film_keeps"), outcomes := [])

        self._engine(conn, mock_plex).run_scan()

        assert outcomes[0] == "database is locked"

    @pytest.mark.parametrize("run", ["sync_library", "run_scan"])
    @pytest.mark.parametrize("carry", ["carry_stranded_keeps", "carry_show_keeps"])
    def test_cannot_change_the_keeps_while_they_are_carried(
        self, conn, db_path, mock_plex, monkeypatch, carry, run
    ):
        self._interrupt(monkeypatch, db_path, (repository, carry), outcomes := [])

        getattr(self._engine(conn, mock_plex, {"1": "show", "2": "show"}), run)()

        assert set(outcomes) == {"database is locked"}
