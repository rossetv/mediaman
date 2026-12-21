"""Transfer queues: one per disk, idle until started, and no job lost to a crash."""

from __future__ import annotations

import os
import threading

import pytest

from mediaman.domain.engine.importing import disks
from mediaman.domain.engine.importing.disks import DiskQueues, same_folder_roots
from mediaman.domain.engine.importing.transfer import Failed, Failure, Placed
from mediaman.platform.storage import mounts as mount_table

_WAIT = 5


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """Two target folders that count as two disks."""
    a, b = tmp_path / "disk-a", tmp_path / "disk-b"
    a.mkdir()
    b.mkdir()
    monkeypatch.setattr(disks, "disk_key", lambda folder: 1 if folder == str(a) else 2)
    return a, b


@pytest.fixture
def queues_of():
    made = []

    def make(run):
        made.append(DiskQueues(run))
        return made[-1]

    yield make
    for queues in made:
        queues.stop()


def test_nothing_runs_until_start_and_one_disk_runs_one_job_at_a_time(folders, queues_of):
    a, _b = folders
    order, running, most = [], [0], [0]
    lock = threading.Lock()

    def run(src, dest, *, keep_source, progress, aside):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        order.append(src)
        with lock:
            running[0] -= 1
        return Placed("renamed")

    queues = queues_of(run)
    jobs = [queues.submit(f"/in/{n}.mkv", str(a / f"{n}.mkv")) for n in range(3)]
    assert not any(job.result.done() for job in jobs) and order == []
    queues.start()
    assert [job.result.result(_WAIT) for job in jobs] == [Placed("renamed")] * 3
    assert order == ["/in/0.mkv", "/in/1.mkv", "/in/2.mkv"] and most[0] == 1


def test_a_slow_copy_on_one_disk_does_not_hold_up_another(folders, queues_of):
    a, b = folders
    release = threading.Event()

    def run(src, dest, *, keep_source, progress, aside):
        if dest.startswith(str(a)):
            release.wait(_WAIT)
        return Placed("copied")

    queues = queues_of(run)
    queues.start()
    slow = queues.submit("/in/big.mkv", str(a / "big.mkv"))
    quick = queues.submit("/in/small.mkv", str(b / "small.mkv"))
    assert quick.result.result(_WAIT) == Placed("copied")
    assert not slow.result.done()
    release.set()
    assert slow.result.result(_WAIT) == Placed("copied")


def test_a_job_reports_its_copy_progress(folders, queues_of):
    a, _b = folders
    halfway = threading.Event()
    go_on = threading.Event()

    def run(src, dest, *, keep_source, progress, aside):
        progress(50, 100)
        halfway.set()
        go_on.wait(_WAIT)
        progress(100, 100)
        return Placed("copied")

    queues = queues_of(run)
    queues.start()
    job = queues.submit("/in/a.mkv", str(a / "a.mkv"))
    assert halfway.wait(_WAIT) and job.progress == (50, 100)
    go_on.set()
    job.result.result(_WAIT)
    assert job.progress == (100, 100)


def test_a_job_that_raises_does_not_stop_the_queue(folders, queues_of):
    a, _b = folders

    def run(src, dest, *, keep_source, progress, aside):
        if src.endswith("bad.mkv"):
            raise RuntimeError("boom")
        return Placed("renamed")

    queues = queues_of(run)
    bad = queues.submit("/in/bad.mkv", str(a / "bad.mkv"))
    good = queues.submit("/in/good.mkv", str(a / "good.mkv"))
    queues.start()
    with pytest.raises(RuntimeError):
        bad.result.result(_WAIT)
    assert good.result.result(_WAIT) == Placed("renamed")


def test_stop_cancels_jobs_still_queued(folders, queues_of):
    a, _b = folders
    started, release = threading.Event(), threading.Event()

    def run(src, dest, *, keep_source, progress, aside):
        started.set()
        release.wait(_WAIT)
        return Placed("copied")

    queues = queues_of(run)
    queues.start()
    first = queues.submit("/in/1.mkv", str(a / "1.mkv"))
    started.wait(_WAIT)
    waiting = queues.submit("/in/2.mkv", str(a / "2.mkv"))
    stopper = threading.Thread(target=queues.stop)
    stopper.start()
    release.set()
    stopper.join(_WAIT)
    assert first.result.result(_WAIT) == Placed("copied")
    assert waiting.result.cancelled()


