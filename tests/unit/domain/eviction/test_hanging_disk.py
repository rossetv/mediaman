"""A disk that hangs part-way through a removal: it holds up itself alone, and what became of the
title is told once, by what is on the disk."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
from collections import namedtuple
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.eviction import aside, removed, removing, run
from mediaman.domain.eviction import disks as disks_module
from mediaman.domain.eviction.disks import NO_ANSWER
from mediaman.domain.eviction.incoming import IncomingReport
from mediaman.domain.eviction.line import GB
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.scanner.deletions import recover_stuck_deletions
from mediaman.domain.media_actions.deletion import DeletePlan, DeleteRefused, delete_confirm
from mediaman.platform.db import open_thread_connection
from mediaman.platform.storage import deletion, disk_reads
from mediaman.platform.storage.deletion import ASIDE
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.mountinfo import container_mounts

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
_Usage = namedtuple("_Usage", "total used free")
_unlink = os.unlink


def _playing(title: str) -> PlexSession:
    return PlexSession(rating_key=title)


class World:
    """Two disks of one library each, 5 GB short of what must stay free, with two films each."""

    def __init__(self, conn, root) -> None:
        self.conn, self.root = conn, root
        self.engine = FakeEngine(now=NOW)
        self.now = NOW
        #: The files a removal hangs on, until ``answer`` says what becomes of them.
        self.hung: set[str] = set()
        self.unlinks: list[str] = []
        self.playing: set[str] = set()
        self._answers = threading.Event()
        self._fails = False
        self.free = {"one": 15 * GB, "two": 15 * GB}

    def folder(self, disk: str) -> str:
        return str(self.root / disk)

    def disk_of(self, path) -> str:
        return os.path.relpath(path, self.root).split(os.sep)[0]

    def film(self, disk: str, name: str, *, days: int, files: int = 1) -> list[str]:
        folder = self.root / disk / name
        folder.mkdir(parents=True)
        paths = [str(folder / f"{name}.{n}.mkv") for n in range(files)]
        for path in paths:
            with open(path, "wb") as f:
                f.truncate(10 * GB // files)
        insert_media_item(
            self.conn,
            id=name,
            plex_rating_key=name,
            title=name,
            plex_library_id=1 if disk == "one" else 2,
            added_at=(NOW - timedelta(days=days)).isoformat(),
            file_path=str(folder),
            file_size_bytes=10 * GB,
        )
        tmdb_id = 100 + self.conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0]
        self.engine.know_movie(tmdb_id, name, year=2020)
        self.engine.add_title(TitleKey("movie", tmdb_id))
        tracked = [{"path": path, "size": 10 * GB // files} for path in paths]
        self.conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ? WHERE id = ?",
            (tmdb_id, json.dumps(tracked), name),
        )
        self.conn.commit()
        return paths

    def unlink(self, path, **kw) -> None:
        self.unlinks.append(str(path))
        if str(path) in self.hung or (kw and self.hung):
            self._answers.wait(3)
            if self._fails:
                raise OSError(5, "Input/output error")
        _unlink(path, **kw)

    def answer(self, *, fails: bool = False) -> None:
        """Let the disk answer the removal it hangs on, and wait for that to end."""
        self._fails = fails
        self._answers.set()
        for thread in threading.enumerate():
            if thread.name in ("disk-removal", "delete-aside"):
                thread.join(10)
        self.hung.clear()

    def still_hangs(self) -> bool:
        return bool(self.hung) and not self._answers.is_set() and bool(removing.hanging_folders())

    def run_pass(self, minutes: float = 1) -> None:
        self.now += timedelta(minutes=minutes)
        assert run.run_eviction(
            self.conn,
            "secret",
            now=self.now,
            read_sessions=lambda: [_playing(title) for title in self.playing],
            read_libraries=lambda: {"1": "movie", "2": "movie"},
        )

    def notice(self, disk: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            "SELECT kind, detail FROM eviction_notices WHERE disk_key = ?", (self.folder(disk),)
        ).fetchone()
        return tuple(row) if row else None

    def evicted(self) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            "SELECT media_item_id, space_reclaimed_bytes FROM audit_log WHERE action = 'evicted' ORDER BY id"
        )
        return [tuple(row) for row in rows]

    def counted_today(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT disk_key, evicted_bytes FROM eviction_days")
        return {self.disk_of(row[0]): row[1] for row in rows}

    def rows(self) -> list[tuple[str, str]]:
        rows = self.conn.execute("SELECT media_item_id, delete_status FROM scheduled_actions")
        return [tuple(row) for row in rows]


@pytest.fixture
def world(conn, tmp_path, monkeypatch):
    root = tmp_path / "media"
    made = World(conn, root)
    # Two drives of one size, alike in what they hold free: only the mounts tell them apart.
    drives = {"one": "/dev/sdb1", "two": "/dev/sdc1"}
    base = container_mounts(
        monkeypatch,
        tmp_path,
        *(f"31 20 8:1 /{n} {{base}}/media/{n} rw - ext4 {drive} rw" for n, drive in drives.items()),
    )
    table = tmp_path / "mounts"
    table.write_text(
        "".join(f"{drive} {base}/media/{n} ext4 rw 0 0\n" for n, drive in drives.items())
    )
    monkeypatch.setattr(disks_module, "MOUNTS", str(table))
    for name in drives:
        (root / name).mkdir(parents=True)
        (root / name / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f"{root / 'one'}:{root / 'two'}")
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [made.engine])
    monkeypatch.setattr(run, "foresee_engine", lambda *_: IncomingReport({}, ()))
    monkeypatch.setattr(run, "_last_in_full", None)
    monkeypatch.setattr(run, "_turned_down", None)
    monkeypatch.setattr(run, "_unanswered", set())
    monkeypatch.setattr(removed, "now_utc", lambda: made.now)
    monkeypatch.setattr(removing, "ANSWERS_WITHIN", 0.2)
    # A file's size gives its disk no more time.
    monkeypatch.setattr(removing, "BYTES_A_SECOND", float("inf"), raising=False)
    monkeypatch.setattr(deletion.os, "unlink", made.unlink)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: _Usage(1000 * GB, 0, made.free[made.disk_of(path)]),
    )
    insert_settings(
        conn,
        plex_libraries='["1", "2"]',
        keep_free_gb="20",
        eviction_mode="on",
        evict_only_recoverable="false",
        disk_thresholds=json.dumps(
            {"1": {"path": str(root / "one")}, "2": {"path": str(root / "two")}}
        ),
    )
    disks_module._reads.reset()
    yield made
    made.answer()
    disks_module._reads.reset()


def _hang_on_disk_one(world, files: int = 1) -> tuple[list[str], str]:
    """Films on both disks, the first to go from disk one hanging; its files and the next film's."""
    first = world.film("one", "first", days=300, files=files)
    [second] = world.film("one", "second", days=200)
    world.film("two", "other", days=300)
    world.hung.add(first[0])
    return first, second


