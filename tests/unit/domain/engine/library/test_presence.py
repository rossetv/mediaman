"""A library whose disk is away is told from a new, empty one, wherever its mount point is left."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.importing import run
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import presence, store
from tests.helpers.factories import insert_media_item

ISO = "2026-03-01T12:00:00+00:00"


@pytest.fixture
def library(conn, tmp_path, monkeypatch):
    """An empty library folder that is a mount of its own, as every one is in a container."""
    monkeypatch.setattr(run.disks, "is_own_mount", lambda path: True)
    folder = tmp_path / "tv"
    folder.mkdir()
    store.add_root_folder(conn, "tv", str(folder), ISO)
    return folder


def _unplug(folder, *, incoming):
    """Leave the empty mount point, with what the download client makes again in it."""
    kept = folder.with_name("unplugged")
    folder.rename(kept)
    folder.mkdir()
    if incoming:
        (folder / ".mediaman-incoming" / "mm-tv").mkdir(parents=True)
    return kept


def test_a_new_empty_library_is_there_and_is_marked(conn, library):
    assert presence.away(conn) == []

    presence.note_seen(conn, mark_root)

    assert (library / presence.MARKER).is_file()
    assert presence.away(conn) == []


@pytest.mark.parametrize("incoming", [False, True])
def test_an_emptied_library_is_away_without_its_marker_and_there_again_with_it(
    conn, library, incoming
):
    presence.note_seen(conn, mark_root)
    disk = _unplug(library, incoming=incoming)

    presence.note_seen(conn, mark_root)

    # The mount point left behind is not marked, or it would pass for the library from then on.
    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]
    library.rename(library.with_name("mount-point"))
    disk.rename(library)
    assert presence.away(conn) == []


def test_a_marker_on_a_mount_point_does_not_pass_for_a_library_with_titles(conn, library):
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    (library / presence.MARKER).touch()
    assert presence.away(conn) == [str(library)]

    (library / "Show").mkdir()
    assert presence.away(conn) == []


def test_a_folder_that_is_a_library_again_after_it_was_removed_may_be_new(conn, library):
    presence.note_seen(conn, mark_root)
    conn.execute("DELETE FROM engine_root_folders")
    presence.note_seen(conn, mark_root)
    (library / presence.MARKER).unlink()

    store.add_root_folder(conn, "tv", str(library), ISO)

    assert presence.away(conn) == []


def test_a_library_that_cannot_be_read_is_away(conn, library, monkeypatch):
    def broken(folder):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(presence.os, "scandir", broken)

    assert presence.away(conn) == [str(library)]
