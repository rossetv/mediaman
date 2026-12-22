"""Removals that a disk that hangs part-way cannot hold the evictor with.

Each runs on a thread of its own, at most one for each disk. It asks before each file goes, and
is waited for ``ANSWERS_WITHIN`` between two of its files. After that it is left to itself: the
file it hangs on may still go once the disk answers, but no other. Until it ends its disk counts
as one that does not answer, and what it did is then told by what is on the disk, as after a crash.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection
from typing import Any

logger = logging.getLogger(__name__)

#: Seconds; a large file can take a slow disk many of them to remove.
ANSWERS_WITHIN = 30.0

#: Told the path of a file about to go and the bytes that frees; raises ``OSError`` to keep it.
type Note = Callable[[str, int], object]


class DiskHangs(Exception):
    """A removal did not get on in time; the file it was at may still go."""


class _Removal[T]:
    def __init__(self, folders: Collection[str], rows: Collection[int]) -> None:
        self.folders, self.rows = frozenset(folders), frozenset(rows)
        self.left = False
        self._changed = threading.Condition()
        self._asked: tuple[str, int] | None = None
        self._refused: OSError | None = None
        self._done = False
        self._result: list[T] = []
        self._error: BaseException | None = None

    def run(self, work: Callable[[Note], T]) -> None:
        try:
            self._result.append(work(self._ask))
        except BaseException as exc:  # rationale: raised again on the thread that waits
            self._error = exc
        with _lock:
            _running.discard(self)
        with self._changed:
            self._done = True
            self._changed.notify_all()
        if self.left:
            logger.info("The disk of %s answered; its removal ended", sorted(self.folders))

    def _ask(self, path: str, size: int) -> None:
        with self._changed:
            if not self.left:
                self._asked = path, size
                self._changed.notify_all()
                self._changed.wait_for(lambda: self._asked is None or self.left)
            if self.left:
                raise OSError("the disk answered too late")
            if self._refused is not None:
                raise self._refused

    def wait(self, note: Note) -> T:
        """What the removal returns or raises, *note* told on this thread of each file to go."""
        with self._changed:
            try:
                while self._changed.wait_for(lambda: self._done or self._asked, ANSWERS_WITHIN):
                    if self._asked is None:
                        break
                    try:
                        note(*self._asked)
                        self._refused = None
                    except OSError as exc:
                        self._refused = exc
                    self._asked = None
                    self._changed.notify_all()
            finally:
                # Whatever ends the wait, no file goes that nobody waits for.
                self.left = not self._done
                self._changed.notify_all()
        if self.left:
            raise DiskHangs("the disk does not answer")
        if self._error is not None:
            raise self._error
        return self._result[0]


_lock = threading.Lock()
_running: set[_Removal[Any]] = set()


def remove[T](
    work: Callable[[Note], T], note: Note, *, folders: Collection[str], rows: Collection[int]
) -> T:
    """Return ``work(ask)``, run apart; it must call ``ask`` as a ``Note`` before each file goes.

    *folders* are those of its disk and *rows* the ids of the deletions it carries out.

    Raises:
        DiskHangs: when it does not get on in time, or an earlier one on the disk has not ended.
    """
    removal = _Removal[T](folders, rows)
    with _lock:
        if any(not one.folders.isdisjoint(removal.folders) for one in _running):
            raise DiskHangs("the disk does not answer")
        _running.add(removal)
    try:
        # A daemon: the interpreter waits for any other thread when it exits.
        threading.Thread(target=removal.run, args=(work,), name="disk-removal", daemon=True).start()
    except RuntimeError:
        with _lock:
            _running.discard(removal)
        raise
    return removal.wait(note)


def _left() -> list[_Removal[Any]]:
    with _lock:
        return [one for one in _running if one.left]


def hanging_folders() -> frozenset[str]:
    """The library folders of the disks a removal hangs on."""
    return frozenset().union(*(one.folders for one in _left()))


def hanging_rows() -> frozenset[int]:
    """The ids of the deletions whose removal hangs: what became of them is not known yet."""
    return frozenset().union(*(one.rows for one in _left()))