def test_a_removal_that_hangs_holds_up_only_its_own_disk(world):
    [first], second = _hang_on_disk_one(world)

    world.run_pass()

    # The pass is over, with the disk still silent: the other disk has its room, and a library
    # sync or a scan may run.
    assert world.still_hangs()
    assert not run.PASS_LOCK.locked()
    assert [title for title, _ in world.evicted()] == ["other"]

    world.run_pass()
    world.run_pass()

    # Nothing else is asked of the silent disk, no other title is chosen for the same need, and
    # the title is not told as gone.
    assert world.still_hangs()
    assert [path for path in world.unlinks if world.disk_of(path) == "one"] == [first]
    assert os.path.exists(second)
    assert [title for title, _ in world.evicted()] == ["other"]
    assert world.rows() == [("first", "deleting")]
    assert world.notice("one") == ("untrusted", NO_ANSWER)


def test_a_title_that_went_once_the_disk_answered_is_booked_once_and_no_other_goes_for_it(world):
    [first], second = _hang_on_disk_one(world)
    world.run_pass()
    world.run_pass(minutes=3 * 24 * 60)  # long past the time a file's space is waited for
    world.answer()

    # Its space is not there yet, and the need is still the same.
    world.run_pass()
    world.run_pass()

    assert not os.path.exists(first) and os.path.exists(second)
    assert world.evicted() == [("other", 10 * GB), ("first", 10 * GB)]
    assert world.counted_today()["one"] == 10 * GB
    assert world.rows() == []
    assert world.notice("one") != ("untrusted", NO_ANSWER)


