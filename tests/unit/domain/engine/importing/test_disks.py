"""Transfer queues: one per disk, idle until started, and no job lost to a crash."""

from __future__ import annotations

import os
import threading

import pytest

from mediaman.domain.engine.importing import disks
from mediaman.domain.engine.importing.disks import DiskQueues, same_folder_roots
from mediaman.domain.engine.importing.transfer import Failed, Failure, Placed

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

    def run(src, dest, *, keep_source, progress):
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

    def run(src, dest, *, keep_source, progress):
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

    def run(src, dest, *, keep_source, progress):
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

    def run(src, dest, *, keep_source, progress):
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

    def run(src, dest, *, keep_source, progress):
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
