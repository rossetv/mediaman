"""One read of the disks at a time, however many ask, so a disk that hangs holds one request
and not every thread the app answers with."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Hashable

#: How long an ask waits for another's read: past any read whose own parts keep to their limits
#: (some 2 s each for the folders and for what plays) and far past a usual one.
WAIT_S = 5.0


class OneRead[T]:
    """Runs one read at a time, on the thread of whoever asks.

    An ask that finds a read under way waits for it to end, then reads for itself or takes what
    another ask read, if that read began after this ask did: never what was read before it, so
    what a person just changed always shows. A result is kept only while an ask waits for it.
    """

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._reads = 0  # begun so far
        self._began: float | None = None  # when the read under way began
        self._waiting = 0
        self._ended: tuple[int, Hashable, T] | None = None

    def get(self, key: Hashable, read: Callable[[], T]) -> T:
        """What *read* returns, or another ask's read of the same *key* begun since this call.
        Raises TimeoutError when the read under way does not end in time."""
        asked = time.monotonic()
        with self._changed:
            before = self._reads
            self._waiting += 1
            try:
                while True:
                    ended = self._ended
                    if ended is not None and ended[0] > before and ended[1] == key:
                        return ended[2]
                    if self._began is None:
                        break
                    # Counted from the read's start too: nobody new waits on one long stuck.
                    left = min(asked, self._began) + WAIT_S - time.monotonic()
                    if left <= 0:
                        raise TimeoutError("the disks are still being read")
                    self._changed.wait(left)
            finally:
                self._waiting -= 1
                if not self._waiting:
                    self._ended = None
            self._reads += 1
            mine = self._reads
            self._began = time.monotonic()
        try:
            found = read()
            with self._changed:
                if self._waiting:
                    self._ended = mine, key, found
            return found
        finally:
            with self._changed:
                self._began = None
                self._changed.notify_all()


logger = logging.getLogger(__name__)

#: How long an answer stands before it is read again.
KEPT_S = 30.0
#: How long an ask waits for that read before it takes the answer from before.
HOLD_S = 1.0
#: An answer older than this is taken for none.
STALE_S = 600.0


class KeptRead[T]:
    """The last answer of a read, so that a slow disk does not hold who asks.

    The *key* stands for what the answer was made from: with another key it is read there and
    then. Else an answer past ``KEPT_S`` is read again on a thread of its own, one at a time.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: tuple[Hashable, float, T] | None = None
        self._under_way: threading.Event | None = None

    def get(self, key: Hashable, read: Callable[[], T], read_aside: Callable[[], T]) -> T:
        """The answer for *key*; *read_aside* reads as *read* does, on another thread."""
        now = time.monotonic()
        with self._lock:
            kept = self._kept
            if kept is None or kept[0] != key or now - kept[1] >= STALE_S:
                done = None
            elif now - kept[1] < KEPT_S:
                return kept[2]
            elif (done := self._under_way) is None:
                done = self._under_way = threading.Event()
                threading.Thread(
                    target=self._aside, args=(key, read_aside, done), name="kept-read", daemon=True
                ).start()
        if kept is None or done is None:
            return self._keep(key, read)
        done.wait(HOLD_S)
        with self._lock:
            newest = self._kept
        return newest[2] if newest is not None and newest[0] == key else kept[2]

    def _keep(self, key: Hashable, read: Callable[[], T]) -> T:
        began = time.monotonic()
        answer = read()
        with self._lock:
            if self._kept is None or self._kept[1] <= began:
                self._kept = key, began, answer
        return answer

    def _aside(self, key: Hashable, read: Callable[[], T], done: threading.Event) -> None:
        try:
            self._keep(key, read)
        except Exception:  # rationale: the next ask tries again, and until then the last stands
            logger.warning("dashboard.kept_read_failed", exc_info=True)
        finally:
            with self._lock:
                self._under_way = None
            done.set()