def test_a_title_the_disk_failed_to_remove_in_the_end_is_still_there(world):
    [first], second = _hang_on_disk_one(world)
    world.run_pass()
    world.answer(fails=True)
    world.free["one"] = 900 * GB

    world.run_pass()

    assert os.path.exists(first) and os.path.exists(second)
    assert [title for title, _ in world.evicted()] == ["other"]
    assert world.rows() == []
    assert "one" not in world.counted_today()


def test_once_a_removal_is_given_up_only_the_file_it_hangs_on_may_still_go(world):
    # Long enough for the other disk's removal on a busy machine; the fixture puts it back.
    removing.ANSWERS_WITHIN = 1.0
    first, _ = _hang_on_disk_one(world, files=3)
    world.run_pass()

    world.answer()

    assert [os.path.exists(path) for path in first] == [False, True, True]

    # Nothing hangs from here on, so a removal may take as long as it needs.
    removing.ANSWERS_WITHIN = 10.0
    # The next pass finishes the title, and counts each file once.
    world.run_pass()
    assert not any(map(os.path.exists, first))
    assert [title for title, _ in world.evicted()] == ["other", "first"]
    assert world.counted_today()["one"] == 3 * (10 * GB // 3)


@pytest.mark.parametrize("films", [1, 2])
def test_history_says_when_every_title_in_line_stays_as_its_files_changed(world, films):
    paths = [world.film("one", f"film{n}", days=300 - n)[0] for n in range(films)]
    for path in paths:
        os.truncate(path, 9 * GB)
    world.free["two"] = 100 * GB

    for _ in range(3):
        world.run_pass()

    assert all(map(os.path.exists, paths))
    [(title, said)] = world.conn.execute(
        "SELECT media_item_id, detail FROM audit_log WHERE action = 'delete_refused'"
    )
    assert title == "film0" and "changed since Plex last read them" in said
    assert ("1 more title" in said) == (films == 2)


def test_history_does_not_say_so_while_another_title_can_go(world):
    [changed] = world.film("one", "changed", days=300)
    [goes] = world.film("one", "goes", days=200)
    os.truncate(changed, 9 * GB)
    world.free["two"] = 100 * GB

    for _ in range(3):
        world.run_pass()

    assert os.path.exists(changed) and not os.path.exists(goes)
    assert not world.conn.execute(
        "SELECT 1 FROM audit_log WHERE action = 'delete_refused'"
    ).fetchall()


def test_a_restart_while_the_disk_hangs_waits_for_it_and_books_the_title_once_it_answers(
    world, monkeypatch
):
    [first], second = _hang_on_disk_one(world)
    world.run_pass()
    # The process ends, and with it all it knew; the next finds the disk still silent.
    removing._running.clear()
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(disk_reads, "_PATIENT_SECONDS", 0.1)
    answers, lstat = threading.Event(), os.lstat

    def silent(path, **kw):
        if str(path) == first and not answers.is_set():
            answers.wait(3)
        return lstat(path, **kw)

    monkeypatch.setattr(os, "lstat", silent)

    recover_stuck_deletions(world.conn, book=False)

    assert not answers.is_set()
    assert world.rows() == [("first", "deleting")]

    world.answer()
    answers.set()
    time.sleep(0.05)
    world.run_pass()
    world.run_pass()

    assert not os.path.exists(first) and os.path.exists(second)
    assert world.evicted() == [("other", 10 * GB), ("first", 10 * GB)]
    assert world.counted_today()["one"] == 10 * GB
    assert world.rows() == []


def test_a_removal_that_hangs_again_after_a_restart_costs_no_other_title(world):
    [first], second = _hang_on_disk_one(world)
    world.run_pass()
    removing._running.clear()

    # What the disk tells can be read; only the removal hangs.
    world.run_pass()

    assert os.path.exists(first) and os.path.exists(second)
    assert world.rows() == [("first", "deleting")]
    assert [title for title, _ in world.evicted()] == ["other"]


def test_a_keep_that_runs_out_while_the_removal_hangs_leaves_word_of_it(world):
    _hang_on_disk_one(world)
    world.run_pass()
    # As a person's keep is written over a removal under way.
    world.conn.execute(
        "UPDATE scheduled_actions SET action = 'snoozed', execute_at = ?",
        ((world.now + timedelta(days=3)).isoformat(),),
    )
    world.conn.commit()

    world.run_pass(minutes=4 * 24 * 60)

    said = world.conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'delete_incomplete' AND media_item_id = 'first'"
    ).fetchall()
    assert len(said) == 1 and "cut off" in said[0][0]


