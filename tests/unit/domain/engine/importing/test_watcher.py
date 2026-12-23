"""The watcher: grabs follow the client, finished jobs are imported, and cleanup comes last."""

from __future__ import annotations

import errno
import json
import os
import shutil
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import NO_ROOM, EngineUnavailable
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadClientError,
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import cleanup, run, watcher
from mediaman.domain.engine.importing.run import (
    NO_VIDEO,
    NOT_A_VIDEO,
    USED,
    Folder,
    Importer,
    ImportResult,
    Result,
    folder_owners,
    is_not_placed,
    kept_folders,
    mark_root,
    not_placed_reason,
)
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.select import Left, Reason, VideoFile
from mediaman.domain.engine.importing.transfer import Failed, Failure, transfer
from mediaman.domain.engine.importing.watcher import Watcher
from mediaman.domain.engine.library import presence, store, wanted
from mediaman.domain.engine.live import actions, reads
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.reasons import plain_reason
from mediaman.platform.storage import disk_reads
from tests.helpers.factories import insert_media_item

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC).timestamp()
NOW = datetime.fromtimestamp(START, UTC).isoformat()


def _job(tracking="trk-1", status=JobStatus.QUEUED, in_history=False, **kw):
    fields: dict[str, Any] = {
        "client_id": "7",
        "tracking_id": tracking,
        "name": "job",
        "status": status,
        "category": "mm-tv",
        "total_bytes": 100,
        "remaining_bytes": 50,
        "in_history": in_history,
    }
    return DownloadJob(**{**fields, **kw})


def _done(path="/downloads/.mediaman-incoming/mm-tv/Example.Show", **kw):
    return _job(status=JobStatus.COMPLETED, in_history=True, output_path=path, **kw)


class _Client:
    def __init__(self):
        self.queued: list[DownloadJob] = []
        self.finished: list[DownloadJob] = []
        self.removed: list[DownloadJob] = []
        self.finished_again: list[DownloadJob] = []
        self.reads = 0
        self.history_reads = 0
        self.down = False
        self.history_down = False
        self.dest = "/downloads/.mediaman-incoming/mm-tv"
        self.inter = "/downloads/intermediate"
        self.disk = None

    def queue(self):
        self.reads += 1
        if self.down:
            raise DownloadClientError("no answer")
        return self.queued

    def history(self):
        self.history_reads += 1
        if self.history_down:
            raise DownloadClientError("reply too large")
        return self.finished

    def categories(self):
        return [
            ClientCategory("mm-tv", self.dest),
            ClientCategory("mm-movies", "/downloads/.mediaman-incoming/mm-movies"),
        ]

    def news_server_fails(self, since):
        return False

    def inter_dir(self):
        return self.inter

    def inter_disk(self):
        return self.disk

    def remove(self, job):
        self.removed.append(job)

    def finish_again(self, job):
        self.finished_again.append(job)


class _Imports:
    """The import callable: each hand-over is a future the test resolves."""

    def __init__(self):
        self.calls: list[tuple[DownloadJob, str]] = []
        self.futures: list[Future[ImportResult]] = []

    def __call__(self, job, local_path):
        self.calls.append((job, local_path))
        future: Future[ImportResult] = Future()
        self.futures.append(future)
        return future


@pytest.fixture
def lib(tmp_path):
    folder = tmp_path / "library" / ".mediaman-incoming" / "mm-tv" / "Example.Show"
    folder.mkdir(parents=True)
    (folder / "Example.Show.S01E01.mkv").write_bytes(b"video")
    return tmp_path / "library", folder


@pytest.fixture
def client():
    return _Client()


@pytest.fixture
def imports():
    return _Imports()


@pytest.fixture
def make(conn, lib, client, imports):
    root, _ = lib
    mapper = PathMapper([("/downloads", str(root))])
    clock = [START]

    def build(client_for=None, hand_over=None, **kw):
        w = Watcher(lambda: conn, client_for or (lambda: client), mapper, hand_over or imports,
                    clock=lambda: clock[0], **kw)  # fmt: skip
        w.clock = clock
        w.imports = imports
        return w

    return build


def _grab(conn, tracking="trk-1", at=NOW):
    movie = store.add_movie(conn, tmdb_id=1, title="Example Movie", now=NOW)
    gid = state.begin_grab(
        conn, tracking_id=tracking, kind="movie", title_id=movie, release_title="Example.Movie",
        origin="press", now=at, movie_id=movie,
    )  # fmt: skip
    return gid


def _state(conn, gid):
    return state.get_grab(conn, gid)["state"]


def _at(conn, gid, new):
    """Walk a fresh grab to *new* through allowed states."""
    path = {
        "queued": ["queued"],
        "downloading": ["queued", "downloading"],
        "completed": ["queued", "downloading", "completed"],
    }[new]
    for step in path:
        state.set_grab_state(conn, gid, step, NOW)


def test_a_grab_follows_its_job_from_queued_to_downloading_and_keeps_the_client_id(
    conn, client, make
):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    w = make()
    client.queued = [_job(status=JobStatus.QUEUED)]
    w.poll()
    assert _state(conn, gid) == "queued"
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w.poll()
    assert _state(conn, gid) == "downloading"
    assert state.get_grab(conn, gid)["client_job_id"] == "7"


def test_a_downloading_grab_stays_put_when_its_job_is_paused(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.queued = [_job(status=JobStatus.PAUSED)]
    make().poll()
    assert _state(conn, gid) == "downloading"


def test_a_grab_the_sender_is_still_adding_is_left_until_the_grace_has_passed(conn, client, make):
    gid = _grab(conn)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w = make()
    w.clock[0] = START + watcher.SENDING_GRACE - 1
    w.poll()
    assert _state(conn, gid) == "sending"
    w.clock[0] = START + watcher.SENDING_GRACE
    w.poll()
    assert _state(conn, gid) == "downloading"


def test_a_job_mediaman_did_not_add_is_ignored(conn, client, imports, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_done(tracking=None), _done(tracking="someone-elses")]
    make().poll()
    assert _state(conn, gid) == "downloading" and imports.calls == []


def test_a_finished_job_is_handed_to_the_import_once_with_its_folder_mapped(
    conn, lib, client, imports, make
):
    root, folder = lib
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_done()]
    w = make()
    w.poll()
    w.poll()
    assert _state(conn, gid) == "completed"
    assert [(j.tracking_id, p) for j, p in imports.calls] == [("trk-1", str(folder))]


def test_a_finished_job_with_no_folder_holds_its_grab_instead_of_importing(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_done(path=None)]
    make().poll()
    assert _state(conn, gid) == "held" and imports.calls == []
    assert state.get_grab(conn, gid)["last_error"]


def test_a_failed_download_blocklists_its_release_and_asks_for_the_next_one(
    conn, lib, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.finished = [_job(status=JobStatus.FAILED, in_history=True, message="par failed")]
    asked = []
    make(next_release=asked.append).poll()
    row = state.get_grab(conn, gid)
    assert row["state"] == "failed" and row["last_error"] == "par failed"
    assert imports.calls == []
    assert [r[0] for r in conn.execute("SELECT release_title FROM engine_blocklist")] == [
        "Example.Movie"
    ]
    assert [(u.kind, u.title_id) for u in asked] == [("movie", row["title_id"])]


def test_a_failed_download_loses_its_folder_and_its_history_entry(conn, lib, client, make):
    _, folder = lib
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    failed = _job(
        status=JobStatus.FAILED,
        in_history=True,
        message="par failed",
        output_path=_done().output_path,
    )
    client.finished = [failed]
    make().poll()
    assert _state(conn, gid) == "failed"
    assert not folder.exists() and client.removed == [failed]


def _left_in_intermediate(tracking="trk-1", client_id="7", **kw):
    fields = {"status": JobStatus.FAILED, "removal_deletes_files": True}
    return _job(
        tracking, in_history=True, client_id=client_id, message="unpack FAILURE",
        output_path=f"/downloads/intermediate/Example.Movie.#{client_id}", **{**fields, **kw},
    )  # fmt: skip


def test_a_failed_download_mediaman_cannot_reach_is_removed_by_the_client_after_the_retry(
    conn, client, make
):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_left_in_intermediate()]
    removed_at_retry = []
    make(next_release=lambda _unit: removed_at_retry.append(list(client.removed))).poll()
    assert _state(conn, gid) == "failed"
    assert removed_at_retry == [[]] and client.removed == client.finished


def test_a_failed_cleanup_leaves_the_retry_standing_and_is_not_tried_every_round(
    conn, client, make
):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_left_in_intermediate()]
    tries, asked = [], []

    def refuse(job):
        tries.append(job)
        raise DownloadClientError("no answer")

    client.remove = refuse
    w = make(next_release=asked.append)
    for _ in range(3):
        w.poll()
        w.clock[0] += watcher.HISTORY_SECONDS
    assert _state(conn, gid) == "failed"
    assert len(asked) == 1 and len(tries) == 1


def _ended_grab(conn, tracking, tmdb_id, *path, **last):
    movie = store.add_movie(conn, tmdb_id=tmdb_id, title=tracking, now=NOW)
    gid = state.begin_grab(
        conn, tracking_id=tracking, kind="movie", title_id=movie, release_title=tracking,
        origin="press", now=EARLIER, movie_id=movie,
    )  # fmt: skip
    for step in path[:-1]:
        state.set_grab_state(conn, gid, step, EARLIER)
    if path:
        state.set_grab_state(conn, gid, path[-1], EARLIER, **last)
    return gid


def test_the_first_round_removes_the_failed_downloads_an_earlier_process_left_and_no_other(
    conn, client, make
):
    _ended_grab(conn, "trk-failed", 11, "queued", "failed")
    _ended_grab(conn, "trk-retried", 12, "queued", "failed")
    _ended_grab(conn, "trk-held", 13, "downloading", "held", error="disk full", our_fault=True)
    _ended_grab(conn, "trk-imported", 14, "completed", "importing", "imported")
    client.disk = (10**12, 0)  # still full
    failed = _left_in_intermediate("trk-failed", "1")
    client.finished = [
        failed,
        _done(tracking="trk-retried", client_id="2"),
        _left_in_intermediate("trk-held", "3"),
        _left_in_intermediate("trk-imported", "4"),
        _left_in_intermediate("someone-elses", "5"),
        _left_in_intermediate(None, "6"),
    ]
    w = make()
    w.poll()
    assert client.removed == [failed]
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert client.removed == [failed]  # once, at the first round only


@pytest.mark.parametrize(
    ("why", "removed"),
    [(NOT_A_VIDEO, True), (NO_VIDEO, True), ("the download holds nothing to import", False)],
)
def test_the_first_round_removes_a_download_an_earlier_process_refused_unless_a_person_may_want_it(
    conn, lib, client, make, why, removed
):
    _, folder = lib
    _ended_grab(conn, "trk-bad", 11, "completed", "importing", "failed", error=why)
    client.finished = [_done(tracking="trk-bad")]
    _look_through(make())
    assert folder.exists() is not removed
    assert client.removed == (client.finished if removed else [])


def _look_through(w):
    """The first round, and the next once what it had looked through is found worthless."""
    w.poll()
    for future in w.imports.futures:
        future.set_result(ImportResult(Result.FAILED, 1, folder=Folder.MAY_GO))
    w.poll()


def _refused_grab(conn):
    _ended_grab(conn, "trk-old", 11, "completed", "importing", "failed", error=NOT_A_VIDEO)
    return _done(tracking="trk-old", client_id="1")


def test_an_old_refused_download_never_takes_the_folder_of_a_new_one_of_its_name(
    conn, lib, client, imports, make
):
    _, folder = lib
    old = _refused_grab(conn)
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    new = _done(path="/downloads/.mediaman-incoming/mm-tv/Example.Show/", client_id="2")
    client.finished = [old, new]
    client.remove = lambda job: (client.removed.append(job), client.finished.remove(job))
    w = make()
    w.poll()
    looked, new_one = imports.futures
    looked.set_result(ImportResult(Result.FAILED, 1, folder=Folder.MAY_GO))
    w.poll()
    assert folder.exists() and client.removed == [old]
    new_one.set_result(ImportResult(Result.IMPORTED, 2, folder=Folder.MAY_GO))
    w.poll()
    assert not folder.exists() and client.removed == [old, new]  # the last one takes it along


def _same_name(status=JobStatus.DOWNLOADING, total=100, remaining=50):
    return _job(
        "trk-new", client_id="2", name="Example.Show", status=status,
        total_bytes=total, remaining_bytes=remaining,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("job", "inter", "unpacking", "kept"),
    [
        # Nothing of these is in the finished folder while NZBGet has an InterDir.
        (_same_name(JobStatus.QUEUED, remaining=100), "/downloads/intermediate", False, False),
        (_same_name(), "/downloads/intermediate", False, False),
        (_same_name(JobStatus.PAUSED, remaining=100), "/downloads/intermediate", False, False),
        # Post-processing: all is downloaded, or all but the par files nothing asked for.
        (_same_name(remaining=0), "/downloads/intermediate", False, True),
        (_same_name(JobStatus.PAUSED, remaining=10), "/downloads/intermediate", False, True),
        # NZBGet writes into the finished folder as it downloads.
        (_same_name(), "", False, True),
        (_same_name(JobStatus.QUEUED), "", False, True),
        (_same_name(JobStatus.QUEUED, remaining=100), "", False, False),
        (_same_name(), "/downloads/intermediate", True, True),
    ],
    ids=[
        "queued", "downloading", "paused before it began", "unpacking", "paused pars",
        "no InterDir", "no InterDir, waiting part way", "no InterDir, not begun",
        "unpacking as it downloads",
    ],
)  # fmt: skip
def test_a_refused_download_waits_only_while_a_job_of_its_name_has_files_in_the_folder(
    conn, lib, client, make, job, inter, unpacking, kept
):
    _, folder = lib
    if unpacking:
        (folder / "_unpack").mkdir()
    client.finished = [_refused_grab(conn)]
    client.queued = [job]
    client.inter = inter
    _look_through(make())
    assert folder.exists() is kept


@pytest.mark.parametrize(
    ("path", "kept"),
    [([], False), (["queued"], True), (["queued", "downloading", "completed"], True)],
    ids=["being sent", "queued and gone from the client", "completed"],
)
def test_a_refused_download_waits_for_a_grab_of_its_name_only_once_its_files_can_be_there(
    conn, lib, client, make, path, kept
):
    _, folder = lib
    client.finished = [_refused_grab(conn)]
    _ended_grab(conn, "Example.Show", 12, *path)
    _look_through(make())
    assert folder.exists() is kept


def test_a_refused_download_does_not_wait_for_a_grab_whose_job_of_its_name_has_not_begun(
    conn, lib, client, make
):
    _, folder = lib
    client.finished = [_refused_grab(conn)]
    _ended_grab(conn, "Example.Show", 12, "queued")
    client.queued = [_job("Example.Show", client_id="2", name="Example.Show", remaining_bytes=100)]
    _look_through(make())
    assert not folder.exists()


def test_the_next_release_of_the_same_name_is_imported_after_the_bad_one_is_removed(
    conn, lib, client, make
):
    root, spare = lib
    shutil.rmtree(spare)
    (root / "Other Show").mkdir()
    name = "Example.Show.S01E01"
    folder = spare.parent / name
    rid = store.add_root_folder(conn, "tv", str(root), NOW)
    show = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, root_folder_id=rid, path="Example Show"
    )
    episode = store.add_episode(conn, show, 1, 1)

    def grab(tracking):
        return state.begin_grab(
            conn, tracking_id=tracking, kind="tv", title_id=show, release_title=name,
            origin="press", now=NOW, episode_ids=[episode],
        )  # fmt: skip

    def lands(tracking, client_id, body):
        folder.mkdir(exist_ok=True)
        (folder / f"obfuscated{client_id}.mkv").write_bytes(body)
        path = f"/downloads/.mediaman-incoming/mm-tv/{name}"
        client.finished.append(_done(path=path, tracking=tracking, client_id=client_id))

    def read(path):
        if path.read_bytes().startswith(b"0"):
            raise NotAVideo(path)
        return 3000.0

    importer = Importer(
        lambda: conn, clock=lambda: NOW, read=read, next_release=lambda _u: grab("trk-2")
    )

    def hand_over(job, local_path):
        future: Future[ImportResult] = Future()
        future.set_result(importer.import_job(job, local_path))
        return future

    client.remove = lambda job: client.finished.remove(job)
    w = Watcher(lambda: conn, lambda: client, PathMapper([("/downloads", str(root))]), hand_over)
    _at(conn, grab("trk-1"), "queued")
    lands("trk-1", "1", b"0" * 90)
    w.poll()
    w.poll()
    assert not folder.exists()
    second = state.get_grab(conn, 2)
    assert second["state"] == "sending"
    state.set_grab_state(conn, 2, "queued", NOW)
    lands("trk-2", "2", b"1" * 85)
    w.poll()
    w.poll()
    assert state.get_grab(conn, 2)["state"] == "imported", state.get_grab(conn, 2)["last_error"]
    placed = list((root / "Example Show").rglob("*.mkv"))
    assert [p.read_bytes() for p in placed] == [b"1" * 85]
    assert not folder.exists() and client.finished == []
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 1


def test_a_refused_download_waits_while_a_held_grab_of_its_name_may_own_the_folder(
    conn, lib, client, make
):
    _, folder = lib
    client.finished = [_refused_grab(conn)]
    gid = _ended_grab(conn, "Example.Show", 12, "completed", "held", error="x", our_fault=True)
    _look_through(make())
    assert _state(conn, gid) == "held"
    assert folder.exists() and client.removed == []


def test_an_imported_download_leaves_a_folder_another_job_shares(conn, lib, client, imports, make):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    mine = client.finished[0]
    client.finished = [mine, _done(tracking=None, client_id="99")]
    _imported(imports)
    w.poll()
    assert folder.exists() and client.removed == [mine]


@pytest.mark.parametrize(
    "error",
    [
        "no file's runtime could be read",
        "NZBGet did not unpack this download",
        "the download cannot be read: folders more than 4 deep",
    ],
)
def test_the_first_round_looks_once_more_at_a_download_held_for_what_may_have_been_put_right(
    conn, lib, client, imports, make, error
):
    held = {"our_fault": True}
    _ended_grab(conn, "trk-held", 11, "completed", "importing", "held", error=error, **held)
    _ended_grab(conn, "trk-other", 12, "completed", "importing", "held", error="no root", **held)
    client.finished = [_done(tracking="trk-held"), _done(tracking="trk-other")]
    w = make()
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-held"]
    imports.futures[0].set_result(ImportResult(Result.HELD, 1, error))
    w.poll()
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert len(imports.calls) == 1 and client.removed == []


