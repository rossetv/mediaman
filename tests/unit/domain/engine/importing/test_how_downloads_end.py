"""Every reason a download can stop for, and how each ends with nobody doing anything."""

from __future__ import annotations

import ast
import errno
import inspect
import os
import shutil
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from mediaman.domain.engine import failures, health_check, state
from mediaman.domain.engine.clients import nzbget
from mediaman.domain.engine.clients.base import DownloadClientError, DownloadJob, JobStatus
from mediaman.domain.engine.importing import run, watcher
from mediaman.domain.engine.importing.transfer import Failure
from mediaman.domain.engine.library import store, wanted

from .test_watcher import NOW, START, _at, _Client, _Films, _job, _state

HALF_AN_HOUR = watcher.PATIENCE_SECONDS
DAY = 86400
LOST = "the job is lost"
START_AT = datetime.fromtimestamp(START, UTC)

#: The release is bad: it is blocked and the next one comes, at once or after half an hour.
NOW_NEXT, LATER_NEXT = "the next at once", "the next in the end"
#: The next one comes with nothing blamed, at once or after half an hour.
NOW_AGAIN, LATER_AGAIN = "again at once", "again in the end"
#: Nothing is fetched or blamed, and it goes on as soon as the cause is gone.
GOES_ON = "goes on"
STOPPED = "stopped"


class _Home(_Films):
    """A film whose import stops for *fault*, for as long as there is one."""

    def __init__(self, conn, tmp_path, client):
        super().__init__(conn, tmp_path, client)
        self.importer._clock = lambda: watcher._iso(self.clock[0])
        self.fault: str | Exception | None = None
        self.mend: Callable[[], object] = lambda: setattr(self, "fault", None)
        self.folder = self.download()
        self.job = self.client.finished[0]

    def hand_over(self, job, local_path):
        if self.fault is None:
            return super().hand_over(job, local_path)
        future: Future[Any] = Future()
        (gid,) = self.conn.execute(
            "SELECT id FROM engine_grabs WHERE tracking_id = ?", (job.tracking_id,)
        ).fetchone()
        if _state(self.conn, gid) != "importing":
            state.set_grab_state(self.conn, gid, "importing", watcher._iso(self.clock[0]))
        if isinstance(self.fault, Exception):
            future.set_exception(self.fault)
        else:
            future.set_result(self.importer._held(self.conn, gid, self.fault))
        return future

    def until_over(self, most: float) -> float:
        """The seconds until the download is over, or *most*."""
        start = self.clock[0]
        while self.clock[0] - start < most and _state(self.conn, self.gid) not in state._FINISHED:
            self.rounds(1)
        return self.clock[0] - start


@pytest.fixture
def home(conn, tmp_path):
    return _Home(conn, tmp_path, _Client())


def _import(reason: str) -> Callable[[_Home], None]:
    return lambda home: setattr(home, "fault", reason)


def _nzbget(**said: object) -> Callable[[_Home], None]:
    """What NZBGet's history says of the download, read by its real client; its files are not where
    it says unless *seen*."""

    def stop(home: _Home) -> None:
        seen = said.pop("seen", False)
        entry = {
            "NZBID": 7, "Name": "Film.2020", "Category": "mm-movies", "SuccessArticles": 9,
            "DestDir": home.job.output_path if seen else "/nzbget/intermediate/Film.2020.#7",
            "Parameters": [{"Name": "drone", "Value": "trk-f"}],
            "ParStatus": "SUCCESS", "UnpackStatus": "SUCCESS", "MoveStatus": "SUCCESS",
            "ScriptStatus": "NONE", "DeleteStatus": "NONE", "MarkStatus": "NONE", **said,
        }  # fmt: skip
        reader = nzbget.NzbgetClient.__new__(nzbget.NzbgetClient)
        reader.call_list = lambda *_a, **_k: [entry]  # type: ignore[method-assign]
        home.client.finished = reader.history()

    return stop


