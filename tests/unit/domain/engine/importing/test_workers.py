"""Import workers: one per disk, idle until started, and one import per grab at a time."""

from __future__ import annotations

import threading

import pytest

from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.importing import disks
from mediaman.domain.engine.importing.run import ImportResult, Result
from mediaman.domain.engine.importing.workers import ImportWorkers

_WAIT = 5


def _job(tracking):
    return DownloadJob(
        client_id="1", tracking_id=tracking, name="job", status=JobStatus.COMPLETED,
        category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip


class _Importer:
    """Imports that wait for their gate; jobs "a*" go to disk A, the rest to disk B."""

    def __init__(self):
        self.gates: dict[str, threading.Event] = {}
        self.started: list[str] = []
        self.unfinished_grabs: list[tuple[int, str]] = []
        self._lock = threading.Lock()

    def root_for(self, tracking_id):
        return "/disk-a" if tracking_id.startswith("a") else "/disk-b"

    def import_job(self, job, local_path):
        return self._work(job.tracking_id)

    def resume(self, grab_id):
        return self._work(f"resumed-{grab_id}")

    def unfinished(self):
        return self.unfinished_grabs

    def _work(self, name):
        with self._lock:
            self.started.append(name)
            gate = self.gates.setdefault(name, threading.Event())
        assert gate.wait(_WAIT)
        return ImportResult(Result.IMPORTED, detail=name)

    def open(self, name):
        with self._lock:
            self.gates.setdefault(name, threading.Event()).set()


@pytest.fixture
def importer(monkeypatch):
    monkeypatch.setattr(disks, "disk_key", lambda root: 1 if root == "/disk-a" else 2)
    return _Importer()


@pytest.fixture
def workers(importer):
    made = ImportWorkers(importer)
    yield made
    for name in ("a1", "a2", "b1", "resumed-7"):
        importer.open(name)
    made.stop()


def test_nothing_runs_until_start_and_a_job_handed_over_twice_is_imported_once(importer, workers):
    first = workers.hand_over(_job("a1"), "/in/a1")
    again = workers.hand_over(_job("a1"), "/in/a1")
    assert again is first
    assert importer.started == []
    assert not any(t.name.startswith("import-disk") for t in threading.enumerate())
    workers.start()
    importer.open("a1")
    assert first.result(_WAIT).detail == "a1"
    assert importer.started == ["a1"]


def test_one_disk_imports_one_at_a_time_and_another_disk_is_not_held_up(importer, workers):
    workers.start()
    a1 = workers.hand_over(_job("a1"), "/in/a1")
    a2 = workers.hand_over(_job("a2"), "/in/a2")
    b1 = workers.hand_over(_job("b1"), "/in/b1")
    importer.open("b1")
    assert b1.result(_WAIT).detail == "b1"
    assert "a2" not in importer.started and not a2.done()
    importer.open("a1")
    importer.open("a2")
    assert [a1.result(_WAIT).detail, a2.result(_WAIT).detail] == ["a1", "a2"]


def test_unfinished_imports_are_resumed_on_their_disk(importer, workers):
    importer.unfinished_grabs = [(7, "a-seven")]
    workers.start()
    (resumed,) = workers.resume_all()
    importer.open("resumed-7")
    assert resumed.result(_WAIT).detail == "resumed-7"
