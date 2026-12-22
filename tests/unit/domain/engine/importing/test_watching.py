"""An import that would replace a file someone is watching waits until they stop."""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.importing.run import Importer, Result
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.eviction.playing import playing_now
from mediaman.domain.library.activity.sources import PlexSession
from tests.helpers.factories import insert_media_item

START = datetime.fromisoformat("2026-01-01T12:00:00+00:00")
NOW = START.isoformat()
PACK = "Example.Show.S01.1080p.WEB-DL.x264-GRP"
JOB = DownloadJob(
    client_id="1", tracking_id="trk-1", name="job", status=JobStatus.COMPLETED,
    category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True,
)  # fmt: skip


class _Home:
    """A show of two episodes with a file each, a pack of better ones, and who watches what."""

    def __init__(self, conn, tmp_path):
        self.conn, self.now, self.reads = conn, START, 0
        self.watched: list[str] = []
        self.plex_answers = True
        root = tmp_path / "tv"
        self.job = root / ".mediaman-incoming" / "mm-tv" / PACK
        self.job.mkdir(parents=True)
        self.season = root / "Example Show" / "Season 1"
        self.season.mkdir(parents=True)
        root_id = store.add_root_folder(conn, "tv", str(root), NOW)
        self.series = store.add_series(
            conn, tmdb_id=1, title="Example Show", now=NOW, root_folder_id=root_id,
            path="Example Show",
        )  # fmt: skip
        self.eps = [store.add_episode(conn, self.series, 1, n) for n in (1, 2)]
        for n, ep in enumerate(self.eps, 1):
            self.old(n).write_bytes(b"old video")
            store.add_episode_file(conn, [ep], f"Season 1/old {n}.mkv", NOW)
            (self.job / f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-GRP.mkv").write_bytes(b"new")
        insert_media_item(
            conn, id="s1", media_type="tv_season", season_number=1, show_rating_key="show",
            file_path="/elsewhere/Example Show/Season 1", plex_library_id=1,
        )  # fmt: skip
        listed = [{"key": f"e{n}", "number": n, "path": f"/elsewhere/{n}.mkv"} for n in (1, 2)]
        conn.execute("UPDATE media_items SET tmdb_id = 1, episode_keys = ?", (json.dumps(listed),))
        conn.commit()
        self.grab = state.begin_grab(
            conn, tracking_id="trk-1", kind="tv", title_id=self.series, release_title=PACK,
            origin="press", now=NOW, episode_ids=self.eps,
        )  # fmt: skip
        state.set_grab_state(conn, self.grab, "completed", NOW)

    def old(self, n):
        return self.season / f"old {n}.mkv"

    def new(self, n):
        return [p for p in self.season.iterdir() if p.read_bytes() == b"new" and f"E0{n}" in p.name]

    def later(self, **kw):
        self.now += timedelta(**kw)

    def _sessions(self):
        if not self.plex_answers:
            raise OSError("no answer")
        return [
            PlexSession("mia", "A TV", "tv", "", False, True, 0.0, key, "s1", "show")
            for key in self.watched
        ]

    def _read(self, _path):
        self.reads += 1
        return 3000.0

    def importer(self, **kw):
        return Importer(
            lambda: self.conn, clock=lambda: self.now.isoformat(), read=self._read,
            playing=lambda conn: playing_now(conn, self._sessions), **kw,
        )  # fmt: skip

    def state(self):
        return state.get_grab(self.conn, self.grab)["state"]


@pytest.fixture
def home(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    return _Home(conn, tmp_path)


def test_a_better_copy_waits_while_its_episode_is_watched_and_goes_in_once_they_stop(home):
    importer = home.importer()
    home.later(hours=1)
    home.watched = ["e1"]

    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    # The other episode of the pack does not wait for it.
    assert home.old(1).exists() and not home.new(1)
    assert home.new(2) and not home.old(2).exists()
    # Neither a fault nor a failed try, and what it is for is not free to be fetched again.
    assert home.state() == "importing"
    assert home.conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0
    active = "SELECT COUNT(*) FROM engine_grab_items WHERE active = 1"
    assert home.conn.execute(active).fetchone()[0] == 2
    read = home.reads
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.reads == read

    home.watched = []
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert home.new(1) and not home.old(1).exists()
    assert home.state() == "imported"


def test_after_a_restart_it_waits_on_and_first_for_what_the_restart_cut_off_to_come_back(home):
    before = home.importer()
    home.later(hours=1)
    home.watched = ["e1"]
    before.import_job(JOB, str(home.job))

    home.watched = []
    after = home.importer()
    assert after.unfinished() == [(home.grab, "trk-1")]
    assert after.resume(home.grab).result is Result.WATCHED
    home.watched = ["e1"]
    home.later(minutes=10)
    assert after.import_job(JOB, str(home.job)).result is Result.WATCHED
    home.watched = []
    assert after.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert home.new(1) and not home.old(1).exists()


def test_nothing_is_replaced_for_hours_while_plex_cannot_say_what_plays_but_not_for_ever(home):
    importer = home.importer()
    home.later(hours=1)
    home.plex_answers = False
    # The second episode has no file to lose.
    home.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE id = ?", (home.eps[1],))
    home.conn.commit()

    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.new(2) and not home.new(1)
    home.later(hours=5)
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    home.later(hours=2)
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert home.new(1)


def test_an_eviction_stops_an_import_that_waits_for_someone_to_stop(home):
    importer = home.importer()
    home.later(hours=1)
    home.watched = ["e1", "e2"]
    importer.import_job(JOB, str(home.job))
    wanted.mark_evicted(home.conn, "series", home.series, 1, NOW)

    assert importer.import_job(JOB, str(home.job)).result is Result.STOPPED
    assert home.state() == "cancelled" and not home.new(1)


def test_an_old_file_someone_began_to_watch_as_it_was_replaced_is_deleted_after_they_stop(home):
    begins = iter([["e1"], ["e1"]])
    # Between the check and the delete.
    importer = home.importer(request_scan=lambda _: setattr(home, "watched", next(begins, [])))
    home.later(hours=1)
    assert importer.import_job(JOB, str(home.job)).old_files_waiting
    assert home.new(1) and home.old(1).exists()

    home.watched = []
    assert importer.import_job(JOB, "").result is Result.IMPORTED
    assert not home.old(1).exists()


def test_a_file_a_crash_caught_half_replaced_does_not_wait_with_nothing_at_its_name(home):
    first = home.importer()
    home.later(hours=1)
    first.import_job(JOB, str(home.job))
    [name] = home.new(1)
    again = state.begin_grab(
        home.conn, tracking_id="trk-2", kind="tv", title_id=home.series, release_title=PACK,
        origin="press", now=NOW, episode_ids=home.eps[:1],
    )  # fmt: skip
    state.set_grab_state(home.conn, again, "completed", NOW)
    (home.job / name.name).write_bytes(b"newer")

    def dies(_src, dest, *, aside, **_kw):
        os.rename(dest, aside)
        raise KeyboardInterrupt

    job = dataclasses.replace(JOB, tracking_id="trk-2")
    importer = home.importer(move=dies)
    home.later(hours=1)
    with pytest.raises(KeyboardInterrupt):
        importer.import_job(job, str(home.job))
    home.watched = ["e1"]

    home.importer().resume(again)

    assert name.read_bytes() == b"newer"