def _gone(home: _Home) -> None:
    shutil.rmtree(home.folder)
    home.client.finished = []


def _finished_and_gone(home: _Home) -> None:
    _at_completed(home)
    _gone(home)


def _at_completed(home: _Home) -> None:
    state.set_grab_state(home.conn, home.gid, "completed", watcher._iso(home.clock[0]))


def _no_room_at_nzbget(home: _Home) -> None:
    _nzbget(UnpackStatus="SPACE")(home)
    home.client.disk = (10**13, 0)
    home.mend = lambda: setattr(home.client, "finished", [home.job])


def _disk_away(home: _Home) -> None:
    home.unplug()
    _nzbget(MoveStatus="FAILURE")(home)

    def mend():
        home.plug()
        home.client.finish_again = lambda job: setattr(home.client, "finished", [home.job])

    home.mend = mend


def _finishes_as(**fields: object) -> Callable[[_Home], None]:
    def stop(home: _Home) -> None:
        home.client.finished = [replace(home.job, **fields)]
        home.mend = lambda: setattr(home.client, "finished", [home.job])

    return stop


def _unreadable(home: _Home) -> None:
    home.client.finished, home.client.queued = [], [_job(tracking="someone-elses")]
    real = Path.is_dir

    def is_dir(path, **kw):
        if path == home.folder:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real(path, **kw)

    home.patch.setattr(Path, "is_dir", is_dir)


def _shared(home: _Home) -> None:
    home.client.finished = [replace(home.job, tracking_id=None, client_id="9")]
    home.client.remove = lambda job: None


def _skipped(home: _Home) -> None:
    _nzbget(DeleteStatus="COPY")(home)
    home.client.inter = ""  # so what is there may still be being written


def _paused(**fields: object) -> Callable[[_Home], None]:
    def stop(home: _Home) -> None:
        home.client.finished = []
        home.client.queued = [_job("trk-f", status=JobStatus.PAUSED, client_id="7", **fields)]

        def finish(*_job):
            home.client.finished, home.client.queued = [home.job], []

        if fields:
            home.mend = finish
        else:
            home.client.resume = finish

    return stop


def _stands(**fields: object) -> Callable[[_Home], None]:
    """The job stands in the queue; the client goes on with it once it is resumed."""

    def stop(home: _Home) -> None:
        home.client.finished, home.client.queued = [], [_job("trk-f", **fields)]
        home.client.resume = lambda _job: vars(home.client).update(finished=[home.job], queued=[])
        home.client.remove = lambda job: (
            home.client.finished if job.in_history else home.client.queued
        ).remove(job)

    return stop


class Row(NamedTuple):
    #: The places in the code it is the row of, as ``_reasons`` finds them.
    of: tuple[str, ...]
    stop: Callable[[_Home], None]
    ends: str


def _errno(number: int, text: str = "") -> str:
    return f"{text}{OSError(number, os.strerror(number), 'x')}"


