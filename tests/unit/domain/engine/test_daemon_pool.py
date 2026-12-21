"""The engine's daemon thread pool: work runs on it and gives its result; work not started at
shutdown is cancelled with its callbacks run, and nothing is taken after."""

from __future__ import annotations

import threading

import pytest

from mediaman.domain.engine.daemon_pool import DaemonPool

WAIT = 5.0


def test_work_waiting_at_shutdown_is_cancelled_and_its_callbacks_run():
    pool = DaemonPool(1, "test-pool")
    release = threading.Event()
    running = pool.submit(release.wait, WAIT)
    waiting = pool.submit(lambda: "never")
    called = []
    waiting.add_done_callback(called.append)

    pool.shutdown(wait=False, cancel_futures=True)
    release.set()

    assert running.result(WAIT) is True
    assert waiting.cancelled() and called == [waiting]
    with pytest.raises(RuntimeError):
        pool.submit(lambda: None)


def test_work_runs_on_up_to_its_threads_at_once_and_an_error_reaches_its_future():
    pool = DaemonPool(2, "test-pool")
    both = threading.Barrier(2, timeout=WAIT)
    first, second = pool.submit(both.wait), pool.submit(both.wait)
    failed = pool.submit(int, "not a number")

    assert {first.result(WAIT), second.result(WAIT)} == {0, 1}
    assert isinstance(failed.exception(WAIT), ValueError)
    pool.shutdown()
