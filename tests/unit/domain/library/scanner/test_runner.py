"""Tests for run_scan_from_db: what it builds the engine from and how it reports libraries left out."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
import requests
from plexapi.exceptions import Unauthorized

from mediaman.domain.library.scanner import runner
from mediaman.domain.setup import plex_server
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.http.url_safety import SSRFRefused
from mediaman.shared.settings_reader import ConfigDecryptError
from tests.helpers.plex_library import PlexLibrary


def _set_setting(conn, key, value):
    str_value = json.dumps(value) if isinstance(value, (dict, list, bool)) else str(value)
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, str_value, now),
    )
    conn.commit()


def _make_plex_mock(libraries: list[dict]) -> PlexLibrary:
    """Return a PlexClient fake whose get_libraries() returns *libraries*."""
    plex = PlexLibrary()
    plex.get_libraries.return_value = libraries
    return plex


def _make_engine_mock() -> MagicMock:
    engine = MagicMock()
    engine.run_scan.return_value = {"scanned": 0}
    return engine


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


def _seed_plex_settings(conn, lib_ids: list[str]):
    """Insert the minimum required Plex settings into the DB."""
    _set_setting(conn, "plex_url", "http://localhost:32400")
    _set_setting(conn, "plex_token", "fake-token")
    _set_setting(conn, "plex_libraries", lib_ids)


class TestEngineBuiltFromSettings:
    def _build(self, conn, libraries, ticked):
        _seed_plex_settings(conn, ticked)
        plex = _make_plex_mock(libraries)
        with (
            patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
            patch(
                "mediaman.domain.library.scanner.engine.ScanEngine",
                return_value=_make_engine_mock(),
            ) as made,
            patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
        ):
            runner.run_scan_from_db(conn, "test-secret")
        return made.call_args.kwargs

    def test_every_ticked_library_is_scanned_however_empty_its_disk(self, conn):
        _set_setting(conn, "disk_thresholds", {"1": {"path": "/", "threshold": 100}})
        libraries = [
            {"id": "1", "title": "Movies", "type": "movie"},
            {"id": "2", "title": "TV", "type": "show"},
        ]
        with patch("shutil.disk_usage") as disk_usage:
            kwargs = self._build(conn, libraries, ["1", "2", "9"])

        disk_usage.assert_not_called()
        assert set(kwargs["library_ids"]) == {"1", "2", "9"}

    def test_a_library_named_anime_holds_anime_whatever_the_case_of_its_name(self, conn):
        _seed_plex_settings(conn, ["1"])
        plex = _make_plex_mock([{"id": "1", "title": "Anime", "type": "show"}])
        plex.get_show_seasons.return_value = [
            {
                "plex_rating_key": "10",
                "title": "Season 1",
                "show_title": "Show",
                "season_number": 1,
                "file_path": "/anime/Show/Season 1",
            }
        ]
        plex.get_season_watch_history.return_value = []
        with (
            patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
            patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
        ):
            runner.run_library_sync(conn, "test-secret")

        assert [r[0] for r in conn.execute("SELECT media_type FROM media_items")] == [
            "anime_season"
        ]

    def test_a_library_left_out_again_after_it_was_scanned_is_told_again(self, conn):
        for left_out in (["1"], ["1", "2"], [], ["2"]):
            runner._audit_left_out(
                conn, "k", dict.fromkeys(left_out, "why"), {"1": "Movies", "2": "TV"}
            )

        told = conn.execute(
            "SELECT media_item_id FROM audit_log WHERE action = 'library_left_out' ORDER BY id"
        )
        assert [row[0] for row in told] == ["_library:1", "_library:2", "_library:2"]

    def test_a_library_left_out_for_another_reason_is_told_again(self, conn):
        for reason in ("one", "one", "two"):
            runner._audit_left_out(conn, "k", {"1": reason}, {"1": "Movies"})

        told = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'library_left_out'")
        assert told.fetchone()[0] == 2

    @pytest.mark.parametrize("stored", ["", "not json", "5", "null", '["1"]'])
    def test_a_record_of_what_was_left_out_that_cannot_be_read_is_none(self, conn, stored):
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ('k', ?, '2026')", (stored,)
        )
        for _ in range(2):
            runner._audit_left_out(conn, "k", {"1": "why"}, {})

        told = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'library_left_out'")
        assert told.fetchone()[0] == 1


class TestPlexSSRFRefusalAtScan:
    """When PlexClient construction is refused by the SSRF guard at
    use-time, the runner must skip the scan rather than crash, and no
    ScanEngine must be built. This is the use-time revalidation safety
    net for a stored URL that has since started resolving to a metadata
    or internal endpoint."""

    def test_run_scan_skips_with_reason_when_plex_url_refused(self, conn):
        """A stored Plex URL whose host has been rebound to an internal
        address must cause the scan to be skipped."""
        _seed_plex_settings(conn, ["1"])

        with (
            patch(
                "mediaman.domain.library.scanner.runner._build_plex",
                side_effect=SSRFRefused("SSRF guard refused plex_url"),
            ),
            patch("mediaman.domain.library.scanner.engine.ScanEngine") as MockEngine,
            patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
        ):
            from mediaman.domain.library.scanner.runner import run_scan_from_db

            result = run_scan_from_db(conn, "test-secret")

        # No engine was built, no scan executed.
        MockEngine.assert_not_called()
        assert result == {"skipped_reason": "Plex couldn’t be reached"}

    def test_run_library_sync_returns_empty_when_plex_url_refused(self, conn):
        """Same use-time guard for the lighter ``run_library_sync`` path."""
        _seed_plex_settings(conn, ["1"])

        with (
            patch(
                "mediaman.domain.library.scanner.runner._build_plex",
                side_effect=SSRFRefused("SSRF guard refused plex_url"),
            ),
            patch("mediaman.domain.library.scanner.engine.ScanEngine") as MockEngine,
            patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
        ):
            from mediaman.domain.library.scanner.runner import run_library_sync

            result = run_library_sync(conn, "test-secret")

        MockEngine.assert_not_called()
        assert result == {}


class TestPlexClientUnbuildable:
    def test_configured_plex_without_client_skips_with_reason(self, conn):
        _seed_plex_settings(conn, ["1"])
        with (
            patch("mediaman.domain.library.scanner.runner._build_plex_client", return_value=None),
            patch("mediaman.domain.library.scanner.engine.ScanEngine") as MockEngine,
        ):
            from mediaman.domain.library.scanner.runner import run_scan_from_db

            result = run_scan_from_db(conn, "test-secret")

        MockEngine.assert_not_called()
        assert result == {"skipped_reason": "Plex couldn’t be reached"}


class TestLibraryPlexDidNotAnswerFor:
    def _scan(self, conn, left_out, ids=("1", "2"), *, listed=None):
        """Scan the ticked libraries *ids*, of which Plex lists *listed*: all, unless given."""
        _seed_plex_settings(conn, list(ids))
        listed = ids if listed is None else listed
        plex = _make_plex_mock(
            [{"id": i, "title": f"Library {i}", "type": "movie"} for i in listed]
        )
        engine = MagicMock()
        engine.run_scan.return_value = {"scanned": 0, "left_out": left_out}
        with (
            patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
            patch("mediaman.domain.library.scanner.engine.ScanEngine", return_value=engine),
            patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
        ):
            return runner.run_scan_from_db(conn, "test-secret")

    @staticmethod
    def _told(conn):
        rows = conn.execute("SELECT detail FROM audit_log WHERE action = 'library_left_out'")
        return [row[0] for row in rows]

    def test_is_told_in_the_history_once_per_change_and_in_how_the_scan_ended(self, conn):
        for _ in range(2):
            summary = self._scan(conn, {"1": "Plex failed to answer for it"})

        note = "Plex library 'Library 1' was not scanned: Plex failed to answer for it"
        assert self._told(conn) == [note]
        assert runner.scan_end(summary) == ("done", note)

        assert runner.scan_end(self._scan(conn, {})) == ("done", None)
        self._scan(conn, {"1": "Plex failed to answer for it"})
        assert len(self._told(conn)) == 2

    def test_a_scan_that_read_none_failed(self, conn):
        summary = self._scan(conn, {"1": "Plex does not list it", "2": "Plex does not list it"})

        assert runner.scan_end(summary) == ("error", runner.SCAN_FAILED_NO_LIBRARY)

    def test_a_scan_of_no_library_did_not_fail(self, conn):
        assert runner.scan_end(self._scan(conn, {}, ids=())) == ("done", None)

    def test_a_scan_whose_ticked_libraries_plex_lists_none_of_failed(self, conn):
        summary = self._scan(conn, {"9": "Plex does not list it"}, ids=("9",), listed=())

        assert runner.scan_end(summary) == ("error", runner.SCAN_FAILED_NO_LIBRARY)


@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (requests.ConnectionError("http://plex?X-Plex-Token=sekret"), "UNREACHABLE"),
        (Unauthorized("(401) unauthorized"), "REFUSED"),
        (SafeHTTPError(401, "", "http://plex"), "REFUSED"),
        (ConfigDecryptError("plex_token", ValueError("bad key")), "SETTINGS"),
    ],
    ids=["unreachable", "plexapi refused", "http refused", "unreadable"],
)
def test_a_scan_that_could_not_use_plex_ends_saying_why(conn, raised, reason):
    said = {
        "UNREACHABLE": runner.SCAN_FAILED_PLEX_UNREACHABLE,
        "REFUSED": runner.SCAN_FAILED_PLEX_REFUSED,
        "SETTINGS": runner.SCAN_FAILED_SETTINGS_UNREADABLE,
    }[reason]
    with patch.object(runner, "_build_plex_client", side_effect=raised):
        summary = runner.run_scan_from_db(conn, "k")

    assert runner.scan_end(summary) == ("error", said)


def test_a_sync_names_what_it_could_not_read_and_counts_what_plex_no_longer_lists(conn):
    _seed_plex_settings(conn, ["1", "9"])
    plex = _make_plex_mock([{"id": "1", "title": "Films", "type": "movie"}])
    plex.get_movie_items.side_effect = requests.ConnectionError
    with (
        patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
        patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
    ):
        result = runner.run_library_sync(conn, "test-secret")

    assert (result["errors"], result["unread"], result["gone"]) == (2, ["Films"], 1)


@pytest.mark.parametrize("says", ["shed-id", None])
def test_neither_sync_nor_scan_reads_a_server_that_is_not_the_noted_one(conn, says):
    _seed_plex_settings(conn, ["1"])
    _set_setting(conn, "setup_plex_server", "attic-id")
    conn.execute("UPDATE settings SET value = 'attic-id' WHERE key = 'setup_plex_server'")
    conn.commit()
    plex = _make_plex_mock([{"id": "1", "title": "Movies", "type": "movie"}])
    plex.server.identity.return_value.machineIdentifier = says
    with (
        patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
        patch("mediaman.domain.library.scanner.engine.ScanEngine") as engine,
        patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
    ):
        synced = runner.run_library_sync(conn, "test-secret")
        scanned = runner.run_scan_from_db(conn, "test-secret")

    engine.assert_not_called()
    assert synced["skipped_reason"] == scanned["skipped_reason"]
    assert "Plex" in scanned["skipped_reason"]


def test_a_scan_goes_by_the_folders_plex_keeps_its_libraries_in_now(conn):
    """The ones setup read may be old; a library Plex names no folder of keeps those it had."""
    _seed_plex_settings(conn, ["1", "2"])
    _set_setting(conn, "setup_plex_locations", {"1": ["/old/films"], "2": ["/data/tv"]})
    plex = _make_plex_mock(
        [
            {"id": "1", "type": "movie", "title": "Films", "folders": ["/new/films"]},
            {"id": "2", "type": "show", "title": "TV"},
            {"id": "3", "type": "movie", "title": "Home", "folders": ["/home"]},
        ]
    )
    seen = []

    def built(**_kwargs):
        [stored] = conn.execute(
            "SELECT value FROM settings WHERE key = 'setup_plex_locations'"
        ).fetchone()
        seen.append(json.loads(stored))
        return _make_engine_mock()

    with (
        patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
        patch("mediaman.domain.library.scanner.engine.ScanEngine", side_effect=built),
        patch.object(runner, "_not_the_known_server", return_value=None),
        patch("mediaman.domain.downloads.notifications.check_download_notifications"),
    ):
        runner.run_scan_from_db(conn, "k" * 64)
        _set_setting(conn, "setup_plex_locations", {"1": ["/old/films"], "2": ["/data/tv"]})
        runner.run_library_sync(conn, "k" * 64)

    assert seen == [{"1": ["/new/films"], "2": ["/data/tv"]}] * 2


@pytest.mark.parametrize(("left", "noted"), [({}, True), ({"1": "why"}, False)])
def test_a_sync_notes_that_plex_answered_only_once_it_read_a_library(conn, left, noted):
    _seed_plex_settings(conn, ["1"])
    engine = _make_engine_mock()
    engine.left_out = left
    engine.sync_library.return_value = {"synced": 0, "errors": 0, "removed": 0}
    plex = _make_plex_mock([{"id": "1", "type": "movie", "title": "Films"}])
    with (
        patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
        patch("mediaman.domain.library.scanner.engine.ScanEngine", return_value=engine),
        patch.object(runner, "_not_the_known_server", return_value=None),
        patch("mediaman.domain.downloads.notifications.check_download_notifications"),
    ):
        runner.run_library_sync(conn, "k" * 64)

    assert (plex_server.last_answered(conn) is not None) is noted