TABLE = [
    # What NZBGet says.
    Row(("ParStatus",), _nzbget(ParStatus="FAILURE"), NOW_NEXT),
    Row(("ParStatus",), _nzbget(ParStatus="MANUAL"), NOW_NEXT),
    Row(("UnpackStatus",), _nzbget(UnpackStatus="PASSWORD"), NOW_NEXT),
    Row(("UnpackStatus",), _nzbget(UnpackStatus="FAILURE"), NOW_NEXT),
    Row(("UnpackStatus", "self._why_unfinished(job)", "why"), _no_room_at_nzbget, GOES_ON),
    Row(("MoveStatus",), _nzbget(MoveStatus="FAILURE"), LATER_AGAIN),
    Row(("MoveStatus", "self._why_unfinished(job)"), _disk_away, GOES_ON),
    Row(("ScriptStatus",), _nzbget(ScriptStatus="FAILURE", seen=True), "imported"),
    Row(("MarkStatus",), _nzbget(MarkStatus="BAD"), NOW_NEXT),
    *(
        Row(("DeleteStatus", how), _nzbget(DeleteStatus=how), NOW_NEXT)
        for how in nzbget._DELETE_FAILED
    ),
    *(
        Row(("DeleteStatus", how, "job.message"), _skipped, LATER_AGAIN)
        for how in nzbget._DELETE_DUPLICATE
    ),
    Row(("DeleteStatus", "deleted"), _nzbget(DeleteStatus="MANUAL"), STOPPED),
    Row(("paused",), _paused(), "imported"),
    Row(("paused",), _paused(client_paused=True), GOES_ON),
    Row(("only_repair_left",), _stands(status=JobStatus.PAUSED, remaining_bytes=0), "imported"),
    Row((failures.STOOD_STILL,), _stands(), LATER_AGAIN),
    Row(("MISSING", "lost"), _gone, LATER_AGAIN),
    Row(("REMOVED_BEFORE_IMPORT",), _finished_and_gone, LATER_AGAIN),
    Row(("NO_FOLDER",), _finishes_as(output_path=None), LATER_NEXT),
    Row(("UNUSABLE",), _finishes_as(output_path="/films/../elsewhere"), GOES_ON),
    Row(("unreadable_reason(conn, exc.path, exc.error)",), _unreadable, LATER_AGAIN),
    Row(("cleanup.SHARED", "why"), _shared, LATER_AGAIN),
    Row(("IMPORT_RAISES",), lambda home: setattr(home, "fault", ValueError("x")), LATER_AGAIN),
    # What stops an import.
    Row(("gone", "missing"), _import(f"{run.NOT_AT}/x"), LATER_AGAIN),
    Row(("DISK_AWAY", "gone", "missing"), _import(run.DISK_AWAY), GOES_ON),
    Row(("fault",), _import("the root folder /x is not mounted"), GOES_ON),
    Row(("fault",), _import(f"the root folder /x {run.CANNOT_MARK}"), GOES_ON),
    Row(
        ("unreadable_reason(conn, local_path, exc)",),
        _import(_errno(errno.EIO, f"{run.CANNOT_READ}: ")),
        LATER_AGAIN,
    ),
    Row(
        ("unreadable_reason(conn, local_path, exc)",),
        _import(_errno(errno.EACCES, f"{run.CANNOT_READ}: ")),
        GOES_ON,
    ),
    Row(("NOT_UNPACKED",), _import(run.NOT_UNPACKED), LATER_NEXT),
    Row(("NO_ROOT",), _import(run.NO_ROOT), GOES_ON),
    Row(("no place in the library for ",), _import("no place in the library for x: y"), LATER_NEXT),
    Row(("the file at ",), _import("the file at x is another title's too"), LATER_NEXT),
    # A stray file in the way is rare, and stops any release that would take its name: each is blocked
    # in turn, so that the title gives up rather than fetch the same for ever.
    Row((Failure.TARGET_EXISTS,), _import("target_exists: x"), LATER_NEXT),
    Row(("another file is already at ",), _import("another file is already at x"), LATER_NEXT),
    Row(
        ("_NO_PLACE",), _import(_errno(errno.EROFS, f"{run._NO_PLACE}x cannot be made: ")), GOES_ON
    ),
    Row(
        ("_NO_PLACE",),
        _import(_errno(errno.ENAMETOOLONG, f"{run._NO_PLACE}x cannot be made: ")),
        LATER_NEXT,
    ),
    Row(
        ("_CAME_MEANWHILE",),
        _import("another file of it came in meanwhile"),
        LATER_AGAIN,
    ),
    Row(("_PLACED_GONE",), _import("the placed file is gone: x"), LATER_AGAIN),
    Row(("NO_MOVIE",), _import(run.NO_MOVIE), NOW_NEXT),
    Row(("_NO_EPISODES",), _import(f"{run._NO_EPISODES}x cannot be told"), NOW_NEXT),
    Row(("str(exc)",), _import(_errno(errno.EIO)), LATER_AGAIN),
    Row(("str(exc)",), _import(_errno(errno.ENOSPC)), GOES_ON),
    Row(("left",), _import("no file of the download was planned"), LATER_AGAIN),
    Row(("left",), _import("x was not imported"), LATER_AGAIN),
    Row((Failure.NO_ROOM,), _import("no_room: x"), GOES_ON),
    Row((Failure.PERMISSION_DENIED,), _import("permission_denied: x"), GOES_ON),
    Row((Failure.NOT_A_FILE,), _import("not_a_file: x"), NOW_NEXT),
    *(
        Row((how,), _import(f"{how}: x"), LATER_AGAIN)
        for how in (
            Failure.VERIFY_FAILED,
            Failure.SOURCE_VANISHED,
            Failure.TARGET_FOLDER_MISSING,
            Failure.IO_ERROR,
            # Neither of these stops an import: one waits for who watches, one is copied.
            Failure.IN_USE,
            Failure.NEEDS_COPY,
        )
    ),
]