def test_a_missing_target_folder_fails_the_job_at_once(tmp_path):
    src = tmp_path / "a.mkv"
    src.write_bytes(b"x")
    job = DiskQueues().submit(str(src), str(tmp_path / "gone" / "a.mkv"))
    outcome = job.result.result(0)
    assert isinstance(outcome, Failed) and outcome.failure is Failure.TARGET_FOLDER_MISSING


def test_roots_that_are_one_folder_are_found(tmp_path):
    tv, movies = tmp_path / "tv", tmp_path / "movies"
    tv.mkdir()
    movies.mkdir()
    os.symlink(tv, tmp_path / "shows")
    roots = [str(tv), str(movies), str(tmp_path / "shows"), str(tv) + "/", str(tmp_path / "gone")]
    assert same_folder_roots(roots) == [[str(tv), str(tmp_path / "shows"), str(tv) + "/"]]


@pytest.fixture
def container(tmp_path, monkeypatch):
    """Folders laid out as a container's bind mounts that all report one device id, and a
    mount table, written by the test, to say which host folder each one is."""
    base = os.path.realpath(tmp_path)
    for name in ("tv/Show", "tv2", "movies", "media library", "ro-tv", "all/TV"):
        os.makedirs(os.path.join(base, name))
    table = tmp_path / "mountinfo"

    def mount(*lines: str) -> None:
        rows = ["20 1 0:30 / / rw,relatime - overlay overlay rw", *lines]
        table.write_text("".join(f"{row.format(base=base)}\n" for row in rows))

    monkeypatch.setattr(mount_table, "_MOUNTINFO", str(table))
    return base, mount


def test_two_bind_mounts_with_one_device_id_are_two_disks(container):
    base, mount = container
    mount(
        "31 20 0:52 /Volumes/Disk1/TV {base}/tv rw - virtiofs share rw",
        "32 20 0:52 /Volumes/Disk2/Movies {base}/movies rw - virtiofs share rw",
    )
    assert disks.disk_key(f"{base}/tv") != disks.disk_key(f"{base}/movies")
    assert disks.disk_key(f"{base}/tv") == disks.disk_key(f"{base}/tv/Show")


def test_a_folder_beside_a_mount_with_a_longer_name_is_not_on_it(container):
    base, mount = container
    mount("31 20 0:52 /Volumes/Disk1/TV {base}/tv rw - virtiofs share rw")
    assert disks.disk_key(f"{base}/tv2") != disks.disk_key(f"{base}/tv")
    assert disks.disk_key(f"{base}/tv2") == disks.disk_key(f"{base}/all")


def test_a_mount_point_with_a_space_is_read(container):
    base, mount = container
    mount(r"31 20 0:52 /Volumes/Disk1/Lib {base}/media\040library rw - virtiofs share rw")
    assert disks.disk_key(f"{base}/media library") != disks.disk_key(f"{base}/all")


def test_a_missing_folder_still_fails_with_a_mount_table(container):
    base, mount = container
    mount()
    with pytest.raises(OSError):
        disks.disk_key(f"{base}/gone")


def test_two_mounts_of_one_host_folder_are_one_folder_and_one_disk(container):
    base, mount = container
    mount(
        "31 20 0:52 /Volumes/Disk1/TV {base}/tv rw - virtiofs share rw",
        "32 20 0:52 /Volumes/Disk1/TV {base}/ro-tv ro - virtiofs share rw",
        "33 20 0:52 /Volumes/Disk1 {base}/all ro - virtiofs share rw",
        "34 20 0:52 /Volumes/Disk2/TV {base}/movies rw - virtiofs share rw",
    )
    roots = [f"{base}/tv", f"{base}/ro-tv", f"{base}/all/TV", f"{base}/movies"]
    assert disks.same_folder_roots(roots) == [[f"{base}/tv", f"{base}/ro-tv", f"{base}/all/TV"]]
    assert disks.disk_key(f"{base}/tv") == disks.disk_key(f"{base}/ro-tv")
