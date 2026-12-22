"""What a scan and a library sync ask of Radarr and Sonarr, by who is in charge of downloads."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.scanner import runner
from mediaman.platform.db import init_db
from tests.helpers.plex_library import PlexLibrary


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])


@pytest.fixture
def arrs():
    """Radarr and Sonarr builders; each hands back a client that is told apart by its name."""
    with (
        patch.object(runner, "_build_radarr", return_value=MagicMock(name="radarr")) as radarr,
        patch.object(runner, "_build_sonarr", return_value=MagicMock(name="sonarr")) as sonarr,
    ):
        yield radarr, sonarr


def _on(monkeypatch, engine):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])


def _scan(conn):
    """Run a scan whose scan engine is a stand-in; return the arguments it was built with."""
    for key, value in (
        ("plex_url", "http://localhost:32400"),
        ("plex_token", "fake-token"),
        ("plex_libraries", '["1"]'),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
            (key, value, datetime.now(UTC).isoformat()),
        )
    conn.commit()
    plex = PlexLibrary()
    plex.get_libraries.return_value = [{"id": "1", "title": "Movies", "type": "movie"}]
    scan = MagicMock()
    scan.run_scan.return_value = {"scanned": 0}
    with (
        patch("mediaman.domain.library.metadata.plex.PlexClient", return_value=plex),
        patch("mediaman.domain.library.scanner.engine.ScanEngine", return_value=scan) as made,
        patch("mediaman.platform.crypto.decrypt_value", return_value="fake-token"),
        patch.object(runner, "_unmonitor_deleted"),
    ):
        runner.run_scan_from_db(conn, "test-secret")
    return made.call_args.kwargs


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_a_scan_off_or_in_shadow_gives_the_scan_both_arr_clients_and_never_asks_the_engine(
    mode, conn, arrs, monkeypatch
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    kwargs = _scan(conn)
    assert kwargs["radarr_client"] is arrs[0].return_value
    assert kwargs["sonarr_client"] is arrs[1].return_value


@pytest.mark.parametrize("running", ["starting", "running"])
def test_a_scan_with_the_engine_on_builds_no_arr_client(running, conn, arrs, monkeypatch):
    _on(
        monkeypatch,
        FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC)) if running == "running" else None,
    )
    kwargs = _scan(conn)
    assert kwargs["radarr_client"] is None
    assert kwargs["sonarr_client"] is None
    assert not kwargs["unusable_arrs"]
    arrs[0].assert_not_called()
    arrs[1].assert_not_called()


def _tell_deleted(conn):
    with (
        patch.object(runner, "has_pending_unmonitors", return_value=True),
        patch("mediaman.domain.library.scanner.deletions.unmonitor_deleted") as unmonitor,
        patch("mediaman.domain.library.scanner.deletions.rescan_deleted"),
    ):
        runner._unmonitor_deleted(conn, "test-secret")
    return unmonitor


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_tell_the_arrs_of_deletions_and_link_titles(mode, conn, arrs, monkeypatch):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    _tell_deleted(conn).assert_called_once()
    with patch("mediaman.domain.library.scanner.arr_link.link_arr_ids") as link:
        runner._link_arr_ids(conn, "test-secret")
    link.assert_called_once()


@pytest.mark.parametrize("running", ["starting", "running"])
def test_with_the_engine_on_no_arr_is_told_of_deletions_or_linked(running, conn, arrs, monkeypatch):
    _on(
        monkeypatch,
        FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC)) if running == "running" else None,
    )
    _tell_deleted(conn).assert_not_called()
    with patch("mediaman.domain.library.scanner.arr_link.link_arr_ids") as link:
        runner._link_arr_ids(conn, "test-secret")
    link.assert_not_called()
    arrs[0].assert_not_called()
    arrs[1].assert_not_called()
