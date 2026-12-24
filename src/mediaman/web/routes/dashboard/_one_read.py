"""One reading of the disks, kept for whoever asks and made on a thread of its own, so a disk
that hangs holds that one thread and not every thread the app answers with."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Hashable

logger = logging.getLogger(__name__)

#: How long an ask with nothing to take waits: past any reading whose own parts keep to their
#: limits (some 2 s each for the folders and for what plays) and far past a usual one.
WAIT_S = 5.0
#: How long an answer stands before it is read again.
KEPT_S = 30.0
#: How long an ask whose own change the kept answer does not show waits for one that does.
HOLD_S = 1.0
#: A new answer asked for this long ago and still not here: the kept one is told no more.
LOST_S = 60.0
#: An answer older than this is told as one that lacks something.
OLD_S = 3600.0
#: Once nobody has asked for this long, only what is cheap to hold of the answer is kept.
DROP_S = 300.0


class StillReading(TimeoutError):
    """There is no answer to tell yet, but the reading that will give one is under way."""


class KeptRead[M, T]:
    """The last answer of a read, given at once while the next one is read on a thread of its own.

    Each answer is kept with the mark, taken just before it was read, of what it was made from,
    and with what played then. One reading at a time, begun by an ask alone; *let_go* gives what
    is left of an answer once nobody asks. For show only: nothing may be decided from it.
    """

    def __init__(self, let_go: Callable[[T], T]) -> None:
        self._changed = threading.Condition()
        self._let_go = let_go
        #: The mark, what played (None once let go), when its reading began, the reading's
        #: number and the answer.
        self._kept: tuple[M, Hashable, float, int, T] | None = None
        self._reads = 0  # begun so far
        self._began: float | None = None  # when the reading under way began
        # What was asked for since then, held to the newest mark and each thing playing: asks of
        # a reading that hangs are without number.
        self._next: M | None = None
        self._next_plays: set[Hashable] = set()
        self._wanted: float | None = None  # when a new answer was first asked for in vain
        self._asked = 0.0  # when one was last asked for in vain
        self._used = 0.0  # when anything was last asked
        self._idle: threading.Timer | None = None

    def get(
        self,
        mark: M,
        shows: Callable[[M], bool],
        read: Callable[[], tuple[M, Hashable, T]],
        *,
        plays: Hashable = None,
    ) -> tuple[T, bool, bool]:
        """The answer, whether a newer one is on its way, and whether it lacks what *shows* asks
        of its mark or is old. *mark* is the one of now. With *plays*, what plays now, an answer
        that lacks something and was read before this ask is not given.
        Raises TimeoutError when there is none to tell, StillReading when one is being read."""
        must = plays is not None
        asked = time.monotonic()
        with self._changed:
            self._used = asked
            kept = self._kept
            fresh = kept is not None and kept[0] == mark and plays in (None, kept[1])
            if kept is not None and fresh and asked - kept[2] < KEPT_S:
                return kept[4], False, False
            before = self._reads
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
                self._reads += 1
            else:
                self._next = mark
                if must:
                    self._next_plays.add(plays)

            def has(got: tuple[M, Hashable, float, int, T]) -> bool:
                return shows(got[0]) and plays in (None, got[1])

            def there() -> bool:
                got = self._kept
                return got is not None and (has(got) or (must and got[3] > before))

            # With nothing to tell, counted from the reading's start: nobody waits on one long stuck.
            if self._kept is None:
                left = self._began + WAIT_S - asked
            else:
                left = WAIT_S if must else HOLD_S
            self._changed.wait_for(lambda: self._began is None or there(), max(left, 0))
            got = self._kept
            if got is None or (must and not there()):
                if self._began is None:
                    raise TimeoutError("the disks could not be read")
                raise StillReading("the disks are still being read")
            lacks = not has(got) or asked - got[2] >= OLD_S
            return got[4], lacks or self._began is not None, lacks

    def _run(self, read: Callable[[], tuple[M, Hashable, T]]) -> None:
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
                    self._kept = found[0], found[1], began, self._reads, found[2]
                    self._wanted = None
                    if self._idle is None:
                        self._let_go_after(DROP_S)
                # Once more only for a change that came after this reading began.
                going = found is not None and (
                    self._next not in (None, found[0])
                    or any(plays != found[1] for plays in self._next_plays)
                )
                self._next = None
                self._next_plays.clear()
                self._began = time.monotonic() if going else None
                self._reads += going
                self._changed.notify_all()

    def _let_go_after(self, seconds: float) -> None:
        self._idle = threading.Timer(seconds, self._let_go_if_idle)
        self._idle.daemon = True
        self._idle.start()

    def _let_go_if_idle(self) -> None:
        with self._changed:
            left = self._used + DROP_S - time.monotonic()
            if left > 0:
                self._let_go_after(left)
                return
            self._idle = None
            if self._kept is not None:
                mark, _, made, number, answer = self._kept
                self._kept = mark, None, made, number, self._let_go(answer)
