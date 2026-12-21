"""The import run: place, record, then remove what was replaced, and resume after a crash."""

from __future__ import annotations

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


@pytest.fixture
def lib(tmp_path):
    """A tv root whose incoming folder holds one finished job."""
    root = tmp_path / "tv"
    job = root / ".mediaman-incoming" / "mm-tv" / "Example.Show.S01E01"
    job.mkdir(parents=True)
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


def _grab(conn, episodes=(), movie=None, release=RELEASE, tracking="trk-1", title=None):
    kind = "movie" if movie is not None else "tv"
    if title is None:
        title = movie if movie is not None else store.get_episode(conn, episodes[0])["series_id"]
    gid = state.begin_grab(
        conn, tracking_id=tracking, kind=kind, title_id=title, release_title=release,
        origin="press", now=NOW, episode_ids=episodes, movie_id=movie,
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
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.STOPPED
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
