"""A thread pool whose threads end when there is nothing to do.

A ``ThreadPoolExecutor`` never ends a thread, and each one that read the database keeps a
SQLite connection of its own for the life of the process. A thread of this pool ends after
:data:`IDLE_SECONDS` without work, which closes that connection, and the next work starts a
new one.
"""

from __future__ import annotations

import atexit
import collections
import threading
import time
import weakref
from collections.abc import Callable
from concurrent.futures import Executor, Future
from typing import Any

IDLE_SECONDS = 60.0

_Work = tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any]]


class IdlePool(Executor):
    """Up to *max_workers* threads, started as work comes; ``submit`` gives a Future.

    As with ``ThreadPoolExecutor``, work already submitted is finished before the process
    exits. With *exit_wait*, for work that can be left undone, the exit drops what has not
    begun and waits that many seconds at most for what has.
    """

    def __init__(
        self,
        max_workers: int,
        name: str,
        *,
        idle_seconds: float = IDLE_SECONDS,
        exit_wait: float | None = None,
    ) -> None:
        self._exit_wait = exit_wait
        self._max_workers = max_workers
        self._name = name
        self._idle_seconds = idle_seconds
        self._changed = threading.Condition()
        self._queue: collections.deque[_Work] = collections.deque()
        self._threads: set[threading.Thread] = set()
        self._idle = 0
        self._started = 0
        self._shut = False
        _pools.add(self)

    def submit[**P, T](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        future: Future[T] = Future()
        with self._changed:
            if self._shut:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._queue.append((future, fn, args, kwargs))
            # Each waiting thread takes one piece of work; any more needs a thread of its own.
            if len(self._queue) > self._idle and len(self._threads) < self._max_workers:
                thread = threading.Thread(
                    target=self._work, name=f"{self._name}_{self._started}", daemon=True
                )
                self._started += 1
                thread.start()
                self._threads.add(thread)
            self._changed.notify()
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """Take no more work; with *cancel_futures*, cancel what has not started (its done
        callbacks run). With *wait*, wait for the work to end."""
        with self._changed:
            self._shut = True
            if cancel_futures:
                while self._queue:
                    self._queue.popleft()[0].cancel()
            self._changed.notify_all()
            threads = list(self._threads)
        if wait:
            for thread in threads:
                thread.join()

    def _work(self) -> None:
        while (work := self._next()) is not None:
            _run(*work)
            # Dropped before waiting, so an idle thread holds nothing of the last job.
            del work

    def _next(self) -> _Work | None:
        """The next piece of work; None when this thread is to end."""
        with self._changed:
            waited_out = False
            while not self._queue:
                if self._shut or waited_out:
                    self._threads.discard(threading.current_thread())
                    return None
                self._idle += 1
                waited_out = not self._changed.wait(self._idle_seconds)
                self._idle -= 1
            return self._queue.popleft()


def _run(
    future: Future[Any], fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> None:
    if not future.set_running_or_notify_cancel():
        return
    try:
        result = fn(*args, **kwargs)
    except BaseException as exc:
        future.set_exception(exc)
        # The error's traceback holds this frame: drop the future to break the cycle.
        del future
    else:
        future.set_result(result)


_pools: weakref.WeakSet[IdlePool] = weakref.WeakSet()


@atexit.register
def _finish_at_exit() -> None:
    pools = list(_pools)
    for pool in pools:
        pool.shutdown(wait=False, cancel_futures=pool._exit_wait is not None)
    began = time.monotonic()
    for pool in pools:
        if pool._exit_wait is not None:
            for thread in list(pool._threads):
                thread.join(max(0.0, began + pool._exit_wait - time.monotonic()))
    for pool in pools:
        if pool._exit_wait is None:
            pool.shutdown()
