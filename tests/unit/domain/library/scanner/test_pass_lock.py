"""A library sync and a scan wait for an eviction pass to end before they touch the library."""

from __future__ import annotations

import contextlib
import threading
from unittest.mock import MagicMock

from mediaman.domain.eviction.run import PASS_LOCK
from mediaman.domain.library.scanner import runner
from mediaman.domain.library.scanner.engine import ScanEngine


class _Stop(Exception):
    pass


def _waits_for_the_pass(start, reached: threading.Event) -> None:
    with PASS_LOCK:
        worker = threading.Thread(target=start, daemon=True)
        worker.start()
        assert not reached.wait(0.3)
    assert reached.wait(2)
    worker.join(2)
    assert not PASS_LOCK.locked()


def test_a_library_sync_waits_for_an_eviction_pass(monkeypatch):
    reached = threading.Event()
    monkeypatch.setattr(runner, "_unmonitor_deleted", lambda conn, key: reached.set())
    monkeypatch.setattr(runner, "_build_plex_client", lambda conn, key: None)

    _waits_for_the_pass(lambda: runner.run_library_sync(MagicMock(), "key"), reached)


def test_a_scan_waits_for_an_eviction_pass():
    reached = threading.Event()
    engine = ScanEngine(
        conn=MagicMock(),
        plex_client=MagicMock(),
        library_ids=[],
        library_types={},
        secret_key="key",
    )

    def loads():
        reached.set()
        raise _Stop

    engine._arr_cache.ensure_loaded = loads

    def scan():
        with contextlib.suppress(_Stop):
            engine.run_scan()

    _waits_for_the_pass(scan, reached)


def test_a_scans_unmonitoring_waits_for_an_eviction_pass(monkeypatch):
    reached = threading.Event()

    def unmonitor(conn, key):
        reached.set()
        raise _Stop

    monkeypatch.setattr(runner, "_unmonitor_deleted", unmonitor)
    monkeypatch.setattr(
        runner,
        "_build_plex_client",
        lambda conn, key: runner.PlexClientBundle(MagicMock(), [], {}, {}, {}),
    )
    monkeypatch.setattr(runner.repository, "read_setting", lambda conn, name: "x")

    def scan():
        with contextlib.suppress(_Stop):
            runner.run_scan_from_db(MagicMock(), "key")

    _waits_for_the_pass(scan, reached)
