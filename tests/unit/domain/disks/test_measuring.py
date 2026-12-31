"""A disk is tested three times a week, at night, when nothing else is going on."""

from __future__ import annotations

import errno
import shutil
from datetime import datetime, timedelta

import pytest

from mediaman.domain.disks import measuring, rules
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


def _add(conn, tmp_path, name: str) -> int:
    folder = tmp_path / name / "films"
    folder.mkdir(parents=True)
    (folder / ".mediaman-root").write_text("x")
    root = store.add_root_folder(conn, "movie", str(folder), NOON.isoformat())
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, added_at) VALUES (?, ?, ?)",
        (name, str(folder.parent), NOON.isoformat()),
    ).lastrowid
    conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, root))
    conn.commit()
    return disk


@pytest.fixture
def disk_id(conn, tmp_path) -> int:
    return _add(conn, tmp_path, "Flash")


@pytest.fixture
def measured(conn, monkeypatch):
    """Test the disk of an id at a time, which finds it as fast as told."""

    def run(disk_id: int, at: datetime, figure: int) -> None:
        monkeypatch.setattr(measuring, "now_utc", lambda: at)
        monkeypatch.setattr(speed, "measure", lambda folder, **_: figure)
        assert measuring.run(conn, places.disk(conn, disk_id), stop=lambda: False)

    return run


@pytest.fixture
def tested(measured):
    """Test the disk of an id three times, an hour apart, from a time on."""

    def run(disk_id: int, at: datetime, *figures: int) -> None:
        for hours, figure in enumerate(figures or (5, 5, 5)):
            measured(disk_id, at + timedelta(hours=hours), figure)

    return run


def _order(conn) -> list[list[str]]:
    return [[disk.name for disk in group] for group in rules.by_speed(places.disks(conn))]


@pytest.mark.parametrize(
    ("age", "now", "is_due"),
    [(6, NIGHT, False), (8, NIGHT, True), (8, NOON, False), (11, NOON, True)],
)
def test_when_a_disk_is_tested_anew(conn, disk_id, tested, age, now, is_due):
    tested(disk_id, now - timedelta(days=age))

    assert (measuring.due(conn, now) is not None) is is_due


def test_the_second_and_third_test_wait_an_hour_each_and_not_for_the_night(conn, disk_id, measured):
    for hours in range(2):
        measured(disk_id, NOON + timedelta(hours=hours), 5)
        assert measuring.due(conn, NOON + timedelta(hours=hours, minutes=59)) is None
        assert measuring.due(conn, NOON + timedelta(hours=hours + 1)) is not None


def test_a_slow_first_test_is_made_good_by_the_next(conn, disk_id, tmp_path, measured, tested):
    tested(_add(conn, tmp_path, "Archive"), NOON - timedelta(hours=2), 200, 200, 200)
    measured(disk_id, NOON, 50)
    assert _order(conn) == [["Archive"], ["Flash"]]

    disk = measuring.due(conn, NOON + timedelta(hours=1))
    assert disk is not None
    measured(disk.id, NOON + timedelta(hours=1), 500)

    assert _order(conn) == [["Flash"], ["Archive"]]


def test_one_slow_test_in_a_later_week_changes_nothing(conn, disk_id, tmp_path, measured, tested):
    tested(_add(conn, tmp_path, "Archive"), NIGHT, 200, 200, 200)
    tested(disk_id, NIGHT, 500, 460, 450)

    measured(disk_id, NIGHT + timedelta(days=7), 50)

    assert _order(conn) == [["Flash"], ["Archive"]]


def test_a_disk_that_is_slow_in_three_tests_is_ranked_lower(conn, disk_id, tmp_path, tested):
    tested(_add(conn, tmp_path, "Archive"), NIGHT, 200, 200, 200)
    tested(disk_id, NIGHT, 500, 460, 450)

    tested(disk_id, NIGHT + timedelta(days=7), 60, 50, 55)

    assert _order(conn) == [["Archive"], ["Flash"]]
    assert places.disk(conn, disk_id).speed == 60


def test_each_disk_is_tested_three_times_a_week_and_no_more(conn, disk_id, tmp_path, measured):
    tests: dict[int, list[datetime]] = {disk_id: [], _add(conn, tmp_path, "Archive"): []}
    minutes = range(0, 28 * 24 * 60, 30)
    for at in (NOON + timedelta(minutes=m) for m in minutes):
        if disk := measuring.due(conn, at):
            measured(disk.id, at, 5)
            tests[disk.id].append(at)

    for times in tests.values():
        assert len(times) >= 9
        assert all(d - a >= timedelta(days=7) for a, d in zip(times, times[3:], strict=False))


def test_nothing_is_measured_while_something_downloads(conn, disk_id):
    movie = store.add_movie(conn, tmdb_id=1, title="Night Ferry", now=NOON.isoformat())
    state.begin_grab(
        conn, tracking_id="one", kind="movie", title_id=movie, release_title="one",
        origin="press", now=NOON.isoformat(), movie_id=movie,
    )  # fmt: skip

    assert measuring.due(conn, NIGHT) is None


def test_a_disk_without_room_for_the_test_keeps_its_figure_for_some_days(
    conn, disk_id, monkeypatch, tested
):
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(9, 1, 20 * GB))
    tested(disk_id, NIGHT - timedelta(days=8))

    assert measuring.due(conn, NIGHT) is None


@pytest.mark.parametrize(
    ("free_gb", "small"), [(20, True), (100, False)], ids=["full", "with-room"]
)
def test_a_disk_that_stays_full_is_measured_with_a_small_file_once_overdue(
    conn, disk_id, monkeypatch, tested, free_gb, small
):
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(9, 1, free_gb * GB)
    )
    tested(disk_id, NOON - timedelta(days=11))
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
