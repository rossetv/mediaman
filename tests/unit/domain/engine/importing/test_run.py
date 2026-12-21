"""The import run: place, record, then remove what was replaced, and resume after a crash."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.importing.run import Importer, Result, stop_for_eviction
from mediaman.domain.engine.importing.transfer import Failed, Failure, transfer
from mediaman.domain.engine.library import store, wanted
from mediaman.platform.storage import TrackedFilesResult, delete_tracked_files

NOW = "2026-01-01T12:00:00+00:00"
RELEASE = "Example.Show.S01E01.1080p.WEB-DL.x264-GRP"


class _Crash(Exception):
    pass


@pytest.fixture(autouse=True)
def _delete_roots(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))


@pytest.fixture
def lib(tmp_path):
    """A tv root whose incoming folder holds one finished job."""
    root = tmp_path / "tv"
    job = root / ".mediaman-incoming" / "mm-tv" / "Example.Show.S01E01"
    job.mkdir(parents=True)
    (root / "Other Show").mkdir()
    return root, job


@pytest.fixture
def show(conn, lib):
    root, _ = lib
    root_id = store.add_root_folder(conn, "tv", str(root), NOW)
    series = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, root_folder_id=root_id, path="Example Show"
    )
    eps = [store.add_episode(conn, series, 1, n, title=f"Part {n}") for n in (1, 2)]
    return series, eps


def _job(tracking="trk-1"):
    return DownloadJob(
        client_id="1", tracking_id=tracking, name="job", status=JobStatus.COMPLETED,
        category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip


def _grab(conn, episodes=(), movie=None, release=RELEASE, tracking="trk-1", title=None, **kw):
    kind = "movie" if movie is not None else "tv"
    if title is None:
        title = movie if movie is not None else store.get_episode(conn, episodes[0])["series_id"]
    gid = state.begin_grab(
        conn, tracking_id=tracking, kind=kind, title_id=title, release_title=release,
        origin="press", now=NOW, episode_ids=episodes, movie_id=movie, **kw,
    )  # fmt: skip
    state.set_grab_state(conn, gid, "completed", NOW)
    return gid


def _video(path: Path, body: bytes = b"new video") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def _importer(conn, **kw):
    kw.setdefault("read", lambda _p: 3000.0)
    return Importer(lambda: conn, clock=lambda: NOW, **kw)


def _old_file(conn, root, eps, relative, body=b"old video"):
    """An episode file already in the library, current for *eps*."""
    _video(root / "Example Show" / relative, body)
    return store.add_episode_file(conn, eps, relative, NOW, quality_name="HDTV-720p")


def _steps(conn, gid):
    return [r["step"] for r in conn.execute(
        "SELECT step FROM engine_import_steps WHERE grab_id = ? ORDER BY id", (gid,))]  # fmt: skip


def _current(conn, ep):
    fid = store.get_episode(conn, ep)["file_id"]
    return None if fid is None else store.get_episode_file(conn, fid)


def test_a_new_episode_is_moved_into_the_library_and_recorded_with_its_quality_and_size(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and result.folder_removable
    row = _current(conn, eps[0])
    assert row["quality_name"] == "WEBDL-1080p" and row["size_bytes"] == 100
    placed = root / "Example Show" / row["relative_path"]
    assert placed.read_bytes() == b"x" * 100
    assert not (job / f"{RELEASE}.mkv").exists()
    assert state.get_grab(conn, gid)["state"] == "imported"
    assert _steps(conn, gid) == ["done"]


def test_an_upgrade_deletes_the_old_file_only_after_the_new_one_is_recorded(conn, lib, show):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    seen = []

    def delete(files, **kw):
        seen.append((_steps(conn, gid), _current(conn, eps[0])["id"] != old))
        return delete_tracked_files(files, **kw)

    result = _importer(conn, delete=delete).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert seen == [(["recorded"], True)]
    assert not (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert store.get_episode_file(conn, old) is None
    assert (root / "Example Show" / _current(conn, eps[0])["relative_path"]).exists()


def test_a_new_file_of_the_same_name_replaces_the_old_one_without_deleting_it_first(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    first = _importer(conn)
    _grab(conn, [eps[0]], tracking="trk-0")
    assert first.import_job(_job("trk-0"), str(job)).result is Result.IMPORTED
    old = _current(conn, eps[0])
    _video(job / f"{RELEASE}.mkv", b"better video")
    _grab(conn, [eps[0]], tracking="trk-1")
    assert first.import_job(_job("trk-1"), str(job)).result is Result.IMPORTED
    new = _current(conn, eps[0])
    assert new["relative_path"] == old["relative_path"] and new["id"] != old["id"]
    folder = root / "Example Show" / "Season 1"
    assert (folder / Path(new["relative_path"]).name).read_bytes() == b"better video"
    assert [p.name for p in folder.iterdir()] == [Path(new["relative_path"]).name]
    assert store.get_episode_file(conn, old["id"]) is None


def test_a_failed_transfer_puts_the_old_file_of_the_same_name_back(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]], tracking="trk-0")
    _importer(conn).import_job(_job("trk-0"), str(job))
    old = _current(conn, eps[0])
    placed = root / "Example Show" / old["relative_path"]
    _video(job / f"{RELEASE}.mkv", b"better video")
    gid = _grab(conn, [eps[0]], tracking="trk-1")
    full = _importer(conn, move=lambda *_a, **_k: Failed(Failure.NO_ROOM, "full"))
    result = full.import_job(_job("trk-1"), str(job))
    assert result.result is Result.HELD
    assert placed.read_bytes() == b"new video"
    assert [p.name for p in placed.parent.iterdir()] == [placed.name]
    assert _current(conn, eps[0])["id"] == old["id"]
    assert state.get_grab(conn, gid)["state"] == "held"
    assert state.get_grab(conn, gid)["our_fault"] == 1


def test_an_old_file_that_still_holds_an_episode_not_replaced_is_kept(conn, lib, show):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, eps, "Season 1/both.mkv")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert (root / "Example Show" / "Season 1" / "both.mkv").exists()
    assert _current(conn, eps[1])["id"] == old
    assert store.get_episode_file(conn, old) is not None


def test_an_old_file_whose_folder_looks_unmounted_is_kept_and_its_step_waits(conn, lib, show):
    root, job = lib
    _, eps = show
    (root / "Example Show" / "Mount").mkdir(parents=True)
    old = store.add_episode_file(conn, [eps[0]], "Mount/Season 1/old.mkv", NOW)
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and result.old_files_waiting
    assert _steps(conn, gid) == ["recorded"]
    assert store.get_episode_file(conn, old) is not None


def test_a_failed_delete_waits_and_a_resume_finishes_it(conn, lib, show):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def fails(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    _importer(conn, delete=fails).import_job(_job(), str(job))
    assert _steps(conn, gid) == ["recorded"]
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    _importer(conn).resume(gid)
    assert _steps(conn, gid) == ["done"]
    assert not (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert store.get_episode_file(conn, old) is None


def test_a_crash_right_after_the_rename_resumes_without_losing_the_file(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def rename_then_crash(src, dest, **kw):
        transfer(src, dest, **kw)
        raise _Crash

    with pytest.raises(_Crash):
        _importer(conn, move=rename_then_crash).import_job(_job(), str(job))
    assert _steps(conn, gid) == ["transferring"]
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    row = _current(conn, eps[0])
    assert (root / "Example Show" / row["relative_path"]).read_bytes() == b"new video"
    assert _steps(conn, gid) == ["done"]


def test_an_evicted_season_is_not_imported_and_its_grab_is_cancelled(conn, lib, show):
    _, job = lib
    series, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    wanted.mark_evicted(conn, "series", series, 1, NOW)
    moved = []
    result = _importer(conn, move=lambda *a, **_k: moved.append(a)).import_job(_job(), str(job))
    assert result.result is Result.STOPPED and moved == []
    assert (job / f"{RELEASE}.mkv").exists()
    assert state.get_grab(conn, gid)["state"] == "cancelled"
    assert conn.execute("SELECT COUNT(*) FROM engine_episode_files").fetchone()[0] == 0


def test_an_eviction_after_the_file_is_placed_puts_it_back_and_records_nothing(conn, lib, show):
    root, job = lib
    series, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def place_then_evict(src, dest, **kw):
        outcome = transfer(src, dest, **kw)
        wanted.mark_evicted(conn, "series", series, 1, NOW)
        return outcome

    result = _importer(conn, move=place_then_evict).import_job(_job(), str(job))
    assert result.result is Result.STOPPED
    assert (job / f"{RELEASE}.mkv").read_bytes() == b"new video"
    assert sorted(p.name for p in (root / "Example Show" / "Season 1").iterdir()) == ["old.mkv"]
    assert store.get_episode_file(conn, old) is not None
    assert _steps(conn, gid) == ["failed"]
    assert state.get_grab(conn, gid)["state"] == "cancelled"


def test_a_multi_episode_file_replaces_both_old_files(conn, lib, show):
    root, job = lib
    _, eps = show
    olds = [_old_file(conn, root, [e], f"Season 1/old{n}.mkv") for n, e in enumerate(eps)]
    release = "Example.Show.S01E01E02.1080p.WEB-DL.x264-GRP"
    _video(job / f"{release}.mkv")
    gid = _grab(conn, eps, release=release)
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    new = _current(conn, eps[0])
    assert _current(conn, eps[1])["id"] == new["id"]
    assert [p.name for p in (root / "Example Show" / "Season 1").iterdir()] == [
        Path(new["relative_path"]).name
    ]
    assert [store.get_episode_file(conn, o) for o in olds] == [None, None]
    assert _steps(conn, gid) == ["done", "done"]


def test_a_download_with_no_video_fails_its_grab(conn, lib, show):
    _, job = lib
    _, eps = show
    (job / "readme.txt").write_text("nothing here")
    gid = _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.FAILED
    assert state.get_grab(conn, gid)["state"] == "failed"


def test_unreadable_runtimes_hold_the_grab_as_our_fault(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: None).import_job(_job(), str(job))
    assert result.result is Result.HELD
    assert state.get_grab(conn, gid)["state"] == "held"
    assert (job / f"{RELEASE}.mkv").exists()


def test_a_root_holding_only_mediamans_own_folders_counts_as_not_mounted(conn, lib, show):
    root, job = lib
    _, eps = show
    (root / "Other Show").rmdir()
    (root / ".mediaman-swap").mkdir()
    (root / ".mediaman-part-a1b2c3").write_bytes(b"x")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.HELD
    assert state.get_grab(conn, gid)["state"] == "held"
    assert (job / f"{RELEASE}.mkv").exists()


def test_a_title_with_no_root_folder_holds_the_grab_and_moves_nothing(conn, lib):
    _, job = lib
    series = store.add_series(conn, tmdb_id=5, title="Rootless Show", now=NOW)
    ep = store.add_episode(conn, series, 1, 1)
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [ep])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.HELD
    assert state.get_grab(conn, gid)["state"] == "held"
    assert (job / f"{RELEASE}.mkv").exists()
    assert _steps(conn, gid) == []


def test_a_movie_takes_its_librarys_root_folder_and_gets_its_folder(conn, tmp_path):
    root = tmp_path / "movies"
    job = root / ".mediaman-incoming" / "mm-movies" / "job"
    (root / "Other Film (2001)").mkdir(parents=True)
    release = "Example.Film.2020.2160p.BluRay.x265-GRP"
    _video(job / f"{release}.mkv", b"film")
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, root_folder_id)"
        " VALUES ('7', 'movie', ?)",
        (root_id,),
    )
    conn.commit()
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=NOW,
                            plex_library_id="7")  # fmt: skip
    _grab(conn, movie=movie, release=release)
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    folder = store.get_title_path(conn, "movie", movie)
    row = store.get_movie_file(conn, store.get_movie(conn, movie)["file_id"])
    assert row["quality_name"] == "Bluray-2160p"
    assert (Path(folder) / row["relative_path"]).read_bytes() == b"film"


def test_stopping_for_an_eviction_cancels_only_the_grabs_nothing_is_working_on(conn, show):
    _, eps = show
    queued = _grab(conn, [eps[0]], tracking="a")
    importing = _grab(conn, [eps[1]], tracking="b")
    state.set_grab_state(conn, importing, "importing", NOW)
    left = stop_for_eviction(conn, [queued, importing], NOW)
    assert left == [importing]
    assert state.get_grab(conn, queued)["state"] == "cancelled"
    assert state.get_grab(conn, importing)["state"] == "importing"


@pytest.mark.parametrize("same_name", [False, True], ids=["new-name", "same-name"])
@pytest.mark.parametrize(
    "crash_after", ["transferring", "verified", "the record", "recorded", "old_removed"]
)
def test_an_upgrade_cut_short_after_any_step_resumes_to_one_file(
    conn, lib, show, monkeypatch, same_name, crash_after
):
    root, job = lib
    _, eps = show
    if same_name:
        _video(job / f"{RELEASE}.mkv", b"old video")
        _grab(conn, [eps[0]], tracking="trk-0")
        _importer(conn).import_job(_job("trk-0"), str(job))
        old_path = root / "Example Show" / _current(conn, eps[0])["relative_path"]
    else:
        _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
        old_path = root / "Example Show" / "Season 1" / "old.mkv"
    _video(job / f"{RELEASE}.mkv", b"better video")
    gid = _grab(conn, [eps[0]])
    advance, record = state.advance_import_step, store.record_episode_file

    def crash_advance(conn_, step_id, step, now, **kw):
        advance(conn_, step_id, step, now, **kw)
        if step == crash_after:
            raise _Crash

    def crash_record(*a, **kw):
        record(*a, **kw)
        raise _Crash

    monkeypatch.setattr(state, "advance_import_step", crash_advance)
    if crash_after == "the record":
        monkeypatch.setattr(store, "record_episode_file", crash_record)
    with pytest.raises(_Crash):
        _importer(conn).import_job(_job(), str(job))
    monkeypatch.setattr(state, "advance_import_step", advance)
    monkeypatch.setattr(store, "record_episode_file", record)
    olds = list(old_path.parent.glob(".mediaman-old-*")) + [p for p in [old_path] if p.exists()]
    if crash_after in ("transferring", "verified"):
        assert b"old video" in [p.read_bytes() for p in olds]
    _importer(conn).resume(gid)
    files = conn.execute("SELECT relative_path FROM engine_episode_files").fetchall()
    assert len(files) == 1
    folder = root / "Example Show" / "Season 1"
    assert [p.read_bytes() for p in folder.iterdir()] == [b"better video"]
    assert _steps(conn, gid) == ["done"]
    assert state.get_grab(conn, gid)["state"] == "imported"


def test_a_movie_cut_short_after_its_rename_does_not_take_the_smaller_file_left(conn, tmp_path):
    root = tmp_path / "movies"
    job = root / ".mediaman-incoming" / "mm-movies" / "job"
    (root / "Other Film (2001)").mkdir(parents=True)
    release = "Example.Film.2020.1080p.WEB-DL-GRP"
    _video(job / f"{release}.mkv", b"the film" * 10)
    _video(job / "other.mkv", b"short")
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=NOW,
                            root_folder_id=root_id)  # fmt: skip
    gid = _grab(conn, movie=movie, release=release)

    def rename_then_crash(src, dest, **kw):
        transfer(src, dest, **kw)
        raise _Crash

    with pytest.raises(_Crash):
        _importer(conn, move=rename_then_crash).import_job(_job(), str(job))
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    row = store.get_movie_file(conn, store.get_movie(conn, movie)["file_id"])
    placed = Path(store.get_title_path(conn, "movie", movie)) / row["relative_path"]
    assert placed.read_bytes() == b"the film" * 10
    assert _steps(conn, gid) == ["done"]


def test_the_stored_quality_is_the_one_the_grab_judged(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]], quality_name="WEBRip-1080p", quality_source="webrip")
    _importer(conn).import_job(_job(), str(job))
    row = _current(conn, eps[0])
    assert (row["quality_name"], row["quality_source"]) == ("WEBRip-1080p", "webrip")


def test_an_old_file_outside_the_configured_delete_folders_is_kept(
    conn, lib, show, tmp_path, monkeypatch
):
    root, job = lib
    _, eps = show
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and result.old_files_waiting
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert _steps(conn, gid) == ["recorded"]
    assert store.get_episode_file(conn, old) is not None


def _abort_step_insert(conn, when):
    """Make the database refuse an import step's row, as a crash at that write would."""
    conn.execute(
        "CREATE TEMP TRIGGER abort_step BEFORE INSERT ON engine_import_steps"
        f" WHEN {when} BEGIN SELECT RAISE(ABORT, 'crash'); END"
    )
    conn.commit()


