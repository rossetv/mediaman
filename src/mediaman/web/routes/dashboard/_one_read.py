"""One read of the disks at a time, however many ask, so a disk that hangs holds one request
and not every thread the app answers with."""

from __future__ import annotations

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
