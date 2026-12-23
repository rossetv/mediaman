"""What tells one file from another at the same path, on a disk that gives a new file the inode
of one just removed."""

from __future__ import annotations

import json
import os

import pytest

from mediaman.platform.storage import (
    delete_tracked_files,
    file_stamp,
    same_file,
    saw_it_go,
    still_on_disk,
)


def _file(path, size=5):
    path.write_bytes(b"x" * size)
    return str(path)


def _as_if_reused(stamp, path):
    """*stamp* as the disk would have it, had it given the file now at *path* its inode."""
    return [file_stamp(path)[0], *stamp[1:]]


@pytest.mark.parametrize("size", [5, 9])
def test_a_new_file_with_the_inode_of_a_removed_one_is_not_that_file(tmp_path, size):
    old = _file(tmp_path / "e1.mkv")
    stamp = file_stamp(old)
    os.unlink(old)
    new = _file(tmp_path / "e2.mkv", size)
    os.utime(new, ns=(1, 1))
    stamp = _as_if_reused(stamp, new)

    assert saw_it_go(old, stamp)
    assert not same_file(file_stamp(new), stamp)


def test_a_new_file_at_the_same_path_with_the_same_inode_is_not_the_one_removed(tmp_path):
    path = _file(tmp_path / "e1.mkv")
    stamp = file_stamp(path)
    os.unlink(path)
    _file(tmp_path / "e1.mkv", 9)
    stamp = _as_if_reused(stamp, path)

    assert still_on_disk({path: stamp}, wait_seconds=0) == []


def test_a_file_under_another_name_in_its_folder_did_not_go(tmp_path):
    path = _file(tmp_path / "e1.mkv")
    stamp = json.loads(json.dumps(file_stamp(path)))
    os.rename(path, tmp_path / "renamed.mkv")

    assert not saw_it_go(path, stamp)


def test_a_file_changed_where_it_is_did_not_go(tmp_path):
    path = _file(tmp_path / "e1.mkv")
    stamp = file_stamp(path)
    _file(tmp_path / "e1.mkv", 9)

    assert not saw_it_go(path, stamp, [path])


@pytest.mark.parametrize("spelt", ["{folder}//e1.mkv", "{folder}/E1.MKV"], ids=["slash", "case"])
def test_a_changed_file_did_not_go_however_its_path_is_spelt(tmp_path, spelt):
    path = _file(tmp_path / "e1.mkv")
    stamp = file_stamp(path)
    _file(tmp_path / "e1.mkv", 9)
    asked = spelt.format(folder=tmp_path)
    if not os.path.exists(asked):
        pytest.skip("this disk tells the two spellings apart")

    assert not saw_it_go(asked, stamp, [asked])


def test_a_stamp_of_an_earlier_version_still_tells_the_file(tmp_path):
    path = _file(tmp_path / "e1.mkv")
    now, found = file_stamp(path), os.lstat(path)
    folder = os.stat(tmp_path).st_ino

    assert same_file(now, [found.st_ino, found.st_ctime_ns, folder])
    assert not same_file(now, [found.st_ino, found.st_ctime_ns - 1, folder])


def test_a_hard_link_written_into_as_the_other_goes_stays(tmp_path, monkeypatch):
    from mediaman.platform.storage import deletion

    first = _file(tmp_path / "e1.mkv")
    second = str(tmp_path / "e2.mkv")
    os.link(first, second)
    stamps = {path: file_stamp(path) for path in (first, second)}
    real = deletion._unlink_regular_file

    def unlink(path, roots):
        size = real(path, roots)
        with open(second, "ab") as file:
            file.write(b"more")
        return size

    monkeypatch.setattr(deletion, "_unlink_regular_file", unlink)

    result = delete_tracked_files(
        [{"path": first}, {"path": second}], allowed_roots=[str(tmp_path)], stamps=stamps
    )

    assert result.removed == [first]
    assert os.path.exists(second)