def _names(row: Row) -> str:
    return f"{row.of[0]}: {row.ends}"


@pytest.mark.parametrize("row", TABLE, ids=_names)
def test_a_stopped_download_ends_or_goes_on_by_itself(home, monkeypatch, row):
    home.patch = monkeypatch
    row.stop(home)

    took = home.until_over(3 * HALF_AN_HOUR)
    how, blocked = _state(home.conn, home.gid), home.blocked()

    if row.ends == GOES_ON:
        assert how not in state._FINISHED and (blocked, home.searched) == (0, [])
        home.mend()
        home.until_over(2 * watcher.MAX_RETRY_SECONDS)
        assert _state(home.conn, home.gid) == "imported"
    elif row.ends in ("imported", STOPPED):
        assert (how, blocked) == ("cancelled" if row.ends == STOPPED else "imported", 0)
    else:
        assert how == "failed" and len(home.searched) == 1
        assert bool(blocked) == (row.ends in (NOW_NEXT, LATER_NEXT))
        assert (took >= HALF_AN_HOUR) == (row.ends in (LATER_NEXT, LATER_AGAIN))
    if row.ends == LATER_AGAIN:
        why = state.get_grab(home.conn, home.gid)["last_error"]
        # A lost job, or one NZBGet turned away or left standing, says nothing of the library.
        no_filing = {run.MISSING, run.REMOVED_BEFORE_IMPORT, failures.SKIPPED, failures.STOOD_STILL}
        assert (run.cause(why) is None) == (why in no_filing), why


def _reasons() -> set[str]:
    """Every reason for which the code stops a download: each it gives where it holds one, each way
    a file can fail to be placed, and each status and pause of NZBGet's."""
    found = {str(failure) for failure in Failure}
    found |= {name for name in nzbget._HISTORY_FIELDS if name.endswith("Status")}
    found |= {*nzbget._DELETE_FAILED, *nzbget._DELETE_DUPLICATE}
    found |= {str(status) for status in (JobStatus.PAUSED, JobStatus.DELETED)}
    found |= {failures.STOOD_STILL}
    found |= {
        name
        for name, _ in inspect.getmembers(DownloadJob, inspect.isdatadescriptor)
        if name.startswith("only_")
    }
    at = {"_Hold": 0, "_held": 2, "_hold": 2, "_say": 2}
    for module in (run, watcher):
        for call in ast.walk(ast.parse(inspect.getsource(module))):
            # Of several files' reasons the first is kept.
            if isinstance(call, ast.Assign) and ast.unparse(call).startswith("held = held or "):
                found |= _said(call.value.values[-1])  # type: ignore[attr-defined]
            if not isinstance(call, ast.Call):
                continue
            name = getattr(call.func, "id", getattr(call.func, "attr", ""))
            if name not in at or len(call.args) <= at[name]:
                continue
            found |= _said(call.args[at[name]])
    return found


