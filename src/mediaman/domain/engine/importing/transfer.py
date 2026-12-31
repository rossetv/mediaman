"""Put a downloaded file at its place in the library.

On one disk this is a rename, which takes no time and no room. Across disks it is a
copy to a hidden temp file in the target folder, synced to disk and checked against the
source before it takes the final name.

Nothing here deletes a file that is not its own: a copy leaves the source where it is,
and a file already at the target is never replaced, not even one that lands there at the last
moment where the system has such a rename; an old file the caller names an aside for is moved
there just before the new file takes its name. Every failure comes back as a typed
outcome, so the caller can tell a problem on our side from a bad release.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import logging
import os
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from mediaman.platform.storage.speed import drop_cache

#: Every temp file a copy makes starts with this, so one a crash left behind can be found.
TEMP_PREFIX = ".mediaman-part-"
#: Free space a copy leaves on the disk on top of the file itself.
ROOM_MARGIN = 1 << 30
_CHUNK = 8 << 20
#: How much a copy writes between two syncs, after each of which the bytes copied are let go
#: from the page cache, so a long copy does not push everything else on the host out of it.
_FLUSH = 64 << 20
# How much of each end of a file the check reads.
_SAMPLE = 4 << 20
# What a mount with no sync, or a file we may not open, answers.
_CANNOT_SYNC = (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EACCES, errno.EPERM)

#: How often, and how many times, it is asked again whether an old file is watched while that
#: cannot be told: a copy just made is not thrown away for one answer that did not come.
ASK_EVERY = 10.0
ASKS = 6

Progress = Callable[[int, int], None]
Note = Callable[[str, int], object]
Side = Literal["source", "target"]

logger = logging.getLogger(__name__)


class Failure(StrEnum):
    NO_ROOM = "no_room"
    VERIFY_FAILED = "verify_failed"
    PERMISSION_DENIED = "permission_denied"
    TARGET_EXISTS = "target_exists"
    SOURCE_VANISHED = "source_vanished"
    #: The source is a folder, a link or a device, not a plain file.
    NOT_A_FILE = "not_a_file"
    #: The target folder is not there; it is not made here, since under a root that is
    #: not mounted it would land on the wrong disk.
    TARGET_FOLDER_MISSING = "target_folder_missing"
    IO_ERROR = "io_error"
    #: Someone watches the old file the new one would take the name of: it stays as it is.
    IN_USE = "in_use"
    #: The two are on different disks and the caller asked for no copy: nothing was moved.
    NEEDS_COPY = "needs_copy"
    #: The caller said to stop: nothing was placed.
    STOPPED = "stopped"


@dataclass(frozen=True)
class Placed:
    """The file is at the target. After "copied" or "linked" the source is still there;
    "already" means the target held this same file before the call."""

    how: Literal["renamed", "linked", "copied", "already"]


@dataclass(frozen=True)
class Failed:
    failure: Failure
    detail: str = ""
    #: The code of the OSError behind the failure, where there was one.
    errno: int | None = None
    #: Which of the two files that error was met on, None where that cannot be told.
    side: Side | None = None


Outcome = Placed | Failed


def transfer(
    src: str,
    dest: str,
    *,
    keep_source: bool = False,
    progress: Progress | None = None,
    copy: bool = True,
    aside: str | None = None,
    note: Note | None = None,
    in_use: Callable[[str], bool | None] | None = None,
) -> Outcome:
    """Move *src* to *dest*, or with *keep_source* hard-link it there, falling back to a
    checked copy when the two are on different disks, or to NEEDS_COPY without *copy*.
    *progress* gets (bytes done, total) while a copy runs; an exception it raises ends
    the copy and takes the temp file with it. With *aside*, a plain file at *dest* is the
    old file the new one replaces: it is moved to *aside* only just before the new file
    takes its name, and back if the new file does not. *note* is told the part of a failed copy
    and its size just before it is removed. *in_use* is asked, once a copy is made, whether the old
    file at *dest* is watched, None when it cannot tell now; one that is stays, and the copy goes."""
    try:
        source = os.lstat(src)
        if not stat.S_ISREG(source.st_mode):
            return Failed(Failure.NOT_A_FILE, src)
        found = _already_there(src, dest, aside)
        if found is not None:
            return found
        moved = _move_aside(dest, aside)
        try:
            if keep_source:
                os.link(src, dest)
            else:
                rename_new(src, dest)
        except OSError as exc:
            if moved:
                _put_back(aside, dest)
            if not _copy_instead(exc, keep_source):
                raise
            if not copy:
                return Failed(Failure.NEEDS_COPY, src)
            return _copy(src, source, dest, progress, aside, note, in_use)
        _sync_folder(os.path.dirname(dest))
        return Placed("linked" if keep_source else "renamed")
    except OSError as exc:
        return outcome_of_error(exc, src)


class _Stop(Exception):
    pass


def copy_whole(src: str, dest: str, *, progress: Progress, stop: Callable[[], bool]) -> Outcome:
    """Copy *src* to *dest*, never linking it, and compare the whole of both files before the
    copy takes the name. "copied" means this call made *dest*; "already" that *dest* held the
    same bytes before it, and was left as it was. Any other file at *dest* stays, and *src*
    is never changed. *stop* is asked between blocks, of the copy and of the comparing."""

    def step(done: int, total: int) -> None:
        if stop():
            raise _Stop
        progress(done, total)

    try:
        source = os.lstat(src)
        if not stat.S_ISREG(source.st_mode):
            return Failed(Failure.NOT_A_FILE, src)
        try:
            with _on("target"):
                there = os.lstat(dest)
        except FileNotFoundError:
            return _copy(
                src,
                source,
                dest,
                step,
                aside=None,
                note=None,
                in_use=None,
                same=lambda a, b: _same_whole(a, b, stop),
            )
        if (
            not stat.S_ISREG(there.st_mode)
            or os.path.samestat(source, there)
            or there.st_size != source.st_size
        ):
            return Failed(Failure.TARGET_EXISTS, dest)
        # Whoever wrote it may not have: the cache can only be passed for bytes on the disk.
        with _on("target"):
            sync_placed(dest)
        if not _same_whole(src, dest, stop):
            return Failed(Failure.TARGET_EXISTS, dest)
        return Placed("already")
    except _Stop:
        return Failed(Failure.STOPPED, src)
    except OSError as exc:
        return outcome_of_error(exc, src)


def _same_whole(src: str, copy: str, stop: Callable[[], bool]) -> bool:
    """Whether all the bytes of the two files are the same, *copy*'s read from its disk."""
    with _on("source"):
        whole = _whole_hash(src, stop)
    with _on("target"):
        return _whole_hash(copy, stop) == whole


