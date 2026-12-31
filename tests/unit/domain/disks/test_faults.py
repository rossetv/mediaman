"""A disk is failing after two errors of its own in a day, and well again after three clean days."""

from __future__ import annotations

import errno
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.disks import faults
from mediaman.domain.engine.library import places, store
from mediaman.platform.storage import speed

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
DAY = timedelta(days=1)


class Disk:
    def __init__(self, conn, tmp_path, monkeypatch):
        self.conn, self.now = conn, NOW
        self.folder = tmp_path / "Garage" / "films"
        self.folder.mkdir(parents=True)
        (self.folder / ".mediaman-root").write_text("x")
        root = store.add_root_folder(conn, "movie", str(self.folder), NOW.isoformat())
        self.id = conn.execute(
            "INSERT INTO engine_disks (name, path, added_at) VALUES ('Garage', ?, ?)",
            (str(self.folder.parent), NOW.isoformat()),
        ).lastrowid
        conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (self.id, root))
        conn.commit()
        self.test_fails = False
        self.tests = 0
        monkeypatch.setattr(faults, "now_utc", lambda: self.now)
        monkeypatch.setattr(speed, "clean_test", self._test)

    def _test(self, folder):
        self.tests += 1
        if self.test_fails:
            raise OSError(errno.EIO, "bad", folder)

    def error(self, code=errno.EIO, after=timedelta()):
        self.now += after
        faults.note(self.conn, str(self.folder / "a film.mkv"), OSError(code, "bad"))

    def look(self, after=DAY):
        self.now += after
        faults.look(self.conn)

    @property
    def bad(self) -> bool:
        return places.disk(self.conn, self.id).bad


@pytest.fixture
def disk(conn, tmp_path, monkeypatch) -> Disk:
    return Disk(conn, tmp_path, monkeypatch)


def test_two_errors_within_a_day_make_a_disk_failing(disk):
    disk.error()
    disk.error(after=2 * DAY)
    assert not disk.bad

    disk.error(errno.EROFS, after=timedelta(hours=1))

    assert disk.bad


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EACCES])
def test_a_full_or_closed_folder_is_no_fault_of_the_disk(disk, code):
    disk.error(code)
    disk.error(code)

    assert not disk.bad


def test_a_disk_without_its_marker_is_away_not_failing(disk):
    (disk.folder / ".mediaman-root").unlink()

    disk.error()
    disk.error()

    assert not disk.bad


def test_another_disk_in_the_place_of_a_failing_one_is_not_tested(disk):
    disk.error()
    disk.error()
    disk.conn.execute(
        "INSERT INTO engine_meta VALUES (?, '1:another')", (f"library_seen:{disk.folder}",)
    )
    disk.conn.execute("UPDATE engine_disks SET shared = 1, away_since = ?", (NOW.isoformat(),))
    (disk.folder / "Old Harbour").mkdir()

    disk.look()

    assert disk.tests == 0 and disk.bad


def test_a_failing_disk_is_well_after_three_days_of_clean_tests(disk):
    disk.error()
    disk.error()

    disk.look()
    disk.look(after=timedelta(hours=1))
    disk.look()
    assert disk.bad and disk.tests == 2

    disk.look()
    assert not disk.bad


def test_a_failed_test_starts_the_three_days_again(disk):
    disk.error()
    disk.error()
    disk.test_fails = True
    disk.look()
    disk.test_fails = False

    disk.look()
    disk.look()
    assert disk.bad

    disk.look()
    assert not disk.bad