def _said(node: ast.expr) -> set[str]:
    if isinstance(node, ast.IfExp):
        return _said(node.body) | _said(node.orelse)
    if isinstance(node, ast.JoinedStr):
        start = node.values[0]
        return _said(start.value if isinstance(start, ast.FormattedValue) else start)
    return {node.value if isinstance(node, ast.Constant) else ast.unparse(node)}


def test_every_reason_in_the_code_has_a_row():
    rows = {str(name) for row in TABLE for name in row.of}
    # These only pass on a reason that has a row of its own.
    passed_on = {"reason", "outcome.failure", "str(hold)", "held", "detail"}
    assert _reasons() - passed_on == rows - passed_on


def _past_health_in_the_queue(home: _Home) -> None:
    home.client.finished = []
    home.client.remove = lambda job: None
    home.client.queued = [
        _job("trk-f", status=JobStatus.FAILED, message="deleted HEALTH", client_id="7")
    ]


@pytest.mark.parametrize(
    ("stop", "counted"),
    [
        (_nzbget(DeleteStatus="HEALTH", FailedArticles=5), 0),
        (_past_health_in_the_queue, 0),
        (_nzbget(ParStatus="FAILURE", FailedArticles=5), 0),
        (_nzbget(UnpackStatus="FAILURE", FailedArticles=5), 0),
        (_stands(), 0),
        (_nzbget(ParStatus="FAILURE"), 1),
        (_nzbget(UnpackStatus="FAILURE"), 1),
        (_nzbget(UnpackStatus="PASSWORD", FailedArticles=5), 1),
        (_nzbget(MarkStatus="BAD", ParStatus="FAILURE", FailedArticles=5), 1),
    ],
    ids=[
        "given up for its health",
        "past health in the queue",
        "no repair, articles missing",
        "no unpack, articles missing",
        "stood still",
        "no repair, all there",
        "no unpack, all there",
        "password",
        "marked bad",
    ],
)
def test_only_a_download_that_arrived_counts_as_a_failure(home, stop, counted):
    stop(home)

    home.until_over(3 * HALF_AN_HOUR)

    assert _state(home.conn, home.gid) == "failed"
    total = "SELECT COALESCE(SUM(failures), 0) FROM engine_wanted_attempts"
    assert home.conn.execute(total).fetchone()[0] == counted


# --- the half hour ------------------------------------------------------------------------


@pytest.mark.parametrize("out", ["NZBGet", "the disk"])
def test_the_half_hour_stands_still_while_nzbget_or_the_disk_is_away(home, out):
    home.fault = "verify_failed: x"
    home.until_over(HALF_AN_HOUR - 300)

    if out == "NZBGet":
        home.client.down = True
    else:
        home.unplug()
    home.until_over(3 * HALF_AN_HOUR)
    assert _state(home.conn, home.gid) == "held" and home.blocked() == 0
    if out == "NZBGet":
        home.client.down = False
    else:
        home.plug()

    assert 100 <= home.until_over(HALF_AN_HOUR) <= 500
    assert _state(home.conn, home.gid) == "failed"


def test_a_job_that_comes_back_begins_its_half_hour_again(home):
    _gone(home)
    home.until_over(HALF_AN_HOUR - 300)
    home.client.queued = [_job("trk-f", status=JobStatus.DOWNLOADING)]
    home.rounds(2)
    assert _state(home.conn, home.gid) == "downloading"
    home.client.queued = []

    assert home.until_over(2 * HALF_AN_HOUR) >= HALF_AN_HOUR


def _fetch(home: _Home, number: int) -> None:
    """The next download of *home*'s film is sent and, unless it is lost too, arrives."""
    title = state.get_grab(home.conn, home.gid)["title_id"]
    home.gid = state.begin_grab(
        home.conn, tracking_id=f"again-{number}", kind="movie", title_id=title,
        release_title="Film.2020", origin="retry", now=watcher._iso(home.clock[0]),
        movie_id=title, client_job_id="7",
    )  # fmt: skip
    _at(home.conn, home.gid, "downloading")
    if home.fault != LOST:
        home.folder.mkdir(parents=True, exist_ok=True)
        (home.folder / "Film.2020.mkv").write_bytes(b"the film")
        home.client.finished = [replace(home.job, tracking_id=f"again-{number}")]


