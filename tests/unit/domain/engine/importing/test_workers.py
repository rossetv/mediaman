"""Import workers: one per disk, idle until started, and one import per grab at a time."""

from __future__ import annotations

import errno
import itertools
import os
import sqlite3
import threading
from datetime import datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.importing import disks
from mediaman.domain.engine.importing import transfer as transfer_module
from mediaman.domain.engine.importing.run import Importer, ImportResult, Result
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.importing.workers import ImportWorkers
from mediaman.domain.engine.library import store
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.platform.db.connection import _configure_connection
from mediaman.platform.storage import disk_reads
from tests.helpers.factories import insert_media_item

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

    def is_look_over(self, tracking_id):
        return tracking_id.startswith("a-look")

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


def test_a_look_through_a_finished_folder_holds_up_no_import_of_its_disk(importer, workers):
    workers.start()
    look = workers.hand_over(_job("a-look"), "/x")
    imported = workers.hand_over(_job("a1"), "/x")
    importer.open("a1")
    assert imported.result(_WAIT).detail == "a1" and not look.done()
    importer.open("a-look")


def test_a_disk_that_hangs_holds_up_neither_the_hand_over_nor_another_disks_imports(
    importer, workers, monkeypatch
):
    answers, waited_out = threading.Event(), []
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)

    def disk_key(root):
        if root == "/disk-a" and not answers.wait(_WAIT):
            waited_out.append(root)
        return root

    monkeypatch.setattr(disks, "disk_key", disk_key)
    workers.start()
    try:
        workers.hand_over(_job("a1"), "/in/a1")
        b1 = workers.hand_over(_job("b1"), "/in/b1")
        importer.open("b1")
        assert b1.result(_WAIT).detail == "b1"
        assert not waited_out
    finally:
        answers.set()


def test_the_tidy_runs_apart_and_not_again_while_one_hangs(importer, workers):
    answers, tidied = threading.Event(), []

    def sweep_leftovers():
        tidied.append(threading.current_thread())
        answers.wait(_WAIT)

    importer.sweep_leftovers = sweep_leftovers
    workers.start()
    try:
        workers.tidy()
        workers.tidy()
        a1 = workers.hand_over(_job("a1"), "/in/a1")
        importer.open("a1")
        assert a1.result(_WAIT).detail == "a1"
        assert len(tidied) == 1 and tidied[0] is not threading.current_thread()
    finally:
        answers.set()


def test_unfinished_imports_are_resumed_on_their_disk(importer, workers):
    importer.unfinished_grabs = [(7, "a-seven")]
    workers.start()
    resumed = workers.resume_all()["a-seven"]
    importer.open("resumed-7")
    assert resumed.result(_WAIT).detail == "resumed-7"


# --- with the real importer: copies wait on their disk's transfer queue ------------

_NOW = "2026-01-01T12:00:00+00:00"
_real_rename = os.rename


@pytest.fixture
def connect(db_path, conn):
    """A connection per thread, as the workers use the importer."""
    local, opened = threading.local(), []

    def get():
        if not hasattr(local, "conn"):
            # Not tied to its thread, so the fixture can close it after the worker is gone.
            local.conn = sqlite3.connect(str(db_path), check_same_thread=False)
            _configure_connection(local.conn)
            opened.append(local.conn)
        return local.conn

    yield get
    for one in opened:
        one.close()


@pytest.fixture
def library(conn, tmp_path, monkeypatch):
    """A show of two episodes; the download of the first sits on another disk."""
    monkeypatch.setattr(transfer_module, "_CHUNK", 1000)
    root = tmp_path / "tv"
    (root / "Other Show").mkdir(parents=True)
    root_id = store.add_root_folder(conn, "tv", str(root), _NOW)
    series = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=_NOW, root_folder_id=root_id, path="Example Show"
    )
    downloads = {}
    for number, tracking in ((1, "trk-far"), (2, "trk-near")):
        episode = store.add_episode(conn, series, 1, number, title=f"Part {number}")
        release = f"Example.Show.S01E0{number}.1080p.WEB-DL.x264-GRP"
        folder = root / ".mediaman-incoming" / release
        folder.mkdir(parents=True)
        (folder / f"{release}.mkv").write_bytes(os.urandom(5000))
        grab = state.begin_grab(
            conn, tracking_id=tracking, kind="tv", title_id=series, release_title=release,
            origin="press", now=_NOW, episode_ids=[episode], movie_id=None,
        )  # fmt: skip
        state.set_grab_state(conn, grab, "completed", _NOW)
        downloads[tracking] = (grab, folder)
    far = str(downloads["trk-far"][1] / "Example.Show.S01E01.1080p.WEB-DL.x264-GRP.mkv")

    def rename(src, dest):
        if os.fspath(src) == far:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        _real_rename(src, dest)

    monkeypatch.setattr(transfer_module, "_RENAME", None)
    monkeypatch.setattr(os, "rename", rename)
    return downloads


