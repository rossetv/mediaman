"""An import that would replace a file someone is watching waits until they stop."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
from datetime import datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.run import (
    ROOT_MARKER,
    Importer,
    Result,
    not_placed_reason,
)
from mediaman.domain.engine.importing.transfer import Failed, Failure, transfer
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live import actions, reads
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
        #: Plex's keys of the episodes that play, and whole sessions.
        self.watched: list[str] = []
        self.sessions: list[PlexSession] = []
        self.plex_answers, self.asked = True, 0
        #: What mediaman's own players play.
        self.own: set[str] = set()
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
        self.asked += 1
        if not self.plex_answers:
            raise OSError("no answer")
        return [
            PlexSession("mia", "A TV", "tv", "", False, True, 0.0, key, "s1", "show")
            for key in self.watched
        ] + self.sessions

    def playing_keys(self):
        return self.own

    def _read(self, _path):
        self.reads += 1
        return 3000.0

    def importer(self, **kw):
        return Importer(
            lambda: self.conn, clock=lambda: self.now.isoformat(), read=self._read,
            playing=lambda conn: playing_now(conn, self._sessions, players=self), **kw,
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

    home.later(minutes=1)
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
    home.later(minutes=1)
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


def test_an_old_file_someone_began_to_watch_as_it_was_replaced_is_asked_about_until_they_stop(
    home,
):
    def begins(_folder):
        home.later(minutes=1)
        home.watched = ["e1"]

    # Between the check and the delete.
    importer = home.importer(request_scan=begins)
    home.later(hours=1)
    # Asked again like one that waits to go in: so its space is still counted on.
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.new(1) and home.old(1).exists() and home.state() == "importing"

    home.later(minutes=1)
    home.watched = []
    importer._request_scan = None
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert not home.old(1).exists()


def _session(**kw):
    kw = {"media": "episode", "name": "Example Show", "season": 1, "number": 1, **kw}
    return PlexSession("mia", "A TV", "tv", "", False, True, 0.0, "unlisted", **kw)


@pytest.mark.parametrize(
    ("plays", "waits"),
    [
        ({}, True),
        ({"path": "/elsewhere/tv/old 1.mkv", "name": "Beispiel"}, True),
        ({"path": "/elsewhere/tv/another.mkv"}, False),
        ({"name": "Another Show"}, False),
        ({"season": 2}, False),
        ({"media": "movie"}, False),
        ({"media": "track", "name": ""}, False),
    ],
    ids=[
        "the episode by its place",
        "its file",
        "another file",
        "another show",
        "another season",
        "a film",
        "a song",
    ],
)
def test_what_plays_before_the_library_lists_it_holds_only_what_it_may_be(home, plays, waits):
    importer = home.importer()
    home.later(hours=1)
    home.sessions = [_session(**plays)]

    importer.import_job(JOB, str(home.job))

    assert home.old(1).exists() is waits
    assert not home.old(2).exists()


@pytest.mark.parametrize("player", ["Plex", "mediaman's own"])
def test_an_episode_plex_has_under_no_id_is_known_by_its_files_name(home, player):
    importer = home.importer()
    home.later(hours=1)
    listed = [{"key": "e1", "number": 1, "path": "/elsewhere/tv/old 1.mkv"}]
    home.conn.execute(
        "UPDATE media_items SET tmdb_id = NULL, episode_keys = ?", (json.dumps(listed),)
    )
    home.conn.commit()
    if player == "Plex":
        home.sessions = [
            dataclasses.replace(_session(path="/elsewhere/tv/old 1.mkv"), rating_key="e1")
        ]
    else:
        home.own = {"e1"}

    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.old(1).exists() and not home.old(2).exists()


def test_a_copy_in_place_as_mediaman_stopped_is_taken_in_and_never_left_behind(home):
    def copies(src, dest, **_kw):
        shutil.copy(src, dest)
        raise KeyboardInterrupt

    importer = home.importer(move=copies)
    home.later(hours=1)
    with pytest.raises(KeyboardInterrupt):
        importer.import_job(JOB, str(home.job))
    home.watched = ["e1", "e2"]

    importer = home.importer()
    home.later(hours=1)
    assert importer.resume(home.grab).result is Result.WATCHED

    # Its file is the title's now, so a stop leaves nothing behind that nothing knows of.
    [placed] = home.new(1)
    file = store.get_episode_file(home.conn, store.get_episode(home.conn, home.eps[0])["file_id"])
    assert file["relative_path"].endswith(placed.name) and home.old(1).exists()
    assert not state.import_waits(home.conn, home.grab)


def test_a_copy_in_place_on_a_disk_that_is_away_is_not_stopped_unseen_and_goes_on_once_it_is_back(
    home, tmp_path
):
    def copies(src, dest, **_kw):
        shutil.copy(src, dest)
        raise KeyboardInterrupt

    importer = home.importer(move=copies)
    home.later(hours=1)
    with pytest.raises(KeyboardInterrupt):
        importer.import_job(JOB, str(home.job))
    root, away = home.season.parents[1], tmp_path / "away"
    away.mkdir()
    for name in (home.season.parent.name, ROOT_MARKER):
        (root / name).rename(away / name)
    home.watched = ["e1", "e2"]

    importer = home.importer()
    home.later(hours=1)
    importer.resume(home.grab)

    steps = "SELECT step FROM engine_import_steps ORDER BY id"
    assert home.conn.execute(steps).fetchone()[0] == "transferring"
    assert not state.import_waits(home.conn, home.grab)

    for name in (home.season.parent.name, ROOT_MARKER):
        (away / name).rename(root / name)
    home.watched = []
    home.later(minutes=1)
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert len(home.new(1)) == 1 and home.new(2) and not home.old(1).exists()


def test_the_hours_of_a_wait_end_with_the_download_being_held(home):
    importer = home.importer()
    home.later(hours=1)
    home.plex_answers = False
    importer.import_job(JOB, str(home.job))
    assert state.doubted_since(home.conn, home.grab)

    state.set_grab_state(home.conn, home.grab, "held", NOW, error="full", our_fault=True)

    assert state.doubted_since(home.conn, home.grab) is None


def test_one_left_paused_for_hours_no_longer_counts_as_watching(home, caplog):
    importer = home.importer()
    home.later(hours=1)
    home.sessions = [dataclasses.replace(_session(), rating_key="e1", paused=True)]
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    home.later(hours=5)
    # Played again: the hours count from when it is paused next.
    home.watched = ["e1"]
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    home.watched = []
    for hours, result in ((1, Result.WATCHED), (5, Result.WATCHED), (2, Result.IMPORTED)):
        home.later(hours=hours)
        assert importer.import_job(JOB, str(home.job)).result is result
    said = [r.getMessage() for r in caplog.records if "is replaced though" in r.getMessage()]
    assert len(said) == 1


def test_the_hours_plex_may_be_silent_go_on_through_a_restart_and_start_anew_with_each_wait(home):
    importer = home.importer()
    home.later(hours=1)
    home.plex_answers = False
    importer.import_job(JOB, str(home.job))
    home.later(hours=5)
    importer = home.importer()
    assert importer.resume(home.grab).result is Result.WATCHED
    home.later(hours=2)
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED

    # Days later, one answer that does not come is a wait of its own.
    home.later(days=3)
    again = state.begin_grab(
        home.conn, tracking_id="trk-2", kind="tv", title_id=home.series, release_title=PACK,
        origin="press", now=NOW, episode_ids=home.eps[:1],
    )  # fmt: skip
    state.set_grab_state(home.conn, again, "completed", NOW)
    (home.job / "Example.Show.S01E01.1080p.WEB-DL.x264-GRP.mkv").write_bytes(b"newer")
    job = dataclasses.replace(JOB, tracking_id="trk-2")
    assert importer.import_job(job, str(home.job)).result is Result.WATCHED


def test_an_episode_that_failed_is_tried_again_while_another_of_its_pack_is_watched(home):
    full = [True]

    def move(src, dest, **kw):
        return Failed(Failure.NO_ROOM, "full") if full[0] else transfer(src, dest, **kw)

    importer = home.importer(move=move)
    home.later(hours=1)
    home.watched = ["e1"]
    for _ in range(3):
        assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    steps = "SELECT COUNT(*) FROM engine_import_steps"
    assert not home.new(2) and home.conn.execute(steps).fetchone()[0] == 2

    full[0] = False
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.new(2) and not home.new(1)


@pytest.mark.parametrize("answers", [True, False])
def test_plex_is_asked_once_for_all_the_files_of_a_download(home, answers):
    importer = home.importer()
    home.later(hours=1)
    home.watched, home.plex_answers = ["e1", "e2"], answers
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.asked == 1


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


def _stopped_with_the_disk_away(home, tmp_path, grab):
    """mediaman starts again without the library's disk, a person stops the download, and the disk
    comes back. The new process's importer."""
    root, away = home.season.parents[1], tmp_path / "away"
    away.mkdir()
    for name in (home.season.parent.name, ROOT_MARKER):
        (root / name).rename(away / name)
    importer = home.importer()
    home.later(hours=1)
    assert importer.resume(grab).result is Result.HELD
    left = actions._stop_grabs(
        home.conn, [grab], NOW, "stopped", client=None, mapper=PathMapper([])
    )
    assert left == [] and state.get_grab(home.conn, grab)["state"] == "cancelled"
    for name in (home.season.parent.name, ROOT_MARKER):
        (away / name).rename(root / name)
    return importer


