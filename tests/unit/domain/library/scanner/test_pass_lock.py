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
    # Returns None, so the sync ends here.
    monkeypatch.setattr(runner, "_build_plex_client", lambda conn, key: reached.set())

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

    engine._import_dates.ensure_loaded = loads

    def scan():
        with contextlib.suppress(_Stop):
            engine.run_scan()

    _waits_for_the_pass(scan, reached)