def _allow_step_insert(conn):
    conn.execute("DROP TRIGGER abort_step")
    conn.commit()


def test_a_crash_while_planning_a_pack_does_not_finish_with_a_file_unplanned(conn, lib, show):
    root, job = lib
    _, eps = show
    for n in (1, 2):
        _video(job / f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-GRP.mkv", f"part {n}".encode())
    gid = _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")
    _abort_step_insert(
        conn, "(SELECT COUNT(*) FROM engine_import_steps WHERE grab_id = NEW.grab_id) >= 1"
    )
    with pytest.raises(sqlite3.IntegrityError):
        _importer(conn).import_job(_job(), str(job))
    _allow_step_insert(conn)
    resumed = _importer(conn).resume(gid)
    assert not resumed.folder_removable
    assert state.get_grab(conn, gid)["state"] != "imported"
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    placed = [root / "Example Show" / _current(conn, e)["relative_path"] for e in eps]
    assert [p.read_bytes() for p in placed] == [b"part 1", b"part 2"]


def test_a_crash_before_the_delete_only_steps_are_written_leaves_no_old_file(conn, lib, show):
    root, job = lib
    _, eps = show
    olds = [_old_file(conn, root, [e], f"Season 1/old{n}.mkv") for n, e in enumerate(eps)]
    release = "Example.Show.S01E01E02.1080p.WEB-DL.x264-GRP"
    _video(job / f"{release}.mkv")
    gid = _grab(conn, eps, release=release)
    _abort_step_insert(conn, "NEW.target_path IS NULL")
    with pytest.raises(sqlite3.IntegrityError):
        _importer(conn).import_job(_job(), str(job))
    _allow_step_insert(conn)
    _importer(conn).resume(gid)
    _importer(conn).import_job(_job(), str(job))
    new = _current(conn, eps[0])
    assert [p.name for p in (root / "Example Show" / "Season 1").iterdir()] == [
        Path(new["relative_path"]).name
    ]
    assert [store.get_episode_file(conn, o) for o in olds] == [None, None]
    assert state.get_grab(conn, gid)["state"] == "imported"


def test_a_resume_does_not_finish_a_pack_whose_other_file_failed(conn, lib, show):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    second = _video(job / "Example.Show.S01E02.1080p.WEB-DL.x264-GRP.mkv", b"part 2")
    _video(job / "Example.Show.S01E01.1080p.WEB-DL.x264-GRP.mkv", b"part 1")
    gid = _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")

    def no_room_for_the_second(src, dest, **kw):
        if src == str(second):
            return Failed(Failure.NO_ROOM, "full")
        return transfer(src, dest, **kw)

    def busy(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    first = _importer(conn, move=no_room_for_the_second, delete=busy).import_job(_job(), str(job))
    assert first.result is Result.HELD
    resumed = _importer(conn).resume(gid)
    assert resumed.result is not Result.IMPORTED and not resumed.folder_removable
    assert second.read_bytes() == b"part 2"
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert (root / "Example Show" / _current(conn, eps[1])["relative_path"]).exists()


def test_an_eviction_while_the_old_file_is_aside_deletes_it_rather_than_put_it_back(
    conn, lib, show
):
    root, job = lib
    series, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]], tracking="trk-0")
    _importer(conn).import_job(_job("trk-0"), str(job))
    _video(job / f"{RELEASE}.mkv", b"better video")
    gid = _grab(conn, [eps[0]], tracking="trk-1")

    def evict_then_place(src, dest, **kw):
        wanted.mark_evicted(conn, "series", series, 1, NOW)
        return transfer(src, dest, **kw)

    result = _importer(conn, move=evict_then_place).import_job(_job("trk-1"), str(job))
    assert result.result is Result.STOPPED
    assert list((root / "Example Show" / "Season 1").iterdir()) == []
    assert (job / f"{RELEASE}.mkv").read_bytes() == b"better video"
    assert state.get_grab(conn, gid)["state"] == "cancelled"