def test_a_failed_download_outside_its_category_keeps_its_folder_and_history_entry(
    conn, lib, client, make
):
    _, folder = lib
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.dest = "/downloads/.mediaman-incoming/mm-tv/elsewhere"
    client.finished = [
        _job(status=JobStatus.FAILED, in_history=True, output_path=_done().output_path)
    ]
    make().poll()
    assert _state(conn, gid) == "failed"
    assert folder.exists() and client.removed == []


def test_a_failed_job_whose_grab_has_moved_past_failing_is_not_removed(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    client.finished = [_left_in_intermediate()]
    make().poll()
    assert _state(conn, gid) == "completed" and client.removed == []


@pytest.mark.parametrize("status", [JobStatus.FAILED, JobStatus.WARNING, JobStatus.DELETED])
def test_a_grab_held_for_an_unread_runtime_is_not_tried_again_unless_its_job_is_complete(
    conn, client, imports, make, status
):
    gid = _ended_grab(
        conn, "trk-unread", 11, "completed", "importing", "held",
        error="no file's runtime could be read", our_fault=True,
    )  # fmt: skip
    client.finished = [
        _job("trk-unread", status=status, in_history=True, output_path=_done().output_path)
    ]
    make().poll()
    assert imports.calls == [] and _state(conn, gid) == "held"


@pytest.mark.parametrize(
    ("message", "told"),
    [
        ("move FAILURE", "NZBGet couldn’t move the finished download"),
        ("script FAILURE", "NZBGet’s post-processing script failed"),
        ("deleted GOOD", "NZBGet skipped it: it already has a good copy"),
    ],
)
def test_any_warning_holds_the_grab_where_the_admin_sees_it(conn, client, make, message, told):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_job(status=JobStatus.WARNING, in_history=True, message=message)]
    make().poll()
    assert _state(conn, gid) == "held"
    assert failures.held_problems(conn) == (f"Example.Movie is held: {told}",)
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_warning_from_our_own_disk_holds_the_grab_without_blaming_the_release(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.finished = [
        _job(status=JobStatus.WARNING, in_history=True, message="disk full", our_fault=True)
    ]
    client.disk = (10**12, 0)
    make().poll()
    row = state.get_grab(conn, gid)
    assert row["state"] == "held" and row["our_fault"] == 1 and imports.calls == []


def test_a_job_missing_from_one_read_does_not_cancel_its_grab(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS - 1
    w.poll()
    assert _state(conn, gid) == "downloading"
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w.poll()
    client.queued = []
    w.clock[0] += 2
    w.poll()
    assert _state(conn, gid) == "downloading"


def test_a_job_the_client_reports_deleted_by_hand_cancels_its_grab(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_job(status=JobStatus.DELETED, in_history=True)]
    make().poll()
    assert _state(conn, gid) == "cancelled"
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


@pytest.mark.parametrize("at", ["queued", "downloading"])
def test_a_job_the_client_keeps_lacking_holds_its_grab_instead_of_grabbing_again(
    conn, client, make, at
):
    gid = _grab(conn)
    _at(conn, gid, at)
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "held"
    assert failures.held_problems(conn) == (
        "Example.Movie is held: The download disappeared from NZBGet and its files weren’t found",
    )


def test_a_grab_held_for_a_missing_job_goes_on_when_the_client_lists_it_again(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    client.queued = [_job(status=JobStatus.QUEUED)]
    w.poll()
    assert _state(conn, gid) == "downloading"


def _movie_folder(lib, client):
    """The grab's folder in its category, and a client that lists some other job."""
    folder = lib[0] / ".mediaman-incoming" / "mm-movies" / "Example.Movie"
    folder.mkdir(parents=True)
    (folder / "Example.Movie.mkv").write_bytes(b"video")
    client.queued = [_job(tracking="someone-elses")]
    return folder


@pytest.mark.parametrize("at", ["queued", "downloading", "completed"])
def test_a_job_gone_from_the_client_with_its_folder_on_disk_is_imported_from_there(
    conn, lib, client, imports, make, at
):
    folder = _movie_folder(lib, client)
    gid = _grab(conn)
    _at(conn, gid, at)
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "completed"
    assert [(j.tracking_id, p) for j, p in imports.calls] == [("trk-1", str(folder))]
    _imported(imports)
    w.poll()
    assert not folder.exists() and client.removed == []


@pytest.mark.parametrize("category", ["films", "mm-movies"], ids=["named now", "sent before"])
def test_a_folder_is_found_and_cleaned_up_whether_or_not_it_was_sent_to_the_named_category(
    conn, lib, client, imports, make, category
):
    folder = lib[0] / ".mediaman-incoming" / category / "Example.Movie"
    folder.mkdir(parents=True)
    (folder / "Example.Movie.mkv").write_bytes(b"video")
    client.queued = [_job(tracking="someone-elses")]
    client.categories = lambda: [
        ClientCategory(name, f"/downloads/.mediaman-incoming/{name}")
        for name in ("films", "mm-movies")
    ]
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make(categories={"movie": "films", "tv": "mm-tv", "anime": "mm-anime"})
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert [(j.category, p) for j, p in imports.calls] == [(category, str(folder))]
    _imported(imports)
    w.poll()
    assert not folder.exists()


def test_a_folder_found_on_disk_is_kept_while_a_job_of_its_name_is_moving_files_into_it(
    conn, lib, client, imports, make
):
    folder = _movie_folder(lib, client)
    client.queued = [
        _job("someone-elses", name="Example.Movie", category="mm-movies", remaining_bytes=0)
    ]
    gid = _grab(conn)
    _at(conn, gid, "completed")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    _imported(imports)
    w.poll()
    assert folder.exists()


def test_a_folder_found_on_disk_is_imported_again_after_an_import_that_raised(
    conn, lib, client, imports, make
):
    _movie_folder(lib, client)
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    imports.futures[0].set_exception(OSError("disk busy"))
    w.poll()
    w.clock[0] += watcher.RETRY_SECONDS
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert len(imports.calls) == 2 and _state(conn, gid) == "completed"


@pytest.mark.parametrize(
    "client_says",
    ["downloads straight into the category folder", "lists no job at all"],
)
def test_a_folder_that_may_be_a_download_still_being_written_is_not_imported(
    conn, lib, client, imports, make, client_says
):
    folder = _movie_folder(lib, client)
    if client_says == "lists no job at all":
        client.queued = []
    else:
        client.inter = ""
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "held" and imports.calls == [] and folder.exists()


def test_a_folder_is_not_imported_when_the_clients_settings_cannot_be_read(
    conn, lib, client, imports, make, monkeypatch
):
    _movie_folder(lib, client)

    def down():
        raise DownloadClientError("no answer")

    monkeypatch.setattr(client, "inter_dir", down)
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "held" and imports.calls == []


def test_a_missing_job_is_left_alone_while_the_client_categories_cannot_be_read(
    conn, client, make, monkeypatch
):
    client.queued = [_job(tracking="someone-elses")]
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS

    def down():
        raise DownloadClientError("no answer")

    monkeypatch.setattr(client, "categories", down)
    w.poll()
    assert _state(conn, gid) == "downloading"


def test_a_finished_job_deleted_before_its_import_holds_the_grab(conn, client, imports, make):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "held" and imports.calls == []


def test_a_finished_job_the_client_reports_deleted_by_hand_holds_the_grab(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    client.finished = [_job(status=JobStatus.DELETED, in_history=True)]
    make().poll()
    assert _state(conn, gid) == "held" and imports.calls == []


def test_an_import_left_without_its_job_or_its_import_is_held_once_the_job_is_gone(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    state.set_grab_state(conn, gid, "importing", NOW)
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS - 1
    w.poll()
    assert _state(conn, gid) == "importing"
    w.clock[0] += 1
    w.poll()
    assert _state(conn, gid) == "held" and failures.held_problems(conn)


# --- after the import -------------------------------------------------------------


def _imported(imports, **kw):
    kw.setdefault("folder", Folder.KEPT if kw.get("flagged") else Folder.MAY_GO)
    imports.futures[0].set_result(ImportResult(Result.IMPORTED, 1, **kw))


def _handed_over(conn, client, imports, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.finished = [_done()]
    w = make()
    w.poll()
    assert len(imports.calls) == 1
    return w


def test_an_import_that_waits_for_someone_to_stop_watching_is_asked_again_every_minute(
    conn, lib, client, imports, make, caplog
):
    w = _handed_over(conn, client, imports, make)
    for turn in range(1, 6):
        imports.futures[-1].set_result(ImportResult(Result.WATCHED, 1))
        w.poll()
        w.poll()
        assert len(imports.calls) == turn
        w.clock[0] += watcher.WATCHED_SECONDS
        w.poll()
        assert len(imports.calls) == turn + 1
    assert client.removed == [] and lib[1].exists() and not caplog.records


def test_an_import_with_its_file_in_place_goes_on_though_the_client_forgets_the_job(
    conn, client, imports, make
):
    w = _handed_over(conn, client, imports, make)
    gid = conn.execute("SELECT id FROM engine_grabs").fetchone()[0]
    state.set_grab_state(conn, gid, "importing", NOW)
    step = state.begin_import_step(conn, gid, "/in/a.mkv", NOW, target_path="/lib/a.mkv")
    for to in ("transferring", "verified", "recorded"):
        state.advance_import_step(conn, step, to, NOW)
    imports.futures[0].set_result(ImportResult(Result.WATCHED, gid))
    client.finished, client.inter = [], ""
    for _ in range(4):
        w.clock[0] += watcher.WATCHED_SECONDS
        w.poll()
    assert _state(conn, gid) == "importing" and imports.calls[-1][1] == ""
    assert len(imports.calls) == 2


def test_the_history_is_read_when_a_job_leaves_the_queue_and_otherwise_only_now_and_then(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w = make()
    for _ in range(4):
        w.poll()
    assert client.history_reads == 1
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert client.history_reads == 2
    client.queued, client.finished = [], [_done()]
    w.poll()
    assert client.history_reads == 3 and len(imports.calls) == 1
    assert _state(conn, gid) == "completed"


def test_a_history_read_that_failed_is_not_tried_again_until_the_usual_wait_has_passed(
    conn, client, make, caplog
):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    client.history_down = True
    w = make()
    for _ in range(4):
        w.poll()
        w.clock[0] += watcher.ACTIVE_SECONDS
    assert client.history_reads == 1
    assert len([r for r in caplog.records if "history not read" in r.getMessage()]) == 1

    w.clock[0] += watcher.HISTORY_SECONDS
    client.history_down = False
    w.poll()

    assert client.history_reads == 2


def test_an_import_still_running_does_not_have_the_history_read_each_round(
    conn, client, imports, make
):
    w = _handed_over(conn, client, imports, make)
    reads = client.history_reads
    for _ in range(4):
        assert w.poll()
    assert client.history_reads == reads
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert client.history_reads == reads + 1


def test_nothing_is_removed_while_the_import_is_still_running(conn, lib, client, imports, make):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    w.poll()
    assert folder.exists() and client.removed == []


def test_an_imported_job_loses_its_folder_and_its_history_entry(conn, lib, client, imports, make):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    _imported(imports)
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_a_job_of_the_same_number_on_another_nzbget_is_never_removed(
    conn, lib, client, imports, make
):
    _, folder = lib
    saved = [client]
    w = _handed_over(conn, client, imports, lambda: make(client_for=lambda: saved[0]))
    other = _Client()
    other.finished = [_done("/downloads/elsewhere/Another.Show", tracking="trk-other")]
    saved[0] = other

    _imported(imports)
    w.poll()

    assert other.removed == [] and client.removed == []
    assert folder.exists()


def test_a_job_with_files_left_for_a_person_keeps_its_folder_and_history(
    conn, lib, client, imports, make
):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    _imported(imports, flagged=(Left(None, Reason.EXTRA),))
    w.poll()
    assert folder.exists() and client.removed == []


@pytest.mark.parametrize(
    "result",
    [
        ImportResult(Result.HELD, 1),
        ImportResult(Result.NOT_READY, 1),
        ImportResult(Result.FAILED, 1, flagged=(Left(None, Reason.UNPARSED),)),
    ],
    ids=["held", "not ready", "failed with a file for a person"],
)
def test_an_import_that_did_not_finish_removes_nothing(conn, lib, client, imports, make, result):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    imports.futures[0].set_result(result)
    w.poll()
    assert folder.exists() and client.removed == []


def test_a_download_refused_for_good_loses_its_folder_and_its_history_entry(
    conn, lib, client, imports, make
):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    imports.futures[0].set_result(ImportResult(Result.FAILED, 1, folder=Folder.MAY_GO))
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


@pytest.mark.parametrize("dest", ["/downloads/.mediaman-incoming/mm-tv", "/downloads"])
@pytest.mark.parametrize("outcome", [Result.FAILED, Result.IMPORTED])
def test_a_file_that_is_no_video_goes_though_its_folder_stays_for_a_person(
    conn, lib, client, imports, make, outcome, dest
):
    _, folder = lib
    client.dest = dest
    (folder / "sub").mkdir()
    bad, good = folder / "sub" / "bad.mp4", folder / "Example.Show.S01E01.mkv"
    bad.write_bytes(bytes(50))
    w = _handed_over(conn, client, imports, make)
    flagged = (
        Left(VideoFile(bad, "sub/bad.mp4", 50), Reason.NOT_A_VIDEO),
        Left(VideoFile(good, good.name, 5), Reason.UNPARSED),
    )
    imports.futures[0].set_result(ImportResult(outcome, 1, flagged=flagged, folder=Folder.KEPT))
    w.poll()
    # Outside the category's own incoming folder nothing is touched.
    assert bad.exists() is (dest == "/downloads")
    assert good.exists() and client.removed == []


def test_a_file_that_is_no_video_stays_while_another_job_shares_its_folder(
    conn, lib, client, imports, make
):
    _, folder = lib
    (folder / "bad.mp4").write_bytes(bytes(50))
    w = _handed_over(conn, client, imports, make)
    client.finished = [client.finished[0], _done(tracking=None, client_id="99")]
    flagged = (
        Left(VideoFile(folder / "bad.mp4", "bad.mp4", 50), Reason.NOT_A_VIDEO),
        Left(VideoFile(folder / "other.mkv", "other.mkv", 5), Reason.UNPARSED),
    )
    imports.futures[0].set_result(
        ImportResult(Result.IMPORTED, 1, flagged=flagged, folder=Folder.KEPT)
    )
    w.poll()
    assert (folder / "bad.mp4").exists()


def test_a_held_download_keeps_even_a_file_that_is_no_video(conn, lib, client, imports, make):
    _, folder = lib
    (folder / "bad.mp4").write_bytes(bytes(50))
    w = _handed_over(conn, client, imports, make)
    flagged = (Left(VideoFile(folder / "bad.mp4", "bad.mp4", 50), Reason.NOT_A_VIDEO),)
    imports.futures[0].set_result(ImportResult(Result.HELD, 1, flagged=flagged))
    w.poll()
    assert (folder / "bad.mp4").exists()


def test_an_import_stopped_for_an_eviction_loses_its_folder_and_its_history_entry(
    conn, lib, client, imports, make
):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    imports.futures[0].set_result(ImportResult(Result.STOPPED, 1))
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def _evict(conn, gid):
    wanted.mark_evicted(conn, "movie", state.get_grab(conn, gid)["title_id"], None, NOW)


def test_an_evicted_titles_download_is_removed_from_the_client_and_its_grab_cancelled(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    _evict(conn, gid)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    make().poll()
    assert _state(conn, gid) == "cancelled"
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_an_evicted_finished_download_waiting_on_a_retry_is_removed_once_the_history_is_read(
    conn, client, imports, make
):
    w = _handed_over(conn, client, imports, make)
    gid = conn.execute("SELECT id FROM engine_grabs WHERE tracking_id = ?", ("trk-1",)).fetchone()[
        0
    ]
    _fail_import(imports, w)
    _evict(conn, gid)
    w.poll()
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert _state(conn, gid) == "cancelled"
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_a_send_that_lands_after_the_title_was_evicted_is_removed_not_imported(
    conn, lib, client, imports, make
):
    _, folder = lib
    gid = _grab(conn)
    _evict(conn, gid)
    client.finished = [_done()]
    w = make()
    w.clock[0] += watcher.SENDING_GRACE
    w.poll()
    assert _state(conn, gid) == "cancelled"
    assert imports.calls == [] and not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_an_evicted_titles_send_the_client_never_shows_is_failed_not_imported(
    conn, lib, client, imports, make
):
    _movie_folder(lib, client)
    gid = _grab(conn, at=EARLIER)
    _evict(conn, gid)
    client.queued = [_job(tracking="someone-elses")]
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "failed" and imports.calls == []


def test_a_grab_left_importing_with_no_step_by_a_crash_is_handed_over_again(
    conn, client, imports, make
):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    state.set_grab_state(conn, gid, "importing", NOW)
    client.finished = [_done()]
    make().poll()
    assert len(imports.calls) == 1


def test_tidying_runs_on_the_first_round_and_then_only_after_its_interval(conn, make):
    calls = []
    w = make(tidy=lambda: calls.append(w.clock[0]))
    w.poll()
    w.clock[0] += watcher.TIDY_SECONDS - 1
    w.poll()
    w.clock[0] += 1
    w.poll()
    assert calls == [START, START + watcher.TIDY_SECONDS]


def _with_open_step(conn, at, tmdb_id):
    movie = store.add_movie(conn, tmdb_id=tmdb_id, title="Example Movie", now=NOW)
    gid = state.begin_grab(
        conn, tracking_id=f"trk-{at}", kind="movie", title_id=movie,
        release_title="Example.Movie", origin="press", now=NOW, movie_id=movie,
    )  # fmt: skip
    _at(conn, gid, "completed")
    state.set_grab_state(conn, gid, "importing", NOW)
    state.set_grab_state(conn, gid, at, NOW)
    state.begin_import_step(conn, gid, "/downloads/x.mkv", NOW, target_path="/library/x.mkv")
    return gid


def test_tidying_hands_over_again_the_finished_grabs_whose_import_left_a_step_open(
    conn, imports, make
):
    _with_open_step(conn, "imported", 1)
    _with_open_step(conn, "held", 2)
    w = make()
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-imported"]
    imports.futures[0].set_result(ImportResult(Result.IMPORTED, 1, folder=Folder.MAY_GO))
    w.poll()
    assert len(imports.calls) == 1


def test_tidying_that_raises_does_not_stop_the_round(conn, client, imports, make):
    def broken():
        raise OSError("disk gone")

    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    make(tidy=broken).poll()
    assert _state(conn, gid) == "downloading"


def test_an_import_that_raised_removes_nothing_and_does_not_stop_the_round(
    conn, lib, client, imports, make
):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    imports.futures[0].set_exception(RuntimeError("disk gone"))
    w.poll()
    assert folder.exists() and client.removed == []


def test_a_folder_outside_the_category_is_kept_and_so_is_the_history_entry(
    conn, lib, client, imports, make
):
    _, folder = lib
    client.dest = "/downloads"  # a category folder that is not <library>/.mediaman-incoming/<name>
    w = _handed_over(conn, client, imports, make)
    _imported(imports)
    w.poll()
    assert folder.exists() and client.removed == []


def test_a_folder_already_gone_still_loses_its_history_entry(conn, lib, client, imports, make):
    _, folder = lib
    w = _handed_over(conn, client, imports, make)
    shutil.rmtree(folder)
    _imported(imports)
    w.poll()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def _fail_import(imports, w):
    imports.futures[-1].set_exception(RuntimeError("disk gone"))
    w.poll()  # reaps it


def test_an_import_that_keeps_raising_is_handed_over_again_after_longer_and_longer_waits(
    conn, client, imports, make, monkeypatch
):
    monkeypatch.setattr(watcher, "MAX_RETRY_SECONDS", 12.0)
    w = _handed_over(conn, client, imports, make)
    for wait in (5.0, 10.0, 12.0, 12.0):  # the third would be 20 s without the cap
        _fail_import(imports, w)
        handed = len(imports.calls)
        w.clock[0] += wait - 0.5
        w.poll()
        assert len(imports.calls) == handed
        w.clock[0] += 0.5
        w.poll()
        assert len(imports.calls) == handed + 1


def test_an_import_that_works_after_failing_starts_the_waits_again(conn, client, imports, make):
    w = _handed_over(conn, client, imports, make)
    _fail_import(imports, w)
    w.clock[0] += watcher.RETRY_SECONDS
    w.poll()  # second hand-over
    _fail_import(imports, w)
    w.clock[0] += 2 * watcher.RETRY_SECONDS
    w.poll()  # third hand-over
    imports.futures[-1].set_result(ImportResult(Result.HELD, 1))
    w.poll()  # reaped as worked
    w.poll()  # handed over again with no wait, as the grab is still open
    _fail_import(imports, w)
    handed = len(imports.calls)
    w.clock[0] += watcher.RETRY_SECONDS
    w.poll()
    assert len(imports.calls) == handed + 1


# --- cadence and the thread -----------------------------------------------------------


def test_a_round_asks_for_a_quick_next_one_only_while_a_grab_is_on_its_way(
    conn, client, imports, make
):
    w = make()
    w.poll()  # the first round reads the client for what an earlier process left
    reads = client.reads
    assert w.poll() is False and client.reads == reads  # nothing to follow: the client is not asked
    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.queued = [_job()]
    assert w.poll() is True
    client.queued = []
    client.finished = [_job(status=JobStatus.FAILED, in_history=True)]
    assert w.poll() is False


def test_a_round_stays_quick_while_an_import_waits_to_be_cleaned_up(conn, client, imports, make):
    w = _handed_over(conn, client, imports, make)
    state.set_grab_state(conn, 1, "importing", NOW)
    state.set_grab_state(conn, 1, "imported", NOW)
    assert w.poll() is True
    _imported(imports)
    assert w.poll() is False


def test_a_client_that_does_not_answer_changes_nothing_and_is_asked_again_later(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.down = True
    assert make().poll() is True  # still asked quickly: the grab may have finished meanwhile
    assert _state(conn, gid) == "queued"


def test_a_client_that_does_not_answer_is_not_asked_quickly_for_a_grab_it_is_done_with(
    conn, client, make
):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    state.set_grab_state(conn, gid, "importing", NOW)
    client.down = True
    assert make().poll() is False


def test_no_client_set_up_changes_nothing(conn, make):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    make(lambda: None).poll()
    assert _state(conn, gid) == "queued"


class _Stop:
    """A stop event that never waits: it records the timeouts and ends after *rounds*."""

    def __init__(self, rounds):
        self.rounds = rounds
        self.waited: list[float] = []

    def is_set(self):
        return len(self.waited) >= self.rounds

    def wait(self, timeout):
        self.waited.append(timeout)

    def clear(self):
        pass


def test_the_loop_waits_a_few_seconds_when_busy_and_much_longer_when_idle(make, monkeypatch):
    w = make()
    answers = iter([True, True, False, RuntimeError("one bad round"), False])
    monkeypatch.setattr(w, "poll", lambda: _next(answers))
    w._stop = w._wake = stop = _Stop(5)
    w._run()
    assert stop.waited == [
        watcher.ACTIVE_SECONDS, watcher.ACTIVE_SECONDS, watcher.IDLE_SECONDS,
        watcher.IDLE_SECONDS, watcher.IDLE_SECONDS,
    ]  # fmt: skip
    assert watcher.ACTIVE_SECONDS <= 3 and 30 <= watcher.IDLE_SECONDS <= 60


def _next(answers):
    value = next(answers)
    if isinstance(value, Exception):
        raise value
    return value


def test_nothing_runs_until_start_and_stop_ends_the_thread(make, monkeypatch):
    w = make()
    ran = threading.Event()
    monkeypatch.setattr(w, "poll", lambda: ran.set() or False)
    assert w._thread is None and not ran.is_set()
    w.start()
    assert ran.wait(5)
    thread = w._thread
    w.stop()
    assert thread is not None and not thread.is_alive()


def test_a_wake_brings_the_next_round_at_once_instead_of_after_the_idle_wait(make, monkeypatch):
    w = make()
    rounds = threading.Semaphore(0)
    monkeypatch.setattr(w, "poll", lambda: rounds.release() or False)  # idle: waits 45 s
    w.start()
    try:
        assert rounds.acquire(timeout=5)
        w.wake()
        assert rounds.acquire(timeout=5)
    finally:
        w.stop()


# --- imports started elsewhere: resumed at startup, or handed over by the tidy ----------


def test_an_adopted_import_that_finishes_before_any_round_has_its_job_cleaned_up(
    conn, lib, client, imports, make
):
    _, folder = lib
    client.finished = [_done()]
    resumed: Future[ImportResult] = Future()
    resumed.set_result(ImportResult(Result.IMPORTED, 1, folder=Folder.MAY_GO))
    w = make()
    w.adopt({"trk-1": resumed})
    w.poll()
    # Asked again with the real job, so files the first pass left for a person are seen.
    assert [(job.output_path, path) for job, path in imports.calls] == [
        (_done().output_path, str(folder))
    ]
    _imported(imports)
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_an_adopted_import_that_stopped_loses_its_folder_and_history_entry(
    conn, lib, client, imports, make
):
    _, folder = lib
    client.finished = [_done()]
    stopped: Future[ImportResult] = Future()
    stopped.set_result(ImportResult(Result.STOPPED, 1))
    w = make()
    w.adopt({"trk-1": stopped})
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_a_grab_the_tidy_hands_over_has_its_job_cleaned_up_once_its_import_is_done(
    conn, lib, client, imports, make
):
    _, folder = lib
    _with_open_step(conn, "imported", 1)
    client.finished = [_done(tracking="trk-imported")]
    w = make()
    w.poll()
    imports.futures[0].set_result(ImportResult(Result.IMPORTED, 1, folder=Folder.MAY_GO))
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-imported", "trk-imported"]
    imports.futures[1].set_result(ImportResult(Result.IMPORTED, 1, folder=Folder.MAY_GO))
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-imported"]


# --- after a restart ------------------------------------------------------------------

EARLIER = datetime.fromtimestamp(START - 10, UTC).isoformat()
#: After any file a test makes was last changed, which only the machine's own clock tells.
LONG_AFTER = datetime(2100, 1, 1, tzinfo=UTC)


def test_a_send_an_earlier_process_left_is_adopted_at_once_when_the_client_has_it(
    conn, client, make
):
    gid = _grab(conn, at=EARLIER)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    make().poll()  # the client fake has no add call: sending again would raise
    assert _state(conn, gid) == "downloading"


def test_a_send_an_earlier_process_left_that_the_client_keeps_lacking_fails_as_ours(
    conn, client, make
):
    gid = _grab(conn, at=EARLIER)
    client.queued = [_job(tracking="someone-elses")]
    w = make()
    w.poll()
    assert _state(conn, gid) == "sending"
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    row = state.get_grab(conn, gid)
    assert row["state"] == "failed" and row["our_fault"] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_send_an_earlier_process_left_is_searched_for_again_when_the_client_lists_nothing(
    conn, client, make
):
    gid = _grab(conn, at=EARLIER)
    asked = []
    w = make(next_release=asked.append)
    w.poll()
    assert asked == []  # the client may only just have started
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    row = state.get_grab(conn, gid)
    assert row["state"] == "failed" and row["our_fault"] == 1
    assert [(unit.kind, unit.title_id) for unit in asked] == [("movie", row["title_id"])]
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_grab_held_since_a_restart_that_the_client_never_took_is_searched_for_again(
    conn, client, make
):
    gid = _grab(conn, at=EARLIER)
    state.set_grab_state(conn, gid, "held", NOW, error=watcher.MISSING, our_fault=True)
    asked = []
    w = make(next_release=asked.append)
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "failed" and len(asked) == 1


def _lost_send(conn, client, w):
    """A send of an earlier process that the client has not listed for long enough."""
    gid = _grab(conn, at=EARLIER)
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert _state(conn, gid) == "failed"
    return gid


def test_a_failed_read_starts_the_wait_for_a_missing_job_again(conn, client, make):
    gid = _grab(conn, at=EARLIER)
    w = make()
    w.poll()
    client.down = True
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    client.down = False
    w.poll()  # the client may only just be back up
    assert _state(conn, gid) == "sending"


def test_the_job_of_a_send_judged_lost_is_followed_again_when_it_shows_up(conn, client, make):
    w = make()
    gid = _lost_send(conn, client, w)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w.poll()
    w.poll()
    assert _state(conn, gid) == "downloading" and client.removed == []


def test_the_job_of_a_send_judged_lost_stays_until_what_replaces_it_is_in(conn, client, make):
    w = make()
    gid = _lost_send(conn, client, w)
    movie = state.get_grab(conn, gid)["title_id"]
    other = state.begin_grab(
        conn, tracking_id="trk-2", kind="movie", title_id=movie, release_title="Another.Movie",
        origin="press", now=NOW, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, other, "queued", NOW, client_job_id="8")
    late = _job(status=JobStatus.DOWNLOADING)
    client.queued = [late, _job(tracking="trk-2", client_id="8", status=JobStatus.DOWNLOADING)]
    w.poll()
    assert client.removed == [] and _state(conn, gid) == "failed"

    for to in ("completed", "importing", "imported"):
        state.set_grab_state(conn, other, to, NOW)
    w.poll()
    assert client.removed == [late] and _state(conn, gid) == "failed"


@pytest.mark.parametrize("after", [0, 60 * 86400], ids=["at once", "after two months"])
@pytest.mark.parametrize("ends", ["failed", "cancelled"])
def test_the_job_of_a_send_judged_lost_is_followed_again_once_what_replaced_it_failed(
    conn, client, make, ends, after
):
    w = make()
    gid = _lost_send(conn, client, w)
    movie = state.get_grab(conn, gid)["title_id"]
    other = state.begin_grab(
        conn, tracking_id="trk-2", kind="movie", title_id=movie, release_title="Another.Movie",
        origin="press", now=NOW, movie_id=movie,
    )  # fmt: skip
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w.poll()
    assert client.removed == []
    w.clock[0] += after
    state.set_grab_state(conn, other, ends, NOW)
    make_read = _grab_of_another_film(conn)
    w.poll()
    assert _state(conn, make_read) == "queued"
    assert client.removed == [] and _state(conn, gid) == "queued"


def test_the_job_of_a_send_judged_lost_goes_once_its_title_is_no_longer_wanted(conn, client, make):
    w = make()
    gid = _lost_send(conn, client, w)
    conn.execute("UPDATE engine_movies SET monitored = 0")
    conn.commit()
    late = _job(status=JobStatus.DOWNLOADING)
    client.queued = [late]
    w.poll()
    assert client.removed == [late] and _state(conn, gid) == "failed"


@pytest.mark.parametrize("first", ["queued", "downloading"])
def test_a_job_sent_twice_is_followed_though_nzbget_skipped_the_second_as_a_copy(
    conn, client, imports, make, first
):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.queued = [_job(status=JobStatus(first))]
    client.finished = [_skipped_job(client_id="9")]
    asked = []
    w = make(next_release=asked.append)
    w.poll()
    assert _state(conn, gid) == first and asked == []

    client.queued = []
    client.finished = [_done(), _skipped_job(client_id="9")]
    w.poll()
    assert _state(conn, gid) == "completed" and len(imports.calls) == 1 and asked == []


def _grab_of_another_film(conn):
    """A download under way, for which the client is read."""
    movie = store.add_movie(conn, tmdb_id=2, title="Another Movie", now=NOW)
    gid = state.begin_grab(
        conn, tracking_id="trk-9", kind="movie", title_id=movie, release_title="Film.Two",
        origin="press", now=NOW, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, gid, "queued", NOW, client_job_id="9")
    return gid


def _skipped_job(**kw):
    return _job(
        status=JobStatus.WARNING, in_history=True, message="deleted COPY", our_fault=True,
        duplicate=True, **kw,
    )  # fmt: skip


def test_a_download_skipped_as_a_duplicate_with_no_files_left_gives_way_to_the_next_release(
    conn, client, make
):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    client.finished = [_skipped_job()]
    asked = []
    make(next_release=asked.append).poll()
    row = state.get_grab(conn, gid)
    assert row["state"] == "failed" and row["our_fault"] == 1 and len(asked) == 1
    assert [r[0] for r in conn.execute("SELECT reason FROM engine_blocklist")] == [failures.SKIPPED]
    assert conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0


@pytest.mark.parametrize("apart", [True, False], ids=["finished", "perhaps not finished"])
def test_a_download_skipped_as_a_duplicate_whose_files_are_there_is_imported_or_held(
    conn, lib, client, imports, make, apart
):
    gid = _grab(conn)
    _at(conn, gid, "queued")
    folder = _movie_folder(lib, client)
    client.inter = "/downloads/intermediate" if apart else ""
    client.finished = [_skipped_job()]
    w = make()
    w.poll()
    w.poll()  # with the import under way, or the grab held, nothing more happens
    assert [path for _, path in imports.calls] == ([str(folder)] if apart else [])
    assert _state(conn, gid) == ("completed" if apart else "held")


def test_a_send_an_earlier_process_left_is_not_fetched_again_while_its_folder_is_there(
    conn, lib, client, make
):
    gid = _grab(conn, at=EARLIER)
    folder = _movie_folder(lib, client)
    client.queued = []
    asked = []
    w = make(next_release=asked.append)
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()
    assert folder.is_dir() and _state(conn, gid) == "held" and asked == []


def test_a_send_still_waiting_in_this_process_is_never_failed_for_a_missing_job(conn, client, make):
    gid = _grab(conn)
    w = make()
    for _ in range(3):
        w.clock[0] += watcher.SENDING_GRACE + watcher.VANISHED_SECONDS
        w.poll()
    assert _state(conn, gid) == "sending"


def test_a_client_down_at_start_settles_nothing_until_it_answers(conn, lib, client, imports, make):
    gid = _grab(conn, at=EARLIER)
    imported = _imported_grab(conn)
    client.finished = [_done(tracking="trk-imported")]
    client.down = True
    w = make()
    for _ in range(2):
        w.clock[0] += watcher.VANISHED_SECONDS
        w.poll()
    assert _state(conn, gid) == "sending" and imports.calls == []
    client.down = False
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-imported"]
    assert _state(conn, imported) == "imported"


def _imported_grab(conn):
    movie = store.add_movie(conn, tmdb_id=2, title="Example Other", now=NOW)
    gid = state.begin_grab(
        conn, tracking_id="trk-imported", kind="movie", title_id=movie,
        release_title="Example.Other", origin="press", now=EARLIER, movie_id=movie,
    )  # fmt: skip
    for step in ("queued", "downloading", "completed", "importing", "imported"):
        state.set_grab_state(conn, gid, step, EARLIER)
    return gid


def test_a_download_an_earlier_process_imported_but_never_cleaned_up_after_is_cleaned_now(
    conn, lib, client, imports, make
):
    _, folder = lib
    _imported_grab(conn)
    client.finished = [_done(tracking="trk-imported")]
    w = make()
    w.poll()
    _imported(imports)
    w.poll()
    assert not folder.exists()
    assert [j.tracking_id for j in client.removed] == ["trk-imported"]
    w.poll()
    assert len(imports.calls) == 1  # looked at once, at the first round only


def test_a_leftover_download_with_files_for_a_person_is_kept(conn, lib, client, imports, make):
    _, folder = lib
    _imported_grab(conn)
    client.finished = [_done(tracking="trk-imported")]
    w = make()
    w.poll()
    left = VideoFile(folder / "other.mkv", "other.mkv", 5)
    _imported(imports, flagged=(Left(left, Reason.EXTRA),))
    w.poll()
    assert folder.exists() and client.removed == []


def test_each_jobs_speed_comes_from_the_last_two_reads_of_the_queue(conn, client, make):
    _at(conn, _grab(conn), "downloading")
    w = make()
    client.queued = [_job(status=JobStatus.DOWNLOADING, remaining_bytes=50)]
    w.poll()
    assert w.speeds() == {}

    w.clock[0] += 10
    client.queued = [
        _job(status=JobStatus.DOWNLOADING, remaining_bytes=30),
        _job("trk-2", status=JobStatus.DOWNLOADING, remaining_bytes=10),
    ]
    w.poll()
    assert w.speeds() == {"trk-1": 2}

    w.clock[0] += 10
    client.queued = [_job(status=JobStatus.PAUSED, remaining_bytes=30)]
    w.poll()
    assert w.speeds() == {}


def test_last_read_is_the_latest_queue_with_its_time_and_survives_a_failed_read(conn, client, make):
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    w = make()
    assert w.last_read() is None

    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w.poll()
    snapshot = client.queued
    assert w.last_read() == (snapshot, START)
    assert w.last_read()[0] is snapshot

    w.clock[0] += 10
    client.down = True
    w.poll()
    assert w.last_read() == (snapshot, START)

    client.down = False
    client.queued = [_job(status=JobStatus.PAUSED)]
    w.poll()
    assert w.last_read() == (client.queued, START + 10)


def test_a_failed_read_of_the_queue_is_told_with_its_time(conn, client, make):
    _at(conn, _grab(conn), "downloading")
    w = make()
    w.poll()
    assert w.last_failed_read() is None

    w.clock[0] += 10
    client.down = True
    w.poll()
    assert w.last_failed_read() == START + 10


# --- the jobs of cancelled grabs ----------------------------------------------------------


def _cancelled(conn, tracking="trk-1", at=NOW):
    gid = _grab(conn, tracking)
    state.set_grab_state(conn, gid, "cancelled", at, error="cancelled by the admin")
    return gid


def test_a_job_that_landed_for_a_grab_cancelled_before_a_restart_is_removed(conn, client, make):
    _cancelled(conn)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    make().poll()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_a_cancelled_grabs_job_is_removed_once_the_client_answers_again(conn, client, make):
    _cancelled(conn)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    client.down = True
    w = make()
    w.poll()
    assert client.removed == []
    client.down = False
    w.clock[0] += watcher.IDLE_SECONDS
    w.poll()
    assert [j.tracking_id for j in client.removed] == ["trk-1"]


def test_what_the_client_has_is_known_once_it_answered_or_none_is_set_up(conn, client, make):
    client.down = True
    w = make()
    w.poll()
    assert not w.past_is_known(conn)
    client.down = False
    w.poll()
    assert w.past_is_known(conn)
    assert make(client_for=lambda: None).past_is_known(conn)


def test_a_cancelled_grab_whose_job_is_gone_stops_the_client_being_read(conn, client, make):
    _cancelled(conn)
    w = make()
    w.clock[0] += watcher.SENDING_GRACE
    w.poll()
    reads = client.reads
    w.clock[0] += watcher.IDLE_SECONDS
    w.poll()
    assert client.reads == reads


def test_the_job_of_a_cancelled_grab_whose_import_is_still_open_is_kept(conn, client, make):
    gid = _cancelled(conn)
    conn.execute(
        "INSERT INTO engine_import_steps (grab_id, source_path, step, updated_at)"
        " VALUES (?, '/downloads/x.mkv', 'transferring', ?)",
        (gid, NOW),
    )
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    make().poll()
    assert client.removed == []


def _switched_on(conn):
    row = conn.execute("SELECT value FROM engine_meta WHERE key = 'switched_on_at'").fetchone()
    return None if row is None else row[0]


def test_the_first_start_marks_the_engine_switched_on_and_a_later_one_keeps_that_time(
    make, monkeypatch, conn
):
    for hours in (0, 1):
        w = make()
        w.clock[0] = START + hours * 3600
        monkeypatch.setattr(w, "poll", lambda: False)
        w.start()
        w.stop()
        assert _switched_on(conn) == NOW


def test_a_cancelled_grabs_job_removed_from_the_queue_is_removed_again_once_in_the_history(
    conn, client, make
):
    _cancelled(conn)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w = make()
    w.poll()
    # It finished as it was removed, so it turns up in the history instead.
    client.queued = []
    client.finished = [_job(status=JobStatus.COMPLETED, in_history=True)]
    w.clock[0] += watcher.IDLE_SECONDS
    w.poll()
    assert [j.in_history for j in client.removed] == [False, True]


def test_a_stopped_downloads_files_are_gone_only_once_the_client_no_longer_lists_it(
    conn, client, make
):
    _cancelled(conn)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    client.down = True
    w = make()
    for _ in range(3):
        w.poll()
        w.clock[0] += watcher.REFUSES_SECONDS
        assert w.taken_out(conn, "trk-1") == "not yet" and not w.past_is_known(conn)
    client.down = False
    w.poll()
    assert client.removed and w.taken_out(conn, "trk-1") == "not yet"
    assert not w.past_is_known(conn)
    client.queued = []
    w.clock[0] += watcher.IDLE_SECONDS
    w.poll()
    assert w.taken_out(conn, "trk-1") == "gone" and not w.refused()
    assert w.taken_out(conn, "never sent") == "gone" and w.past_is_known(conn)


def test_a_client_that_answers_and_keeps_a_stopped_download_refuses_until_it_is_gone(
    conn, client, make
):
    _cancelled(conn)
    client.queued = [_job(status=JobStatus.DOWNLOADING)]
    w = make()
    w.poll()
    # While it did not answer it refused nothing.
    client.down = True
    w.clock[0] += watcher.REFUSES_SECONDS
    w.poll()
    client.down = False
    w.poll()
    assert w.taken_out(conn, "trk-1") == "not yet" and not w.refused()

    w.clock[0] += watcher.REFUSES_SECONDS
    w.poll()
    assert w.taken_out(conn, "trk-1") == "refused" and w.refused() == ["trk-1"]
    told = len(client.removed)
    w.clock[0] += watcher.IDLE_SECONDS
    w.poll()
    assert len(client.removed) == told
    client.queued = []
    w.clock[0] += watcher.ASK_AGAIN_SECONDS
    w.poll()
    assert w.taken_out(conn, "trk-1") == "gone" and not w.refused()


def _over(conn, how, error=None):
    gid = _grab(conn)
    _at(conn, gid, "completed")
    state.set_grab_state(conn, gid, "importing", NOW)
    state.set_grab_state(conn, gid, how, NOW, error=error)
    return gid


def _rounds(w, seconds=watcher.HISTORY_SECONDS):
    w.clock[0] += seconds
    w.poll()


def test_the_files_of_a_failed_download_are_waited_for_until_its_removal_is_made_good(
    conn, client, make
):
    _over(conn, "failed", "unpack FAILURE")
    client.finished = [_job(status=JobStatus.FAILED, in_history=True)]
    # The removal that came with the failure never reached the client.
    client.down = True
    w = make()
    w.poll()
    assert w.taken_out(conn, "trk-1") == "not yet" and not w.past_is_known(conn)

    client.down = False
    w._recovered = True
    w.poll()
    assert w.taken_out(conn, "trk-1") == "not yet"
    _rounds(w, watcher.REMOVE_AGAIN_SECONDS)
    assert [j.tracking_id for j in client.removed] == ["trk-1"]
    client.finished = []
    _rounds(w)
    assert w.taken_out(conn, "trk-1") == "gone" and w.past_is_known(conn)


def test_a_finished_import_whose_source_was_not_removed_is_looked_through_again(
    conn, client, make, imports
):
    _over(conn, "imported")
    client.finished = [_done()]
    w = make()
    w._recovered = True
    w.poll()
    assert w.taken_out(conn, "trk-1") == "not yet"
    assert [job.tracking_id for job, _ in imports.calls] == []
    _rounds(w, watcher.REMOVE_AGAIN_SECONDS)
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-1"]


@pytest.mark.parametrize("how", ["kept for a person", "never removed"])
def test_files_that_stay_after_an_import_are_not_waited_for_without_end(conn, client, make, how):
    _over(conn, "imported")
    # One with no folder known is never looked through again.
    client.finished = [_done() if how == "kept for a person" else _job(in_history=True)]
    w = make()
    if how == "kept for a person":
        watcher._keep_folder(conn, w._local(_done()), {"videos": [["a.mkv", 5]]})
    w._recovered = True
    w.poll()
    if how == "never removed":
        assert w.taken_out(conn, "trk-1") == "not yet"
        _rounds(w, watcher.REFUSES_SECONDS)
    assert w.taken_out(conn, "trk-1") == "refused" and w.past_is_known(conn)
    assert client.removed == []


def _held_for_room(conn, lib, tmdb_id=21, error="no_room: 9 bytes needed, 1 free"):
    root, folder = lib
    gid = _ended_grab(
        conn, "trk-full", tmdb_id, "completed", "importing", "held", error=error, our_fault=True
    )
    step = state.begin_import_step(
        conn,
        gid,
        str(folder / "Example.Show.S01E01.mkv"),
        NOW,
        target_path=str(root / "film.mkv"),
    )
    state.advance_import_step(conn, step, state.IMPORT_FAILED, NOW, error=error)
    return gid


def test_a_download_held_for_room_is_imported_once_its_folder_has_it_and_not_before(
    conn, lib, client, imports, make, monkeypatch
):
    free = [1]
    monkeypatch.setattr(
        watcher.os, "statvfs", lambda _p: SimpleNamespace(f_bavail=free[0], f_frsize=1)
    )
    _held_for_room(conn, lib)
    client.finished = [_done(tracking="trk-full")]
    w = make()
    w.poll()
    assert imports.calls == [] and client.history_reads <= 1

    free[0] = watcher.ROOM_MARGIN + 100
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()

    assert [job.tracking_id for job, _ in imports.calls] == ["trk-full"]
    imports.futures[0].set_result(ImportResult(Result.HELD, 1, "no_room: again"))
    w.poll()
    w.poll()
    assert len(imports.calls) == 1, "not tried again with no more free than before"
    free[0] += 1
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert len(imports.calls) == 2


def test_a_disk_that_hangs_holds_up_no_round(conn, lib, client, imports, make, monkeypatch):
    answers = threading.Event()
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(watcher.os, "statvfs", lambda _p: answers.wait(5))
    _held_for_room(conn, lib)
    client.finished = [_done(tracking="trk-full")]
    w = make()
    before = threading.active_count()
    try:
        for _ in range(3):
            w.poll()
        assert not answers.is_set() and imports.calls == []
        assert threading.active_count() <= before + 1
    finally:
        answers.set()


class _Finishing:
    """A film the client could not finish, saying *said*, by the size of 100 it was listed at;
    the free space of its category's folder, of the library and of the client's own disk."""

    def __init__(self, conn, lib, client, make, monkeypatch, status, said) -> None:
        self.conn, self.client = conn, client
        library, other = lib[0], lib[0].parent / "other" / "mm-tv"
        other.mkdir(parents=True)
        client.dest = str(other)
        self.free = {"folder": 10**12, "library": 10**12}

        def statvfs(path):
            free = self.free["folder" if str(path).startswith(str(other)) else "library"]
            return SimpleNamespace(f_bavail=free, f_frsize=1)

        monkeypatch.setattr(watcher.os, "statvfs", statvfs)
        self.gid = _grab(conn)
        _at(conn, self.gid, "downloading")
        root = store.add_root_folder(conn, "movie", str(library), NOW)
        conn.execute("UPDATE engine_movies SET root_folder_id = ?, path = 'film'", (root,))
        conn.execute("UPDATE engine_grabs SET size_bytes = 90")
        conn.commit()
        client.finished = [replace(_done(), status=status, message=said)]
        self.watcher = make()

    def rounds(self, count: int) -> int:
        """How often the client has been told to finish it again, *count* rounds on."""
        for _ in range(count):
            self.watcher.poll()
            self.watcher.clock[0] += watcher.HISTORY_SECONDS
        return len(self.client.finished_again)

    @property
    def held_for(self) -> str:
        grab = state.get_grab(self.conn, self.gid)
        return plain_reason(grab["last_error"] or "") if grab["state"] == "held" else ""


ENOUGH = watcher.ROOM_MARGIN + 100


@pytest.fixture
def finishing(conn, lib, client, make, monkeypatch):
    return lambda status, said: _Finishing(conn, lib, client, make, monkeypatch, status, said)


@pytest.mark.parametrize("full", ["folder", "its own"])
@pytest.mark.parametrize(
    ("status", "said"),
    [
        (JobStatus.WARNING, "disk full"),
        (JobStatus.WARNING, "move FAILURE"),
        # What NZBGet says of a 7z it had no room to unpack.
        (JobStatus.FAILED, "unpack FAILURE"),
    ],
)
def test_a_download_the_client_had_no_room_to_finish_is_finished_there_once_there_is(
    conn, client, finishing, status, said, full
):
    film = finishing(status, said)

    def leave(free: int) -> None:
        film.free["folder"] = free if full == "folder" else 10**12
        client.disk = (10**13, free if full == "its own" else 10**12)

    # The client cuts what it moves to a full disk short, so nearly enough is not enough.
    leave(ENOUGH - 1)
    assert film.rounds(100) == 0
    assert film.held_for == NO_ROOM
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0

    leave(ENOUGH)
    assert film.rounds(1) == 1
    assert _state(conn, film.gid) == "downloading"
    in_an_hour = int(3600 / watcher.HISTORY_SECONDS)
    film.rounds(in_an_hour // 2)
    assert len(client.finished_again) == 1, "it fails again for a reason of its own"


def test_a_download_is_not_finished_again_where_its_folder_cannot_be_seen(client, finishing):
    film = finishing(JobStatus.WARNING, "disk full")
    client.dest = "/not/seen/mm-tv"

    assert film.rounds(5) == 0
    assert film.held_for == NO_ROOM


@pytest.mark.parametrize(
    ("status", "said", "after"),
    [(JobStatus.WARNING, "move FAILURE", "held"), (JobStatus.FAILED, "unpack FAILURE", "failed")],
)
def test_a_download_that_failed_though_there_was_room_is_judged_as_the_client_says(
    conn, client, finishing, status, said, after
):
    film = finishing(status, said)
    client.disk = (10**13, 10**12)

    assert film.rounds(3) == 0
    grab = state.get_grab(conn, film.gid)
    assert (grab["state"], grab["last_error"]) == (after, said)


def test_a_download_held_for_anything_else_as_well_stays_with_the_person(
    conn, lib, client, imports, make
):
    gid = _held_for_room(conn, lib)
    conn.execute(
        "UPDATE engine_import_steps SET error = 'permission_denied: x' WHERE grab_id = ?", (gid,)
    )
    conn.commit()
    client.finished = [_done(tracking="trk-full")]

    make().poll()

    assert imports.calls == []


# --- held for room, and gone from the client's history -------------------------------------


def _held_film_for_room(conn, root, monkeypatch, *, free=10**12):
    """A film held for want of room, its download still in its own folder of the client's."""
    room = [free]
    monkeypatch.setattr(
        watcher.os, "statvfs", lambda _p: SimpleNamespace(f_bavail=room[0], f_frsize=1)
    )
    (root / "Another Film").mkdir()
    folder = root / ".mediaman-incoming" / "mm-movies" / "trk-full"
    folder.mkdir(parents=True)
    source = folder / "film.mkv"
    source.write_bytes(b"video")
    error = "no_room: 9 bytes needed, 1 free"
    gid = _ended_grab(
        conn, "trk-full", 21, "completed", "importing", "held", error=error, our_fault=True
    )
    step = state.begin_import_step(
        conn, gid, str(source), NOW, target_path=str(root / "Another Film" / "film.mkv")
    )
    state.advance_import_step(conn, step, state.IMPORT_FAILED, NOW, error=error)
    return gid, folder, room


def test_a_download_held_for_room_that_left_the_history_is_imported_from_its_folder(
    conn, lib, client, imports, make, monkeypatch
):
    _, folder, _ = _held_film_for_room(conn, lib[0], monkeypatch)
    w = make()
    w.poll()
    assert [(j.tracking_id, p) for j, p in imports.calls] == [("trk-full", str(folder))]


def test_a_download_held_for_room_whose_folder_is_deleted_fails_and_another_is_grabbed(
    conn, lib, client, imports, make, monkeypatch
):
    gid, folder, _ = _held_film_for_room(conn, lib[0], monkeypatch)
    shutil.rmtree(folder)
    asked = []
    make(next_release=asked.append).poll()
    assert _state(conn, gid) == "failed" and [u.kind for u in asked] == ["movie"]
    assert imports.calls == []


def test_a_download_held_for_room_on_an_unmounted_disk_is_not_taken_for_deleted(
    conn, lib, client, imports, make, monkeypatch
):
    root = lib[0]
    gid, folder, _ = _held_film_for_room(conn, root, monkeypatch)
    # What an empty mount point looks like once the client has made its folders again.
    shutil.rmtree(folder)
    (root / "Another Film").rmdir()
    asked = []
    make(next_release=asked.append).poll()
    assert _state(conn, gid) == "held" and asked == [] and client.history_reads == 1


def test_a_download_held_for_room_is_imported_from_where_it_was_read_whatever_the_folders_name(
    conn, lib, client, imports, make, monkeypatch
):
    _, folder, _ = _held_film_for_room(conn, lib[0], monkeypatch)
    renamed = folder.rename(folder.with_name("trk-full_1"))
    conn.execute("UPDATE engine_import_steps SET source_path = ?", (str(renamed / "film.mkv"),))
    conn.commit()
    make().poll()
    assert [p for _, p in imports.calls] == [str(renamed)]


def test_a_download_held_for_room_with_one_of_its_files_deleted_is_imported_with_the_rest(
    conn, lib, client, imports, make, monkeypatch
):
    root = lib[0]
    gid, folder, _ = _held_film_for_room(conn, root, monkeypatch)
    step = state.begin_import_step(
        conn, gid, str(folder / "extra.mkv"), NOW, target_path=str(root / "Another Film" / "x.mkv")
    )
    state.advance_import_step(conn, step, state.IMPORT_FAILED, NOW, error="no_room: 1 free")
    make().poll()
    assert [p for _, p in imports.calls] == [str(folder)]


def test_a_download_held_for_room_whose_folder_another_job_shares_says_so_and_waits_no_more(
    conn, lib, client, imports, make, monkeypatch
):
    gid, _, _ = _held_film_for_room(conn, lib[0], monkeypatch)
    path = "/downloads/.mediaman-incoming/mm-movies/trk-full"
    client.finished = [_done(path, tracking=None, client_id="9")]
    make().poll()
    row = state.get_grab(conn, gid)
    assert (row["state"], row["last_error"]) == ("held", cleanup.SHARED)
    assert imports.calls == []


def test_the_history_is_read_for_a_download_held_for_room_no_sooner_than_its_wait(
    conn, lib, client, imports, make, monkeypatch
):
    _held_film_for_room(conn, lib[0], monkeypatch)
    client.queued = [_job("trk-full", category="mm-movies")]
    w = make()
    w.poll()
    reads = client.history_reads
    w.poll()
    assert client.history_reads == reads
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert client.history_reads == reads + 1 and imports.calls == []


# --- clean-ups of the first round -----------------------------------------------------------


def _left_over_failures(conn, client, *names):
    jobs = []
    for number, name in enumerate(names, 1):
        _ended_grab(conn, name, 30 + number, "queued", "failed")
        jobs.append(_left_in_intermediate(name, str(number)))
    client.finished = jobs
    return jobs


def test_an_entry_that_is_no_longer_the_grabs_does_not_stop_the_other_clean_ups(conn, client, make):
    first, second = _left_over_failures(conn, client, "trk-a", "trk-b")
    reads = []

    def history():
        reads.append(1)
        return [first, second] if len(reads) == 1 else [second]

    client.history = history
    make().poll()
    assert client.removed == [second]


def test_the_first_rounds_clean_ups_share_one_look_at_the_client(conn, client, make):
    jobs = _left_over_failures(conn, client, "trk-a", "trk-b", "trk-c")
    make().poll()
    assert client.removed == jobs and client.history_reads == 2


# --- the folders of failed downloads whose history entry is gone ----------------------------


def _looking(conn, read):
    """A hand-over that looks through the folder at once, as a worker would in time."""
    importer = Importer(lambda: conn, clock=lambda: NOW, read=read)

    def hand_over(job, local_path):
        future: Future[ImportResult] = Future()
        future.set_result(importer.import_job(job, local_path))
        return future

    return hand_over


def _junk_is_no_video(path):
    if path.stem == "junk":
        raise NotAVideo(path)
    return 3600.0


def _refused_and_forgotten(conn, lib):
    """A refused download's folder, its history entry deleted by hand."""
    folder = lib[0] / ".mediaman-incoming" / "mm-movies" / "Example.Movie"
    folder.mkdir(parents=True)
    (folder / "junk.mkv").write_bytes(b"junk")
    (folder / "notes.nfo").write_bytes(b"text")
    gid = _grab(conn)
    state.set_grab_state(conn, gid, "failed", NOW, error=NOT_A_VIDEO)
    return folder


def test_the_folder_of_a_failed_download_gone_from_the_history_is_removed(conn, lib, client, make):
    folder = _refused_and_forgotten(conn, lib)
    make(hand_over=_looking(conn, _junk_is_no_video)).poll()
    assert not folder.exists() and folder.parent.exists()


@pytest.mark.parametrize("why", ["readable video", "queued job", "finished job", "another grab"])
def test_a_forgotten_folder_stays_while_anything_may_want_it(conn, lib, client, make, why):
    folder = _refused_and_forgotten(conn, lib)
    if why == "readable video":
        (folder / "Another.Movie.mkv").write_bytes(b"video")
    elif why == "queued job":
        client.queued = [_job("someone-elses", name="example.movie", category="mm-movies")]
    elif why == "finished job":
        path = "/downloads/.mediaman-incoming/mm-movies/Example.Movie"
        client.finished = [_done(path, tracking=None, client_id="9")]
    else:
        movie = store.add_movie(conn, tmdb_id=2, title="Example Movie", now=NOW)
        state.begin_grab(
            conn, tracking_id="trk-2", kind="movie", title_id=movie,
            release_title="Example.Movie", origin="press", now=NOW, movie_id=movie,
        )  # fmt: skip
    make(hand_over=_looking(conn, _junk_is_no_video)).poll()
    assert (folder / ("Another.Movie.mkv" if why == "readable video" else "junk.mkv")).exists()


# --- what earlier processes left in the download folders -----------------------


def _movie_job_folder(lib, name, file="film.mkv"):
    folder = lib[0] / ".mediaman-incoming" / "mm-movies" / name
    folder.mkdir(parents=True)
    (folder / file).write_bytes(b"video")
    return folder


@pytest.mark.parametrize("listed", [True, False], ids=["in the history", "only on disk"])
def test_an_old_failed_download_that_left_a_video_is_held_for_a_person_once(
    conn, lib, client, make, listed
):
    folder = _movie_job_folder(lib, "trk-old")
    gid = _ended_grab(
        conn, "trk-old", 11, "completed", "importing", "failed",
        error="the download holds nothing to import",
    )  # fmt: skip
    other = _ended_grab(conn, "trk-other", 12, "completed", "importing", "failed", error="refused")
    _movie_job_folder(lib, "trk-other")
    path = "/downloads/.mediaman-incoming/mm-movies/trk-old"
    client.finished = [_done(path, tracking="trk-old", category="mm-movies")] if listed else []
    make().poll()
    grab = state.get_grab(conn, gid)
    assert grab["state"] == "held" and is_not_placed(grab["state"], grab["last_error"])
    assert "(5 B)" in grab["last_error"] and grab["size_bytes"] is None
    assert folder.exists() and client.removed == []
    assert _state(conn, other) == "failed"
    held_since = grab["state_since"]
    again = make()
    again.clock[0] += 3600
    again.poll()
    assert state.get_grab(conn, gid)["state_since"] == held_since


@pytest.mark.parametrize(
    "why",
    [
        state.TRIED_ANOTHER,
        "tried another release, cleared",
        "cancelled by request",
        "no longer wanted",
        "the title was evicted",
    ],
)
@pytest.mark.parametrize("shared", [False, True], ids=["its own", "of a name another has"])
def test_a_held_download_dropped_after_the_client_forgot_it_loses_its_folder(
    conn, lib, client, make, shared, why
):
    folder = _movie_job_folder(lib, "trk-kept")
    _ended_grab(
        conn, "trk-kept", 11, "completed", "importing", "held",
        error="kept", our_fault=True,
    )  # fmt: skip
    if shared:
        gid = _ended_grab(conn, "trk-same", 12, "completed", "importing", "failed", error="refused")
        conn.execute("UPDATE engine_grabs SET release_title = 'trk-kept' WHERE id = ?", (gid,))
        conn.commit()
    conn.execute(
        "UPDATE engine_grabs SET state = 'cancelled', last_error = ?, state_since = ?"
        " WHERE tracking_id = 'trk-kept'",
        (why, LONG_AFTER.isoformat()),
    )
    conn.commit()
    w = make()
    w.clock[0] = LONG_AFTER.timestamp() + watcher.SENDING_GRACE
    w.poll()
    assert folder.exists() is shared


def test_a_folder_put_there_since_a_download_of_its_name_was_dropped_stays(conn, lib, client, make):
    error = {"error": "cancelled by request", "our_fault": True}
    _ended_grab(conn, "trk-kept", 11, "completed", "importing", "held", "cancelled", **error)
    folder = _movie_job_folder(lib, "trk-kept")  # made by this test: long after EARLIER
    w = make()
    w.clock[0] += watcher.SENDING_GRACE
    w.poll()
    assert folder.exists()


def test_a_new_download_of_a_kept_folders_name_does_not_take_it_along(conn, lib, client, make):
    folder = _movie_job_folder(lib, "trk-a")
    _ended_grab(conn, "trk-a", 11, "completed", "importing", "imported")
    make(hand_over=_looking(conn, lambda _p: 3000.0)).poll()
    path = "/downloads/.mediaman-incoming/mm-movies/trk-a"
    client.finished = [_done(path, tracking="trk-b", client_id="9", category="mm-movies")]
    _ended_grab(conn, "trk-b", 12, "completed", "cancelled")
    make(hand_over=_looking(conn, lambda _p: 3000.0)).poll()
    assert folder.exists()


def test_the_folder_of_an_import_the_client_forgot_is_handed_over_to_be_cleaned(
    conn, lib, client, imports, make
):
    _movie_job_folder(lib, "trk-done")
    _ended_grab(conn, "trk-done", 11, "completed", "importing", "imported")
    _ended_grab(conn, "trk-gone", 12, "completed", "importing", "imported")
    w = make()
    w.poll()
    assert [(job.tracking_id, path) for job, path in imports.calls] == [
        ("trk-done", str(lib[0] / ".mediaman-incoming" / "mm-movies" / "trk-done"))
    ]
    imports.futures[0].set_result(ImportResult(Result.IMPORTED, 1, folder=Folder.MAY_GO))
    w.poll()
    assert not (lib[0] / ".mediaman-incoming" / "mm-movies" / "trk-done").exists()


@pytest.mark.parametrize(
    ("job", "says"),
    [
        (_done(tracking="trk-full", message="par FAILURE"), "held"),
        (_job(tracking="trk-full", status=JobStatus.DOWNLOADING), "downloading"),
    ],
    ids=["finished no more", "in the queue again"],
)
def test_a_download_held_for_room_the_client_lists_otherwise_does_not_wait_in_silence(
    conn, lib, client, imports, make, job, says
):
    gid = _held_for_room(conn, lib)
    if job.in_history:
        client.finished = [replace(job, status=JobStatus.FAILED)]
    else:
        client.queued = [job]
    w = make()
    w.poll()
    grab = state.get_grab(conn, gid)
    assert grab["state"] == says
    assert says != "held" or grab["last_error"].startswith(watcher.NOT_FINISHED)
    assert imports.calls == []


def test_past_imports_the_client_forgot_go_only_without_videos_and_one_line_tells_the_rest(
    conn, lib, client, caplog
):
    empty = _movie_job_folder(lib, "trk-empty", "notes.nfo")
    cuts = [_movie_job_folder(lib, name) for name in ("trk-a", "trk-b")]
    cancelled = _movie_job_folder(lib, "trk-off", "notes.nfo")
    for tmdb, name in enumerate(("trk-empty", "trk-a", "trk-b"), start=11):
        _ended_grab(conn, name, tmdb, "completed", "importing", "imported")
    _ended_grab(conn, "trk-off", 20, "completed", "cancelled")
    importer = Importer(lambda: conn, clock=lambda: NOW, read=lambda _p: 3000.0)

    def hand_over(job, local_path):
        done: Future[ImportResult] = Future()
        done.set_result(importer.import_job(job, local_path))
        return done

    mapper = PathMapper([("/downloads", str(lib[0]))])
    Watcher(lambda: conn, lambda: client, mapper, hand_over, clock=lambda: START).poll()
    assert not empty.exists() and cancelled.exists()
    assert all((folder / "film.mkv").exists() for folder in cuts)
    told = [r.getMessage() for r in caplog.records if "folders kept" in r.getMessage()]
    assert len(told) == 1 and told[0].endswith("2, holding 10 B")


def test_a_download_waiting_for_room_goes_on_waiting_while_the_client_calls_it_unfinished(
    conn, lib, client, imports, make, monkeypatch
):
    free = [1]
    monkeypatch.setattr(
        watcher.os, "statvfs", lambda _p: SimpleNamespace(f_bavail=free[0], f_frsize=1)
    )
    gid = _held_for_room(conn, lib)
    finished = _done(tracking="trk-full")
    client.finished = [replace(finished, status=JobStatus.WARNING, message="par FAILURE")]
    w = make()

    def said(room, job):
        free[0] = room
        client.finished = [job]
        w.clock[0] += watcher.HISTORY_SECONDS
        w.poll()
        return state.get_grab(conn, gid)["last_error"]

    both = said(1, client.finished[0])
    assert both.startswith(watcher.NOT_FINISHED) and "broken" in both and "disk is full" in both
    room = said(watcher.ROOM_MARGIN + 100, client.finished[0])
    assert room.startswith(watcher.NOT_FINISHED) and "disk is full" not in room
    # Finished again, but no room: it says so as before, for eviction to make some.
    assert said(1, finished).startswith("no_room:")
    said(watcher.ROOM_MARGIN + 100, finished)
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-full"]


@pytest.mark.parametrize("why", [NO_VIDEO, NOT_A_VIDEO])
@pytest.mark.parametrize("listed", [True, False], ids=["in the history", "only on disk"])
def test_an_old_failed_download_holding_a_disc_is_held_and_not_removed(
    conn, lib, client, make, listed, why
):
    folder = _movie_job_folder(lib, "trk-old", "film.iso")
    gid = _ended_grab(conn, "trk-old", 11, "completed", "importing", "failed", error=why)
    path = "/downloads/.mediaman-incoming/mm-movies/trk-old"
    client.finished = [_done(path, tracking="trk-old", category="mm-movies")] if listed else []
    make().poll()
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])
    assert (folder / "film.iso").exists() and client.removed == []


def test_a_forgotten_failed_downloads_files_are_read_by_a_worker_not_the_watcher(
    conn, lib, client, imports, make
):
    folder = _movie_job_folder(lib, "trk-bad")
    _ended_grab(conn, "trk-bad", 11, "completed", "importing", "failed", error="refused")
    make().poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-bad"]
    assert folder.exists()


def test_a_folder_kept_for_a_video_is_not_read_again_until_it_changes(conn, lib, client, caplog):
    folder = _movie_job_folder(lib, "trk-a")
    _ended_grab(conn, "trk-a", 11, "completed", "importing", "imported")
    read = []

    def runtime(path):
        read.append(path.name)
        return 3000.0

    def start():
        caplog.clear()
        read.clear()
        mapper = PathMapper([("/downloads", str(lib[0]))])
        w = Watcher(
            lambda: conn, lambda: client, mapper, _looking(conn, runtime), clock=lambda: START
        )
        w.poll()
        return [r.getMessage() for r in caplog.records if "folders kept" in r.getMessage()]

    first = start()
    assert read == ["film.mkv"] and first[0].endswith("1, holding 5 B")
    assert start() == first and read == []
    (folder / "other.mkv").write_bytes(b"video!!")
    assert start()[0].endswith("1, holding 12 B") and read


def test_a_folder_that_could_not_be_judged_is_looked_at_again_within_the_hour(
    conn, client, imports, make
):
    w = _handed_over(conn, client, imports, make)
    conn.execute("UPDATE engine_grabs SET state = 'failed'")
    conn.commit()
    imports.futures[0].set_result(ImportResult(Result.FAILED, 1, folder=Folder.UNJUDGED))
    w.poll()
    w.poll()
    assert len(imports.calls) == 1
    # Until then a download of the same name does not take the folder along.
    assert [g.tracking_id for g in folder_owners(conn)] == ["trk-1"]
    w.clock[0] += watcher.TIDY_SECONDS
    w.poll()
    assert imports.calls[1] == imports.calls[0]
    imports.futures[1].set_result(ImportResult(Result.FAILED, 1, folder=Folder.KEPT))
    w.poll()
    w.clock[0] += watcher.TIDY_SECONDS
    w.poll()
    assert len(imports.calls) == 2


def test_the_record_of_kept_folders_keeps_what_an_earlier_process_wrote(
    conn, lib, client, imports, make
):
    earlier = _movie_job_folder(lib, "trk-earlier")
    away = lib[0] / "not mounted" / "trk-away"
    gone = lib[0] / ".mediaman-incoming" / "mm-movies" / "trk-gone"
    for folder in (earlier, away, gone):
        watcher._keep_folder(conn, str(folder), {"videos": [], "bytes": 5, "by": [folder.name]})
    listed = [*client.categories(), ClientCategory("mm-away", "/downloads/not mounted")]
    client.categories = lambda: listed
    # An import resumed at the start ends before the client answers for the first time.
    client.down = True
    client.finished = [_done()]
    w = make()
    ended: Future[ImportResult] = Future()
    ended.set_result(ImportResult(Result.IMPORTED, 1))
    w.adopt({"trk-1": ended})
    w.poll()
    video = Left(VideoFile(lib[1] / "a.mkv", "a.mkv", 7), Reason.PART, "it runs 5 of 45 minutes")
    imports.futures[0].set_result(
        ImportResult(Result.IMPORTED, 1, flagged=(video,), folder=Folder.KEPT)
    )
    w.poll()
    kept = kept_folders(conn)
    assert set(kept) == {str(earlier), str(away), str(gone), str(lib[1])}
    assert kept[str(lib[1])]["why"] == "it runs 5 of 45 minutes"
    client.down = False
    w.poll()
    assert set(kept_folders(conn)) == {str(earlier), str(away), str(lib[1])}


# --- a disk that is away ------------------------------------------------------------


def _unplugged(monkeypatch, folder):
    """Make looking at *folder* fail as on a mount that dropped, until the returned call."""
    real = Path.is_dir
    bad = {folder}

    def is_dir(path, **kw):
        if path in bad:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real(path, **kw)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    return bad.clear


class _Films:
    """A movie library with finished downloads in it, watched by a real importer."""

    def __init__(self, conn, tmp_path, client, **importer):
        self.conn, self.client = conn, client
        self.root, self.away = tmp_path / "films", tmp_path / "unplugged"
        (self.root / "Other Film (2001)").mkdir(parents=True)
        self.root_id = store.add_root_folder(conn, "movie", str(self.root), NOW)
        self.searched: list[object] = []
        self.imports = 0
        self.importer = Importer(
            lambda: conn, clock=lambda: NOW, read=lambda _p: 6000.0,
            next_release=self.searched.append, **importer,
        )  # fmt: skip
        self.clock = [START]
        client.categories = lambda: [
            ClientCategory("mm-movies", "/films/.mediaman-incoming/mm-movies")
        ]
        self.watcher = self.restart()

    def restart(self):
        return Watcher(
            lambda: self.conn, lambda: self.client, PathMapper([("/films", str(self.root))]),
            self.hand_over, clock=lambda: self.clock[0],
        )  # fmt: skip

    def hand_over(self, job, local_path):
        self.imports += 1
        future: Future[ImportResult] = Future()
        future.set_result(self.importer.import_job(job, local_path))
        return future

    def download(self):
        folder = self.root / ".mediaman-incoming" / "mm-movies" / "Film.2020"
        folder.mkdir(parents=True)
        (folder / "Film.2020.mkv").write_bytes(b"the film")
        movie = store.add_movie(
            self.conn, tmdb_id=5, title="Film", year=2020, now=NOW,
            root_folder_id=self.root_id, path="Film (2020)",
        )  # fmt: skip
        self.gid = state.begin_grab(
            self.conn, tracking_id="trk-f", kind="movie", title_id=movie,
            release_title="Film.2020", origin="press", now=NOW, movie_id=movie,
        )  # fmt: skip
        _at(self.conn, self.gid, "downloading")
        self.client.finished = [
            _done("/films/.mediaman-incoming/mm-movies/Film.2020", tracking="trk-f",
                  category="mm-movies")
        ]  # fmt: skip
        self.client.remove = lambda job: self.client.finished.remove(job)
        return folder

    def unplug(self):
        self.root.rename(self.away)

    def plug(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.away.rename(self.root)

    def rounds(self, count=2, after=watcher.HISTORY_SECONDS):
        for _ in range(count):
            self.clock[0] += after
            self.watcher.poll()

    def why(self):
        return plain_reason(state.get_grab(self.conn, self.gid)["last_error"])

    def placed(self):
        return any((self.root / "Film (2020)").glob("*.mkv"))

    def blocked(self):
        return self.conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0]


@pytest.fixture
def films(conn, tmp_path, client):
    return _Films(conn, tmp_path, client)


@pytest.mark.parametrize("left_behind", ["nothing", "an empty folder under the mount point"])
def test_a_download_finished_while_its_disk_was_away_is_imported_once_it_is_back(
    conn, films, left_behind
):
    folder = films.download()
    presence.note_seen(conn, mark_root)
    films.unplug()
    if left_behind != "nothing":
        folder.mkdir(parents=True)
    films.rounds()
    assert _state(conn, films.gid) == "held" and "disk" in films.why()
    assert "connected" in films.why() and films.blocked() == 0
    films.plug()
    films.rounds()
    assert _state(conn, films.gid) == "imported" and films.placed()
    assert films.blocked() == 0 and films.searched == []


def test_a_download_gone_from_a_disk_that_is_back_reads_as_gone_and_is_left_to_a_person(
    conn, films
):
    folder = films.download()
    films.unplug()
    films.rounds()
    shutil.rmtree(films.away / folder.relative_to(films.root))
    films.plug()
    films.rounds(3)
    assert _state(conn, films.gid) == "held" and films.imports == 1
    assert films.why() == "The downloaded files aren’t where NZBGet said"


def test_a_download_whose_disk_is_back_is_imported_though_the_client_lists_it_no_more(conn, films):
    films.download()
    films.unplug()
    films.rounds()
    films.client.finished, films.client.queued = [], [_job(tracking="someone-elses")]
    films.plug()
    films.watcher = films.restart()
    films.rounds()
    assert _state(conn, films.gid) == "imported" and films.placed()


@pytest.mark.parametrize("what", ["the disk drops", "the file is deleted"])
def test_an_import_that_loses_its_file_goes_on_only_when_it_was_the_disk_that_went(
    conn, tmp_path, client, what
):
    fail = [True]

    def move(src, dest, **kw):
        if fail.pop() if fail else False:
            films.unplug() if what == "the disk drops" else Path(src).unlink()
        return transfer(src, dest, **kw)

    films = _Films(conn, tmp_path, client, move=move)
    films.download()
    films.rounds(1)
    assert _state(conn, films.gid) == "held"
    if what == "the disk drops":
        films.plug()
    films.rounds(3)
    if what == "the disk drops":
        assert _state(conn, films.gid) == "imported" and films.placed()
    else:
        assert films.imports == 1 and films.why() == "The downloaded file disappeared"


def test_a_disk_that_keeps_failing_the_import_is_tried_less_and_less_often(
    conn, lib, client, imports, make
):
    reason = "the download cannot be read: [Errno 5] Input/output error"
    gid = _ended_grab(
        conn, "trk-bad", 11, "completed", "importing", "held", error=reason, our_fault=True
    )
    (lib[0] / "Another Film").mkdir()  # a library with something in it is mounted
    client.finished = [_done(tracking="trk-bad")]
    w = make()
    for _ in range(8):
        w.poll()
        if imports.futures and not imports.futures[-1].done():
            imports.futures[-1].set_result(ImportResult(Result.HELD, gid, reason))
        w.clock[0] += 1
    # The start's own try, one at once, and one after the first wait.
    assert len(imports.calls) == 3


def test_try_again_on_a_disk_that_is_away_changes_nothing_and_imports_at_once_when_it_is_back(
    conn, tmp_path, client, monkeypatch
):
    drops: list[bool] = []

    def move(src, dest, **kw):
        if drops and drops.pop():
            films.unplug()
        return transfer(src, dest, **kw)

    films = _Films(conn, tmp_path, client, move=move)
    searched: list[object] = []
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, grabber=None, workers=None, slots={},
        runner=SimpleNamespace(retry_later=lambda *a, **_k: searched.append(a)),  # type: ignore[arg-type]
        watcher=films.watcher, client_for=lambda: client,
        mapper=PathMapper([("/films", str(films.root))]),
    )  # fmt: skip
    engine = LiveEngine(parts, clock=lambda: datetime.fromtimestamp(START, UTC))
    films.download()
    films.unplug()
    films.rounds()
    with pytest.raises(EngineUnavailable, match="disk with the download isn’t connected"):
        engine.retry("trk-f")
    assert _state(conn, films.gid) == "held" and films.blocked() == 0 and searched == []

    # The disk drops again as the import runs, so the next try of its own would wait.
    drops.append(True)
    films.plug()
    films.rounds(1)
    assert _state(conn, films.gid) == "held"
    woken: list[bool] = []
    monkeypatch.setattr(films.watcher, "wake", lambda: woken.append(True))
    films.plug()
    engine.retry("trk-f")
    films.watcher.poll()
    assert woken and _state(conn, films.gid) == "imported" and films.placed()
    assert films.blocked() == 0 and searched == []


def _title_recorded(conn, root):
    insert_media_item(conn, id="t", file_path=f"{root}/Other Film (2001)/film.mkv")


@pytest.mark.parametrize("left_there", [".mediaman-root", ".DS_Store"])
def test_nothing_is_imported_onto_a_bare_mount_point_where_titles_are_recorded(
    conn, tmp_path, client, left_there
):
    films = _Films(conn, tmp_path, client)
    _title_recorded(conn, films.root)
    films.unplug()
    films.root.mkdir()
    (films.root / left_there).touch()
    films.download()  # the download client writes onto the disk below

    films.rounds(4)

    assert _state(conn, films.gid) == "held" and not films.placed()
    assert films.imports == 1 and "connected" in films.why()


def test_a_download_held_for_room_is_not_taken_for_deleted_under_an_old_marker(
    conn, lib, client, imports, make, monkeypatch
):
    root = lib[0]
    gid, folder, _ = _held_film_for_room(conn, root, monkeypatch)
    _title_recorded(conn, root)
    # What an empty mount point looks like once an older start marked it and the client made
    # its folders again.
    (folder / "film.mkv").unlink()
    folder.rmdir()
    (root / "Another Film").rmdir()
    (root / ".mediaman-root").touch()
    asked = []

    make(next_release=asked.append).poll()

    assert _state(conn, gid) == "held" and asked == []
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def _away_over_a_restart(conn, films):
    """A download held for its disk, then a restart with a client that lists nothing."""
    folder = films.download()
    films.unplug()
    films.rounds()
    films.client.finished = []
    films.watcher = films.restart()
    films.rounds()
    return folder


@pytest.mark.parametrize("files", ["there", "gone"])
def test_a_download_the_client_forgot_is_settled_once_its_disk_is_back(
    conn, tmp_path, client, files
):
    films = _Films(conn, tmp_path, client)
    folder = _away_over_a_restart(conn, films)
    films.plug()
    if files == "gone":
        shutil.rmtree(folder)

    films.rounds(3)

    if files == "there":
        assert _state(conn, films.gid) == "imported" and films.placed()
    else:
        assert films.why() == plain_reason(watcher.MISSING) and films.blocked() == 0


@pytest.mark.parametrize("files", ["there", "gone"])
def test_try_again_on_a_download_the_client_forgot_is_answered_from_its_disk(
    conn, tmp_path, client, files
):
    films = _Films(conn, tmp_path, client)
    folder = _away_over_a_restart(conn, films)
    films.plug()
    if files == "gone":
        shutil.rmtree(folder)

    missing = films.watcher.disk_missing(conn, "trk-f")

    assert missing == ("" if files == "there" else watcher.MISSING)


def test_a_send_the_client_never_took_is_searched_again_after_a_restart(conn, client, make):
    gid = _grab(conn, at=EARLIER)
    asked = []
    w = make(next_release=asked.append)  # a client back with nothing listed
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    w.poll()

    row = state.get_grab(conn, gid)
    assert (row["state"], row["our_fault"]) == ("failed", 1) and len(asked) == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


# --- one bad folder or download ----------------------------------------------------


def _two_lost(conn, lib, client, make):
    """Two downloading grabs whose jobs the client lost, each with its finished folder."""
    bad, good = _grab(conn, "trk-bad"), _ended_grab(conn, "trk-good", 11, "queued")
    conn.execute("UPDATE engine_grabs SET release_title = 'Bad' WHERE id = ?", (bad,))
    conn.commit()
    _at(conn, bad, "downloading")
    state.set_grab_state(conn, good, "downloading", NOW)
    (lib[0] / "Another Film").mkdir()  # a library with something in it is mounted
    for name in ("Bad", "trk-good"):
        _movie_job_folder(lib, name)
    client.queued = [_job(tracking="someone-elses")]
    w = make()
    w.poll()
    w.clock[0] += watcher.VANISHED_SECONDS
    return w, bad, good


def test_a_download_folder_that_cannot_be_read_is_shown_and_stops_no_other(
    conn, lib, client, imports, make, monkeypatch
):
    w, bad, good = _two_lost(conn, lib, client, make)
    readable = _unplugged(monkeypatch, lib[1].parent.parent / "mm-movies" / "Bad")
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-good"]
    assert failures.held_problems(conn) == (
        "Bad is held: mediaman can’t read the download’s folder",
    )
    readable()
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-good", "trk-bad"]


def test_a_folder_that_reads_again_without_the_download_says_the_files_are_gone(
    conn, lib, client, make, monkeypatch
):
    w, bad, _good = _two_lost(conn, lib, client, make)
    folder = lib[1].parent.parent / "mm-movies" / "Bad"
    readable = _unplugged(monkeypatch, folder)
    w.poll()
    readable()
    shutil.rmtree(folder)
    w.clock[0] += watcher.HISTORY_SECONDS
    w.poll()
    why = plain_reason(state.get_grab(conn, bad)["last_error"])
    assert why == "The downloaded files aren’t where NZBGet said"


def test_the_first_round_goes_on_past_a_folder_that_cannot_be_read(
    conn, lib, client, imports, make, monkeypatch
):
    for tmdb_id, tracking in ((11, "trk-bad"), (12, "trk-good")):
        _ended_grab(conn, tracking, tmdb_id, "completed", "importing", "imported")
        _movie_job_folder(lib, tracking)
    _unplugged(monkeypatch, lib[1].parent.parent / "mm-movies" / "trk-bad")
    make().poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-good"]


def test_one_download_that_breaks_the_round_stops_no_other(conn, client, make, caplog):
    for tmdb_id, tracking in ((11, "trk-bad"), (12, "trk-good")):
        _ended_grab(conn, tracking, tmdb_id, "queued", "downloading")
    client.finished = [_done(tracking="trk-bad"), _done(tracking="trk-good")]
    handed: list[str] = []

    def hand_over(job, _local):
        if job.tracking_id == "trk-bad":
            raise RuntimeError("boom")
        handed.append(job.tracking_id)
        return Future()

    make(hand_over=hand_over).poll()
    assert handed == ["trk-good"] and "trk-bad" in caplog.text


def test_one_cancelled_download_that_breaks_its_removal_stops_no_other(conn, client, make):
    for tmdb_id, tracking in ((11, "trk-bad"), (12, "trk-good")):
        _ended_grab(conn, tracking, tmdb_id, "queued", "cancelled")
    conn.execute("UPDATE engine_grabs SET state_since = ?", (NOW,))
    conn.commit()
    client.queued = [_job("trk-bad", client_id="1"), _job("trk-good", client_id="2")]

    def remove(job):
        if job.tracking_id == "trk-bad":
            raise RuntimeError("boom")
        client.removed.append(job)

    client.remove = remove
    make().poll()
    assert [job.tracking_id for job in client.removed] == ["trk-good"]


def test_an_unreadable_incoming_folder_never_stops_the_round_for_one_held_for_room(
    conn, lib, client, imports, make, monkeypatch
):
    _held_for_room(conn, lib)
    (lib[0] / "Another Film").mkdir()  # a library with something in it is mounted
    _unplugged(monkeypatch, lib[1].parent)
    make().poll()


@pytest.fixture
def hung(monkeypatch):
    """Makes every listing below a folder wait; call what it gives to end that."""
    answers, real = threading.Event(), os.scandir

    def hang(folder):
        def scandir(path):
            if str(path).startswith(str(folder)):
                answers.wait(5)
            return real(path)

        monkeypatch.setattr(watcher.os, "scandir", scandir)
        monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
        return answers.set

    yield hang
    answers.set()


def test_what_a_hung_disk_kept_from_being_removed_goes_once_it_answers(
    conn, lib, client, make, hung
):
    root, folder = lib
    gid = _grab(conn)
    _at(conn, gid, "downloading")
    failed = _job(
        status=JobStatus.FAILED,
        in_history=True,
        message="par failed",
        output_path=_done().output_path,
    )
    client.finished = [failed]
    answer = hung(root)
    w = make()
    w.poll()
    assert _state(conn, gid) == "failed"
    assert folder.exists() and client.removed == []

    answer()
    ends = time.monotonic() + 5
    while folder.exists() and time.monotonic() < ends:
        w.clock[0] += watcher.HISTORY_SECONDS
        w.poll()
        time.sleep(0.01)

    assert not folder.exists() and client.removed == [failed]


@pytest.mark.parametrize("holds", [None, ".DS_Store"])
def test_the_first_download_of_a_new_empty_library_is_imported_once_a_person_says_it_is_there(
    conn, films, holds
):
    (films.root / "Other Film (2001)").rmdir()
    if holds:
        (films.root / holds).touch()
    films.download()
    films.rounds()
    assert _state(conn, films.gid) == "held"

    presence.say_connected(conn, str(films.root), mark_root)
    films.rounds()
    assert _state(conn, films.gid) == "imported" and films.placed()


def test_nothing_is_imported_beneath_a_library_that_was_never_used_before_its_disk_went(
    conn, films
):
    (films.root / "Other Film (2001)").rmdir()
    presence.note_seen(conn, mark_root)
    films.unplug()
    films.root.mkdir()
    films.download()
    for _ in range(3):
        presence.note_seen(conn, mark_root)
        films.rounds()
    assert _state(conn, films.gid) == "held" and "connected" in films.why()
    assert not films.placed()


def test_a_download_for_a_new_library_mediaman_cannot_write_to_says_so_and_goes_on_once_it_can(
    conn, films
):
    (films.root / "Other Film (2001)").rmdir()
    presence.say_connected(conn, str(films.root), lambda _: False)
    films.download()
    films.rounds()
    assert _state(conn, films.gid) == "held" and "write" in films.why()

    presence.say_connected(conn, str(films.root), mark_root)
    films.rounds()
    assert _state(conn, films.gid) == "imported"


def test_nothing_is_imported_onto_the_bare_mount_point_of_a_library_that_was_there(conn, films):
    presence.note_seen(conn, mark_root)
    films.unplug()
    films.root.mkdir()
    films.download()
    films.rounds()
    assert _state(conn, films.gid) == "held" and "connected" in films.why()
    assert not films.placed()


@pytest.mark.parametrize("ends_at", ["unlink", "rmdir"])
def test_a_removal_a_dead_disk_never_ends_holds_up_no_other_download(
    conn, films, monkeypatch, ends_at
):
    """The disk still lists its folders, from memory."""
    films.download()
    films.client.finished = [replace(films.client.finished[0], status=JobStatus.FAILED)]
    other = store.add_movie(conn, tmdb_id=77, title="Another Film", now=NOW)
    gid = state.begin_grab(
        conn, tracking_id="trk-o", kind="movie", title_id=other, release_title="Another.Film",
        origin="press", now=NOW, movie_id=other,
    )  # fmt: skip
    _at(conn, gid, "queued")
    films.client.queued = [_job("trk-o", status=JobStatus.DOWNLOADING)]
    answers, real = threading.Event(), getattr(os, ends_at)

    def hangs(*args, **kwargs):
        answers.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(os, ends_at, hangs)
    monkeypatch.setattr(watcher, "REMOVE_SECONDS", 0.05)
    began = time.monotonic()
    try:
        films.rounds()
        assert _state(conn, gid) == "downloading" and time.monotonic() - began < 5
        assert len([t for t in threading.enumerate() if t.name == "download-remove"]) == 1
    finally:
        answers.set()
    for thread in [t for t in threading.enumerate() if t.name == "download-remove"]:
        thread.join(5)
    films.rounds()
    assert films.client.finished == []


@pytest.mark.parametrize("held_for", ["its disk", "room"])
def test_many_downloads_held_on_a_hung_disk_keep_none_on_another_from_being_tried(
    conn, client, monkeypatch, tmp_path, held_for
):
    free = [0]

    def move(*args, **kwargs):
        full = held_for == "room" and not free[0]
        return Failed(Failure.NO_ROOM, "full") if full else transfer(*args, **kwargs)

    films = _Films(conn, tmp_path, client, move=move)
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_bavail=free[0], f_frsize=1))
    films.download()
    if held_for == "its disk":
        films.unplug()
    films.rounds()
    assert _state(conn, films.gid) == "held"
    hung = tmp_path / "hung"
    _hold_many(conn, films, hung, held_for)
    answers = threading.Event()

    def hangs(real):
        # The disk still lists the library itself, from memory.
        def call(path, *args, **kwargs):
            if str(path).startswith(f"{hung}/.mediaman-incoming"):
                answers.wait(20)
            return real(path, *args, **kwargs)

        return call

    for name in ("scandir", "stat", "lstat"):
        monkeypatch.setattr(os, name, hangs(getattr(os, name)))
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    try:
        films.rounds()
        assert _state(conn, films.gid) == "held"
        if held_for == "its disk":
            films.plug()
        free[0] = 1 << 40
        # A busy machine may read the healthy disk too late for a round, and then a later one has it.
        until = time.monotonic() + 10
        while _state(conn, films.gid) == "held" and time.monotonic() < until:
            films.rounds()
        assert _state(conn, films.gid) == "imported" and not answers.is_set()
    finally:
        answers.set()


def _hold_many(conn, films, root, held_for):
    """Hold 20 finished downloads, more than there are disk reads at once, of a library *root*."""
    (root / "Old Film (1999)").mkdir(parents=True)
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    why = f"{Failure.NO_ROOM}: full" if held_for == "room" else watcher.DISK_AWAY
    for n in range(20):
        name = f"Film.{n}"
        movie = store.add_movie(
            conn, tmdb_id=100 + n, title=name, now=NOW, root_folder_id=root_id, path=name
        )
        gid = state.begin_grab(
            conn, tracking_id=name, kind="movie", title_id=movie, release_title=name,
            origin="press", now=NOW, movie_id=movie,
        )  # fmt: skip
        folder = f"{root}/.mediaman-incoming/mm-movies/{name}"
        for step in ("queued", "downloading", "completed", "importing"):
            state.set_grab_state(conn, gid, step, NOW)
        if held_for == "room":
            conn.execute(
                "INSERT INTO engine_import_steps (grab_id, source_path, target_path, step, error,"
                " updated_at) VALUES (?, ?, ?, 'failed', ?, ?)",
                (gid, f"{folder}/a.mkv", f"{root}/{name}/a.mkv", why, NOW),
            )
            conn.commit()
        failures.hold(conn, gid, why, now=NOW)
        films.client.finished.append(_done(folder, tracking=name, category="mm-movies"))


def _kept_copy(conn, lib, client, name, *, origin="press", kind="movie", **grab):
    """A download that failed with a video nobody could place and is held for it, with its
    folder and history entry."""
    folder = _movie_job_folder(lib, name)
    gid = state.begin_grab(
        conn, tracking_id=name, kind=kind, release_title=name, origin=origin, now=EARLIER, **grab
    )
    for step in ("completed", "importing", "failed"):
        state.set_grab_state(conn, gid, step, EARLIER)
    assert state.hold_failed_grab(conn, gid, EARLIER, error=not_placed_reason(5))
    path = f"/downloads/.mediaman-incoming/mm-movies/{name}"
    client.finished.append(_done(path, tracking=name, category="mm-movies", client_id=name))
    return gid, folder


def _kept_downloads(conn, lib, client, count, *, origin="press", **columns):
    """*count* such downloads of one film, oldest first."""
    movie = store.add_movie(conn, tmdb_id=21, title="Example Movie", now=NOW)
    if origin == "upgrade":
        store.add_movie_file(conn, movie, "film.mkv", NOW, quality_name="HDTV-720p")
    return [
        _kept_copy(
            conn, lib, client, f"trk-part-{n}", origin=origin, title_id=movie, movie_id=movie,
            **columns,
        )
        for n in range(count)
    ]  # fmt: skip


def _past(conn, lib, client, name, *, end="imported", listed=True):
    """A download that is over, whose folder stays for a video the library lacks."""
    folder = _movie_job_folder(lib, name)
    movie = store.add_movie(conn, tmdb_id=len(name) * 100, title=name, now=NOW)
    gid = state.begin_grab(
        conn, tracking_id=name, kind="movie", title_id=movie, movie_id=movie, release_title=name,
        origin="press", now=EARLIER,
    )  # fmt: skip
    for step in ("completed", "importing", end):
        state.set_grab_state(conn, gid, step, EARLIER)
    record = {"videos": watcher._videos_in(str(folder)), "bytes": 5, "by": [name], "why": ""}
    watcher._keep_folder(conn, str(folder), record)
    if listed:
        path = f"/downloads/.mediaman-incoming/mm-movies/{name}"
        client.finished.append(_done(path, tracking=name, category="mm-movies", client_id=name))
    return folder


@pytest.mark.parametrize("listed", [True, False], ids=["in the history", "on the disk alone"])
def test_the_folders_of_past_downloads_go_only_once_a_person_says_so(
    conn, lib, client, make, listed
):
    folders = [_past(conn, lib, client, name, listed=listed) for name in ("one", "three")]
    w = make()
    w.poll()
    assert all(folder.exists() for folder in folders)

    told = run.past_ref(run.past_folders(conn))
    assert run.let_go_past(conn, told)
    later = _past(conn, lib, client, "seventh", listed=listed)
    w.poll()

    assert [folder.exists() for folder in (*folders, later)] == [False, False, True]
    assert set(kept_folders(conn)) == {str(later)}


def _let_go(conn):
    """A person presses Remove on the folders as they are told of now."""
    assert run.let_go_past(conn, run.past_ref(run.past_folders(conn)))


@pytest.mark.parametrize("fails", [False, True], ids=["looked through", "the look fails"])
def test_a_past_folder_that_holds_something_else_by_then_stays_and_the_next_press_takes_it(
    conn, lib, client, make, imports, fails
):
    folder = _past(conn, lib, client, "one")
    w = make()
    w.poll()
    _let_go(conn)
    new = folder / "came.since.mkv"
    new.write_bytes(b"another video")

    w.poll()
    assert new.exists()
    [(job, at)] = imports.calls
    assert (job.tracking_id, at) == ("one", str(folder))
    left = Left(VideoFile(new, new.name, 13), Reason.NOT_MAIN)
    if fails:
        imports.futures[0].set_exception(RuntimeError("the look failed"))
    else:
        imports.futures[0].set_result(
            ImportResult(Result.IMPORTED, 1, flagged=(left,), folder=Folder.KEPT)
        )
    w.poll()

    [told] = run.past_folders(conn).values()
    assert new.name in [name for name, _size in told["videos"]] and "changed" in told["stays"]
    _let_go(conn)
    w.poll()
    assert not folder.exists() and kept_folders(conn) == {}


def test_a_past_folder_goes_though_the_client_forgot_it_and_it_has_another_name(
    conn, lib, client, make
):
    folder = _past(conn, lib, client, "one", listed=False)
    conn.execute("UPDATE engine_grabs SET release_title = 'Another.Name'")
    conn.commit()
    _let_go(conn)
    make().poll()
    assert not folder.exists() and kept_folders(conn) == {}


@pytest.mark.parametrize("why", ["a link", "needs the folder", "no such download folder"])
def test_a_past_folder_that_cannot_go_is_told_of_again_with_why(
    conn, lib, client, make, imports, why
):
    folder = _past(conn, lib, client, "one", listed=why != "no such download folder")
    if why == "a link":
        real = folder.with_name("elsewhere")
        folder.rename(real)
        folder.symlink_to(real)
    elif why == "needs the folder":
        path = "/downloads/.mediaman-incoming/mm-movies/one"
        client.queued = [_job("new", JobStatus.DOWNLOADING, output_path=path, name="one",
                              category="mm-movies", client_id="new")]  # fmt: skip
        client.inter = ""
    else:
        kept = kept_folders(conn)[str(folder)]
        away = lib[0] / "elsewhere" / "one"
        away.parent.mkdir()
        folder.rename(away)
        watcher._keep_folder(conn, str(folder), None)
        watcher._keep_folder(conn, str(away), kept)
        folder = away
    _let_go(conn)

    w = make()
    w.poll()
    for future in imports.futures:  # what a start looks through, as a link cannot be
        future.set_result(ImportResult(Result.IMPORTED, 1, folder=Folder.UNJUDGED))
    w.poll()

    assert folder.exists()
    [told] = run.past_folders(conn).values()
    assert why in told["stays"]


def _waiting(conn, title, at=NOW, *, kind="movie", through=("completed", "held")):
    """A finished download that waits to be imported, which the client lists no more."""
    if kind == "movie":
        what = {"title_id": (movie := store.add_movie(conn, tmdb_id=9000, title="Waits", now=NOW))}
        what["movie_id"] = movie
    else:
        what = {"title_id": (show := store.add_series(conn, tmdb_id=9000, title="Waits", now=NOW))}
        what["episode_ids"] = [store.add_episode(conn, show, 1, 1)]
    gid = state.begin_grab(
        conn, tracking_id="waits", kind=kind, release_title=title, origin="press", now=at, **what
    )
    for step in through:
        state.set_grab_state(conn, gid, step, at)
    return gid


@pytest.mark.parametrize("told_by", ["its import", "its name", "nothing"])
def test_a_past_folder_never_takes_along_the_copy_of_a_download_that_waits(
    conn, lib, client, make, told_by
):
    folder = _past(conn, lib, client, "One_ Another", listed=False)
    # Sent after the folder last changed, only its import or its name tells of it.
    sent = NOW if told_by == "nothing" else LONG_AFTER.isoformat()
    gid = _waiting(conn, "One: Another" if told_by == "its name" else "Wholly.Different", sent)
    copy = folder / "waits.mkv"
    if told_by == "its import":
        state.begin_import_step(conn, gid, str(copy), NOW, target_path="/films/waits.mkv")
    w = make()
    w.poll()
    copy.write_bytes(b"the one copy there is")

    for _ in range(3):
        _let_go(conn)
        w.poll()
        assert copy.exists()
        [told] = run.past_folders(conn).values()
        found = "Wholly.Different’s files can’t be found, so they may be in here"
        assert told["stays"] == (found if told_by == "nothing" else watcher._NEEDED)
        assert copy.name not in [name for name, _size in told["videos"]]


@pytest.mark.parametrize(
    ("folder", "name", "tracking"),
    [
        ("One_ Another", "One: Another", "waits"),
        ("One_ Another", "One: Another", None),
        ("Cafe\u0301 Noir", "Caf\u00e9 Noir", "waits"),
    ],
    ids=["of mediaman", "of someone else", "an accent"],
)
def test_a_past_folder_stays_for_a_job_in_the_queue_that_will_land_in_it(
    conn, lib, client, make, folder, name, tracking
):
    folder = _past(conn, lib, client, folder, listed=False)
    if tracking:
        _waiting(conn, name, LONG_AFTER.isoformat(), through=("queued", "downloading"))
    client.queued = [
        _job(tracking, JobStatus.DOWNLOADING, name=name, category="mm-movies", client_id="8")
    ]
    w = make()
    for _ in range(2):
        _let_go(conn)
        w.poll()
        assert folder.exists()
        assert [k["stays"] for k in run.past_folders(conn).values()] == [watcher._NEEDED]


@pytest.mark.parametrize("told_by", ["the queue", "the history", "what is kept"])
def test_a_past_folder_stays_for_a_download_known_to_lie_in_it_whatever_its_name(
    conn, lib, client, make, told_by
):
    folder = _past(conn, lib, client, "one", listed=False)
    _waiting(conn, "Wholly.Different", LONG_AFTER.isoformat())
    w = make()
    w.poll()
    (folder / "waits.mkv").write_bytes(b"the one copy there is")
    path = "/downloads/.mediaman-incoming/mm-movies/one"
    if told_by == "the queue":
        client.queued = [_job("waits", output_path=path, name="Other", client_id="8")]
    elif told_by == "the history":
        client.finished = [_done(path, tracking="waits", name="Other", client_id="8")]
    _let_go(conn)
    if told_by == "what is kept":
        kept = kept_folders(conn)[str(folder)]
        watcher._keep_folder(conn, str(folder), {**kept, "by": ["one", "waits"]})
    w._clear_past(conn)
    assert folder.exists() and kept_folders(conn)[str(folder)]["stays"] == watcher._NEEDED


@pytest.mark.parametrize("name", ["One: Another", "Wholly.Different"])
@pytest.mark.parametrize(
    "stale",
    [
        "a step",
        "a step seen by its old mapping too",
        "a step of what has gone",
        "a record",
        "a record beside this one",
    ],
)
def test_a_past_folder_stays_for_a_copy_whose_other_known_place_is_no_longer_one(
    conn, lib, client, make, tmp_path, stale, name
):
    folder = _past(conn, lib, client, "One_ Another")
    gid = _waiting(conn, name)
    old = str(tmp_path / "old" / ".mediaman-incoming" / "mm-movies" / "One_ Another")
    if "too" in stale:
        Path(old).mkdir(parents=True)
        (Path(old) / "waits.mkv").write_bytes(b"the one copy there is")
    if "step" in stale:
        at = folder.with_name("gone") if "gone" in stale else old
        state.begin_import_step(conn, gid, f"{at}/waits.mkv", NOW, target_path="/films/waits.mkv")
    w = make()
    w.poll()
    copy = folder / "waits.mkv"
    copy.write_bytes(b"the one copy there is")
    record = {"videos": watcher._videos_in(str(folder)), "bytes": 5, "by": ["One_ Another"]}
    watcher._keep_folder(conn, str(folder), record)
    _let_go(conn)
    if stale == "a record beside this one":
        record = {**record, "by": ["One_ Another", "waits"], "clear": True}
        watcher._keep_folder(conn, str(folder), record)
    if "record" in stale:
        watcher._keep_folder(conn, old, {"videos": [["x.mkv", 1]], "bytes": 1, "by": ["waits"]})

    w.poll()

    found = f"{name}’s files can’t be found, so they may be in here"
    lies = name == "One: Another" or stale == "a record beside this one"
    assert copy.exists()
    assert kept_folders(conn)[str(folder)]["stays"] == (watcher._NEEDED if lies else found)


@pytest.fixture
def unplugged(conn, lib, tmp_path):
    """Takes away the disk of the library, which mediaman has seen there, and leaves *bare* of it;
    what it answers puts the disk back."""
    root, away = lib[0], tmp_path / "unplugged"
    (root / "Some Film").mkdir()
    store.add_root_folder(conn, "movie", str(root), NOW)
    presence.note_seen(conn, mark_root)

    def unplug(bare):
        root.rename(away)
        if bare != "nothing":
            (root / ".mediaman-incoming" / "mm-movies" if bare == "its folders" else root).mkdir(
                parents=True
            )

        def plug():
            shutil.rmtree(root, ignore_errors=True)
            away.rename(root)

        return plug

    return unplug


@pytest.mark.parametrize("bare", ["nothing", "an empty folder", "its folders"])
def test_a_past_folder_on_a_disk_that_is_away_goes_once_the_disk_is_back(
    conn, lib, client, make, unplugged, bare
):
    folder = _past(conn, lib, client, "one")
    w = make()
    w.poll()
    _let_go(conn)
    plug = unplugged(bare)
    for _ in range(watcher.SLOW_TRIES + 1):
        w.poll()
        w.clock[0] += watcher.IDLE_SECONDS
    [kept] = kept_folders(conn).values()
    assert kept["clear"] and "stays" not in kept and client.removed == []

    plug()
    w.poll()
    assert not folder.exists() and kept_folders(conn) == {}


def test_a_past_folder_whose_category_folder_is_missing_is_told_of_as_not_found(
    conn, lib, client, make
):
    folder = _past(conn, lib, client, "one")
    w = make()
    w.poll()
    _let_go(conn)
    folder.parent.rename(lib[0] / "moved")
    w.poll()
    assert kept_folders(conn)[str(folder)]["stays"] == "its folder can’t be found"


def test_a_copy_kept_for_a_person_stays_kept_over_the_bare_mount_point_of_its_disk(
    conn, lib, client, make, unplugged
):
    gid, folder = _unasked(conn, lib, client)
    w = make()
    [grab] = conn.execute("SELECT * FROM engine_grabs WHERE id = ?", (gid,)).fetchall()
    watcher._keep_folder(conn, str(folder), {"videos": [["film.mkv", 5]], "by": [folder.name]})
    unplugged("its folders")
    [job] = client.finished
    w._remove_kept(conn, grab, job, str(folder), (client, [job]))
    assert _state(conn, gid) == "held" and str(folder) in kept_folders(conn)


def test_what_is_kept_is_not_forgotten_for_the_bare_mount_point_of_a_disk_that_is_away(
    conn, lib, client, make, unplugged
):
    folder = _past(conn, lib, client, "one")
    client.finished = []
    unplugged("its folders")
    make().poll()
    assert set(kept_folders(conn)) == {str(folder)}


@pytest.mark.parametrize("told_at", ["a start", "a press"])
def test_a_record_of_a_folder_from_before_the_mapping_changed_is_dropped(
    conn, lib, client, make, told_at
):
    folder = _past(conn, lib, client, "one")
    w = make()
    w.poll()
    old = "/old/.mediaman-incoming/mm-movies/one"
    watcher._keep_folder(conn, old, kept_folders(conn)[str(folder)])
    if told_at == "a start":
        make().poll()
        assert set(run.past_folders(conn)) == {str(folder)}
        return
    _let_go(conn)
    w.poll()
    assert kept_folders(conn) == {} and not folder.exists()


@pytest.mark.parametrize("why", ["its disk is away", "NZBGet does not answer", "it is mapped"])
def test_a_record_whose_place_is_missing_stays_while_that_may_be_back(
    conn, lib, client, make, tmp_path, why
):
    old = tmp_path / "films" / ".mediaman-incoming" / "mm-old" / "one"
    folder = _past(conn, lib, client, "one")
    watcher._keep_folder(conn, str(old), kept_folders(conn)[str(folder)])
    if why == "its disk is away":
        store.add_root_folder(conn, "movie", str(tmp_path / "films"), NOW)
    elif why == "NZBGet does not answer":
        client.categories = _raises
    else:
        client.categories = lambda: [ClientCategory("mm-old", str(old.parent))]
    w = make()
    w._forget_gone(conn)
    assert str(old) in kept_folders(conn)


def _raises():
    raise DownloadClientError("no answer")


def test_a_past_folder_somebody_deleted_by_hand_is_told_of_no_more(conn, lib, client, make):
    folder = _past(conn, lib, client, "one", listed=False)
    kept = kept_folders(conn)[str(folder)]
    watcher._keep_folder(conn, str(folder), None)
    (lib[0] / "elsewhere").mkdir()
    folder.rename(lib[0] / "gone")
    w = make()
    w.poll()
    watcher._keep_folder(conn, str(lib[0] / "elsewhere" / "one"), kept)
    _let_go(conn)
    w.poll()
    assert kept_folders(conn) == {}


def test_a_copy_nobody_finds_keeps_no_past_folder_of_another_kind(conn, lib, client, make):
    folder = _past(conn, lib, client, "one", listed=False)
    _waiting(conn, "Wholly.Different", kind="tv")
    _let_go(conn)
    make().poll()
    assert not folder.exists()


def test_a_past_folder_untouched_since_a_download_was_sent_does_not_wait_for_it(
    conn, lib, client, make
):
    folder = _past(conn, lib, client, "one", listed=False)
    _waiting(conn, "Wholly.Different", at=LONG_AFTER.isoformat())
    _let_go(conn)
    make().poll()
    assert not folder.exists()


def test_a_past_folder_another_finished_download_shares_says_so_though_its_own_entry_went(
    conn, lib, client, make
):
    folder = _past(conn, lib, client, "one")
    path = "/downloads/.mediaman-incoming/mm-movies/one"
    client.finished.append(_done(path, tracking=None, category="mm-movies", client_id="other"))
    _let_go(conn)
    make().poll()
    assert folder.exists() and [job.client_id for job in client.removed] == ["one"]
    [told] = run.past_folders(conn).values()
    assert "another download" in told["stays"]


def test_a_round_over_slow_past_folders_stays_short_and_the_next_comes_soon(
    conn, lib, client, make, monkeypatch
):
    folders = [_past(conn, lib, client, "x" * n) for n in range(1, 8)]
    w = make()
    w.poll()
    _let_go(conn)
    tried = []

    def slow(folder, *_):
        tried.append(folder)
        w.clock[0] += 4
        raise TimeoutError

    monkeypatch.setattr(w, "_clear_folder", slow)
    assert w.poll()
    assert tried == [str(folder) for folder in folders[:3]]
    # The next goes on behind the slow ones, not with them again.
    assert w.poll()
    assert tried[3:] == [str(folder) for folder in folders[3:6]]


def test_a_past_folder_that_never_answers_is_asked_less_and_less_often_and_then_told_of(
    conn, lib, client, make, monkeypatch
):
    folder = _past(conn, lib, client, "one")
    w = make()
    w.poll()
    _let_go(conn)

    def slow(*_):
        raise TimeoutError

    monkeypatch.setattr(w, "_clear_folder", slow)
    waits, reads = [], []
    for _ in range(6):
        before = client.history_reads
        waits.append(w._wait(w.poll()))
        w.poll()  # one that comes for another download's sake asks nothing of the folder
        reads.append(client.history_reads - before)
        w.clock[0] += waits[-1]
    assert waits == [5, 10, 20, 40, 45, 45]
    assert run.past_folders(conn)[str(folder)]["stays"] == "its disk doesn’t answer"
    assert folder.exists()


@pytest.mark.parametrize("ends", ["well", "refused"])
def test_the_past_folders_behind_a_slow_delete_are_seen_to_as_soon_as_it_ends(
    conn, lib, client, make, monkeypatch, ends
):
    folders = [_past(conn, lib, client, name) for name in ("one", "three")]
    w = make()
    w.poll()
    _let_go(conn)
    answers, real = threading.Event(), os.unlink

    def hangs(*args, **kwargs):
        if not answers.is_set():
            answers.wait(10)
            if ends == "refused":
                raise OSError(errno.EIO, "Input/output error")
        return real(*args, **kwargs)

    monkeypatch.setattr(os, "unlink", hangs)
    monkeypatch.setattr(watcher, "REMOVE_SECONDS", 0.05)
    try:
        for _ in range(3):
            w._wake.clear()
            reads = client.history_reads
            assert w._wait(w.poll()) == watcher.IDLE_SECONDS and not w._wake.is_set()
        assert client.history_reads == reads  # while it goes on nothing is asked
        assert all(folder.exists() for folder in folders)
        # Nor is any said to have been refused by the disk.
        assert run.past_folders(conn) == {}
    finally:
        answers.set()
    for thread in [t for t in threading.enumerate() if t.name == "download-remove"]:
        thread.join(5)
    assert w._wake.is_set()
    monkeypatch.setattr(watcher, "REMOVE_SECONDS", 5)
    w.poll()
    assert [folder.exists() for folder in folders] == [ends == "refused", False]
    told = [kept["stays"] for kept in run.past_folders(conn).values()]
    assert told == (["the disk refused"] if ends == "refused" else [])


def test_many_past_folders_go_a_few_a_round_with_the_client_read_once_for_each(
    conn, lib, client, make
):
    folders = [_past(conn, lib, client, "x" * n) for n in range(1, 2 * watcher.CLEAR_A_ROUND)]
    w = make()
    w.poll()
    _let_go(conn)
    before = client.reads, client.history_reads

    assert w.poll()  # the next round comes soon, and others are followed in it

    assert sum(not folder.exists() for folder in folders) == watcher.CLEAR_A_ROUND
    assert (client.reads - before[0], client.history_reads - before[1]) <= (2, 2)
    w.poll()
    assert not any(folder.exists() for folder in folders)


def test_a_past_folder_two_downloads_left_things_in_goes_as_one(conn, lib, client, make):
    folder = _past(conn, lib, client, "one")
    other = _past(conn, lib, client, "three")
    shared = {**kept_folders(conn)[str(folder)], "by": ["one", "three"]}
    watcher._keep_folder(conn, str(folder), shared)
    watcher._keep_folder(conn, str(other), None)
    path = "/downloads/.mediaman-incoming/mm-movies/one"
    client.finished[1] = _done(path, tracking="three", category="mm-movies", client_id="three")
    remove = client.remove

    def gone(job):
        client.finished = [j for j in client.finished if j != job]
        remove(job)

    client.remove = gone
    assert run.let_go_past(conn, run.past_ref(run.past_folders(conn)))
    make().poll()
    assert not folder.exists() and kept_folders(conn) == {}


def test_what_a_person_was_not_shown_is_not_let_go(conn, lib, client):
    _past(conn, lib, client, "one")
    told = run.past_ref(run.past_folders(conn))
    _past(conn, lib, client, "three")
    assert not run.let_go_past(conn, told) and len(run.past_folders(conn)) == 2


def test_a_folder_held_for_a_person_is_no_past_download(conn, lib, client):
    [(_, folder)] = _kept_downloads(conn, lib, client, 1)
    record = {"videos": [["film.mkv", 5]], "bytes": 5, "by": [folder.name], "why": ""}
    watcher._keep_folder(conn, str(folder), record)
    assert run.past_folders(conn) == {}


def _unasked(conn, lib, client):
    """The one kept copy of an upgrade mediaman sent by itself."""
    [copy] = _kept_downloads(conn, lib, client, 1, origin="upgrade", priority=-50)
    return copy


def test_the_copy_kept_from_an_upgrade_nobody_asked_for_is_removed(conn, lib, client, make):
    gid, folder = _unasked(conn, lib, client)

    make().poll()

    assert not folder.exists() and [j.tracking_id for j in client.removed] == ["trk-part-0"]
    # A failed copy still, so that it goes on counting as one that could not be used.
    grab = state.get_grab(conn, gid)
    assert (grab["state"], grab["our_fault"], grab["state_since"]) == ("failed", 0, EARLIER)


def test_a_copy_in_doubt_removed_unseen_still_counts_until_one_comes_in(conn, lib, client, make):
    gid, folder = _unasked(conn, lib, client)
    conn.execute("UPDATE engine_grabs SET in_doubt = 1")
    conn.commit()
    movie = state.get_grab(conn, gid)["title_id"]

    make().poll()

    # Else the next such copy would be fetched in its place, and removed as well.
    assert not folder.exists()
    assert state.in_doubt_by_slot(conn, "movie", movie) == {movie: 1}

    sure = state.begin_grab(
        conn, tracking_id="sure", kind="movie", title_id=movie, movie_id=movie,
        release_title="sure", origin="upgrade", now=NOW,
    )  # fmt: skip
    for step in ("completed", "importing", "imported"):
        state.set_grab_state(conn, sure, step, NOW)
    assert state.in_doubt_by_slot(conn, "movie", movie) == {}


@pytest.mark.parametrize("away", [False, True])
def test_a_kept_copy_an_admin_uses_is_handed_over_after_a_restart_and_once_its_disk_is_there(
    conn, lib, client, imports, make, away
):
    mark_root(str(lib[0]))
    [(gid, folder)] = _kept_downloads(conn, lib, client, 1)
    conn.execute("UPDATE engine_grabs SET in_doubt = 1")
    conn.commit()
    make().poll()
    assert imports.calls == []

    assert state.use_kept(conn, gid, NOW, why=USED, replace=[])
    elsewhere = folder.with_name("elsewhere")
    if away:
        folder.rename(elsewhere)
        make().poll()
        assert imports.calls == [] and _state(conn, gid) == "held"
        elsewhere.rename(folder)
    # A new watcher knows of nothing but what is stored.
    make().poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-part-0"]


def test_a_held_copy_is_looked_at_again_by_itself_once_the_file_there_is_to_be_replaced(
    conn, lib, client, imports, make
):
    [(gid, _folder)] = _kept_downloads(conn, lib, client, 1)
    movie = state.get_grab(conn, gid)["title_id"]
    store.add_movie_file(conn, movie, "wrong.mkv", NOW)
    make().poll()
    assert imports.calls == []

    conn.execute("UPDATE engine_movie_files SET other_show_state = 'again'")
    conn.commit()
    w = make()
    w.poll()
    assert [job.tracking_id for job, _ in imports.calls] == ["trk-part-0"]
    assert client.finished_again == [] and _state(conn, gid) == "held"

    # It could not go in yet: not at every round, and never again once that was judged.
    imports.futures[0].set_result(ImportResult(Result.HELD, gid))
    w.poll()
    w.poll()
    assert len(imports.calls) == 1
    looked = state.marked_for(conn, gid)
    state.put_back(conn, gid, looked=looked) if state.take_up(conn, gid, NOW) else None
    make().poll()
    assert len(imports.calls) == 1


@pytest.mark.parametrize("beside", ["a sample", "another video", "another download of its name"])
def test_a_copy_an_older_version_kept_in_doubt_can_be_used_only_where_its_file_is_certain(
    conn, lib, client, make, monkeypatch, beside
):
    [(gid, folder)] = _kept_downloads(conn, lib, client, 1)
    conn.execute("UPDATE engine_grabs SET in_doubt = 1, kept_file = '{\"ask_over\": 1}'")
    conn.execute("UPDATE engine_movies SET runtime_minutes = 100")
    conn.commit()
    film = folder / "film.mkv"
    film.write_bytes(b"video" * 9)
    if beside == "another download of its name":
        movie = state.get_grab(conn, gid)["title_id"]
        state.begin_grab(
            conn, tracking_id="later", kind="movie", title_id=movie, movie_id=movie,
            release_title="trk-part-0", origin="press", now=NOW,
        )  # fmt: skip
    else:
        name = "sample.mkv" if beside == "a sample" else "other.mkv"
        (folder / name).write_bytes(b"video")
    runs = {"film.mkv": 6000.0, "sample.mkv": 60.0, "other.mkv": 6000.0}
    monkeypatch.setattr(watcher, "read_runtime", lambda path: runs[path.name])

    make().poll()

    kept = reads.kept_copy(conn, state.get_grab(conn, gid))
    if beside == "a sample":
        assert (kept.file, kept.videos, kept.size_bytes) == ("film.mkv", 1, film.stat().st_size)
    else:
        assert kept.videos == 0
    assert json.loads(state.get_grab(conn, gid)["kept_file"])["ask_over"] == 1


def test_a_copy_a_person_may_have_asked_for_stays(conn, lib, client, make):
    # As an admin's "Try again" was stored before grabs said who asked.
    [(gid, folder)] = _kept_downloads(conn, lib, client, 1, origin="upgrade", priority=0)

    make().poll()

    assert folder.exists() and _state(conn, gid) == "held"


def test_of_the_copies_kept_for_a_film_only_the_newest_three_stay(conn, lib, client, make):
    copies = _kept_downloads(conn, lib, client, 4)

    make().poll()

    assert [folder.exists() for _, folder in copies] == [False, True, True, True]
    assert [_state(conn, gid) for gid, _ in copies] == ["failed", "held", "held", "held"]


def _kept_alike(conn, lib, client, *names):
    """Copies of one film posted under nearly the same name, each in a folder of its own."""
    movie = store.add_movie(conn, tmdb_id=21, title="Film", now=NOW)
    return [_kept_copy(conn, lib, client, n, title_id=movie, movie_id=movie) for n in names]


def test_a_kept_copy_is_removed_though_one_of_nearly_its_name_is_kept_too(conn, lib, client, make):
    (_, mine), (other_gid, other) = _kept_alike(
        conn, lib, client, "Film.2020.1080p.GRP", "Film 2020 1080p-GRP"
    )
    w = make()
    w.poll()
    now = datetime.fromtimestamp(START, UTC)
    mapper = PathMapper([("/downloads", str(lib[0]))])

    assert actions.remove_kept(conn, "on", mine.name, now=now, client=client, mapper=mapper)

    assert not mine.exists() and other.exists() and _state(conn, other_gid) == "held"


def test_of_copies_posted_under_nearly_one_name_only_the_newest_three_stay(conn, lib, client, make):
    names = ["Film.2020.GRP", "Film 2020 GRP", "Film_2020_GRP", "Film-2020-GRP", "Film.2020-GRP"]
    copies = _kept_alike(conn, lib, client, *names)
    make().poll()
    assert [folder.exists() for _, folder in copies] == [False, False, True, True, True]


def test_a_folder_that_cannot_be_read_is_not_forgotten_as_gone(
    conn, lib, client, make, monkeypatch
):
    folder = _past(conn, lib, client, "one")
    client.finished = []

    def unreadable(real):
        def look(path, *args, **kwargs):
            if str(path) == str(folder):
                raise OSError(errno.EIO, "Input/output error", str(path))
            return real(path, *args, **kwargs)

        return look

    for name in ("stat", "lstat"):
        monkeypatch.setattr(os, name, unreadable(getattr(os, name)))
    make()._forget_gone(conn)
    assert set(kept_folders(conn)) == {str(folder)}


def test_the_copies_of_different_episodes_do_not_crowd_each_other_out(conn, lib, client, make):
    series = store.add_series(conn, tmdb_id=22, title="Example Show", now=NOW)
    copies = [
        _kept_copy(
            conn, lib, client, f"trk-ep-{n}", kind="tv", title_id=series,
            episode_ids=[store.add_episode(conn, series, 1, n)],
        )
        for n in range(1, 6)
    ]  # fmt: skip

    make().poll()

    assert all(folder.exists() for _, folder in copies)


def test_a_card_whose_files_are_gone_is_not_one_of_the_three(conn, lib, client, make):
    copies = _kept_downloads(conn, lib, client, 4)
    shutil.rmtree(copies[-1][1])

    make().poll()

    assert [folder.exists() for _, folder in copies[:-1]] == [True, True, True]


def test_a_kept_copy_whose_folder_another_download_shares_stays(conn, lib, client, make):
    gid, folder = _unasked(conn, lib, client)
    [own] = client.finished
    client.finished.append(replace(own, tracking_id="other", client_id="99"))

    make().poll()

    assert folder.exists()
    assert _state(conn, gid) == "held"


def test_a_kept_copy_whose_job_the_client_is_at_again_is_left_alone(conn, lib, client, make):
    gid, folder = _unasked(conn, lib, client)
    [own] = client.finished
    client.queued = [replace(own, status=JobStatus.DOWNLOADING, in_history=False)]
    client.finished = []

    make().poll()

    assert folder.exists() and client.removed == []
    assert _state(conn, gid) == "held"


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_stop_around_the_removal_of_a_kept_copy_leaves_no_card_without_its_files(
    conn, lib, client, make, monkeypatch, when
):
    gid, folder = _unasked(conn, lib, client)
    stopping = make()
    remove = stopping._remove

    def stop(*args):
        if when == "after":
            remove(*args)
            client.finished = []
        raise RuntimeError("stopped")

    monkeypatch.setattr(stopping, "_remove", stop)
    with pytest.raises(RuntimeError):
        stopping.poll()

    make().poll()

    assert not folder.exists() and _state(conn, gid) == "failed"


def test_a_kept_copy_on_a_disk_that_is_away_is_removed_once_it_is_back(conn, lib, client, make):
    gid, folder = _unasked(conn, lib, client)
    incoming, away = lib[0] / ".mediaman-incoming", lib[0] / "away"
    incoming.rename(away)
    w = make()
    w.poll()
    assert client.removed == [] and _state(conn, gid) == "held"

    away.rename(incoming)
    w.clock[0] += watcher.TIDY_SECONDS
    w.poll()

    assert not folder.exists() and _state(conn, gid) == "failed"


def _stopped(films):
    """A finished download a person stopped, whose files are still in the library's folder."""
    folder = films.download()
    state.set_grab_state(films.conn, films.gid, "cancelled", NOW, error="stopped by request")
    return folder


@pytest.mark.parametrize("how", ["cancelled", "failed", "imported"])
@pytest.mark.parametrize("away_as", ["a bare mount point", "a disk that hangs"])
def test_the_wait_for_a_downloads_files_that_is_over_outlasts_the_disk_they_are_on(
    conn, films, hung, away_as, how
):
    folder = _stopped(films)
    conn.execute("UPDATE engine_grabs SET state = ? WHERE id = ?", (how, films.gid))
    conn.commit()
    films.watcher._recovered = True
    if how == "failed":
        films.client.finished = [replace(films.client.finished[0], status=JobStatus.FAILED)]
    presence.note_seen(conn, mark_root)
    if away_as == "a disk that hangs":
        back = hung(films.root)
    else:
        back = films.plug
        films.unplug()
        films.root.mkdir()

    for _ in range(3):
        films.rounds(1, after=watcher.REFUSES_SECONDS)
        assert films.watcher.taken_out(conn, "trk-f") == "not yet"
        assert films.client.finished and not films.watcher.refused()

    back()
    ends = time.monotonic() + 5
    while films.watcher.taken_out(conn, "trk-f") == "not yet" and time.monotonic() < ends:
        films.rounds(1)
        time.sleep(0.01)
    # An import's folder is looked through, and stays for a video the library does not have.
    kept = how == "imported"
    assert films.watcher.taken_out(conn, "trk-f") == ("refused" if kept else "gone")
    assert folder.exists() is kept


def test_a_dropped_download_the_client_forgot_is_waited_for_until_its_disk_is_back(conn, films):
    folder = films.download()
    state.set_grab_state(conn, films.gid, "completed", NOW)
    failures.hold(conn, films.gid, watcher.DISK_AWAY, now=NOW)
    presence.note_seen(conn, mark_root)
    films.unplug()
    films.client.finished = []
    dropped = datetime.fromtimestamp(time.time() + 60, UTC).isoformat()
    films.clock[0] = time.time() + 60 + watcher.SENDING_GRACE
    state.set_grab_state(conn, films.gid, "cancelled", dropped, error="removed by request")

    films.rounds(3)
    assert films.watcher.taken_out(conn, "trk-f") == "not yet"

    films.plug()
    films.rounds(3)
    assert films.watcher.taken_out(conn, "trk-f") == "gone" and not folder.exists()


@pytest.mark.parametrize("status", [JobStatus.FAILED, JobStatus.WARNING])
def test_a_download_nzbget_could_not_move_to_an_absent_disk_says_so_and_is_finished_once_it_is_back(
    conn, films, monkeypatch, status
):
    films.download()
    presence.note_seen(conn, mark_root)
    films.client.finished = [
        replace(films.client.finished[0], status=status, message="move FAILURE")
    ]
    asked = []

    def finish_again(job):
        asked.append(job)
        films.client.queued = [replace(job, status=JobStatus.DOWNLOADING, in_history=False)]
        films.client.finished = []

    films.client.finish_again = finish_again
    films.unplug()
    films.root.mkdir()

    films.rounds(3)
    # Not onto the bare mount point.
    assert _state(conn, films.gid) == "held" and asked == [] and films.blocked() == 0
    assert "connected" in films.why() and "full" not in films.why()

    free = [0]
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_bavail=free[0], f_frsize=1))
    films.plug()
    films.rounds()
    assert films.why() == NO_ROOM and asked == []
    free[0] = 1 << 40
    films.rounds()
    assert len(asked) == 1 and _state(conn, films.gid) == "downloading"