def _person_deletes(world, db_path, title: str) -> threading.Thread:
    """A person deletes *title*; the disk hangs on giving back its first file, put aside."""

    def request():
        conn = open_thread_connection(str(db_path))
        with contextlib.suppress(DeleteRefused):
            delete_confirm(
                conn,
                DeletePlan((title,), None),
                user="ann",
                role="admin",
                via="web",
                reauthed=True,
                even_if_playing=True,
                secret_key="x",
            )
        conn.close()

    thread = threading.Thread(target=request, name="disk-removal", daemon=True)
    thread.start()
    until = time.monotonic() + 3
    while not world.unlinks and time.monotonic() < until:
        time.sleep(0.01)
    assert len(world.unlinks) == 1
    return thread


def test_a_persons_delete_that_hangs_costs_no_title_on_its_disk(world, db_path, monkeypatch):
    [first], second = _hang_on_disk_one(world)
    monkeypatch.setattr(removing, "ANSWERS_WITHIN", 30)
    _person_deletes(world, db_path, "first")

    world.run_pass()
    world.run_pass()

    # It may be a quick one yet: nobody is told of the disk, and nothing goes beside it.
    assert not [path for path in world.unlinks if world.disk_of(path) == "one"]
    assert os.path.exists(second) and world.notice("one") is None
    assert [title for title, _ in world.evicted()] == ["other"]

    monkeypatch.setattr(removing, "ANSWERS_WITHIN", 0.2)
    time.sleep(0.25)
    world.run_pass()
    world.run_pass(minutes=3 * 24 * 60)
    assert world.notice("one") == ("untrusted", NO_ANSWER)

    # Its space is not there yet once the file went.
    world.answer()
    world.run_pass()
    assert not os.path.exists(first) and os.path.exists(second)


def test_a_persons_delete_that_failed_holds_its_disk_no_longer(world, db_path):
    [first], _ = _hang_on_disk_one(world)
    _person_deletes(world, db_path, "first")
    world.answer(fails=True)
    assert not os.path.exists(first)

    world.run_pass(minutes=30)

    assert ("second", 10 * GB) in world.evicted()


def test_the_space_of_a_slow_delete_is_counted_once(world, db_path):
    """The disk lacks 15 GB and 10 are on their way, so one more title goes, and not none."""
    _hang_on_disk_one(world)
    world.free["one"] = 5 * GB
    _person_deletes(world, db_path, "first")
    time.sleep(0.25)
    world.answer()

    world.run_pass()

    assert "second" in [title for title, _ in world.evicted()]


def test_no_title_goes_for_the_space_of_files_put_aside_however_long_they_lie(
    world, db_path, monkeypatch
):
    [first], second = _hang_on_disk_one(world)
    world.hung.clear()
    monkeypatch.setattr(aside, "free", lambda _conn: None)
    conn = open_thread_connection(str(db_path))
    delete_confirm(
        conn, DeletePlan(("first",), None), user="ann", role="admin", via="web", reauthed=True,
        even_if_playing=True, secret_key="x",
    )  # fmt: skip
    conn.close()
    assert not os.path.exists(first)

    world.run_pass()
    world.run_pass(minutes=60)

    assert os.path.exists(second)


def _put_aside(world, disk: str) -> Path:
    """The folder of what a delete put aside on *disk*, with a file of 10 GB in it."""
    kept = world.root / disk / ASIDE
    kept.mkdir()
    with open(kept / ("a" * 32), "wb") as file:
        file.truncate(10 * GB)
    return kept


