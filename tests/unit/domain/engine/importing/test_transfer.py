"""Placing a file: a rename on one disk, a checked copy across disks, and nothing lost."""

from __future__ import annotations

import ctypes
import errno
import os
import stat

import pytest

from mediaman.domain.engine.importing import transfer as tr
from mediaman.domain.engine.importing.transfer import Failed, Failure, Placed, transfer

_real_rename = os.rename

_real_write = os.write


@pytest.fixture(autouse=True)
def _small_blocks(monkeypatch):
    monkeypatch.setattr(tr, "_CHUNK", 1000)
    monkeypatch.setattr(tr, "_SAMPLE", 512)


@pytest.fixture(autouse=True)
def _renamed_by_os(request, monkeypatch):
    """As on a system that has no rename that refuses a target, where a test says how one goes."""
    if "refusing" not in request.fixturenames:
        monkeypatch.setattr(tr, "_RENAME", None)


@pytest.fixture
def refusing():
    if tr._RENAME is None:
        pytest.skip("this system has no rename that refuses a target")


@pytest.fixture
def paths(tmp_path):
    incoming = tmp_path / "incoming"
    library = tmp_path / "library" / "Some Show (2020)"
    incoming.mkdir()
    library.mkdir(parents=True)
    src = incoming / "Some.Show.S01E01.mkv"
    src.write_bytes(os.urandom(5000))
    os.chmod(src, 0o644)
    return src, library / "Some Show - S01E01.mkv"


def _cross_device(src, dest):
    if tr.TEMP_PREFIX in str(src):
        return _real_rename(src, dest)
    raise OSError(errno.EXDEV, "Invalid cross-device link")


@pytest.fixture
def other_disk(monkeypatch):
    monkeypatch.setattr(os, "rename", _cross_device)
    monkeypatch.setattr(os, "link", _cross_device)


class _Room:
    def __init__(self, free):
        self.f_bavail, self.f_frsize = free, 1


def _free(monkeypatch, free):
    monkeypatch.setattr(os, "statvfs", lambda _folder: _Room(free))


def _leftovers(folder):
    return [name for name in os.listdir(folder) if name.startswith(tr.TEMP_PREFIX)]


def test_on_one_disk_the_file_is_renamed_and_needs_no_room(paths, monkeypatch):
    src, dest = paths
    data = src.read_bytes()
    _free(monkeypatch, 0)
    assert transfer(str(src), str(dest)) == Placed("renamed")
    assert dest.read_bytes() == data and not src.exists()


def test_a_different_file_at_the_target_is_never_replaced(paths):
    src, dest = paths
    dest.write_bytes(b"an older file")
    data = src.read_bytes()
    assert transfer(str(src), str(dest)) == Failed(Failure.TARGET_EXISTS, str(dest))
    assert dest.read_bytes() == b"an older file" and src.read_bytes() == data


def test_a_target_already_holding_this_file_counts_as_placed(paths):
    src, dest = paths
    dest.write_bytes(src.read_bytes())
    assert transfer(str(src), str(dest)) == Placed("already")
    assert src.exists()


def test_across_disks_the_file_is_copied_checked_and_the_source_kept(paths, other_disk):
    src, dest = paths
    data = src.read_bytes()
    seen = []
    assert transfer(str(src), str(dest), progress=lambda d, t: seen.append((d, t))) == Placed(
        "copied"
    )
    assert dest.read_bytes() == data and src.read_bytes() == data
    assert os.stat(dest).st_mode & 0o777 == 0o644
    assert seen[0] == (1000, 5000) and seen[-1] == (5000, 5000)
    assert _leftovers(dest.parent) == []


def test_across_disks_without_copy_nothing_is_moved_or_written(paths, other_disk):
    src, dest = paths
    assert transfer(str(src), str(dest), copy=False) == Failed(Failure.NEEDS_COPY, str(src))
    assert src.exists() and not dest.exists()
    assert _leftovers(dest.parent) == []