def _stopped_in_its_copy(home, tmp_path):
    """The pack's first file is in place as mediaman stops; it starts again with the library's
    disk away, a person stops the download, and the disk comes back. The new process's importer."""

    def copies(src, dest, **_kw):
        shutil.copy(src, dest)
        raise KeyboardInterrupt

    importer = home.importer(move=copies)
    home.later(hours=1)
    with pytest.raises(KeyboardInterrupt):
        importer.import_job(JOB, str(home.job))
    return _stopped_with_the_disk_away(home, tmp_path, home.grab)


def _fetched_again(home, importer):
    """The same release comes in once more, as another download in a folder of its own."""
    folder = home.job.with_name("again")
    folder.mkdir()
    for n in (1, 2):
        (folder / f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-GRP.mkv").write_bytes(b"new")
    grab = state.begin_grab(
        home.conn, tracking_id="trk-2", kind="tv", title_id=home.series, release_title=PACK,
        origin="press", now=NOW, episode_ids=home.eps,
    )  # fmt: skip
    state.set_grab_state(home.conn, grab, "completed", NOW)
    job = dataclasses.replace(JOB, tracking_id="trk-2")
    assert importer.import_job(job, str(folder)).result is Result.IMPORTED


def test_a_copy_stopped_with_its_file_in_place_leaves_nothing_behind_and_keeps_the_old_file(
    home, tmp_path
):
    importer = _stopped_in_its_copy(home, tmp_path)
    assert home.new(1)
    assert importer.import_job(JOB, "").result is Result.STOPPED
    assert not home.new(1) and home.old(1).exists()


@pytest.mark.parametrize("left", ["the download", "nothing"])
def test_the_tidy_after_a_stop_takes_no_file_a_later_download_brought_in(home, tmp_path, left):
    importer = _stopped_in_its_copy(home, tmp_path)
    _fetched_again(home, importer)
    if left == "nothing":
        for file in home.job.iterdir():
            file.unlink()

    assert importer.import_job(JOB, "").result is Result.STOPPED

    assert len(home.new(1)) == len(home.new(2)) == 1


def test_the_tidy_after_a_stop_takes_no_other_file_put_at_its_place(home, tmp_path):
    importer = _stopped_in_its_copy(home, tmp_path)
    [placed] = home.new(1)
    placed.write_bytes(b"a file of somebody else")
    for file in home.job.iterdir():
        file.unlink()

    assert importer.import_job(JOB, "").result is Result.STOPPED

    assert placed.read_bytes() == b"a file of somebody else"


def test_a_stopped_import_moves_nothing_any_more(home, tmp_path):
    _stopped_in_its_copy(home, tmp_path)
    moved = []
    importer = home.importer(move=lambda *a, **_kw: moved.append(a))
    assert importer.import_job(JOB, "").result is Result.STOPPED
    assert moved == []


@pytest.mark.parametrize("reached", ["transferring", "verified"])
@pytest.mark.parametrize("download", ["there", "gone", "gone, its size never saved"])
def test_a_stop_gives_the_old_file_of_the_same_name_its_name_back(
    home, tmp_path, monkeypatch, reached, download
):
    first = home.importer()
    home.later(hours=1)
    first.import_job(JOB, str(home.job))
    [name] = home.new(1)
    files = {p.name for p in home.season.iterdir()}
    grab = state.begin_grab(
        home.conn, tracking_id="trk-2", kind="tv", title_id=home.series, release_title=PACK,
        origin="press", now=NOW, episode_ids=home.eps[:1],
    )  # fmt: skip
    state.set_grab_state(home.conn, grab, "completed", NOW)
    job = dataclasses.replace(JOB, tracking_id="trk-2")
    (home.job / name.name).write_bytes(b"newer")

    def dies(*args, **kw):
        if reached == "transferring":
            transfer(*args, **kw)
        raise KeyboardInterrupt

    importer = home.importer()
    monkeypatch.setattr(importer, "_move" if reached == "transferring" else "_record", dies)
    home.later(hours=1)
    with pytest.raises(KeyboardInterrupt):
        importer.import_job(job, str(home.job))
    assert name.read_bytes() == b"newer"
    importer = _stopped_with_the_disk_away(home, tmp_path, grab)
    if download != "there":
        shutil.rmtree(home.job)
    if "never saved" in download:
        home.conn.execute("UPDATE engine_import_steps SET size_bytes = NULL")
        home.conn.commit()

    assert importer.import_job(job, "").result is Result.STOPPED

    open_step = (grab, "trk-2") in importer.unfinished()
    if "never saved" in download:
        # Nothing shows it to be the import's own: it stays, and is looked at again.
        assert name.read_bytes() == b"newer" and open_step
    else:
        assert name.read_bytes() == b"new" and not open_step
        assert {p.name for p in home.season.iterdir()} == files


# --- a copy kept in doubt that an admin says is the title's ---------------------------------------


def _kept(home):
    """The pack was kept as it may be another show's."""
    state.set_grab_state(home.conn, home.grab, "importing", NOW)
    state.set_grab_state(home.conn, home.grab, "failed", NOW, our_fault=False)
    why = not_placed_reason(3, "its name could also mean another show")
    usable = json.dumps({"file": PACK, "videos": 2, "bytes": 6})
    assert state.hold_failed_grab(
        home.conn, home.grab, NOW, error=why, in_doubt=True, kept_file=usable
    )


def _asked(home):
    return reads.kept_copy(home.conn, state.get_grab(home.conn, home.grab))


def _use(home):
    """An admin says that it is the show's, told of the files it takes the place of."""
    actions.use_kept(
        home.conn, "on", "trk-1", replace=_asked(home).replaces, now=home.now, client=None,
        mapper=PathMapper([]),
    )  # fmt: skip


def _another_file(home, n):
    """A file comes in for episode *n* from elsewhere."""
    (home.season / f"came {n}.mkv").write_bytes(b"came")
    return store.add_episode_file(home.conn, [home.eps[n - 1]], f"Season 1/came {n}.mkv", NOW)


def test_a_copy_an_admin_said_to_use_waits_for_who_watches_the_old_file_and_then_goes_in(home):
    _kept(home)
    _use(home)
    importer = home.importer()
    home.later(hours=1)
    home.watched = ["e1", "e2"]

    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert home.old(1).exists() and _asked(home) is None

    home.later(minutes=1)
    home.watched = []
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert home.new(1) and not home.old(1).exists()


def test_a_file_that_comes_while_the_copy_said_to_be_used_waits_stays_and_it_is_asked_again(home):
    _kept(home)
    _use(home)
    importer = home.importer()
    home.later(hours=1)
    home.watched = ["e1", "e2"]
    importer.import_job(JOB, str(home.job))
    came = _another_file(home, 1)

    home.later(minutes=1)
    home.watched = []
    assert importer.import_job(JOB, str(home.job)).result is Result.HELD

    assert (home.season / "came 1.mkv").exists() and not home.new(1)
    assert came in _asked(home).replaces
    _use(home)
    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert home.new(1) and not (home.season / "came 1.mkv").exists()


def test_the_yes_that_answers_for_what_came_meanwhile_is_not_asked_for_again(home):
    """The plan of an episode still watched names the file it had when the plan was written."""
    _kept(home)
    _use(home)
    importer = home.importer()
    home.later(hours=1)
    home.watched = ["e1", "e2"]
    importer.import_job(JOB, str(home.job))
    for n in (1, 2):
        _another_file(home, n)
    home.later(minutes=1)
    home.watched = ["e1"]
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert importer.import_job(JOB, str(home.job)).result is Result.HELD

    _use(home)
    home.later(minutes=1)
    home.watched = []

    assert importer.import_job(JOB, str(home.job)).result is Result.IMPORTED
    assert home.new(1) and home.new(2)


@pytest.mark.parametrize("picked", [True, False])
def test_the_question_names_a_picked_copy_that_a_yes_would_stop(home, picked):
    """It is downloaded, and waits only for who watches the old file."""
    _kept(home)
    other = state.begin_grab(
        home.conn, tracking_id="trk-2", kind="tv", title_id=home.series, release_title="Better",
        origin="upgrade", now=NOW, episode_ids=home.eps,
    )  # fmt: skip
    home.conn.execute("UPDATE engine_grabs SET picked = ? WHERE id = ?", (picked, other))
    home.conn.commit()
    state.set_grab_state(home.conn, other, "completed", NOW)
    home.later(hours=1)
    home.watched = ["e1", "e2"]
    job = dataclasses.replace(JOB, tracking_id="trk-2")
    assert home.importer().import_job(job, str(home.job)).result is Result.WATCHED

    assert _asked(home).stops_pick is picked

    _use(home)
    assert state.get_grab(home.conn, other)["state"] == "cancelled"


def test_asking_again_drops_only_the_plans_of_files_not_yet_touched(home):
    """What is in or half way in stays, and so does an old file still to go once its new one is."""
    for source, target, step in (
        ("in", "/x/in", "recorded"),
        ("in", None, "planned"),
        ("moving", "/x/moving", "transferring"),
        ("waiting", "/x/waiting", "planned"),
    ):
        made = state.begin_import_step(home.conn, home.grab, source, NOW, target_path=target)
        home.conn.execute("UPDATE engine_import_steps SET step = ? WHERE id = ?", (step, made))
        home.conn.commit()

    state.ask_again(home.conn, home.grab, NOW)

    steps = home.conn.execute("SELECT step FROM engine_import_steps ORDER BY id")
    assert [row[0] for row in steps] == ["recorded", "planned", "transferring", "failed"]


def test_the_hours_of_a_doubt_begin_anew_with_what_an_admin_says_again(home):
    _kept(home)
    _use(home)
    importer = home.importer()
    home.later(hours=1)
    home.plex_answers = False
    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    _another_file(home, 1)
    home.later(hours=7)
    assert importer.import_job(JOB, str(home.job)).result is Result.HELD

    _use(home)

    assert importer.import_job(JOB, str(home.job)).result is Result.WATCHED
    assert (home.season / "came 1.mkv").exists()


def test_a_copy_said_to_be_used_stops_another_that_only_waits_for_who_watches(home):
    _kept(home)
    other = state.begin_grab(
        home.conn, tracking_id="trk-2", kind="tv", title_id=home.series, release_title="Better",
        origin="backlog", now=NOW, episode_ids=home.eps,
    )  # fmt: skip
    state.set_grab_state(home.conn, other, "completed", NOW)
    importer = home.importer()
    home.later(hours=1)
    home.watched = ["e1", "e2"]
    job = dataclasses.replace(JOB, tracking_id="trk-2")
    assert importer.import_job(job, str(home.job)).result is Result.WATCHED

    _use(home)

    assert state.get_grab(home.conn, other)["state"] == "cancelled"
    active = "SELECT DISTINCT grab_id FROM engine_grab_items WHERE active = 1"
    assert [row[0] for row in home.conn.execute(active)] == [home.grab]