def _case_insensitive(folder: Path) -> bool:
    (folder / "Probe").touch()
    try:
        return (folder / "probe").exists()
    finally:
        (folder / "Probe").unlink()


def test_an_upgrade_whose_name_differs_only_by_case_replaces_the_old_file(
    conn, lib, show, tmp_path
):
    if not _case_insensitive(tmp_path):
        pytest.skip("needs a filesystem that ignores letter case")
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]], tracking="trk-0")
    _importer(conn).import_job(_job("trk-0"), str(job))
    old = _current(conn, eps[0])
    name = Path(old["relative_path"]).name
    folder = root / "Example Show" / "Season 1"
    (folder / name).rename(folder / name.lower())
    conn.execute(
        "UPDATE engine_episode_files SET relative_path = ? WHERE id = ?",
        (f"Season 1/{name.lower()}", old["id"]),
    )
    conn.commit()
    _video(job / f"{RELEASE}.mkv", b"better video")
    _grab(conn, [eps[0]], tracking="trk-1")
    assert _importer(conn).import_job(_job("trk-1"), str(job)).result is Result.IMPORTED
    assert [(p.name, p.read_bytes()) for p in folder.iterdir()] == [(name, b"better video")]
    assert store.get_episode_file(conn, old["id"]) is None


def test_an_upgrade_moves_the_old_files_subtitles_to_the_new_name(conn, lib, show):
    root, job = lib
    _, eps = show
    folder = root / "Example Show" / "Season 1"
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    (folder / "old.en.srt").write_bytes(b"english")
    (folder / "old.fr.forced.srt").write_bytes(b"french")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    stem = Path(_current(conn, eps[0])["relative_path"]).stem
    assert (folder / f"{stem}.en.srt").read_bytes() == b"english"
    assert (folder / f"{stem}.fr.forced.srt").read_bytes() == b"french"
    assert not [p for p in folder.iterdir() if p.name.startswith("old.")]


