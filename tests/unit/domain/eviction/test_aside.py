"""What a slow disk has yet to give back of the files put aside."""

from __future__ import annotations

import os

import pytest

from mediaman.domain.eviction import aside
from mediaman.platform.storage.deletion import ASIDE


@pytest.mark.parametrize("fails", [False, True])
def test_a_file_counts_as_waiting_until_its_removal_ends(conn, tmp_path, monkeypatch, fails):
    path = tmp_path / ASIDE / ("0" * 32)
    path.parent.mkdir()
    path.write_bytes(b"x" * 100)
    seen = []

    def remove(name):
        # The name goes first, and the room comes back after.
        os.unlink(name)
        seen.append(aside.waiting(str(tmp_path)))
        if fails:
            raise OSError("the disk broke off")

    monkeypatch.setattr(aside, "remove_set_aside", remove)
    monkeypatch.setattr(aside, "_stuck", set())

    aside._remove_all(str(tmp_path))

    assert seen == [{str(path): 100}]
    assert aside.waiting(str(tmp_path)) == {}


def test_every_folder_a_library_has_is_looked_in(conn, monkeypatch):
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS", raising=False)
    root = conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at, plex_library_id)"
        " VALUES ('movie', '/disks/garage/films', 'x', '1')"
    ).lastrowid
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at)"
        " VALUES ('Garage', '/disks/garage', 1, 'x')"
    ).lastrowid
    conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, root))

    assert "/disks/garage/films" in aside.folders(conn)