def test_a_progress_that_raises_ends_the_copy_and_leaves_no_temp(paths, other_disk):
    src, dest = paths

    def stop(_done, _total):
        raise RuntimeError("stopped")

    noted = []
    with pytest.raises(RuntimeError):
        transfer(str(src), str(dest), progress=stop, note=lambda *file: noted.append(file))
    assert src.exists() and not dest.exists()
    assert _leftovers(dest.parent) == []
    [(part, size)] = noted
    assert os.path.dirname(part) == str(dest.parent) and size == 1000


def test_a_copy_without_room_writes_nothing(paths, other_disk, monkeypatch):
    src, dest = paths
    _free(monkeypatch, 5000 + tr.ROOM_MARGIN - 1)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.NO_ROOM
    assert os.listdir(dest.parent) == [] and src.exists()


def test_a_disk_filling_up_mid_copy_is_no_room_and_leaves_no_temp(paths, other_disk, monkeypatch):
    src, dest = paths

    def full(fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "write", full)
    outcome = transfer(str(src), str(dest))
    monkeypatch.undo()
    assert isinstance(outcome, Failed) and outcome.failure is Failure.NO_ROOM
    assert os.listdir(dest.parent) == [] and src.exists()


def test_short_writes_are_carried_on_until_every_byte_is_written(paths, other_disk, monkeypatch):
    src, dest = paths
    monkeypatch.setattr(os, "write", lambda fd, data: _real_write(fd, bytes(data[:7])))
    assert transfer(str(src), str(dest)) == Placed("copied")
    monkeypatch.undo()
    assert dest.read_bytes() == src.read_bytes()


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda data: data[:-1], id="bytes dropped"),
        pytest.param(lambda data: data[:-1] + bytes([data[-1] ^ 1]), id="last byte changed"),
    ],
)
def test_a_copy_that_does_not_match_the_source_is_not_placed(
    paths, other_disk, monkeypatch, damage
):
    src, dest = paths
    data = src.read_bytes()

    written = [0]

    def lying_write(fd, chunk):
        chunk = bytes(chunk)
        written[0] += len(chunk)
        _real_write(fd, damage(chunk) if written[0] == len(data) else chunk)
        return len(chunk)

    monkeypatch.setattr(os, "write", lying_write)
    outcome = transfer(str(src), str(dest))
    monkeypatch.undo()
    assert isinstance(outcome, Failed) and outcome.failure is Failure.VERIFY_FAILED
    assert os.listdir(dest.parent) == [] and src.read_bytes() == data


def test_a_source_that_changes_during_the_copy_fails_the_check(paths, other_disk):
    src, dest = paths

    def rewrite_a_later_block(done, total):
        if done == 1000:
            with open(src, "r+b") as handle:
                handle.seek(2500)
                handle.write(b"changed")
            os.utime(src, ns=(0, 0))

    outcome = transfer(str(src), str(dest), progress=rewrite_a_later_block)
    assert isinstance(outcome, Failed) and outcome.failure is Failure.VERIFY_FAILED
    assert not dest.exists()


def test_a_file_appearing_at_the_target_during_the_copy_is_kept(paths, other_disk):
    src, dest = paths

    def someone_else_writes(done, total):
        if done == total:
            dest.write_bytes(b"not ours")

    outcome = transfer(str(src), str(dest), progress=someone_else_writes)
    assert outcome == Failed(Failure.TARGET_EXISTS, str(dest))
    assert dest.read_bytes() == b"not ours" and _leftovers(dest.parent) == []


def test_keep_source_links_on_one_disk(paths):
    src, dest = paths
    assert transfer(str(src), str(dest), keep_source=True) == Placed("linked")
    assert os.path.samefile(src, dest)


@pytest.mark.parametrize("code", [errno.EXDEV, errno.EPERM])
def test_keep_source_copies_when_a_link_cannot_be_made(paths, monkeypatch, code):
    src, dest = paths

    def no_link(*_a, **_k):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "link", no_link)
    assert transfer(str(src), str(dest), keep_source=True) == Placed("copied")
    assert dest.read_bytes() == src.read_bytes()


def test_a_vanished_source_is_named(paths):
    src, dest = paths
    src.unlink()
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.SOURCE_VANISHED


def test_a_source_removed_just_before_the_rename_is_named(paths, monkeypatch):
    src, dest = paths

    def gone(a, b):
        os.unlink(a)
        return _real_rename(a, b)

    monkeypatch.setattr(os, "rename", gone)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.SOURCE_VANISHED