def _whole_hash(path: str, stop: Callable[[], bool]) -> bytes:
    digest = hashlib.sha256()
    with open(path, "rb", buffering=0) as handle:
        drop_cache(handle.fileno())
        done = 0
        while chunk := handle.read(_CHUNK):
            if stop():
                raise _Stop
            digest.update(chunk)
            drop_cache(handle.fileno(), done, len(chunk))
            done += len(chunk)
    return digest.digest()


def _refusing_rename() -> Callable[[bytes, bytes], int] | None:
    """The system's rename that fails where the target exists; None where it has none."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "linux":
        renameat2 = getattr(libc, "renameat2", None)
        at_cwd, no_replace = -100, 1
        return renameat2 and (lambda a, b: int(renameat2(at_cwd, a, at_cwd, b, no_replace)))
    renamex = getattr(libc, "renamex_np", None)
    exclusive = 4
    return renamex and (lambda a, b: int(renamex(a, b, exclusive)))


_RENAME = _refusing_rename()
# What a system, or the disk's file system, answers that has no such rename. Some mounts refuse it
# as not permitted; where that is a folder's own answer, the plain rename meets it again.
_NO_SUCH_RENAME = (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM)


def rename_new(src: str, dest: str) -> None:
    """Rename *src* to *dest*, which must not exist: raises FileExistsError where it does. Where
    the system cannot refuse by itself, *dest* is looked for just before."""
    if _RENAME is not None:
        if _RENAME(os.fsencode(src), os.fsencode(dest)) == 0:
            return
        code = ctypes.get_errno()
        if code not in _NO_SUCH_RENAME:
            raise OSError(code, os.strerror(code), src, None, dest)
    if os.path.lexists(dest):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dest)
    os.rename(src, dest)


def outcome_of_error(exc: OSError, src: str) -> Failed:
    """The typed failure for an error met while moving *src*."""
    # A call by path names its file by itself; a rename names two, and could be either's.
    by_path: Side | None = "source" if exc.filename == src and exc.filename2 is None else None
    return Failed(_failure_of(exc.errno, src), str(exc), exc.errno, vars(exc).get("side", by_path))


def _failure_of(code: int | None, src: str) -> Failure:
    if code in (errno.ENOSPC, errno.EDQUOT):
        return Failure.NO_ROOM
    if code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return Failure.PERMISSION_DENIED
    if code == errno.EEXIST:
        return Failure.TARGET_EXISTS
    if code == errno.ENOENT:
        if not os.path.lexists(src):
            return Failure.SOURCE_VANISHED
        return Failure.TARGET_FOLDER_MISSING
    return Failure.IO_ERROR


@contextlib.contextmanager
def _on(side: Side) -> Iterator[None]:
    """Mark an OSError raised inside as met on *side*'s file."""
    try:
        yield
    except OSError as exc:
        vars(exc).setdefault("side", side)
        raise


