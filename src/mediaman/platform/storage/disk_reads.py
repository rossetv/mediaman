"""Disk reads that a mount that hangs must never hold.

A read is waited for 2 s. The evictor's first look at the disks in a pass is made ``patiently``,
long enough for a sleeping drive to spin up.

Not for a deletion guard: there a disk that does not answer must keep refusing.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Hashable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)

_DEADLINE_SECONDS = 2.0
_PATIENT_SECONDS = 30.0
_FAILURE_TTL_SECONDS = 3.0
# As long as the panel keeps a reading, and for how long of it no new read is made.
_LATE_TTL_SECONDS = 30.0
_LATE_FRESH_SECONDS = 3.0


_patient: ContextVar[bool] = ContextVar("patient_disk_reads", default=False)


@contextmanager
def patiently() -> Iterator[None]:
    """Have the reads this thread asks for in the block waited for 30 s."""
    token = _patient.set(True)
    try:
        yield
    finally:
        _patient.reset(token)


def is_patient() -> bool:
    return _patient.get()


def _deadline_seconds() -> float:
    return _PATIENT_SECONDS if _patient.get() else _DEADLINE_SECONDS


class _Read[T]:
    def __init__(self, started: float, disk: Hashable = None) -> None:
        self.started, self.disk = started, disk
        self.done = False
        self.took = 0.0
        self.value: T | None = None


class DiskReads[T]:
    """At most one read in flight per path, and *slots* for each disk, each waited for 2 s at
    most, or 30 s by a caller that runs ``patiently``.
    *disk_of* tells which disk a path is on without looking at it, so that one that hangs
    blocks no other; without it all paths share the slots.

    A path whose read failed is not read again for 3 s, and one whose read hangs is not
    read again, nor waited for, until it ends. What it then found answers for 30 s: a disk
    that is always slow would never answer otherwise. After 3 s of that a new read is made,
    and what was found stays the answer until the new read ends.

    With *keeps* False nothing is kept of a read that failed or ended late, so every answer is
    of now: for what changes while it is read, such as free space. *late_ttl* is how long a late
    answer is kept instead, for a caller that asks less often than every 30 s.
    """

    def __init__(
        self,
        slots: int,
        disk_of: Callable[[str], Hashable] = lambda _path: None,
        *,
        keeps: bool = True,
        late_ttl: float | None = None,
    ) -> None:
        self._slots, self._disk_of = slots, disk_of
        self._keeps = keeps
        self._late_ttl = late_ttl
        self._changed = threading.Condition()
        self._running: dict[str, _Read[T]] = {}
        self._failed_until: dict[str, float] = {}
        self._late: dict[str, tuple[float, _Read[T]]] = {}

    def reset(self) -> None:
        """Forget every failure and late answer, and leave the reads in flight to themselves."""
        with self._changed:
            self._running.clear()
            self._failed_until.clear()
            self._late.clear()

    def forget(self, path: str) -> None:
        """Forget what is known of *path*, a read in flight too: what was just written there
        is in no earlier answer."""
        with self._changed:
            self._running.pop(path, None)
            self._failed_until.pop(path, None)
            self._late.pop(path, None)

    def _kept_for(self) -> float:
        return _LATE_TTL_SECONDS if self._late_ttl is None else self._late_ttl

    def read(self, path: str, reader: Callable[[str], T]) -> T | None:
        """Return ``reader(path)``, or None when it raises or is not back in time."""
        return self.read_all([path], reader)[path]

    def read_all(self, paths: Iterable[str], reader: Callable[[str], T]) -> dict[str, T | None]:
        """Return ``read`` of each of *paths*, read together under one deadline."""
        deadline = time.monotonic() + _deadline_seconds()
        reads = {path: self._start(path, reader, deadline) for path in paths}
        return {path: self._wait(read) if read else None for path, read in reads.items()}

    def _wait(self, read: _Read[T]) -> T | None:
        with self._changed:
            waits = _deadline_seconds()
            left = read.started + waits - time.monotonic()
            self._changed.wait_for(lambda: read.done, max(0.0, left))
            return read.value if read.took < waits else None

    def _start(self, path: str, reader: Callable[[str], T], deadline: float) -> _Read[T] | None:
        """Return the read in flight for *path*, a new one, or None when none may start."""
        disk = self._disk_of(path)
        with self._changed:
            while True:
                now = time.monotonic()
                if self._failed_until.get(path, 0.0) > now:
                    return None
                late = self._late.get(path)
                kept = late[1] if late is not None and late[0] > now else None
                if kept and late and late[0] - self._kept_for() + _LATE_FRESH_SECONDS > now:
                    return kept
                if running := self._running.get(path):
                    return kept or running
                busy = [read.started for read in self._running.values() if read.disk == disk]
                if len(busy) < self._slots:
                    break
                if kept:
                    return kept
                # A slot can only come free soon from a read that is not overdue.
                left = min(deadline, max(busy) + _deadline_seconds()) - now
                if left <= 0:
                    return None
                self._changed.wait(left)
            read: _Read[T] = _Read(now, disk)
            self._running[path] = read
            # A daemon thread: the interpreter waits for a pool's threads when it exits.
            thread = threading.Thread(
                target=self._run, args=(path, reader, read), name="disk-read", daemon=True
            )
            try:
                thread.start()
            except RuntimeError:
                del self._running[path]
                return None
            return kept or read

    def _run(self, path: str, reader: Callable[[str], T], read: _Read[T]) -> None:
        value: T | None = None
        try:
            value = reader(path)
        except OSError:
            logger.debug("Disk read of %s failed", path)
        except Exception:  # rationale: whatever a read raises, its slot must come free
            logger.exception("Disk read of %s failed", path)
        with self._changed:
            now = time.monotonic()
            if self._running.get(path) is read:
                del self._running[path]
                held = self._late.get(path)
                read.took = now - read.started
                if read.took < _PATIENT_SECONDS:
                    read.value = value
                if not self._keeps:
                    pass
                elif value is None:
                    self._late.pop(path, None)
                    self._failed_until = {
                        p: until for p, until in self._failed_until.items() if until > now
                    }
                    self._failed_until[path] = now + _FAILURE_TTL_SECONDS
                elif read.took >= _DEADLINE_SECONDS or (held and held[0] > now):
                    late: _Read[T] = _Read(now)
                    late.done, late.value = True, value
                    self._late = {p: kept for p, kept in self._late.items() if kept[0] > now}
                    self._late[path] = now + self._kept_for(), late
            read.done = True
            self._changed.notify_all()


# Apart, so that the folders an admin types in Settings cannot take the panel's slots.
media_root_reads: DiskReads[dict[str, int]] = DiskReads(1)
settings_disk_reads: DiskReads[dict[str, float]] = DiskReads(4)
