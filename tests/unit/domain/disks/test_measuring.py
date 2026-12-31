"""A disk is measured weekly, at night, when nothing else is going on."""

from __future__ import annotations

import errno
import shutil
from datetime import datetime, timedelta

import pytest

from mediaman.domain.disks import measuring
from mediaman.domain.engine import state
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import places, presence, store
from mediaman.platform.storage import speed

# Local time, as the night is.
NIGHT = datetime(2026, 3, 2, 3).astimezone()
NOON = datetime(2026, 3, 2, 12).astimezone()
GB = 1024**3


@pytest.fixture(autouse=True)
def _room(monkeypatch):
    monkeypatch.setattr(measuring, "_failed", {})
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(9, 1, 100 * GB))


@pytest.fixture
def disk_id(conn, tmp_path) -> int:
    folder = tmp_path / "Flash" / "films"
    folder.mkdir(parents=True)
    (folder / ".mediaman-root").write_text("x")
    root = store.add_root_folder(conn, "movie", str(folder), NOON.isoformat())
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, added_at) VALUES ('Flash', ?, ?)",
        (str(folder.parent), NOON.isoformat()),
    ).lastrowid
    conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, root))
    conn.commit()
    return disk


def _measured(conn, at: datetime):
    conn.execute("UPDATE engine_disks SET measured_at = ?, speed = 5", (at.isoformat(),))
    conn.commit()


@pytest.mark.parametrize(
    ("age", "now", "is_due"),
    [(6, NIGHT, False), (8, NIGHT, True), (8, NOON, False), (11, NOON, True)],
)
def test_when_a_measurement_is_due(conn, disk_id, age, now, is_due):
    _measured(conn, now - timedelta(days=age))

    assert (measuring.due(conn, now) is not None) is is_due


def test_nothing_is_measured_while_something_downloads(conn, disk_id):
    movie = store.add_movie(conn, tmdb_id=1, title="Night Ferry", now=NOON.isoformat())
    state.begin_grab(
        conn, tracking_id="one", kind="movie", title_id=movie, release_title="one",
        origin="press", now=NOON.isoformat(), movie_id=movie,
    )  # fmt: skip

    assert measuring.due(conn, NIGHT) is None


def test_a_disk_without_room_for_the_test_keeps_its_figure_for_some_days(
    conn, disk_id, monkeypatch
):
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(9, 1, 20 * GB))
    _measured(conn, NIGHT - timedelta(days=8))

    assert measuring.due(conn, NIGHT) is None


@pytest.mark.parametrize(
    ("free_gb", "small"), [(20, True), (100, False)], ids=["full", "with-room"]
)
def test_a_disk_that_stays_full_is_measured_with_a_small_file_once_overdue(
    conn, disk_id, monkeypatch, free_gb, small
):
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(9, 1, free_gb * GB)
    )
    _measured(conn, NOON - timedelta(days=11))
    asked = []

    def measure(folder, *, stop, small):
        asked.append(small)
        return 1234

    monkeypatch.setattr(speed, "measure", measure)
    disk = measuring.due(conn, NOON)
    assert disk is not None and measuring.run(conn, disk, stop=lambda: False)

    assert asked == [small] and places.disk(conn, disk_id).speed == 1234


def test_a_disk_with_next_to_nothing_free_is_not_measured(conn, disk_id, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(9, 8, GB // 2))

    assert measuring.due(conn, NIGHT) is None


def test_the_figure_is_stored(conn, disk_id, monkeypatch):
    monkeypatch.setattr(speed, "measure", lambda folder, **_: 1234)
    disk = places.disk(conn, disk_id)

    assert measuring.run(conn, disk, stop=lambda: False) is True
    assert places.disk(conn, disk_id).speed == 1234


def test_no_test_starts_while_somebody_watches(conn, disk_id, monkeypatch):
    monkeypatch.setattr(speed, "measure", lambda folder, **_: pytest.fail("measured"))

    assert measuring.run(conn, places.disk(conn, disk_id), stop=lambda: True) is False


def test_a_test_that_fails_is_not_tried_again_that_day(conn, disk_id, monkeypatch):
    def fail(folder, **_):
        raise OSError(errno.EIO, "bad")

    monkeypatch.setattr(speed, "measure", fail)

    assert measuring.run(conn, places.disk(conn, disk_id), stop=lambda: False) is False
    assert measuring.due(conn, NIGHT) is None


def test_a_disks_size_is_noted_while_it_is_there_and_kept_once_it_is_not(
    conn, disk_id, tmp_path, monkeypatch
):
    measuring.note_sizes(conn)
    assert measuring.size(conn, disk_id) == 9

    # An unplugged disk leaves the folder it was at, which is on another disk.
    presence.note_seen(conn, mark_root)
    (tmp_path / "Flash" / "films" / ".mediaman-root").unlink()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(4, 1, 3))
    measuring.note_sizes(conn)

    assert measuring.size(conn, disk_id) == 9