def test_a_delete_folder_on_no_known_disk_that_does_not_answer_stops_no_disk(
    world, tmp_path, monkeypatch
):
    old_share = str(tmp_path / "old share")
    roots = [str(world.root / "one"), str(world.root / "two"), old_share]
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", ":".join(roots))
    gives, real = threading.Event(), aside.set_aside

    def hangs(folder):
        if folder == old_share:
            gives.wait(20)
        return real(folder)

    monkeypatch.setattr(aside, "set_aside", hangs)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(disk_reads, "_PATIENT_SECONDS", 0.1)
    world.film("one", "first", days=300)
    world.film("two", "other", days=300)

    world.run_pass()
    gives.set()

    assert sorted(title for title, _ in world.evicted()) == ["first", "other"]


def test_the_disk_whose_files_put_aside_cannot_be_told_waits_and_another_goes_on(
    world, monkeypatch
):
    gives, real = threading.Event(), aside.set_aside

    def hangs(folder):
        if folder == world.folder("one"):
            gives.wait(20)
        return real(folder)

    monkeypatch.setattr(aside, "set_aside", hangs)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(disk_reads, "_PATIENT_SECONDS", 0.1)
    world.film("one", "first", days=300)
    world.film("two", "other", days=300)

    world.run_pass()
    gives.set()

    assert [title for title, _ in world.evicted()] == ["other"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read every folder")
def test_a_folder_of_files_put_aside_that_may_not_be_read_counts_for_nothing(world, caplog):
    kept = _put_aside(world, "one")
    world.film("one", "first", days=300)
    kept.chmod(0)
    try:
        aside.free(world.conn)
        world.run_pass()
        world.run_pass()
    finally:
        kept.chmod(0o700)

    assert "first" in [title for title, _ in world.evicted()]
    assert (
        len(
            [
                r
                for r in caplog.records
                if str(kept.parent) in r.getMessage() and "aside" in r.getMessage()
            ]
        )
        == 1
    )


def test_no_title_goes_while_the_disk_fails_to_say_what_is_put_aside(world, monkeypatch, caplog):
    """The room it lacks may be on its way there; the other disk is told of and goes on."""
    kept = _put_aside(world, "one")
    world.film("one", "first", days=300)
    world.film("two", "other", days=300)
    real, failing = os.scandir, []

    def scandir(path="."):
        if isinstance(path, int) and os.path.sameopenfile(path, failing[0]):
            raise OSError(5, "Input/output error")
        return real(path)

    failing.append(os.open(kept, os.O_RDONLY))
    monkeypatch.setattr(deletion.os, "scandir", scandir)
    try:
        aside.free(world.conn)
        world.run_pass()
        world.run_pass()
    finally:
        os.close(failing[0])

    assert [title for title, _ in world.evicted()] == ["other"]
    told = [r.getMessage() for r in caplog.records if "aside" in r.getMessage()]
    assert len([line for line in told if str(kept.parent) in line]) == 1


def test_a_file_put_aside_that_goes_as_it_is_looked_at_leaves_the_others_told(world, monkeypatch):
    kept = _put_aside(world, "one")
    going = kept / ("0" * 32)
    going.touch()
    real = os.scandir

    @contextlib.contextmanager
    def scandir(path="."):
        with real(path) as entries:
            found = list(entries)
        if going.exists():
            going.unlink()
        yield iter(found)

    monkeypatch.setattr(deletion.os, "scandir", scandir)

    assert aside.waiting(world.folder("one")) == {str(kept / ("a" * 32)): 10 * GB}


@pytest.fixture
def silent(monkeypatch):
    """Make the disk silent of the files put in here, though it tells of everything else; the
    threads that waited for it."""
    files: set[str] = set()
    waited: list[threading.Thread] = []
    answers, lstat = threading.Event(), os.lstat

    def look(path, **kw):
        if str(path) in files and not answers.is_set():
            waited.append(threading.current_thread())
            answers.wait(3)
        return lstat(path, **kw)

    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(disk_reads, "_PATIENT_SECONDS", 0.1)
    monkeypatch.setattr(os, "lstat", look)
    yield files, waited
    answers.set()


def test_a_pass_after_a_restart_waits_for_no_file_the_disk_is_silent_of(world, silent):
    [first], second = _hang_on_disk_one(world)
    world.run_pass()
    removing._running.clear()
    # Plex cannot read it either.
    world.conn.execute("UPDATE media_items SET unlisted = 1 WHERE id = 'first'")
    world.conn.commit()
    files, waited = silent
    files.add(first)

    world.run_pass()
    world.run_pass()

    assert waited and threading.main_thread() not in waited
    assert os.path.exists(second)
    assert world.rows() == [("first", "deleting")]
    assert world.notice("one") == ("untrusted", NO_ANSWER)


def test_a_disk_silent_of_one_title_loses_no_other_in_its_place(world, silent):
    first, second = world.film("one", "first", days=300), world.film("one", "second", days=200)
    world.film("two", "other", days=300)
    files, waited = silent
    files.update(first)

    world.run_pass()
    world.run_pass()

    assert waited and threading.main_thread() not in waited
    assert all(map(os.path.exists, second))
    assert [title for title, _ in world.evicted()] == ["other"]
    assert world.notice("one") == ("untrusted", NO_ANSWER)


def test_a_title_that_went_as_mediaman_stopped_counts_against_today(world, monkeypatch):
    [first], second = _hang_on_disk_one(world)
    world.hung.clear()

    def stops(path, **kw):
        _unlink(path, **kw)
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(deletion.os, "unlink", stops)
        with pytest.raises(SystemExit):
            world.run_pass()

    world.run_pass()

    assert not os.path.exists(first) and os.path.exists(second)
    assert world.counted_today()["one"] == 10 * GB


def test_what_a_later_pass_finishes_counts_though_mediaman_stops_on_its_last_file(
    world, monkeypatch
):
    first, _ = _hang_on_disk_one(world, files=3)
    world.run_pass()
    world.answer()
    unlink = deletion.os.unlink

    def stops(path, **kw):
        unlink(path, **kw)
        if str(path) == first[2]:
            raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(deletion.os, "unlink", stops)
        with pytest.raises(SystemExit):
            world.run_pass()

    world.run_pass()

    assert not any(map(os.path.exists, first))
    assert world.counted_today()["one"] == 3 * (10 * GB // 3)


def test_a_file_that_went_counts_once_though_the_rest_of_its_title_is_tried_again(
    world, monkeypatch
):
    first, _ = _hang_on_disk_one(world, files=3)
    world.run_pass()
    world.answer()
    tries: list[str] = []

    def fails_then_stops(path, **kw):
        tries.append(str(path))
        if len(tries) > 2:
            raise SystemExit
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(deletion.os, "unlink", fails_then_stops)
        with pytest.raises(SystemExit):
            world.run_pass()
    assert [os.path.exists(path) for path in first] == [False, True, True]

    world.run_pass()

    assert not any(map(os.path.exists, first))
    assert world.counted_today()["one"] == 3 * (10 * GB // 3)


def test_a_disk_slow_to_tell_of_its_files_holds_no_other_and_has_its_evictions_in_the_end(
    world, monkeypatch
):
    films = [world.film("one", f"film{n}", days=300 - n)[0] for n in range(12)]
    world.film("two", "other", days=300)
    monkeypatch.setattr(removing, "LOOKS_WITHIN", 0.3)
    monkeypatch.setattr(removing, "ANSWERS_WITHIN", 2)
    looked: list[str] = []
    lstat = os.lstat

    def slow(path, **kw):
        if str(path) in films:
            looked.append(str(path))
            time.sleep(0.05)
        return lstat(path, **kw)

    monkeypatch.setattr(os, "lstat", slow)

    world.run_pass()

    assert [title for title, _ in world.evicted()] == ["other"]
    assert len(set(looked)) < len(films)

    for _ in range(4):
        world.run_pass()
    assert "film0" in [title for title, _ in world.evicted()]


def test_a_pass_looks_once_at_a_file_it_does_not_remove(world, monkeypatch):
    world.film("one", "first", days=300)
    [second] = world.film("one", "second", days=200)
    world.run_pass()
    looked: list[str] = []
    lstat = os.lstat

    def look(path, **kw):
        looked.append(str(path))
        return lstat(path, **kw)

    monkeypatch.setattr(os, "lstat", look)

    world.run_pass()

    assert looked.count(second) == 1


def test_a_title_someone_starts_as_the_disks_are_looked_at_keeps_what_is_left_of_it(
    world, monkeypatch
):
    first, _ = _hang_on_disk_one(world, files=3)
    world.run_pass()
    world.answer()
    scandir = os.scandir

    def starts(path):
        # The look lists the folder its files are in.
        removal = threading.current_thread().name == "disk-removal"
        if removal and str(path) == os.path.dirname(first[1]):
            world.playing.add("first")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", starts)

    world.run_pass()

    assert world.playing
    assert [os.path.exists(path) for path in first] == [False, True, True]


def test_a_title_someone_starts_as_another_is_finished_keeps_what_is_left_of_it(world, monkeypatch):
    first = world.film("one", "first", days=300, files=3)
    other = world.film("two", "other", days=300, files=3)
    world.hung.update((first[0], other[0]))
    world.run_pass()
    world.answer()
    unlink = deletion.os.unlink

    def starts(path, **kw):
        world.playing.add("other")
        unlink(path, **kw)

    monkeypatch.setattr(deletion.os, "unlink", starts)

    world.run_pass()

    assert not any(map(os.path.exists, first))
    assert [os.path.exists(path) for path in other] == [False, True, True]


def _on_disk_one(world, monkeypatch, answer) -> None:
    """Have disk one run *answer* before it says what is free on it."""
    free = shutil.disk_usage

    def usage(path):
        if world.disk_of(path) == "one":
            answer()
        return free(path)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    monkeypatch.setattr(disks_module, "_logged", {})


def _parked_disk_one(world, monkeypatch, meanwhile=lambda: None) -> list[bool]:
    """Have the next read of disk one take 7 s, as of a drive that wakes; returns the switch
    that parks it again."""
    clock, parked = [1000.0], [True]
    monkeypatch.setattr(disk_reads, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def wake() -> None:
        if parked[0]:
            parked[0] = False
            clock[0] += 7
            meanwhile()

    _on_disk_one(world, monkeypatch, wake)
    return parked


def test_a_drive_that_takes_seconds_to_wake_is_cleaned_up_though_a_page_gives_up(
    world, monkeypatch
):
    world.film("one", "first", days=300)
    parked = _parked_disk_one(world, monkeypatch)

    page = {disk.disk_key: disk.reason for disk in disks_module.library_disks(world.conn)}
    disks_module._reads.reset()
    parked[0] = True
    world.run_pass()

    assert page[world.folder("one")] == NO_ANSWER
    assert [title for title, _ in world.evicted()] == ["first"]


def test_a_title_started_while_the_drive_wakes_is_not_deleted(world, monkeypatch):
    [first] = world.film("one", "first", days=300)
    world.film("one", "second", days=200)
    _parked_disk_one(world, monkeypatch, lambda: world.playing.add("first"))

    world.run_pass()

    assert os.path.exists(first)
    assert [title for title, _ in world.evicted()] == ["second"]


def test_eviction_switched_off_while_the_drive_wakes_deletes_nothing(world, monkeypatch, db_path):
    [first] = world.film("one", "first", days=300)

    def switch_off() -> None:
        with contextlib.closing(open_thread_connection(db_path)) as other, other:
            other.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")

    _parked_disk_one(world, monkeypatch, switch_off)

    world.run_pass()

    assert os.path.exists(first)
    assert world.evicted() == []


def test_a_drive_that_never_answers_loses_nothing_is_logged_once_and_blocks_no_other(
    world, monkeypatch, caplog
):
    [first] = world.film("one", "first", days=300)
    world.film("two", "other", days=300)
    gone = threading.Event()
    monkeypatch.setattr(disk_reads, "_PATIENT_SECONDS", 0.5)
    _on_disk_one(world, monkeypatch, lambda: gone.wait(10))

    with caplog.at_level("INFO", logger=disks_module.logger.name):
        world.run_pass()
        world.run_pass()
    gone.set()

    assert os.path.exists(first)
    assert [title for title, _ in world.evicted()] == ["other"]
    assert world.notice("one") == ("untrusted", NO_ANSWER)
    assert caplog.text.count(NO_ANSWER) == 1
