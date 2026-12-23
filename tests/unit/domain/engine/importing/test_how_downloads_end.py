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
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients import nzbget
from mediaman.domain.engine.clients.base import DownloadClientError, JobStatus
from mediaman.domain.engine.importing import run, watcher
from mediaman.domain.engine.importing.transfer import Failure
from mediaman.domain.engine.library import store

from .test_watcher import NOW, _at, _Client, _Films, _job, _state

HALF_AN_HOUR = watcher.PATIENCE_SECONDS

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
    Row(("MoveStatus",), _nzbget(MoveStatus="FAILURE"), NOW_NEXT),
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
    Row(("MISSING", "lost"), _gone, LATER_AGAIN),
    Row(("REMOVED_BEFORE_IMPORT",), _finished_and_gone, LATER_AGAIN),
    Row(("NO_FOLDER",), _finishes_as(output_path=None), LATER_NEXT),
    Row(("UNUSABLE",), _finishes_as(output_path="/films/../elsewhere"), GOES_ON),
    Row(("unreadable_reason(conn, exc.path, exc.error)",), _unreadable, LATER_NEXT),
    Row(("cleanup.SHARED", "why"), _shared, LATER_NEXT),
    Row(("IMPORT_RAISES",), lambda home: setattr(home, "fault", ValueError("x")), LATER_NEXT),
    # What stops an import.
    Row(("gone", "missing"), _import(f"{run.NOT_AT}/x"), LATER_NEXT),
    Row(("DISK_AWAY", "gone", "missing"), _import(run.DISK_AWAY), GOES_ON),
    Row(("fault",), _import("the root folder /x is not mounted"), GOES_ON),
    Row(("fault",), _import(f"the root folder /x {run.CANNOT_MARK}"), GOES_ON),
    Row(
        ("unreadable_reason(conn, local_path, exc)",),
        _import(_errno(errno.EIO, f"{run.CANNOT_READ}: ")),
        LATER_NEXT,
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
        ("another file of it came in meanwhile",),
        _import("another file of it came in meanwhile"),
        LATER_NEXT,
    ),
    Row(("the placed file is gone: ",), _import("the placed file is gone: x"), LATER_NEXT),
    Row(("NO_MOVIE",), _import(run.NO_MOVIE), NOW_NEXT),
    Row(("_NO_EPISODES",), _import(f"{run._NO_EPISODES}x cannot be told"), NOW_NEXT),
    Row(("str(exc)",), _import(_errno(errno.EIO)), LATER_NEXT),
    Row(("str(exc)",), _import(_errno(errno.ENOSPC)), GOES_ON),
    Row(("left",), _import("no file of the download was planned"), LATER_NEXT),
    Row(("left",), _import("x was not imported"), LATER_NEXT),
    Row((Failure.NO_ROOM,), _import("no_room: x"), GOES_ON),
    Row((Failure.PERMISSION_DENIED,), _import("permission_denied: x"), GOES_ON),
    Row((Failure.NOT_A_FILE,), _import("not_a_file: x"), NOW_NEXT),
    *(
        Row((how,), _import(f"{how}: x"), LATER_NEXT)
        for how in (
            Failure.VERIFY_FAILED,
            Failure.TARGET_EXISTS,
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


def _reasons() -> set[str]:
    """Every reason for which the code stops a download: each it gives where it holds one, each way
    a file can fail to be placed, and each status and pause of NZBGet's."""
    found = {str(failure) for failure in Failure}
    found |= {name for name in nzbget._HISTORY_FIELDS if name.endswith("Status")}
    found |= {*nzbget._DELETE_FAILED, *nzbget._DELETE_DUPLICATE}
    found |= {str(status) for status in (JobStatus.PAUSED, JobStatus.DELETED)}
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


def test_a_title_that_loses_its_downloads_is_not_fetched_a_fourth_time_within_a_day(home):
    _gone(home)
    title = state.get_grab(home.conn, home.gid)["title_id"]
    for number in range(2):
        assert home.until_over(2 * HALF_AN_HOUR) < 2 * HALF_AN_HOUR
        home.gid = state.begin_grab(
            home.conn, tracking_id=f"trk-{number}", kind="movie", title_id=title,
            release_title="Film.2020", origin="retry", now=watcher._iso(home.clock[0]),
            movie_id=title,
        )  # fmt: skip
        _at(home.conn, home.gid, "downloading")

    home.until_over(4 * HALF_AN_HOUR)
    assert _state(home.conn, home.gid) == "held" and len(home.searched) == 2
    home.clock[0] += 86400
    home.rounds(2)
    assert _state(home.conn, home.gid) == "failed" and len(home.searched) == 3
    assert home.blocked() == 0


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
