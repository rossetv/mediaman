"""Where one mount ends and the next begins, told by the mount table."""

from __future__ import annotations

import errno
import os

import pytest

from mediaman.platform.storage import mounts
from mediaman.platform.storage.mounts import candidates, same_mount
from tests.helpers.mountinfo import container_mounts

TV = "31 20 0:52 /Volumes/Disk1/TV {base}/lib/tv rw - virtiofs share rw"
MOVIES = "32 20 0:52 /Volumes/Disk2/Movies {base}/lib/tv/movies rw - virtiofs share rw"


def _folders(base, *names):
    for name in names:
        os.makedirs(os.path.join(base, name))


def test_a_bind_mount_inside_a_folder_is_another_mount_though_the_device_id_is_one(
    tmp_path, monkeypatch
):
    base = container_mounts(monkeypatch, tmp_path, TV, MOVIES)
    _folders(base, "lib/tv/Show", "lib/tv/movies/Film")

    assert not same_mount(f"{base}/lib/tv/movies/Film", f"{base}/lib/tv")
    assert same_mount(f"{base}/lib/tv/Show", f"{base}/lib/tv")


def test_a_folder_beside_a_mount_with_a_longer_name_is_not_across_it(tmp_path, monkeypatch):
    base = container_mounts(monkeypatch, tmp_path, TV)
    _folders(base, "lib/tv/Show", "lib/tv2")

    assert not same_mount(f"{base}/lib/tv2", f"{base}/lib/tv")


def test_without_a_mount_table_the_device_id_alone_decides(tmp_path, monkeypatch):
    container_mounts(monkeypatch, tmp_path)
    monkeypatch.setattr("mediaman.platform.storage.mounts._MOUNTINFO", str(tmp_path / "none"))
    _folders(tmp_path, "a", "b")

    assert same_mount(str(tmp_path / "a"), str(tmp_path / "b"))


def _mount(point, kind="ext4", device="8:1"):
    return f"40 20 {device} / {point} rw - {kind} disk rw"


def _sizes(monkeypatch, base, **sizes):
    """Each folder under *base* shows the size of the nearest one named, "x" for *base*/x."""

    def statvfs(path):
        parts = os.path.relpath(path, base).split(os.sep)
        total = 100
        for part in parts:
            total = sizes.get(part, total)
        return os.statvfs_result((1, 1, total, 0, 0, 0, 0, 0, 0, 255))

    monkeypatch.setattr(os, "statvfs", statvfs)


@pytest.fixture
def anywhere(monkeypatch):
    """A test's own folders may lie under /tmp, which holds no media."""
    monkeypatch.setattr(mounts, "_SYSTEM", ())


def test_disks_mounted_under_one_folder_are_offered_and_not_that_folder(
    tmp_path, monkeypatch, anywhere
):
    base = container_mounts(
        monkeypatch,
        tmp_path,
        _mount("{base}/disks"),
        _mount("{base}/disks/Garage", device="8:2"),
        _mount("{base}/disks/Shoebox", device="8:3"),
    )
    _folders(base, "disks/Garage", "disks/Shoebox", "disks/plain")
    _sizes(monkeypatch, base)

    assert candidates() == [f"{base}/disks/Garage", f"{base}/disks/Shoebox"]


def test_disks_seen_through_one_shared_folder_are_told_by_their_sizes(
    tmp_path, monkeypatch, anywhere
):
    base = container_mounts(monkeypatch, tmp_path, _mount("{base}/disks", kind="virtiofs"))
    _folders(base, "disks/Media", "disks/Archive", "disks/plain")
    os.symlink(f"{base}/disks/Media", f"{base}/disks/link")
    _sizes(monkeypatch, base, Media=200, Archive=300, link=200)

    assert candidates() == [f"{base}/disks/Archive", f"{base}/disks/Media"]


def test_a_mounted_folder_with_plain_folders_in_it_is_offered_itself(
    tmp_path, monkeypatch, anywhere
):
    base = container_mounts(monkeypatch, tmp_path, _mount("{base}/media"))
    _folders(base, "media/films", "media/tv")
    _sizes(monkeypatch, base)

    assert candidates() == [f"{base}/media"]


def test_single_files_and_what_is_no_real_filesystem_are_not_offered(
    tmp_path, monkeypatch, anywhere
):
    base = container_mounts(
        monkeypatch,
        tmp_path,
        _mount("{base}/hosts"),
        _mount("{base}/scratch", kind="tmpfs"),
        _mount("{base}/layer", kind="overlay"),
        _mount("{base}/pool", kind="fuse.mergerfs"),
    )
    _folders(base, "scratch", "layer", "pool")
    (tmp_path / "hosts").write_text("")
    _sizes(monkeypatch, base)

    assert candidates() == [f"{base}/pool"]


def test_the_systems_own_folders_are_not_offered(tmp_path, monkeypatch):
    system = ["/proc/x", "/sys/x", "/dev/shm", "/etc/x", "/run/x", "/tmp", "/tmp/x"]
    rows = [_mount(point) for point in [*system, "/runner/disk", "/disks/Flash"]]
    container_mounts(monkeypatch, tmp_path, *rows)
    monkeypatch.setattr(os.path, "isdir", lambda _path: True)

    def unreadable(_path):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "scandir", unreadable)

    assert candidates() == ["/disks/Flash", "/runner/disk"]


def test_a_disk_with_another_mounted_inside_it_is_offered_beside_that_one(
    tmp_path, monkeypatch, anywhere
):
    base = container_mounts(
        monkeypatch,
        tmp_path,
        _mount("{base}/Garage", device="8:2"),
        _mount("{base}/Garage/usb", device="8:3"),
    )
    _folders(base, "Garage/usb", "Garage/films/Film")
    _sizes(monkeypatch, base)

    assert candidates() == [f"{base}/Garage", f"{base}/Garage/usb"]


def test_a_desktops_disks_under_run_media_are_offered(tmp_path, monkeypatch):
    container_mounts(monkeypatch, tmp_path, _mount("/run/media/amy/Flash"), _mount("/run/lock"))
    monkeypatch.setattr(os.path, "isdir", lambda _path: True)

    def unreadable(_path):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "scandir", unreadable)

    assert candidates() == ["/run/media/amy/Flash"]


def test_without_a_mount_table_no_disk_is_offered(tmp_path, monkeypatch):
    monkeypatch.setattr(mounts, "_MOUNTINFO", str(tmp_path / "none"))

    assert candidates() == []
