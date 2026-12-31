"""How fast a disk is, and whether it still writes and reads cleanly, told by a file of
mediaman's own that is removed again."""

from __future__ import annotations

import contextlib
import errno
import os
import tempfile
import time
from collections.abc import Callable, Iterator

#: Every file a test writes starts with this.
FILE_PREFIX = ".mediaman-speed-"
_SPEED_SIZE = 512 << 20
_ROUNDS = 3
_CLEAN_SIZE = 64 << 20
_CHUNK = 8 << 20


class Stopped(Exception):
    """A measurement was told to stop: there is no figure."""


def drop_cache(fd: int, offset: int = 0, length: int = 0) -> bool:
    """Let go of what the page cache holds of *fd* (all of it by default), so the next read
    comes from the disk. Only bytes already synced are let go. False where the system cannot."""
    fadvise = getattr(os, "posix_fadvise", None)
    dontneed = getattr(os, "POSIX_FADV_DONTNEED", None)
    if fadvise is None or dontneed is None:
        return False
    try:
        fadvise(fd, offset, length, dontneed)
    except OSError:
        return False
    return True


def measure(folder: str, *, stop: Callable[[], bool], small: bool = False) -> int:
    """The speed of the disk *folder* is on, in bytes a second: the middle of three rounds,
    each as fast as the slower of writing and reading back. Where what was written cannot be
    read from the disk again, writing counts alone. *small* takes little of a disk that is
    nearly full. Raises the OSError it meets, and Stopped once *stop* says so."""
    _clear(folder)
    block = os.urandom(_CHUNK)
    size = _CLEAN_SIZE if small else _SPEED_SIZE
    return sorted(_round(folder, block, size, stop) for _ in range(_ROUNDS))[_ROUNDS // 2]


def clean_test(folder: str) -> None:
    """Write a file in *folder* and read it back. Raises the OSError it meets, EIO where the
    disk gives back other bytes."""
    _clear(folder)
    block = os.urandom(_CHUNK)
    with _test_file(folder) as fd:
        _write(fd, block, _CLEAN_SIZE, lambda: False)
        drop_cache(fd)
        os.lseek(fd, 0, os.SEEK_SET)
        done = 0
        while data := os.read(fd, _CHUNK - done % _CHUNK):
            if data != block[done % _CHUNK :][: len(data)]:
                break
            done += len(data)
        if done != _CLEAN_SIZE:
            raise OSError(errno.EIO, "the disk gave back other bytes", folder)


def _clear(folder: str) -> None:
    """Remove the files an earlier test left in *folder*, one a restart cut off."""
    with contextlib.suppress(OSError), os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith(FILE_PREFIX):
                os.unlink(entry.path)


def _round(folder: str, block: bytes, size: int, stop: Callable[[], bool]) -> int:
    with _test_file(folder) as fd:
        started = time.monotonic()
        _write(fd, block, size, stop)
        written = _rate(size, started)
        if not drop_cache(fd):
            return written
        os.lseek(fd, 0, os.SEEK_SET)
        started = time.monotonic()
        while os.read(fd, _CHUNK):
            if stop():
                raise Stopped
        return min(written, _rate(size, started))


def _rate(size: int, started: float) -> int:
    return int(size / max(time.monotonic() - started, 1e-6))


@contextlib.contextmanager
def _test_file(folder: str) -> Iterator[int]:
    fd, path = tempfile.mkstemp(prefix=FILE_PREFIX, dir=folder)
    try:
        yield fd
    finally:
        # A disk that just failed may refuse both; the error that matters is the first.
        with contextlib.suppress(OSError):
            os.unlink(path)
        with contextlib.suppress(OSError):
            os.close(fd)


def _write(fd: int, block: bytes, size: int, stop: Callable[[], bool]) -> None:
    """Write *size* bytes of *block* over and over, and sync them."""
    done = 0
    while done < size:
        if stop():
            raise Stopped
        written = os.write(fd, memoryview(block)[done % len(block) :][: size - done])
        if written <= 0:
            raise OSError(errno.EIO, "the disk took no bytes")
        done += written
    os.fsync(fd)
