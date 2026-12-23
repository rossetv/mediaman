"""Looking at media folders and files on disks that may not answer.

A read of a hung mount never comes back and cannot be stopped, so each is made on a thread of
its own and waited for only so long. Slow is not hung: the wait starts again with each file that
answers, and a disk that says nothing, as one asleep does, is waited for twice. Look before
taking the database's write lock.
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
from typing import Any

#: How long a disk may say nothing before it is looked at again: one asleep takes several
#: seconds to wake, some half a minute.
LOOK_SECONDS = 20.0
#: How long a save a person waits for gives a disk.
SAVE_SECONDS = 5.0
_FILES_A_LOOK = 500


class DiskSilent(Exception):
    """The disk a folder is on did not answer in time; nothing is known of what is there."""

    def __init__(self, folder: str) -> None:
        super().__init__(f"the disk {folder} is on does not answer")


_lock = threading.Lock()
# The look at each folder that was given up on and has not come back: the folder is not looked
# at again until it does, so that asking again leaves no second thread hanging.
_silent: dict[str, _Look[Any]] = {}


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
                if _silent.get(self._folder) is self:
                    del _silent[self._folder]

    def is_back(self, seconds: float) -> bool:
        return self._done.wait(seconds)

    def wait(self, seconds: float) -> T | None:
        """What was read, None where the disk refused; raises DiskSilent past *seconds*."""
        if not self.is_back(seconds):
            with _lock:
                if not self._done.is_set():
                    _silent[self._folder] = self
                    raise DiskSilent(self._folder)
        return self._value

    def wait_patiently(self, answers: Callable[[], int]) -> T | None:
        """``wait``, for as long as *answers* grows, and twice ``LOOK_SECONDS`` once it stops."""
        heard, quiet = answers(), 0
        while quiet < 2 and not self.is_back(LOOK_SECONDS):
            now = answers()
            heard, quiet = now, 0 if now > heard else quiet + 1
        return self.wait(0)


def look[T](
    folder: str, read: Callable[[str], T], answers: Callable[[], int] = lambda: 0
) -> T | None:
    """``read(folder)``, or None where the disk refuses it. *answers* counts what *read* has
    found so far. Raises DiskSilent for a disk that says nothing for twice ``LOOK_SECONDS``, or
    where an earlier look at the folder is not back by then."""
    _await_earlier([folder])
    with _lock:
        if folder in _silent:
            raise DiskSilent(folder)
    return _Look(folder, read).wait_patiently(answers)


def _await_earlier(folders: Iterable[str]) -> None:
    """Give the looks given up on at *folders* another ``LOOK_SECONDS``, together, to come back."""
    until = time.monotonic() + LOOK_SECONDS
    with _lock:
        hanging = [_silent[folder] for folder in folders if folder in _silent]
    for earlier in hanging:
        earlier.is_back(max(0.0, until - time.monotonic()))


def look_at_all[T](
    paths: Iterable[str], read: Callable[[str], T], seconds: float | None = None
) -> dict[str, T | None]:
    """``look`` at each of *paths* together, so several on one silent disk are waited for once,
    ``LOOK_SECONDS`` unless *seconds* says; a path whose disk does not answer is left out."""
    until = time.monotonic() + (LOOK_SECONDS if seconds is None else seconds)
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


def folders_and_silent(paths: Iterable[str]) -> tuple[dict[str, bool], set[str]]:
    """``folders``, with a second look at those whose disk did not answer the first, and the
    paths that did not answer that either: nothing is known of them."""
    asked = list(dict.fromkeys(paths))
    found = look_at_all(asked, _folder)
    if late := [path for path in asked if path not in found]:
        _await_earlier(late)
        found |= look_at_all(late, _folder)
    here = {path: looked[1] for path, looked in found.items() if looked and looked[0]}
    return here, {path for path in asked if path not in found}


def _folder(path: str) -> tuple[bool, bool]:
    return os.path.isdir(path), os.access(path, os.W_OK | os.X_OK)


def unusable(root: str, sizes: Mapping[str, int]) -> dict[str, str]:
    """Which of the files, given by full path below *root* with the size they should have,
    must not be recorded, and why: not there, empty, or of another size, as in a folder that
    holds other copies of the same titles. A size of 0 is one nobody knows. Raises DiskSilent."""
    wrong = {}
    for some in batched(sizes, _FILES_A_LOOK):
        there: dict[str, int | None] = {}
        look(root, partial(_note_sizes, some, there), there.__len__)
        for path in some:
            size = there.get(path)
            if size is None:
                wrong[path] = f"is not on disk at {path}"
            elif size == 0:
                wrong[path] = f"is empty at {path}"
            elif sizes[path] and size != sizes[path]:
                wrong[path] = f"is not the one at {path}, which has another size"
    return wrong


def sizes_of(paths: Iterable[str]) -> dict[str, int | None]:
    """The size of each file, None for one that is not there. Looks on the caller's own thread."""
    return {path: _size(path) for path in paths}


def _note_sizes(paths: Iterable[str], there: dict[str, int | None], _root: str) -> None:
    for path in paths:
        there[path] = _size(path)


def too_many_missing(missing: int, there: int) -> bool:
    """Whether so many of a folder's files are missing that its disk, or one of several behind
    it, is likelier to be out than the files to be gone: all of them, or one in ten."""
    return missing > 0 and (there == 0 or (missing > 1 and missing * 10 >= missing + there))


def _size(path: str) -> int | None:
    try:
        found = os.stat(path)
    except (OSError, ValueError):  # ValueError for a name no disk can hold
        return None
    return found.st_size if stat.S_ISREG(found.st_mode) else None
