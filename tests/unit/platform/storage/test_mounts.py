"""Where one mount ends and the next begins, told by the mount table."""

from __future__ import annotations

import os

from mediaman.platform.storage.mounts import same_mount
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
