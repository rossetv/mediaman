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
#: How long an ask whose own change the kept answer does not show waits for one that does.
HOLD_S = 1.0
#: A new answer asked for this long ago and still not here: the kept one is told no more.
LOST_S = 60.0
#: An answer older than this is told as one that lacks something.
OLD_S = 3600.0


class KeptRead[M, T]:
    """The last answer of a read, given at once while the next one is read on a thread of its own.

    Each answer is kept with the mark, taken just before it was read, of what it was made from.
    One reading at a time, begun by an ask alone. For show only: nothing may be decided from it.
    """

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._kept: tuple[M, float, T] | None = None
        self._began: float | None = None  # when the reading under way began
        self._next: M | None = None  # the mark asked for since then
        self._wanted: float | None = None  # when a new answer was first asked for in vain
        self._asked = 0.0  # when one was last asked for

    def get(
        self, mark: M, shows: Callable[[M], bool], read: Callable[[], tuple[M, T]]
    ) -> tuple[T, bool, bool]:
        """The answer, whether a newer one is on its way, and whether it lacks what *shows* asks
        of its mark or is old. Raises TimeoutError when there is none to tell."""
        asked = time.monotonic()
        with self._changed:
            kept = self._kept
            if kept is not None and kept[0] == mark and asked - kept[1] < KEPT_S:
                return kept[2], False, False
            # A reading that failed when nobody asked again for long says nothing of the next one.
            alone = self._began is None and asked - self._asked >= 2 * LOST_S
            self._asked = asked
            if self._wanted is None or alone:
                self._wanted = asked
            elif asked - self._wanted >= LOST_S:
                self._kept = None
            if self._began is None:
                threading.Thread(
                    target=self._run, args=(read,), name="kept-read", daemon=True
                ).start()
                self._began = asked
            else:
                self._next = mark
            # With nothing to tell, counted from the reading's start: nobody waits on one long stuck.
            left = HOLD_S if self._kept else self._began + WAIT_S - asked
            self._changed.wait_for(
                lambda: self._began is None or (self._kept is not None and shows(self._kept[0])),
                max(left, 0),
            )
            if self._kept is None:
                raise TimeoutError("the disks are still being read")
            lacks = not shows(self._kept[0]) or asked - self._kept[1] >= OLD_S
            return self._kept[2], lacks or self._began is not None, lacks

    def _run(self, read: Callable[[], tuple[M, T]]) -> None:
        going = True
        while going:
            began = time.monotonic()
            found = None
            try:
                found = read()
            except Exception:  # rationale: the next ask tries again
                logger.warning("dashboard.kept_read_failed", exc_info=True)
            with self._changed:
                if found is not None:
                    self._kept = found[0], began, found[1]
                    self._wanted = None
                # Once more only for a change that came after this reading began.
                going = found is not None and self._next is not None and self._next != found[0]
                self._next = None
                self._began = time.monotonic() if going else None
                self._changed.notify_all()