def _end_and_fetch(home: _Home, until: float, first: int = 0) -> list[float]:
    """Fetch the film each time its download ends, until the clock says *until*. Returns on which
    day each was fetched, counted from now."""
    start, days = home.clock[0], []
    while home.clock[0] < until:
        home.until_over(2 * HALF_AN_HOUR)  # past the half hour, only a wait is left
        while _state(home.conn, home.gid) == "held" and home.clock[0] < until:
            home.clock[0] += 2 * HALF_AN_HOUR
            home.rounds(2)
        if _state(home.conn, home.gid) == "failed":
            _fetch(home, first + len(days))
            days.append((home.clock[0] - start) / DAY)
    return days


@pytest.mark.parametrize("why", ["verify_failed: x", LOST])
def test_a_fault_that_lasts_fetches_a_title_again_after_longer_and_longer_waits(home, why):
    _begin_faulty(home, why)
    days = _end_and_fetch(home, home.clock[0] + 22 * DAY)
    waits = [round(b - a) for a, b in pairwise([0, *days])]
    assert waits == [0, 0, 1, 2, 4, 7, 7]
    assert home.blocked() == 0 and run.cannot_file(home.conn) is None


def _begin_faulty(home: _Home, why: str) -> None:
    home.conn.execute("UPDATE engine_grabs SET client_job_id = '7'")
    home.conn.commit()
    home.fault = why
    if why == LOST:
        _gone(home)


# The one that is held as a person asks ends at once, as the first of the new count.
@pytest.mark.parametrize(("begins", "at_once"), [("a success", 2), ("a person asks again", 1)])
def test_the_wait_begins_anew_with(home, begins, at_once):
    _begin_faulty(home, "verify_failed: x")
    fetched = len(_end_and_fetch(home, home.clock[0] + 2.5 * DAY))
    assert _state(home.conn, home.gid) == "held"
    title = state.get_grab(home.conn, home.gid)["title_id"]
    if begins == "a success":
        home.fault = None
        home.until_over(watcher.MAX_RETRY_SECONDS)
        assert _state(home.conn, home.gid) == "imported"
        home.fault = "verify_failed: x"
    else:
        wanted.redownload(home.conn, "movie", title, now=watcher._iso(home.clock[0]))
        home.rounds(2)  # it goes at once
        assert _state(home.conn, home.gid) == "failed"
    _fetch(home, 90)
    assert len(_end_and_fetch(home, home.clock[0] + 4 * HALF_AN_HOUR, first=fetched)) == at_once


def test_a_lasting_fault_of_ours_is_told_once_three_titles_met_it(home):
    _begin_faulty(home, watcher.IMPORT_RAISES)
    _end_and_fetch(home, home.clock[0] + DAY)
    assert run.cannot_file(home.conn) is None

    _stop_two_others(home)
    home.rounds(20)
    stopped = run.cannot_file(home.conn)
    assert stopped is not None and stopped.what == "not_filed"


# --- a cause that stops them all ------------------------------------------------------------


def _stop_two_others(home: _Home) -> None:
    """Hold a download of each of two more titles for *home*'s fault."""
    for number in range(2):
        title = store.add_movie(home.conn, tmdb_id=50 + number, title="Another", now=NOW)
        gid = state.begin_grab(
            home.conn, tracking_id=f"other-{number}", kind="movie", title_id=title,
            release_title=f"Other.{number}", origin="press", now=NOW, movie_id=title,
        )  # fmt: skip
        _at(home.conn, gid, "downloading")
        home.client.finished.append(replace(home.job, tracking_id=f"other-{number}"))


