"""Looking at media folders and files on disks that may not answer.

A read of a hung mount never comes back and cannot be stopped, so each is made on a thread of
its own and waited for only so long. Look before taking the database's write lock.
"""

from __future__ import annotations

import contextlib
import os
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from itertools import batched

#: How long a disk is waited for: one asleep takes several seconds to wake.
LOOK_SECONDS = 20.0
_FILES_A_LOOK = 500


class DiskSilent(Exception):
    """The disk a folder is on did not answer in time; nothing is known of what is there."""

    def __init__(self, folder: str) -> None:
        super().__init__(f"the disk {folder} is on does not answer")


_lock = threading.Lock()
# Folders whose look was given up on and has not come back: not looked at again until it does,
# so that asking again leaves no second thread hanging.
_silent: set[str] = set()


class _Look[T]:
    def __init__(self, folder: str, read: Callable[[str], T]) -> None:
        self._folder, self._read = folder, read
        self._done = threading.Event()
        self._value: T | None = None
        threading.Thread(target=self._run, name="disk-look", daemon=True).start()

    def _run(self) -> None:
        try:
            self._value = self._read(self._folder)
        except OSError:
            self._value = None
        finally:
            with _lock:
                self._done.set()
                _silent.discard(self._folder)

    def wait(self, seconds: float) -> T | None:
        """What was read, None where the disk refused; raises DiskSilent past *seconds*."""
        if not self._done.wait(seconds):
            with _lock:
                if not self._done.is_set():
                    _silent.add(self._folder)
                    raise DiskSilent(self._folder)
        return self._value


def look[T](folder: str, read: Callable[[str], T]) -> T | None:
    """``read(folder)``, or None where the disk refuses it. Raises DiskSilent for a disk that
    does not answer in time, at once while an earlier look at the folder still hangs."""
    with _lock:
        if folder in _silent:
            raise DiskSilent(folder)
    return _Look(folder, read).wait(LOOK_SECONDS)


def look_at_all[T](paths: Iterable[str], read: Callable[[str], T]) -> dict[str, T | None]:
    """``look`` at each of *paths* together, so several on one silent disk are waited for once;
    a path whose disk does not answer is left out."""
    until = time.monotonic() + LOOK_SECONDS
    with _lock:
        asked = [path for path in dict.fromkeys(paths) if path not in _silent]
    looks = {path: _Look(path, read) for path in asked}
    found = {}
    for path, looking in looks.items():
        with contextlib.suppress(DiskSilent):
            found[path] = looking.wait(max(0.0, until - time.monotonic()))
    return found


def folders(paths: Iterable[str]) -> dict[str, bool]:
    """Those of *paths* that are folders here, each with whether it can be written."""
    found = look_at_all(paths, _folder)
    return {path: looked[1] for path, looked in found.items() if looked and looked[0]}


def _folder(path: str) -> tuple[bool, bool]:
    return os.path.isdir(path), os.access(path, os.W_OK | os.X_OK)


def unusable(root: str, sizes: Mapping[str, int]) -> dict[str, str]:
    """Which of the files, given by full path below *root* with the size they should have,
    must not be recorded, and why: not there, or of another size, as in a folder that holds
    other copies of the same titles. A size of 0 is one nobody knows. Raises DiskSilent."""
    wrong = {}
    for some in batched(sizes, _FILES_A_LOOK):
        there = look(root, partial(_sizes, some)) or {}
        for path in some:
            size = there.get(path)
            if size is None:
                wrong[path] = f"is not on disk at {path}"
            elif sizes[path] and size != sizes[path]:
                wrong[path] = f"is not the one at {path}, which has another size"
    return wrong


def _sizes(paths: Iterable[str], _root: str) -> dict[str, int | None]:
    return {path: _size(path) for path in paths}


def _size(path: str) -> int | None:
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_size if stat.S_ISREG(found.st_mode) else None