def test_moving_an_old_subtitle_never_overwrites_one_at_the_new_name(conn, lib, show):
    root, job = lib
    _, eps = show
    folder = root / "Example Show" / "Season 1"
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    (folder / "old.en.srt").write_bytes(b"old english")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def a_subtitle_arrives(_folder):
        stem = Path(_current(conn, eps[0])["relative_path"]).stem
        (folder / f"{stem}.en.srt").write_bytes(b"new english")

    _importer(conn, request_scan=a_subtitle_arrives).import_job(_job(), str(job))
    stem = Path(_current(conn, eps[0])["relative_path"]).stem
    assert (folder / f"{stem}.en.srt").read_bytes() == b"new english"


def _same_name_upgrade(conn, job, eps):
    """A first import of the episode, then a better copy of it waiting in the download."""
    _video(job / f"{RELEASE}.mkv", b"old video")
    _grab(conn, [eps[0]], tracking="trk-0")
    _importer(conn).import_job(_job("trk-0"), str(job))
    _video(job / f"{RELEASE}.mkv", b"better video")
    return _grab(conn, [eps[0]], tracking="trk-1")


def test_an_eviction_before_a_failed_transfer_deletes_the_old_file_aside(conn, lib, show):
    root, job = lib
    series, eps = show
    _same_name_upgrade(conn, job, eps)

    def evict_then_fail(*_a, **_k):
        wanted.mark_evicted(conn, "series", series, 1, NOW)
        return Failed(Failure.NO_ROOM, "full")

    _importer(conn, move=evict_then_fail).import_job(_job("trk-1"), str(job))
    assert list((root / "Example Show" / "Season 1").iterdir()) == []
    assert (job / f"{RELEASE}.mkv").read_bytes() == b"better video"


def test_a_cancelled_upgrade_puts_the_old_file_of_the_same_name_back(conn, lib, show, monkeypatch):
    root, job = lib
    _, eps = show
    gid = _same_name_upgrade(conn, job, eps)
    placed = root / "Example Show" / _current(conn, eps[0])["relative_path"]
    advance = state.advance_import_step

    def crash_at_transferring(conn_, step_id, step, now, **kw):
        advance(conn_, step_id, step, now, **kw)
        if step == "transferring":
            raise _Crash

    monkeypatch.setattr(state, "advance_import_step", crash_at_transferring)
    with pytest.raises(_Crash):
        _importer(conn).import_job(_job("trk-1"), str(job))
    monkeypatch.setattr(state, "advance_import_step", advance)
    state.set_grab_state(conn, gid, "held", NOW)
    state.set_grab_state(conn, gid, "cancelled", NOW)
    assert _importer(conn).resume(gid).result is Result.STOPPED
    assert [(p.name, p.read_bytes()) for p in placed.parent.iterdir()] == [
        (placed.name, b"old video")
    ]