def test_a_cause_that_stops_three_titles_blames_none_and_is_over_with_the_first_success(home):
    home.fault = run.NOT_UNPACKED
    _stop_two_others(home)

    home.until_over(3 * HALF_AN_HOUR)
    stopped = run.cannot_file(home.conn)
    assert stopped is not None and (stopped.what, stopped.kinds) == ("not_unpacked", ("movie",))
    assert home.blocked() == 0 and home.searched == []

    home.fault = None
    home.until_over(watcher.MAX_RETRY_SECONDS)
    assert _state(home.conn, home.gid) == "imported" and run.cannot_file(home.conn) is None


def test_one_title_that_stops_three_times_is_blamed_as_any(home):
    home.fault = run.NOT_UNPACKED
    title = state.get_grab(home.conn, home.gid)["title_id"]
    for number in range(3):
        home.until_over(2 * HALF_AN_HOUR)
        assert _state(home.conn, home.gid) == "failed"
        assert run.cannot_file(home.conn) is None
        home.gid = state.begin_grab(
            home.conn, tracking_id=f"trk-{number}", kind="movie", title_id=title,
            release_title=f"Film.{number}", origin="retry", now=watcher._iso(home.clock[0]),
            movie_id=title,
        )  # fmt: skip
        _at(home.conn, home.gid, "downloading")
        home.client.finished = [replace(home.job, tracking_id=f"trk-{number}")]
    assert len(home.searched) == 3


# --- what is paused -------------------------------------------------------------------------


def test_a_paused_download_of_ours_is_resumed_and_no_other(home):
    ours = _job("trk-f", status=JobStatus.PAUSED)
    home.client.finished = []
    home.client.queued = [ours, _job("someone-elses", status=JobStatus.PAUSED)]
    home.rounds(1)
    assert home.client.resumed == [ours]


def test_a_queue_paused_with_room_there_is_left_alone(home):
    home.client.finished = []
    home.client.queued = [_job("trk-f", client_paused=True)]
    home.rounds(5)
    home.client.spare = -1  # the disk fills only after that
    home.rounds(5)
    home.client.spare = 10**12
    home.rounds(5)
    assert home.client.resumed == []


@pytest.mark.parametrize("told_by", ["the space", "the log"])
def test_a_queue_nzbget_paused_as_its_disk_was_full_goes_on_once_there_is_room(home, told_by):
    client: _Client = home.client
    client.finished, client.queued = [], [_job("trk-f")]
    home.rounds(1)
    client.queued = [_job("trk-f", client_paused=True)]
    if told_by == "the space":
        client.spare = -1
    else:
        client.spare, client.paused_itself = watcher.ROOM_MARGIN - 1, True
    home.rounds(3)
    assert client.resumed == []
    client.spare = watcher.ROOM_MARGIN
    home.rounds(1)
    assert client.resumed == [None]


def test_a_client_that_pauses_itself_again_with_room_there_is_not_resumed_each_round(home):
    client: _Client = home.client
    client.finished, client.queued = [], [_job("trk-f")]
    home.rounds(1)
    client.queued, client.paused_itself = [_job("trk-f", client_paused=True)], True
    home.rounds(20)
    assert client.resumed == [None]


def test_nothing_is_failed_while_nzbget_cannot_say_how_much_room_it_has(home, monkeypatch):
    _nzbget(MoveStatus="FAILURE")(home)

    def down():
        raise DownloadClientError("no answer")

    monkeypatch.setattr(home.client, "inter_disk", down)
    home.rounds(3)
    assert _state(home.conn, home.gid) == "held" and home.blocked() == 0


# --- what stands still ------------------------------------------------------------------------


def _progress(home: _Home, minutes: int, **fields: object) -> None:
    """*minutes* of rounds in which another job goes on, with *fields*, each half minute."""
    ours = home.client.queued[0]
    for step in range(2 * minutes):
        home.client.queued = [_job("other", client_id="8", articles_got=step, **fields), ours]
        home.rounds(1, after=30)


def test_repair_files_left_over_are_not_fetched_until_the_download_has_stood_for_two_minutes(home):
    left = _job("trk-f", status=JobStatus.PAUSED, remaining_bytes=0)
    home.client.finished, home.client.queued = [], [left]
    home.rounds(4, after=30)
    assert home.client.resumed == []
    home.rounds(1, after=30)
    assert home.client.resumed == [left]