def sync_placed(path: str) -> None:
    """Sync the file at *path*, which a rename leaves as unsynced as its writer did, and its
    folder's entry. Raises OSError when the disk does not take the file's bytes. A file that
    is not there has nothing to sync, and a mount that cannot sync it is only logged."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        if exc.errno not in _CANNOT_SYNC:
            raise
        logger.warning("could not sync file %s: %s", path, exc)
    _sync_folder(os.path.dirname(path))


def same_content(a: str, b: str) -> bool:
    """Whether two files have the same size and the same bytes at each end."""
    with _on("source"):
        size = os.stat(a).st_size
    with _on("target"):
        if os.stat(b).st_size != size:
            return False
    with _on("source"):
        ends = _ends_hash(a, size)
    with _on("target"):
        return _ends_hash(b, size) == ends


def _copy_instead(exc: OSError, keep_source: bool) -> bool:
    if exc.errno == errno.EXDEV:
        return True
    # A filesystem without hard links answers EPERM, ENOTSUP or EMLINK; the copy then
    # reports a real permission problem itself.
    return keep_source and exc.errno in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK)


def _already_there(src: str, dest: str, aside: str | None) -> Outcome | None:
    """None when nothing is at *dest*, or only the old file that can go to *aside*;
    "already" when it is this same file, as a resumed import finds it; otherwise the
    target exists."""
    try:
        there = os.lstat(dest)
    except FileNotFoundError:
        return None
    if stat.S_ISREG(there.st_mode) and same_content(src, dest):
        return Placed("already")
    if _can_go_aside(there, aside):
        return None
    return Failed(Failure.TARGET_EXISTS, dest)


def _can_go_aside(there: os.stat_result, aside: str | None) -> bool:
    return aside is not None and stat.S_ISREG(there.st_mode) and not os.path.lexists(aside)


def _move_aside(dest: str, aside: str | None) -> bool:
    """Move the old file at *dest* to *aside*; False when nothing is at *dest*. Raises
    FileExistsError when what is there cannot go aside."""
    try:
        there = os.lstat(dest)
    except FileNotFoundError:
        return False
    if aside is None or not _can_go_aside(there, aside):
        raise FileExistsError(errno.EEXIST, "a file is already at the target", dest)
    os.rename(dest, aside)
    return True


def _put_back(aside: str | None, dest: str) -> None:
    """Return the old file moved aside to its name, when the new file did not take it."""
    if aside is None:
        return
    try:
        with contextlib.suppress(FileExistsError):
            rename_new(aside, dest)
    except OSError as exc:
        logger.warning("could not put the old file %s back at %s: %s", aside, dest, exc)


def _copy(
    src: str,
    source: os.stat_result,
    dest: str,
    progress: Progress | None,
    aside: str | None,
    note: Note | None,
    in_use: Callable[[str], bool | None] | None,
    same: Callable[[str, str], bool] | None = None,
) -> Outcome:
    folder = os.path.dirname(dest)
    with _on("target"):
        room = os.statvfs(folder)
    free = room.f_bavail * room.f_frsize
    needed = source.st_size + ROOM_MARGIN
    if free < needed:
        return Failed(Failure.NO_ROOM, f"{needed} bytes needed, {free} free")
    with open(src, "rb", buffering=0) as reader:
        with _on("target"):
            fd, temp = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=folder)
        placed = False
        try:
            try:
                # mkstemp makes the file private; a renamed file would keep the source's mode.
                # A mount without modes refuses this, and its files are readable anyway.
                with contextlib.suppress(OSError):
                    os.fchmod(fd, source.st_mode & 0o777)
                _copy_bytes(reader.fileno(), fd, source.st_size, progress)
                with _on("target"):
                    os.fsync(fd)
                if sys.platform == "linux":
                    # So the check below reads the copy back from the disk, not from memory.
                    with contextlib.suppress(OSError):
                        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
            now = os.stat(src)
            if (now.st_size, now.st_mtime_ns) != (source.st_size, source.st_mtime_ns):
                return Failed(Failure.VERIFY_FAILED, "the source changed during the copy")
            if not (same or same_content)(src, temp):
                return Failed(Failure.VERIFY_FAILED, "the copy does not match the source")
            if in_use is not None and os.path.lexists(dest):
                for _ in range(ASKS):
                    if (used := in_use(dest)) is not None:
                        break
                    if progress is not None:
                        progress(source.st_size, source.st_size)  # a stop ends the wait
                    time.sleep(ASK_EVERY)
                if used is not False:
                    return Failed(Failure.IN_USE, dest)
            try:
                moved = _move_aside(dest, aside)
            except FileExistsError:
                return Failed(Failure.TARGET_EXISTS, dest)
            try:
                rename_new(temp, dest)
            except OSError:
                if moved:
                    _put_back(aside, dest)
                raise
            placed = True
        finally:
            if not placed:
                with contextlib.suppress(OSError):
                    if note is not None:
                        note(temp, os.lstat(temp).st_size)
                with contextlib.suppress(OSError):
                    os.unlink(temp)
    _sync_folder(folder)
    return Placed("copied")


def _copy_bytes(reader: int, writer: int, total: int, progress: Progress | None) -> None:
    done = flushed = 0
    while True:
        with _on("source"):
            chunk = os.read(reader, _CHUNK)
        if not chunk:
            return
        view = memoryview(chunk)
        with _on("target"):
            while view:
                written = os.write(writer, view)
                if written <= 0:
                    raise OSError(errno.EIO, "the disk took no bytes")
                view = view[written:]
        done += len(chunk)
        if done - flushed >= _FLUSH:
            with _on("target"):
                _flush(reader, writer, flushed, done - flushed)
            flushed = done
        if progress is not None:
            progress(done, total)


def _flush(reader: int, writer: int, offset: int, length: int) -> None:
    """Sync what was written of the copy, then drop the range from the page cache on both
    sides; a cache that cannot be dropped is no failure."""
    sync = getattr(os, "fdatasync", os.fsync)
    sync(writer)
    fadvise = getattr(os, "posix_fadvise", None)
    dontneed = getattr(os, "POSIX_FADV_DONTNEED", None)
    if fadvise is None or dontneed is None:
        return
    for fd in (reader, writer):
        with contextlib.suppress(OSError):
            fadvise(fd, offset, length, dontneed)


def _ends_hash(path: str, size: int) -> bytes:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        digest.update(handle.read(_SAMPLE))
        if size > _SAMPLE:
            handle.seek(max(_SAMPLE, size - _SAMPLE))
            digest.update(handle.read(_SAMPLE))
    return digest.digest()


def _sync_folder(folder: str) -> None:
    """Sync the folder's entries once the file has its name. The file is in place by
    then, so a folder that cannot be synced (some network and FUSE mounts) is logged,
    not a failure."""
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        logger.warning("could not sync folder %s: %s", folder, exc)