def test_a_denied_rename_is_permission_denied_and_moves_nothing(paths, monkeypatch):
    src, dest = paths

    def denied(*_a, **_k):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(os, "rename", denied)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.PERMISSION_DENIED
    assert src.exists() and not dest.exists()


def test_a_missing_target_folder_is_not_created(paths):
    src, dest = paths
    dest = dest.parent / "Season 01" / dest.name
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.TARGET_FOLDER_MISSING
    assert not dest.parent.exists() and src.exists()


def test_a_folder_given_as_source_is_not_a_file(paths, tmp_path):
    _src, dest = paths
    outcome = transfer(str(tmp_path / "incoming"), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.NOT_A_FILE


@pytest.mark.parametrize("disks", ["one disk", "two disks"])
def test_a_folder_that_cannot_be_synced_does_not_fail_a_placed_file(paths, monkeypatch, disks):
    src, dest = paths
    data = src.read_bytes()
    real_fsync = os.fsync

    def folder_sync_fails(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", folder_sync_fails)
    if disks == "two disks":
        monkeypatch.setattr(os, "rename", _cross_device)
    assert isinstance(transfer(str(src), str(dest)), Placed)
    assert dest.read_bytes() == data


def _download_on_another_disk(monkeypatch, src):
    def rename(a, b):
        if os.fspath(a) == str(src):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        _real_rename(a, b)

    monkeypatch.setattr(os, "rename", rename)


@pytest.mark.parametrize("disk", ["same", "other"])
def test_the_old_file_named_aside_goes_there_as_the_new_file_takes_its_name(
    paths, monkeypatch, disk
):
    src, dest = paths
    dest.write_bytes(b"an older file")
    aside = dest.parent / ".mediaman-old-1"
    data = src.read_bytes()
    if disk == "other":
        _download_on_another_disk(monkeypatch, src)
    outcome = transfer(str(src), str(dest), aside=str(aside))
    assert outcome == Placed("renamed" if disk == "same" else "copied")
    assert dest.read_bytes() == data and aside.read_bytes() == b"an older file"


def test_a_rename_that_needs_a_copy_leaves_the_old_file_at_its_name(paths, monkeypatch):
    src, dest = paths
    dest.write_bytes(b"an older file")
    aside = dest.parent / ".mediaman-old-1"
    _download_on_another_disk(monkeypatch, src)
    outcome = transfer(str(src), str(dest), copy=False, aside=str(aside))
    assert outcome == Failed(Failure.NEEDS_COPY, str(src))
    assert dest.read_bytes() == b"an older file" and not aside.exists()


def test_an_old_file_whose_aside_is_taken_is_never_replaced(paths):
    src, dest = paths
    dest.write_bytes(b"an older file")
    aside = dest.parent / ".mediaman-old-1"
    aside.write_bytes(b"another old file")
    outcome = transfer(str(src), str(dest), aside=str(aside))
    assert outcome == Failed(Failure.TARGET_EXISTS, str(dest))
    assert dest.read_bytes() == b"an older file" and aside.read_bytes() == b"another old file"


def test_a_copy_syncs_and_drops_from_the_cache_at_each_flush_mark(paths, other_disk, monkeypatch):
    src, dest = paths
    monkeypatch.setattr(tr, "_FLUSH", 2000)
    events = []
    monkeypatch.setattr(os, "fdatasync", lambda fd: events.append(("sync", fd)), raising=False)
    monkeypatch.setattr(
        os,
        "posix_fadvise",
        lambda fd, offset, length, advice: events.append(("drop", fd, offset, length, advice)),
        raising=False,
    )
    monkeypatch.setattr(os, "POSIX_FADV_DONTNEED", 4, raising=False)
    assert transfer(str(src), str(dest)) == Placed("copied")
    # A whole-file drop after the final sync has a length of 0.
    marks = [e for e in events if e[0] == "sync" or e[3] > 0]
    assert [(e[0], *e[2:]) for e in marks] == [
        ("sync",),
        ("drop", 0, 2000, 4),
        ("drop", 0, 2000, 4),
        ("sync",),
        ("drop", 2000, 2000, 4),
        ("drop", 2000, 2000, 4),
    ]
    writer = marks[0][1]
    assert {marks[1][1], marks[2][1]} == {marks[4][1], marks[5][1]}
    assert writer in {marks[1][1], marks[2][1]} and marks[1][1] != marks[2][1]
    assert dest.read_bytes() == src.read_bytes()


def test_a_failed_sync_mid_copy_fails_it_and_leaves_no_temp(paths, other_disk, monkeypatch):
    src, dest = paths
    monkeypatch.setattr(tr, "_FLUSH", 2000)

    def broken(_fd):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(os, "fdatasync", broken, raising=False)
    outcome = transfer(str(src), str(dest))
    monkeypatch.undo()
    assert isinstance(outcome, Failed) and outcome.failure is Failure.IO_ERROR
    assert os.listdir(dest.parent) == [] and src.exists()


def _one_lands_after_the_last_look(monkeypatch, dest, *, looks=1):
    looked, made = tr._move_aside, []

    def then_one_lands(*args):
        moved = looked(*args)
        made.append(args)
        if len(made) == looks:
            dest.write_bytes(b"an import")
        return moved

    monkeypatch.setattr(tr, "_move_aside", then_one_lands)


def test_a_file_that_lands_at_the_target_at_the_last_moment_is_not_replaced(
    paths, monkeypatch, refusing
):
    src, dest = paths
    _one_lands_after_the_last_look(monkeypatch, dest)
    # No look at all would see it.
    monkeypatch.setattr(os.path, "lexists", lambda _path: False)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.TARGET_EXISTS
    assert dest.read_bytes() == b"an import" and src.exists()


def test_a_file_that_lands_as_a_copy_ends_is_not_replaced_and_no_part_is_left(
    paths, other_disk, monkeypatch
):
    src, dest = paths
    # The second look is the copy's own, just before it takes the name.
    _one_lands_after_the_last_look(monkeypatch, dest, looks=2)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.TARGET_EXISTS
    assert dest.read_bytes() == b"an import" and src.exists()
    assert _leftovers(dest.parent) == []


def test_a_folder_that_permits_no_rename_at_all_is_told_as_that(paths, monkeypatch):
    src, dest = paths

    def not_permitted(*_args):
        ctypes.set_errno(errno.EPERM)
        return -1

    def denied(*_args):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(tr, "_RENAME", not_permitted)
    monkeypatch.setattr(os, "rename", denied)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.PERMISSION_DENIED
    assert "not permitted" in outcome.detail
    assert src.exists() and not dest.exists()


@pytest.mark.parametrize("refusal", [errno.EINVAL, errno.EPERM])
def test_a_file_system_without_such_a_rename_is_renamed_on_all_the_same(
    paths, monkeypatch, refusal
):
    src, dest = paths

    def not_here(_src, _dest):
        ctypes.set_errno(refusal)
        return -1

    monkeypatch.setattr(tr, "_RENAME", not_here)
    assert transfer(str(src), str(dest)) == Placed("renamed")
    dest.unlink()
    src.write_bytes(b"another")
    _one_lands_after_the_last_look(monkeypatch, dest)
    outcome = transfer(str(src), str(dest))
    assert isinstance(outcome, Failed) and outcome.failure is Failure.TARGET_EXISTS
    assert dest.read_bytes() == b"an import"


def _whole(src, dest, *, stop=lambda: False, progress=lambda _done, _total: None):
    return tr.copy_whole(str(src), str(dest), progress=progress, stop=stop)


def _changed_in_the_middle(data):
    return data[:2500] + bytes([data[2500] ^ 1]) + data[2501:]


def test_a_whole_copy_is_a_file_of_its_own_even_on_one_disk(paths):
    src, dest = paths
    data = src.read_bytes()
    seen = []

    assert _whole(src, dest, progress=lambda d, t: seen.append((d, t))) == Placed("copied")

    assert dest.read_bytes() == data and src.read_bytes() == data
    assert not os.path.samefile(src, dest)
    assert seen[-1] == (5000, 5000) and _leftovers(dest.parent) == []


def test_a_whole_copy_that_differs_only_in_the_middle_is_not_placed(paths, monkeypatch):
    src, dest = paths
    data = src.read_bytes()
    monkeypatch.setattr(
        os, "write", lambda fd, chunk: _real_write(fd, _garbled(bytes(chunk), data))
    )

    outcome = _whole(src, dest)
    monkeypatch.undo()

    assert isinstance(outcome, Failed) and outcome.failure is Failure.VERIFY_FAILED
    assert os.listdir(dest.parent) == [] and src.read_bytes() == data


def _garbled(chunk, data):
    """*chunk* of *data*, with one byte wrong where it is the third block of 1000."""
    return bytes([chunk[0] ^ 1]) + chunk[1:] if chunk == data[2000:3000] else chunk


def test_the_same_file_already_at_the_target_is_said_to_be_there_and_left(paths):
    src, dest = paths
    dest.write_bytes(src.read_bytes())
    before = os.stat(dest)

    assert _whole(src, dest) == Placed("already")

    assert os.stat(dest).st_ino == before.st_ino and os.stat(dest).st_mtime_ns == before.st_mtime_ns


def test_another_file_at_the_target_stays_though_both_ends_match(paths):
    src, dest = paths
    other = _changed_in_the_middle(src.read_bytes())
    dest.write_bytes(other)

    assert _whole(src, dest) == Failed(Failure.TARGET_EXISTS, str(dest))

    assert dest.read_bytes() == other


def test_the_source_under_its_own_name_or_a_link_of_it_is_no_copy(paths):
    src, dest = paths
    os.link(src, dest)

    for target in (src, dest):
        assert _whole(src, target) == Failed(Failure.TARGET_EXISTS, str(target))


def test_a_file_appearing_at_the_target_during_a_whole_copy_is_kept(paths):
    src, dest = paths

    def someone_else_writes(done, total):
        if done == total:
            dest.write_bytes(b"not ours")

    outcome = _whole(src, dest, progress=someone_else_writes)

    assert outcome == Failed(Failure.TARGET_EXISTS, str(dest))
    assert dest.read_bytes() == b"not ours" and _leftovers(dest.parent) == []


# Five blocks copied, then the source and the copy compared, five blocks each.
@pytest.mark.parametrize("block", [1, 7, 12])
def test_a_stop_during_the_copy_or_the_comparing_places_nothing(paths, block):
    src, dest = paths
    data = src.read_bytes()
    asked = iter(range(100))

    outcome = _whole(src, dest, stop=lambda: next(asked) == block)

    assert outcome == Failed(Failure.STOPPED, str(src))
    assert os.listdir(dest.parent) == [] and src.read_bytes() == data


def _copy_by(how, src, dest):
    if how == "whole":
        return _whole(src, dest)
    return transfer(str(src), str(dest))


@pytest.mark.parametrize("how", ["whole", "import"])
@pytest.mark.parametrize(
    ("call", "code", "side"),
    [("read", errno.EIO, "source"), ("write", errno.EROFS, "target")],
)
def test_a_disk_error_in_a_copy_says_its_code_and_its_side(
    paths, other_disk, monkeypatch, how, call, code, side
):
    src, dest = paths

    def broken(*_args):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, call, broken)
    outcome = _copy_by(how, src, dest)
    monkeypatch.undo()

    assert (outcome.errno, outcome.side) == (code, side)
    assert os.listdir(dest.parent) == [] and src.exists()


@pytest.mark.parametrize("side", ["source", "target"])
def test_a_read_error_while_comparing_says_which_file_it_was(paths, monkeypatch, side):
    src, dest = paths
    dest.write_bytes(src.read_bytes())
    failing = os.stat(src if side == "source" else dest).st_ino
    real_open = open

    class Broken:
        def __init__(self, handle):
            self.fileno, self.close = handle.fileno, handle.close

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

        def read(self, _size):
            raise OSError(errno.EIO, "Input/output error")

    def opening(path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        return Broken(handle) if os.fstat(handle.fileno()).st_ino == failing else handle

    monkeypatch.setattr("builtins.open", opening)
    outcome = _whole(src, dest)
    monkeypatch.undo()

    assert (outcome.errno, outcome.side) == (errno.EIO, side)