class _Copier:
    """Real copies that stop part-way until opened, and count what they were given."""

    def __init__(self):
        self.copying, self.gate = threading.Event(), threading.Event()
        self.given: list[str] = []

    def __call__(self, src, dest, *, keep_source, progress, aside):
        self.given.append(src)

        def held(done, total):
            self.copying.set()
            assert self.gate.wait(_WAIT)
            progress(done, total)

        return transfer_module.transfer(
            src, dest, keep_source=keep_source, progress=held, aside=aside
        )


def _real_workers(connect, copier):
    importer = Importer(connect, clock=lambda: _NOW, read=lambda _p: 3000.0)
    return ImportWorkers(importer, disks.DiskQueues(copier))


def _grab_steps(connect, grab):
    rows = connect().execute(
        "SELECT step FROM engine_import_steps WHERE grab_id = ? ORDER BY id", (grab,)
    )
    return [r["step"] for r in rows]


def _placed(tmp_path):
    folder = tmp_path / "tv" / "Example Show" / "Season 1"
    names = sorted(p.name for p in folder.iterdir()) if folder.exists() else []
    return [n for n in names if not n.startswith(".")], [n for n in names if n.startswith(".")]


def test_a_rename_onto_a_disk_is_not_held_up_by_a_copy_onto_it(connect, library, tmp_path):
    copier = _Copier()
    workers = _real_workers(connect, copier)
    workers.start()
    try:
        far_grab, far_folder = library["trk-far"]
        far = workers.hand_over(_job("trk-far"), str(far_folder))
        assert copier.copying.wait(_WAIT)
        near = workers.hand_over(_job("trk-near"), str(library["trk-near"][1]))
        assert near.result(_WAIT).result is Result.IMPORTED
        assert not far.done() and _grab_steps(connect, far_grab) == ["transferring"]
        # The file's own size stands in until its copy reports.
        assert workers.copying("trk-far") == (0, 5000)
        assert workers.copying("trk-near") is None
        copier.gate.set()
        assert far.result(_WAIT).result is Result.IMPORTED
        assert _grab_steps(connect, far_grab) == ["done"]
        assert state.get_grab(connect(), far_grab)["state"] == "imported"
        assert len(_placed(tmp_path)[0]) == 2
    finally:
        copier.gate.set()
        workers.stop()


def test_stop_ends_a_running_copy_and_a_restart_finishes_it(connect, library, tmp_path):
    copier = _Copier()
    workers = _real_workers(connect, copier)
    workers.start()
    far_grab, far_folder = library["trk-far"]
    far = workers.hand_over(_job("trk-far"), str(far_folder))
    assert copier.copying.wait(_WAIT)
    stopper = threading.Thread(target=workers.stop)
    stopper.start()
    # The stop has to be under way when the copy takes its next block.
    for _ in range(_WAIT * 100):
        if workers._transfers._stopping.is_set():
            break
        stopper.join(0.01)
    copier.gate.set()
    stopper.join(_WAIT)
    assert not stopper.is_alive()
    assert far.cancelled()
    assert workers.copying("trk-far") is None and not workers._copies
    assert _placed(tmp_path) == ([], [])
    assert _grab_steps(connect, far_grab) == ["transferring"]

    again = _real_workers(connect, copier)
    again.start()
    try:
        resumed = again.resume_all()["trk-far"]
        assert resumed.result(_WAIT).result is Result.IMPORTED
        assert _grab_steps(connect, far_grab) == ["done"]
        assert len(_placed(tmp_path)[0]) == 1
    finally:
        again.stop()


def test_a_copy_that_fails_holds_the_grab_and_is_not_tried_again(connect, library):
    given = []

    def no_room(src, dest, *, keep_source, progress, aside):
        given.append(src)
        return Failed(Failure.NO_ROOM, "full")

    importer = Importer(connect, clock=lambda: _NOW, read=lambda _p: 3000.0)
    workers = ImportWorkers(importer, disks.DiskQueues(no_room))
    workers.start()
    try:
        far_grab, far_folder = library["trk-far"]
        result = workers.hand_over(_job("trk-far"), str(far_folder)).result(_WAIT)
        assert result.result is Result.HELD
        assert _grab_steps(connect, far_grab) == ["failed"]
        assert len(given) == 1
    finally:
        workers.stop()


def test_how_far_a_copy_is_can_be_asked_until_it_has_ended_in_failure_too(connect, library):
    reported, gate = threading.Event(), threading.Event()

    def fails_part_way(src, dest, *, keep_source, progress, aside):
        progress(2000, 5000)
        reported.set()
        assert gate.wait(_WAIT)
        return Failed(Failure.NO_ROOM, "full")

    workers = _real_workers(connect, fails_part_way)
    workers.start()
    try:
        far = workers.hand_over(_job("trk-far"), str(library["trk-far"][1]))
        assert reported.wait(_WAIT)
        # The disk's worker takes the next import only once it has queued this one's copy.
        workers.hand_over(_job("trk-near"), str(library["trk-near"][1])).result(_WAIT)
        assert workers.copying("trk-far") == (2000, 5000)
        gate.set()
        assert far.result(_WAIT).result is Result.HELD
        assert workers.copying("trk-far") is None and not workers._copies
    finally:
        gate.set()
        workers.stop()