def test_repair_files_left_over_are_fetched_though_another_download_goes_on(home):
    home.client.finished = []
    home.client.queued = [_job("trk-f", status=JobStatus.PAUSED, remaining_bytes=0)]
    _progress(home, 3, status=JobStatus.DOWNLOADING)
    assert len(home.client.resumed) == 1


def test_a_download_that_waits_its_turn_never_stands_still(home):
    home.client.finished, home.client.queued = [], [_job("trk-f")]
    _progress(home, 90, status=JobStatus.DOWNLOADING)
    assert _state(home.conn, home.gid) == "downloading" and home.searched == []


@pytest.mark.parametrize("whose", ["its own", "another's"])
def test_a_long_unpacking_is_no_standing_still(home, whose):
    working = {"status": JobStatus.PAUSED, "remaining_bytes": 0, "finishing": True}
    home.client.finished = []
    home.client.queued = [_job("trk-f", **(working if whose == "its own" else {}))]
    if whose != "its own":
        home.client.queued.append(_job("other", client_id="8", **working))
    home.until_over(3 * HALF_AN_HOUR)
    assert _state(home.conn, home.gid) == "downloading" and home.client.resumed == []


def test_a_download_the_client_says_it_cannot_go_on_with_is_left_to_wait(home):
    _stands()(home)
    home.client.free = False
    home.until_over(3 * HALF_AN_HOUR)
    assert _state(home.conn, home.gid) == "downloading" and home.searched == []


def test_a_release_that_stands_still_twice_is_blocked_the_second_time(home):
    _stands()(home)
    title, blocked = state.get_grab(home.conn, home.gid)["title_id"], []
    for number in range(2):
        assert HALF_AN_HOUR <= home.until_over(2 * HALF_AN_HOUR) < HALF_AN_HOUR + 200
        assert home.client.queued == []  # it is taken out of the client
        blocked.append(home.blocked())
        home.gid = state.begin_grab(
            home.conn, tracking_id=f"trk-{number}", kind="movie", title_id=title,
            release_title="Film.2020", origin="retry", now=watcher._iso(home.clock[0]),
            movie_id=title,
        )  # fmt: skip
        _at(home.conn, home.gid, "downloading")
        home.client.queued = [_job(f"trk-{number}")]
    assert blocked == [0, 1]


def test_of_several_downloads_that_stand_still_only_one_goes_at_a_time(home):
    _stands()(home)
    _stop_two_others(home)
    home.client.queued += [_job(f"other-{n}", client_id=str(n)) for n in range(2)]
    home.until_over(2 * HALF_AN_HOUR)
    home.rounds(10)
    assert len(home.searched) == 1


# --- who paused the queue ------------------------------------------------------------------


def _told(home: _Home) -> str | None:
    found = health_check.find(home.conn, "0" * 64, [], mode="on", now=START_AT, paused=lambda: True)
    return next(p for p in found.problems if p.code == "nzbget_paused").what


@pytest.mark.parametrize("who", ["a full disk", "a person"])
def test_the_health_check_says_of_a_pause_what_the_watcher_makes_of_it(home, who):
    client: _Client = home.client
    client.finished, client.queued = [], [_job("trk-f", client_paused=True)]
    client.spare = -1 if who == "a full disk" else 10**12
    home.rounds(1)
    itself = "space" if who == "a full disk" else None
    assert _told(home) == itself
    client.spare = watcher.ROOM_MARGIN - 1  # room is back, and not enough to go on
    home.rounds(1)
    assert (_told(home), client.resumed) == (itself, [])
    client.spare = watcher.ROOM_MARGIN
    home.rounds(1)
    assert client.resumed == ([None] if itself else [])
    # Once it goes on, the next pause is judged anew.
    client.queued = [_job("trk-f")]
    home.rounds(1)
    assert _told(home) is None
