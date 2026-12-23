"""The thread pool whose idle threads end."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import uuid
from concurrent.futures import Future

import pytest

from mediaman.platform.db import get_db, init_db
from mediaman.platform.idle_pool import IdlePool


def _name() -> str:
    return f"idle-test-{uuid.uuid4().hex[:8]}"


def _threads(name: str) -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith(f"{name}_")]


def _end(name: str) -> list[threading.Thread]:
    """Wait for the pool's threads to end; those still alive."""
    for thread in _threads(name):
        thread.join(2)
    return _threads(name)


def test_idle_threads_end_and_the_next_burst_is_served() -> None:
    name = _name()
    pool = IdlePool(3, name, idle_seconds=0.05)
    together = threading.Barrier(3, timeout=5)
    for _ in range(2):
        asked = [pool.submit(together.wait) for _ in range(3)]
        assert sorted(f.result(5) for f in asked) == [0, 1, 2]
        assert _end(name) == []


def test_no_more_than_the_limit_run_at_once() -> None:
    name = _name()
    pool = IdlePool(2, name)
    release = threading.Event()
    started = threading.Semaphore(0)

    def hold() -> None:
        started.release()
        release.wait(5)

    asked = [pool.submit(hold) for _ in range(5)]
    assert started.acquire(timeout=5) and started.acquire(timeout=5)
    try:
        assert not started.acquire(timeout=0.05)
        assert len(_threads(name)) == 2
    finally:
        release.set()
        for future in asked:
            future.result(5)
        pool.shutdown()


def test_a_task_waiting_on_another_in_its_own_pool_is_served() -> None:
    pool = IdlePool(2, _name())
    pool.submit(int).result(5)
    # One idle thread and two pieces of work: the second needs a thread of its own.
    assert pool.submit(lambda: pool.submit(int, "7").result(5)).result(5) == 7
    pool.shutdown()


def test_a_failing_tasks_error_reaches_its_caller_and_the_pool_works_on() -> None:
    pool = IdlePool(1, _name())
    with pytest.raises(ZeroDivisionError):
        pool.submit(lambda: 1 / 0).result(5)
    assert list(pool.map(str, [1, 2])) == ["1", "2"]
    pool.shutdown()


def test_a_thread_that_ends_closes_its_database_connection(tmp_path) -> None:
    init_db(str(tmp_path / "mediaman.db")).close()
    name = _name()
    pool = IdlePool(1, name, idle_seconds=0.05)
    conn = pool.submit(get_db).result(5)
    _end(name)
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        _ = conn.total_changes


def test_shutdown_finishes_what_runs_and_refuses_new_work() -> None:
    name = _name()
    pool = IdlePool(1, name)
    started, release = threading.Event(), threading.Event()

    def hold() -> bool:
        started.set()
        return release.wait(5)

    asked: list[Future[object]] = [pool.submit(hold), pool.submit(int)]
    assert started.wait(5)
    pool.shutdown(wait=False, cancel_futures=True)
    release.set()
    assert asked[0].result(5) is True
    assert asked[1].cancelled()
    with pytest.raises(RuntimeError):
        pool.submit(int)
    assert _end(name) == []


def test_work_still_queued_when_the_interpreter_exits_is_done() -> None:
    script = (
        "import time\n"
        "from mediaman.platform.idle_pool import IdlePool\n"
        "pool = IdlePool(1, 'exit')\n"
        "pool.submit(time.sleep, 0.05)\n"
        "pool.submit(print, 'done')\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20, check=True
    )
    assert ran.stdout == "done\n"


def test_a_pool_with_an_exit_wait_drops_its_queue_and_does_not_wait_out_hung_work() -> None:
    script = (
        "import time\n"
        "from mediaman.platform.idle_pool import IdlePool\n"
        "pool = IdlePool(1, 'exit', exit_wait=0.1)\n"
        "pool.submit(time.sleep, 60)\n"
        "pool.submit(print, 'begun after all')\n"
        "print('leaving')\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30, check=True
    )
    assert ran.stdout == "leaving\n"