@pytest.fixture
def film(conn, tmp_path, monkeypatch):
    """A movie whose upgrade, on another disk, takes its current file's name."""
    monkeypatch.setattr(transfer_module, "_CHUNK", 1000)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    root = tmp_path / "movies"
    root_id = store.add_root_folder(conn, "movie", str(root), _NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=_NOW,
                            root_folder_id=root_id, path="Example Film (2020)")  # fmt: skip
    old = root / "Example Film (2020)" / "Example Film 2020.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old film")
    store.add_movie_file(conn, movie, old.name, _NOW, quality_name="HDTV-720p")
    release = "Example.Film.2020.2160p.BluRay.x265-GRP"
    folder = root / ".mediaman-incoming" / release
    folder.mkdir(parents=True)
    download = folder / f"{release}.mkv"
    download.write_bytes(os.urandom(5000))
    grab = state.begin_grab(
        conn, tracking_id="trk-film", kind="movie", title_id=movie, release_title=release,
        origin="press", now=_NOW, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "completed", _NOW)

    def rename(src, dest):
        if os.fspath(src) == str(download):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        _real_rename(src, dest)

    monkeypatch.setattr(transfer_module, "_RENAME", None)
    monkeypatch.setattr(os, "rename", rename)
    return grab, folder, old, download.read_bytes()


def test_a_same_name_upgrade_keeps_the_old_file_at_its_name_until_the_copy_is_made(connect, film):
    grab, folder, old, new = film
    copier = _Copier()
    workers = _real_workers(connect, copier)
    workers.start()
    try:
        imported = workers.hand_over(_job("trk-film"), str(folder))
        assert copier.copying.wait(_WAIT)
        assert old.read_bytes() == b"old film"
        copier.gate.set()
        assert imported.result(_WAIT).result is Result.IMPORTED
        assert old.read_bytes() == new
        assert [p.name for p in old.parent.iterdir()] == [old.name]
    finally:
        copier.gate.set()
        workers.stop()


@pytest.fixture
def copying(connect, film, monkeypatch):
    """The film's better copy from another disk, with what each ask of Plex finds, an hour apart:
    whether someone watches the film, or None where Plex does not answer."""
    _, folder, old, _ = film
    insert_media_item(connect(), id="f1", media_type="movie", file_path=str(old))
    monkeypatch.setattr(transfer_module.time, "sleep", lambda _seconds: None)
    copies = []
    copy_bytes = transfer_module._copy_bytes
    monkeypatch.setattr(
        transfer_module, "_copy_bytes", lambda *a: (copies.append(1), copy_bytes(*a))
    )
    now = itertools.count()

    def run(answers):
        def playing(_conn):
            says = next(answers)
            on = frozenset({"f1"} if says else ())
            return PlayingNow(on, frozenset(), says is not None, on)

        importer = Importer(
            connect,
            clock=lambda: (
                datetime.fromisoformat(_NOW) + next(now) * timedelta(minutes=6)
            ).isoformat(),
            read=lambda _p: 3000.0,
            playing=playing,
        )
        workers = ImportWorkers(importer)
        workers.start()
        try:
            return workers.hand_over(_job("trk-film"), str(folder)).result(_WAIT).result
        finally:
            workers.stop()

    return run, copies, old


def test_a_film_someone_began_to_watch_as_its_better_copy_was_copied_stays_till_they_stop(
    copying, film
):
    run, _, old = copying
    assert run(iter([False, True])) is Result.WATCHED
    # What was copied does not take the room meanwhile, and nothing keeps it from being stopped.
    assert old.read_bytes() == b"old film" and [p.name for p in old.parent.iterdir()] == [old.name]
    assert run(itertools.repeat(False)) is Result.IMPORTED and old.read_bytes() == film[3]


def test_a_copy_is_not_thrown_away_for_an_answer_of_plex_that_did_not_come(copying, film):
    run, copies, old = copying
    assert run(itertools.chain([False, None, None], itertools.repeat(False))) is Result.IMPORTED
    assert old.read_bytes() == film[3] and len(copies) == 1


def test_a_copy_is_not_made_again_for_ever_where_plex_fails_as_each_one_is_made(copying):
    run, copies, _ = copying
    for _ in range(20):
        if run(itertools.chain([False], itertools.repeat(None))) is Result.IMPORTED:
            break
    # Each of them, asked for a minute, stands for more than an hour here.
    assert 1 < len(copies) < 8


def test_a_same_name_upgrade_stopped_during_its_copy_leaves_the_old_file_at_its_name(connect, film):
    grab, folder, old, _ = film
    copier = _Copier()
    workers = _real_workers(connect, copier)
    workers.start()
    workers.hand_over(_job("trk-film"), str(folder))
    assert copier.copying.wait(_WAIT)
    stopper = threading.Thread(target=workers.stop)
    stopper.start()
    for _ in range(_WAIT * 100):
        if workers._transfers._stopping.is_set():
            break
        stopper.join(0.01)
    copier.gate.set()
    stopper.join(_WAIT)
    assert not stopper.is_alive()
    assert [p.name for p in old.parent.iterdir()] == [old.name]
    assert old.read_bytes() == b"old film"
