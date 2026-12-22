"""The storage figures as last read, for pages that must not wait on a disk that sleeps, a Plex
that is slow or an app that is busy.

Every ask reads them again, one read at a time and on a thread of its own that ends with it. An
ask waits ``WAIT_S`` for that read, which is ample when nothing is in its way; past that it gets
the figures of the read before, and the read under way is what the next ask finds.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.line import Storage

logger = logging.getLogger(__name__)

#: How long an ask waits for a new read before it takes the last one's figures.
WAIT_S = 0.2
#: How long an ask that has something to show meanwhile waits when nothing was read before.
FIRST_WAIT_S = 10.0


@dataclass
class _Read:
    cfg: EvictionConfig
    started: float
    storage: Storage | None = None
    error: Exception | None = None


class HeldStorage:
    """The last storage figures, kept until the next read ends or the settings differ."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._running: _Read | None = None
        self._ended: _Read | None = None
        self._last: _Read | None = None

    def get(
        self, cfg: EvictionConfig, read: Callable[[], Storage], first_wait: float | None = None
    ) -> tuple[Storage | None, bool]:
        """The storage figures under *cfg*, and whether they were read since this was asked:
        else they are the last known, or None with none known. *read* runs on another thread;
        what it raises is raised here when nothing is known."""
        asked = time.monotonic()
        with self._changed:
            known = self._last.storage if self._last and self._last.cfg == cfg else None
            if first_wait is None:
                first_wait = FIRST_WAIT_S
            deadline = asked + (first_wait if known is None else WAIT_S)
            if self._running and asked - self._running.started > FIRST_WAIT_S:
                return known, False  # stuck: another wait would only hold this thread too
            while True:
                ended = self._ended
                if ended and ended.cfg == cfg and ended.started >= asked:
                    if ended.error is None:
                        return ended.storage, True
                    if known is None:
                        raise ended.error
                    return known, False
                if self._running is None:
                    self._start(cfg, read)
                if not self._changed.wait(max(0.0, deadline - time.monotonic())):
                    return known, False

    def _start(self, cfg: EvictionConfig, read: Callable[[], Storage]) -> None:
        self._running = _Read(cfg, time.monotonic())
        threading.Thread(
            target=self._run, args=(self._running, read), name="storage-figures", daemon=True
        ).start()

    def _run(self, mine: _Read, read: Callable[[], Storage]) -> None:
        try:
            mine.storage = _without_paths(read())
        except Exception as exc:  # handed to whoever asked
            logger.warning("The storage figures could not be read", exc_info=True)
            mine.error = exc
        with self._changed:
            self._running, self._ended = None, mine
            if mine.storage is not None:
                self._last = mine
            self._changed.notify_all()


def _without_paths(st: Storage) -> Storage:
    """*st* without each title's file paths, which no page shows and a library has thousands of."""
    return replace(
        st,
        disks=tuple(replace(d, line=tuple(replace(c, paths=()) for c in d.line)) for d in st.disks),
    )


held = HeldStorage()
