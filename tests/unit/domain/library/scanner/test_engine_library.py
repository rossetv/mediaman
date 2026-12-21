"""Tests for show-level keep rules, per-library orphan guard, and unknown library types."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from xml.etree.ElementTree import ParseError

import pytest
import requests
from plexapi.exceptions import PlexApiException

from mediaman.domain.library.scanner import engine as engine_module
from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
from tests.helpers.factories import insert_kept_show, insert_media_item, insert_scheduled_action
from tests.helpers.plex_library import PlexLibrary


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def mock_plex():
    client = PlexLibrary()
    client.get_movie_items.return_value = []
    client.get_show_seasons.return_value = []
    client.get_watch_history.return_value = []
    client.get_season_watch_history.return_value = []
    return client


class TestShowLevelKeep:
    """Tests for show-level keep rules via kept_shows table."""

    def test_show_rating_key_stored_during_tv_scan(self, conn, mock_plex, freezer):
        now = datetime.now(UTC)
        mock_plex.get_show_seasons.return_value = [
            {
                "plex_rating_key": "600",
                "title": "Test Show",
                "show_title": "Test Show",
                "season_number": 1,
                "added_at": now - timedelta(days=5),
                "file_path": "/media/tv/Test Show/Season 01",
                "file_size_bytes": 5_000_000_000,
                "poster_path": "/library/metadata/600/thumb/1",
                "episode_count": 10,
                "show_rating_key": "599",
            }
        ]

        engine = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["2"],
            library_types={"2": "show"},
            secret_key="test-key",
        )
        engine.run_scan()

        row = conn.execute("SELECT show_rating_key FROM media_items WHERE id='600'").fetchone()
        assert row is not None
        assert row["show_rating_key"] == "599"

    def test_an_expired_show_snooze_is_cleaned_up_by_the_scan(self, conn, mock_plex, freezer):
        now = datetime.now(UTC)
        past = (now - timedelta(days=1)).isoformat()
        insert_kept_show(
            conn, show_rating_key="599", show_title="Test Show", action="snoozed", execute_at=past
        )

        mock_plex.get_show_seasons.return_value = [
            {
                "plex_rating_key": "600",
                "title": "Test Show",
                "show_title": "Test Show",
                "season_number": 1,
                "added_at": now - timedelta(days=90),
                "file_path": "/media/tv/Test Show/Season 01",
                "file_size_bytes": 5_000_000_000,
                "poster_path": None,
                "episode_count": 10,
                "show_rating_key": "599",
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
        engine.run_scan()

        # Expired row should be cleaned up
        row = conn.execute("SELECT * FROM kept_shows WHERE show_rating_key='599'").fetchone()
        assert row is None


class TestPerLibraryOrphanGuard:
    """Orphan-removal numerical safeguards must evaluate
    each library independently. A library that returns 0 items must not
    be wiped just because a sibling library returned 1000.
    """

    def _populate_items(self, conn, lib_id, n):
        for i in range(n):
            insert_media_item(
                conn,
                id=f"item-{lib_id}-{i}",
                title=f"t-{i}",
                plex_library_id=lib_id,
                plex_rating_key=f"item-{lib_id}-{i}",
                added_at="2026-01-01",
                file_path=f"/media/{i}",
                file_size_bytes=1,
            )

    def test_empty_library_does_not_wipe_when_sibling_full(
        self,
        conn,
        mock_plex,
        caplog,
        freezer,
    ):
        """Library 7 had 50 items, library 8 had 0 returned by Plex,
        library 9 returned 1000. Pre-fix the union (1000+0=1000 > 0.10
        of 50+1000=1050 = 105) passed, so library 8's 50 items were
        wiped. Per-library evaluation must protect them.
        """
        self._populate_items(conn, 7, 50)
        self._populate_items(conn, 8, 50)

        def get_movies(lib_id):
            if lib_id == "7":
                return [
                    {
                        "plex_rating_key": f"item-7-{i}",
                        "title": f"t-{i}",
                        "added_at": datetime.now(UTC) - timedelta(days=5),
                        "file_path": f"/media/{i}",
                        "file_size_bytes": 1,
                        "poster_path": None,
                    }
                    for i in range(50)
                ]
            if lib_id == "8":
                return []  # auth hiccup — should be skipped/preserved
            if lib_id == "9":
                return [
                    {
                        "plex_rating_key": f"new-9-{i}",
                        "title": f"new-{i}",
                        "added_at": datetime.now(UTC) - timedelta(days=5),
                        "file_path": f"/media/new-{i}",
                        "file_size_bytes": 1,
                        "poster_path": None,
                    }
                    for i in range(1000)
                ]
            return []

        mock_plex.get_movie_items.side_effect = get_movies

        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["7", "8", "9"],
                library_types={"7": "movie", "8": "movie", "9": "movie"},
                secret_key="k",
            )
            with caplog.at_level("WARNING", logger="mediaman"):
                engine.run_scan()

        assert (
            conn.execute("SELECT COUNT(*) FROM media_items WHERE plex_library_id=8").fetchone()[0]
            == 50
        )
        msgs = " ".join(r.getMessage() for r in caplog.records)
        assert "below_min_items" in msgs


class TestOrphanGuardTwoScanConfirmation:
    """A suspicious item-count drop is no longer refused forever. The first
    such scan records the library as pending and skips; a second consecutive
    suspicious scan confirms the drop is real and prunes. This lets a
    legitimately shrunk library (last show deleted) reconcile, while a one-off
    Plex glitch still gets absorbed.
    """

    def _populate_items(self, conn, lib_id, n):
        for i in range(n):
            insert_media_item(
                conn,
                id=f"item-{lib_id}-{i}",
                title=f"t-{i}",
                plex_library_id=lib_id,
                plex_rating_key=f"item-{lib_id}-{i}",
                added_at="2026-01-01",
                file_path=f"/media/{i}",
                file_size_bytes=1,
            )

    def _plex_movies(self, lib_id, n):
        return [
            {
                "plex_rating_key": f"item-{lib_id}-{i}",
                "title": f"t-{i}",
                "added_at": datetime.now(UTC) - timedelta(days=5),
                "file_path": f"/media/{i}",
                "file_size_bytes": 1,
                "poster_path": None,
            }
            for i in range(n)
        ]

    def _make_engine(self, conn, mock_plex):
        return ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["2"],
            library_types={"2": "movie"},
            secret_key="k",
        )

    def _count_lib2(self, conn):
        return conn.execute("SELECT COUNT(*) FROM media_items WHERE plex_library_id=2").fetchone()[
            0
        ]

    def test_first_suspicious_scan_preserves_items(self, conn, mock_plex, caplog, freezer):
        self._populate_items(conn, 2, 10)
        mock_plex.get_movie_items.return_value = []  # Plex returns nothing

        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
            caplog.at_level("WARNING", logger="mediaman"),
        ):
            self._make_engine(conn, mock_plex).run_scan()

        assert self._count_lib2(conn) == 10
        msgs = " ".join(r.getMessage() for r in caplog.records)
        assert "below_min_items" in msgs
        assert "awaiting a confirming second scan" in msgs

    def test_second_consecutive_suspicious_scan_prunes(self, conn, mock_plex, caplog, freezer):
        self._populate_items(conn, 2, 10)
        mock_plex.get_movie_items.return_value = []

        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
            caplog.at_level("WARNING", logger="mediaman"),
        ):
            self._make_engine(conn, mock_plex).run_scan()  # first: pending
            assert self._count_lib2(conn) == 10
            self._make_engine(conn, mock_plex).run_scan()  # second: confirm + prune

        assert self._count_lib2(conn) == 0
        msgs = " ".join(r.getMessage() for r in caplog.records)
        assert "engine.orphan_guard.confirm" in msgs

    def test_recovery_scan_resets_pending(self, conn, mock_plex, freezer):
        """A glitch (empty) followed by a healthy scan must reset the pending
        marker, so a later glitch starts the two-scan cycle afresh rather than
        immediately pruning."""
        self._populate_items(conn, 2, 10)

        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
        ):
            mock_plex.get_movie_items.return_value = []  # glitch
            self._make_engine(conn, mock_plex).run_scan()  # first suspicious → pending
            assert self._count_lib2(conn) == 10

            mock_plex.get_movie_items.return_value = self._plex_movies(2, 10)  # recovered
            self._make_engine(conn, mock_plex).run_scan()  # healthy → clears pending
            assert self._count_lib2(conn) == 10

            mock_plex.get_movie_items.return_value = []  # glitch again
            self._make_engine(conn, mock_plex).run_scan()  # first-after-reset → skip

        # The lone post-recovery glitch must not have pruned anything.
        assert self._count_lib2(conn) == 10


class TestOrphanGuardPerLibraryConfirmation:
    """Confirmation is PER LIBRARY. ``remove_orphans`` must only prune a
    library on a suspicious scan if THAT specific library was already pending
    from the previous run (a second consecutive suspicious look at it). A
    library that is merely *part of* a larger previously-pending set, but is
    seeing its own first suspicious scan, must be deferred — not pruned.
    """

    def _populate(self, conn, lib_id, n):
        for i in range(n):
            insert_media_item(
                conn,
                id=f"item-{lib_id}-{i}",
                title=f"t-{i}",
                plex_library_id=lib_id,
                plex_rating_key=f"item-{lib_id}-{i}",
                added_at="2026-01-01",
                file_path=f"/media/{lib_id}/{i}",
                file_size_bytes=1,
            )

    def _count(self, conn, lib_id):
        return conn.execute(
            "SELECT COUNT(*) FROM media_items WHERE plex_library_id=?", (lib_id,)
        ).fetchone()[0]

    def test_suspicious_scan_of_lib_not_yet_pending_defers_not_prunes(self, conn):
        """Pending = {1, 2}; this run scans only library 1, suspiciously.
        Library 1 was NOT individually pending (only 2 was, and 1 arrived
        via a larger set in a prior run that no longer holds), so its first
        confirming look must defer — items preserved — and library 1 becomes
        pending. The old subset logic wrongly pruned here.
        """
        from mediaman.domain.library.scanner.phases.delete import (
            _get_pending_guard_libs,
            _set_pending_guard_libs,
            remove_orphans,
        )

        self._populate(conn, 1, 10)
        # Seed library 2 as the only genuinely-pending library.
        _set_pending_guard_libs(conn, {2})
        conn.commit()

        # Suspicious scan of library 1 (Plex returned nothing).
        removed = remove_orphans(conn, seen_keys=set(), scanned_libs={1})

        assert removed == 0
        assert self._count(conn, 1) == 10  # not pruned — deferred
        # Library 1 is now recorded pending alongside the still-pending 2.
        assert _get_pending_guard_libs(conn) == {1, 2}

    def test_second_suspicious_scan_of_already_pending_lib_prunes(self, conn):
        """When the specific library was already pending, a second
        suspicious scan confirms and prunes it.
        """
        from mediaman.domain.library.scanner.phases.delete import (
            _set_pending_guard_libs,
            remove_orphans,
        )

        self._populate(conn, 1, 10)
        _set_pending_guard_libs(conn, {1})  # already pending from a prior run
        conn.commit()

        removed = remove_orphans(conn, seen_keys=set(), scanned_libs={1})

        assert removed == 10
        assert self._count(conn, 1) == 0

    def test_malformed_pending_guard_setting_is_read_safely(self, conn):
        from mediaman.domain.library.scanner.phases.delete import _get_pending_guard_libs

        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, 'x')",
            ("orphan_guard_pending", json.dumps([1, "2", "bad", None, {"lib": 3}, True])),
        )
        conn.commit()

        assert _get_pending_guard_libs(conn) == {1, 2}


class TestUnknownLibraryType:
    """A library with no type mapping must be skipped
    loudly, not scanned as 'movie' by default.
    """

    def test_unknown_library_type_is_skipped_with_warning(
        self,
        conn,
        mock_plex,
        caplog,
    ):
        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["1"],
                library_types={},  # no mapping for "1"
                secret_key="k",
            )
            with caplog.at_level("WARNING", logger="mediaman"):
                result = engine.run_scan()

        assert result["scanned"] == 0
        msgs = " ".join(r.getMessage() for r in caplog.records)
        assert "unknown_library_type" in msgs

    def test_music_library_type_is_skipped_with_warning(
        self,
        conn,
        mock_plex,
        caplog,
    ):
        with (
            patch("mediaman.domain.library.scanner.engine._send_newsletter"),
            patch("mediaman.domain.library.scanner.engine._drop_adult_picks"),
        ):
            engine = ScanEngine(
                conn=conn,
                plex_client=mock_plex,
                library_ids=["3"],
                library_types={"3": "music"},
                secret_key="k",
            )
            with caplog.at_level("WARNING", logger="mediaman"):
                result = engine.run_scan()

        assert result["scanned"] == 0
        msgs = " ".join(r.getMessage() for r in caplog.records)
        assert "unsupported_library_type" in msgs


class TestSyncWithOneBadLibrary:
    @pytest.mark.parametrize(
        "error",
        [
            SafeHTTPError(status_code=200, body_snippet="too large", url="http://plex"),
            ValueError("invalid literal"),
            ParseError("no element found"),
        ],
        ids=["too_large", "bad_value", "bad_xml"],
    )
    def test_the_other_libraries_still_sync(self, conn, mock_plex, error):
        def movies(library_id):
            if library_id == "1":
                raise error
            return [
                {
                    "plex_rating_key": "20",
                    "title": "Film",
                    "added_at": datetime(2020, 1, 1, tzinfo=UTC),
                    "file_path": "/media/film.mkv",
                    "file_size_bytes": 1,
                }
            ]

        insert_media_item(conn, id="10", plex_rating_key="10", plex_library_id=1)
        conn.commit()
        mock_plex.get_movie_items.side_effect = movies

        summary = ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1", "2"],
            library_types={"1": "movie", "2": "movie"},
            secret_key="test-key",
        ).sync_library()

        assert summary["errors"] == 1
        assert {r[0] for r in conn.execute("SELECT id FROM media_items")} == {"10", "20"}


class TestScanWithOneBadLibrary:
    @pytest.fixture(autouse=True)
    def _no_followups(self, monkeypatch):
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._drop_adult_picks", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._send_newsletter", lambda **k: None
        )

    @staticmethod
    def _item(key, path):
        return {
            "plex_rating_key": key,
            "title": key,
            "added_at": datetime(2020, 1, 1, tzinfo=UTC),
            "file_path": str(path),
            "file_size_bytes": 4,
            "tracked_files": [{"path": str(path), "size": 4}],
        }

    def _scan(self, conn, mock_plex, listed, error=None):
        """Scan libraries 1, which answers with *error*, and 2, which lists *listed*."""

        def movies(library_id):
            if library_id == "1":
                raise error or PlexApiException("(500) internal_server_error")
            return listed

        mock_plex.get_movie_items.side_effect = movies
        return ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1", "2"],
            library_types={"1": "movie", "2": "movie"},
            secret_key="test-key",
        ).run_scan()

    @pytest.mark.parametrize(
        "error",
        [
            SafeHTTPError(status_code=502, body_snippet="bad gateway", url="http://plex"),
            PlexApiException("(500) internal_server_error"),
            requests.ConnectionError("refused"),
            ParseError("no element found"),
        ],
        ids=["safe_http", "plexapi", "connection", "bad_xml"],
    )
    def test_the_other_libraries_are_scanned_and_its_own_items_stay(self, conn, mock_plex, error):
        insert_media_item(conn, id="10", plex_rating_key="10", plex_library_id=1)
        conn.commit()

        summary = self._scan(conn, mock_plex, [self._item("20", "/media/film.mkv")], error)

        assert summary["errors"] == 1
        assert {r[0] for r in conn.execute("SELECT id FROM media_items")} == {"10", "20"}


class TestScanWithAnUnreadableLibrary:
    """Library 1 is ticked, but Plex does not list it now, or lists it as another type."""

    @pytest.fixture(autouse=True, params=[{}, {"1": "photo"}], ids=["missing", "unsupported"])
    def _types(self, request, conn, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._drop_adult_picks", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._send_newsletter", lambda **k: None
        )
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) "
            """VALUES ('plex_libraries', '["1", "2"]', '2026')"""
        )
        conn.commit()
        self.types = {**request.param, "2": "movie"}

    def _engine(self, conn, mock_plex, listed=()):
        mock_plex.get_movie_items.side_effect = lambda lib: list(listed) if lib == "2" else []
        return ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["1", "2"],
            library_types=self.types,
            secret_key="test-key",
        )

    def test_the_others_are_scanned_and_it_is_said_to_be_left_out(self, conn, mock_plex, tmp_path):
        insert_media_item(conn, id="10", plex_rating_key="10", plex_library_id=1)
        conn.commit()

        summary = self._engine(
            conn, mock_plex, [TestScanWithOneBadLibrary._item("20", tmp_path / "other.mkv")]
        ).run_scan()

        assert (summary["errors"], list(summary["left_out"])) == (1, ["1"])
        assert {r[0] for r in conn.execute("SELECT id FROM media_items")} == {"10", "20"}

    def test_a_sync_does_not_read_it_as_films(self, conn, mock_plex):
        insert_media_item(conn, id="10", plex_rating_key="10", plex_library_id=1)
        conn.commit()

        summary = self._engine(conn, mock_plex).sync_library()

        assert {call.args for call in mock_plex.get_movie_items.call_args_list} == {("2",)}
        assert summary["errors"] == 1


_HOUR = timedelta(hours=1)


@pytest.mark.usefixtures("prune_gone_libraries")
class TestGoneLibrary:
    """Plex library 1 was removed and made again as 2, the only one ticked."""

    @pytest.fixture(autouse=True)
    def _library(self, conn, tmp_path, monkeypatch, freezer):
        freezer.move_to(datetime(2026, 11, 24, 12, tzinfo=UTC))
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._drop_adult_picks", lambda *a, **k: None
        )
        monkeypatch.setattr(
            "mediaman.domain.library.scanner.engine._send_newsletter", lambda **k: None
        )
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) "
            """VALUES ('plex_libraries', '["2"]', '2026')"""
        )
        self.film = tmp_path / "Film" / "film.mkv"
        insert_media_item(
            conn, id="20", plex_rating_key="20", plex_library_id=2, file_path=str(self.film)
        )
        insert_media_item(
            conn, id="10", plex_rating_key="10", plex_library_id=1, file_path=str(self.film)
        )
        conn.commit()

    def _engine(self, conn, mock_plex, listed, **kwargs):
        mock_plex.get_movie_items.return_value = [TestScanWithOneBadLibrary._item("20", self.film)]
        return ScanEngine(
            conn=conn,
            plex_client=mock_plex,
            library_ids=["2"],
            library_types=dict.fromkeys(listed, "movie"),
            secret_key="test-key",
            **kwargs,
        )

    @staticmethod
    def _ids(conn):
        return {r[0] for r in conn.execute("SELECT id FROM media_items")}

    def test_its_items_go_once_a_run_an_hour_later_finds_it_gone_too(
        self, conn, mock_plex, freezer
    ):
        first = self._engine(conn, mock_plex, ["2"]).run_scan()

        assert first["removed"] == 0
        assert self._ids(conn) == {"10", "20"}

        freezer.tick(_HOUR)
        second = self._engine(conn, mock_plex, ["2"]).run_scan()

        assert second["removed"] == 1
        assert self._ids(conn) == {"20"}

    def test_its_items_go_with_a_sync_an_hour_later_too(self, conn, mock_plex, freezer):
        assert self._engine(conn, mock_plex, ["2"]).sync_library()["removed"] == 0
        freezer.tick(_HOUR)
        assert self._engine(conn, mock_plex, ["2"]).sync_library()["removed"] == 1

        assert self._ids(conn) == {"20"}

    @pytest.mark.parametrize("run", ["sync_library", "run_scan"])
    def test_its_items_stay_however_many_runs_find_it_gone_within_the_hour(
        self, conn, mock_plex, freezer, run
    ):
        for _ in range(3):
            getattr(self._engine(conn, mock_plex, ["2"]), run)()
            freezer.tick(timedelta(minutes=29))

        assert self._ids(conn) == {"10", "20"}

    def test_a_run_begun_within_the_hour_does_not_confirm_it_however_long_it_takes(
        self, conn, mock_plex, freezer
    ):
        self._engine(conn, mock_plex, ["2"]).run_scan()
        freezer.tick(timedelta(minutes=30))
        engine = self._engine(conn, mock_plex, ["2"])
        mock_plex.get_watch_history.side_effect = lambda key: freezer.tick(_HOUR) and []

        engine.run_scan()

        assert self._ids(conn) == {"10", "20"}

    def test_the_hour_begins_when_the_run_that_first_found_it_gone_says_so(
        self, conn, mock_plex, freezer
    ):
        engine = self._engine(conn, mock_plex, ["2"])
        mock_plex.get_watch_history.side_effect = lambda key: freezer.tick(_HOUR) and []
        engine.run_scan()
        mock_plex.get_watch_history.side_effect = None

        self._engine(conn, mock_plex, ["2"]).run_scan()

        assert self._ids(conn) == {"10", "20"}

    @pytest.mark.parametrize(
        "stored",
        [
            "",
            "not json",
            "5",
            "[1]",
            "{}",
            '{"1": 5}',
            '{"x": "2020-01-01"}',
            '{"1": "2099-01-01"}',
        ],
    )
    def test_a_record_that_cannot_be_read_is_a_first_look(self, conn, mock_plex, freezer, stored):
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('gone_libraries', ?, '2026')",
            (stored,),
        )
        conn.commit()

        self._engine(conn, mock_plex, ["2"]).run_scan()
        assert self._ids(conn) == {"10", "20"}

        freezer.tick(_HOUR)
        self._engine(conn, mock_plex, ["2"]).run_scan()
        assert self._ids(conn) == {"20"}

    def test_nobody_can_write_between_the_read_and_the_write_of_when_it_was_found_gone(
        self, conn, db_path, mock_plex, monkeypatch
    ):
        other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
        real, refused = engine_module.fetch_gone_library_ids, []

        def reading(*args):
            try:
                other.execute("DELETE FROM settings WHERE key = 'gone_libraries'")
            except sqlite3.OperationalError as exc:
                refused.append(str(exc))
            return real(*args)

        monkeypatch.setattr(engine_module, "fetch_gone_library_ids", reading)

        self._engine(conn, mock_plex, ["2"]).sync_library()

        assert refused == ["database is locked"]

    def test_one_listed_again_in_between_starts_over(self, conn, mock_plex, freezer):
        for listed in (["2"], ["1", "2"], ["2"]):
            self._engine(conn, mock_plex, listed).run_scan()
            freezer.tick(_HOUR)

        assert self._ids(conn) == {"10", "20"}

    def test_an_empty_list_in_between_is_not_a_run_that_finds_it_gone(
        self, conn, mock_plex, freezer
    ):
        self._engine(conn, mock_plex, ["2"]).run_scan()
        freezer.tick(_HOUR)
        self._engine(conn, mock_plex, []).run_scan()

        assert self._ids(conn) == {"10", "20"}

    def test_an_item_with_a_keep_goes_too(self, conn, mock_plex, freezer):
        insert_scheduled_action(
            conn,
            media_item_id="10",
            action="protected_forever",
            token="tok-10",
            execute_at=None,
            token_used=True,
        )
        conn.commit()

        for _ in range(2):
            self._engine(conn, mock_plex, ["2"]).run_scan()
            freezer.tick(_HOUR)

        assert self._ids(conn) == {"20"}

    def test_a_library_plex_still_lists_keeps_its_hold_though_unticked(
        self, conn, mock_plex, freezer
    ):
        for _ in range(2):
            self._engine(conn, mock_plex, ["1", "2"]).run_scan()
            freezer.tick(_HOUR)

        assert self._ids(conn) == {"10", "20"}

    def test_an_empty_list_of_libraries_prunes_nothing(self, conn, mock_plex):
        engine = self._engine(conn, mock_plex, [])

        engine.run_scan()
        engine.sync_library()

        assert "10" in self._ids(conn)

    def test_a_large_one_goes_only_when_a_run_an_hour_later_finds_it_gone_too(
        self, conn, mock_plex, freezer
    ):
        for n in range(11, 20):
            insert_media_item(conn, id=f"{n}", plex_rating_key=f"{n}", plex_library_id=1)
        conn.commit()

        self._engine(conn, mock_plex, ["2"]).run_scan()
        assert len(self._ids(conn)) == 11

        freezer.tick(_HOUR)
        self._engine(conn, mock_plex, ["2"]).run_scan()
        assert "10" not in self._ids(conn)
