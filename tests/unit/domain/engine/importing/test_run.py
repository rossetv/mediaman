"""The import run: place, record, then remove what was replaced, and resume after a crash."""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadJob,
    DownloadNoAnswerError,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.failures import UNREAD_RUNTIME
from mediaman.domain.engine.importing import run, sample, select, watcher
from mediaman.domain.engine.importing.run import (
    KEPT_SQL,
    NO_VIDEO,
    NOT_A_VIDEO,
    NOT_PLACED,
    ROOT_MARKER,
    Importer,
    Result,
    aside_path,
    is_not_placed,
    mark_root,
    stop_for_eviction,
)
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.transfer import Failed, Failure, transfer
from mediaman.domain.engine.library import presence, store, wanted
from mediaman.domain.engine.live import actions, reads
from mediaman.domain.engine.reasons import plain_reason
from mediaman.domain.eviction.removed import removals
from mediaman.platform.storage import TrackedFilesResult, delete_tracked_files
from tests.helpers.factories import insert_media_item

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


def _job(tracking="trk-1", **kw):
    return DownloadJob(
        client_id="1", tracking_id=tracking, name="job", status=JobStatus.COMPLETED,
        category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True, **kw,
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


def _importer(conn, *, minutes=None, **kw):
    """An importer that reads every file as 50 minutes long; *minutes* is how long each episode
    or film of the library runs."""
    if minutes is not None:
        conn.execute("UPDATE engine_series SET runtime_minutes = ?", (minutes,))
        conn.execute("UPDATE engine_movies SET runtime_minutes = ?", (minutes,))
        conn.commit()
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


@pytest.mark.parametrize("why", ["kept", "not listed by Plex"])
def test_an_old_file_is_deleted_whatever_is_said_of_it_as_the_evictor_counts_on(
    conn, lib, show, why
):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    old = root / "Example Show" / "Season 1" / "old.mkv"
    if why == "kept":
        insert_media_item(conn, id="s1", file_path=str(old), plex_library_id=1)
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used)"
            " VALUES ('s1', 'protected_forever', ?, 1)",
            (NOW,),
        )
        conn.commit()
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert not old.exists()


def _mkv(says: int, holds: int) -> bytes:
    """A Matroska file whose header says *says* bytes follow, and that holds *holds*."""
    head = b"\x1a\x45\xdf\xa3\x84mkv!"
    return head + b"\x18\x53\x80\x67\x01" + says.to_bytes(7, "big") + b"\0" * holds


@pytest.mark.parametrize("holds", [3 << 20, 9 << 20], ids=["cut short", "whole"])
def test_a_video_cut_short_as_it_was_moved_to_a_full_disk_replaces_nothing(
    conn, lib, show, monkeypatch, holds
):
    root, job = lib
    _, eps = show
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: "ffmpeg")
    # Its header still tells the whole length.
    monkeypatch.setattr(sample, "_ask", lambda _ffmpeg, _path: 3000.0)
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    source = job / f"{RELEASE}.mkv"
    _video(source, _mkv(9 << 20, holds))
    gid = _grab(conn, [eps[0]])
    again = []
    importer = _importer(conn, read=sample.read_runtime, next_release=again.append)

    done = importer.import_job(_job(), str(job))

    if holds == 9 << 20:
        assert done.result is Result.IMPORTED
        return
    assert done.result is Result.FAILED and done.folder_removable
    assert _current(conn, eps[0])["id"] == old
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert "disk was full" in plain_reason(state.get_grab(conn, gid)["last_error"])
    # Nothing is wrong with the release, unless it comes cut short again.
    assert len(again) == 1
    blocked = "SELECT COUNT(*) FROM engine_blocklist"
    assert conn.execute(blocked).fetchone()[0] == 0
    _video(source, _mkv(9 << 20, holds))
    _grab(conn, [eps[0]], tracking="trk-2")
    assert importer.import_job(_job(tracking="trk-2"), str(job)).result is Result.FAILED
    assert conn.execute(blocked).fetchone()[0] == 1


def test_a_copy_put_back_is_waited_for_like_any_deleted_file(conn, lib, show, monkeypatch):
    root, job = lib
    _, eps = show
    source = job / f"{RELEASE}.mkv"
    _video(source, b"x" * 100)
    _grab(conn, [eps[0]])
    importer = _importer(conn)
    record = importer._record

    def evicted_since(conn, grab, title, step, episodes):
        # As a copy leaves it: the download is still where it was.
        shutil.copy(step["target_path"], step["source_path"])
        wanted.mark_evicted(conn, "series", show[0], 1, NOW)
        return record(conn, grab, title, step, episodes)

    monkeypatch.setattr(importer, "_record", evicted_since)
    importer.import_job(_job(), str(job))

    [gone] = removals(conn)
    assert gone.bytes == 100 and not os.path.exists(gone.path) and source.exists()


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


_PACK = "Example.Show.S01.1080p.WEB-DL-GRP"


def _scrambled(conn, lib, show, *names, wanted=2, alike=0, origin="press"):
    """Import a pack of *names* with *wanted* of its episodes to bring; the result, the grab as
    it is after, and what was asked for next."""
    _, job = lib
    _, eps = show
    for name in names:
        _video(job / name, name.encode() * 40)
    gid = state.begin_grab(
        conn, tracking_id="trk-1", kind="tv", title_id=show[0], release_title=_PACK, guid="pack",
        origin=origin, now=NOW, episode_ids=eps[:wanted],
    )  # fmt: skip
    state.set_grab_state(conn, gid, "completed", NOW)
    asked = []
    importer = _importer(conn, next_release=asked.append, renamed_alike=lambda _job: alike)
    return importer.import_job(_job(), str(job)), state.get_grab(conn, gid), asked


@pytest.mark.parametrize(
    ("names", "alike", "wanted", "reason"),
    [
        (["a8f3k2.mkv", "b7d1m4.mkv", "c5e2n6.mkv"], 0, 2, failures.UNNAMED),
        (["a8f3k2.mkv", "b7d1m4.mkv", "c5e2n6.mkv"], 0, 1, failures.UNNAMED),
        ([f"{_PACK}.mkv"], 10, 2, "NZBGet kept 1 of the 10 videos: it gave them all one name"),
        ([f"{_PACK}.mkv"], 10, 1, "NZBGet kept 1 of the 10 videos: it gave them all one name"),
        ([f"{_PACK}.mkv"], 0, 2, failures.UNNAMED_ONE),
        ([f"{_PACK}.mkv"], None, 1, failures.UNNAMED_ONE),
    ],
    ids=[
        "scrambled",
        "scrambled, one wanted",
        "one name",
        "one name, one wanted",
        "one video",
        "one named after the pack with nothing to say why",
    ],
)
def test_a_pack_nobody_can_tell_apart_is_held_blamed_for_nothing_and_not_taken_again(
    conn, lib, show, names, alike, wanted, reason
):
    result, grab, asked = _scrambled(conn, lib, show, *names, alike=alike, wanted=wanted)

    assert (grab["state"], grab["last_error"]) == ("held", reason)
    assert not result.folder_removable and (lib[1] / names[0]).exists()
    assert conn.execute("SELECT COUNT(*) FROM engine_wanted_attempts").fetchone()[0] == 0
    assert [tuple(r) for r in conn.execute("SELECT guid, reason FROM engine_blocklist")] == [
        ("pack", reason)
    ]
    # Its episodes are free, and looked for again.
    assert len(asked) == 1 and set(_items_active(conn, grab["id"])) == {0}


@pytest.mark.parametrize(
    ("release", "alike", "name"),
    [(_PACK, 0, _PACK), (_PACK, None, "a8f3k2"), (RELEASE, 2, RELEASE), (RELEASE, None, RELEASE)],
    ids=["named after a season of one", "never renamed", "renamed with its sample", "an episode"],
)
def test_one_video_that_names_no_episode_is_the_one_episode_wanted(
    conn, lib, show, release, alike, name
):
    _, job = lib
    _video(job / f"{name}.mkv")
    gid = _grab(conn, [show[1][0]], release=release)
    _importer(conn, renamed_alike=lambda _job: alike).import_job(_job(), str(job))
    assert state.get_grab(conn, gid)["state"] == "imported"


def _items_active(conn, gid):
    return [r[0] for r in conn.execute(
        "SELECT active FROM engine_grab_items WHERE grab_id = ?", (gid,))]  # fmt: skip


def test_a_pack_held_for_its_names_is_among_the_kept_downloads_and_can_be_removed(conn, lib, show):
    _, grab, _ = _scrambled(conn, lib, show, "a8f3k2.mkv", "b7d1m4.mkv")
    kept = conn.execute(f"SELECT g.id FROM engine_grabs g WHERE {KEPT_SQL}").fetchall()
    assert [r[0] for r in kept] == [grab["id"]]
    actions.remove_kept(conn, "on", "trk-1", now=datetime(2026, 1, 2, tzinfo=UTC), client=None,
                        mapper=PathMapper([]))  # fmt: skip
    assert state.get_grab(conn, grab["id"])["state"] == "cancelled"


def test_a_pack_whose_videos_name_other_episodes_is_still_blamed(conn, lib, show):
    _, grab, _ = _scrambled(conn, lib, show, "Example.Show.S01E08.mkv", "extra7.mkv")
    assert grab["last_error"].startswith(NOT_PLACED)
    assert conn.execute("SELECT failures FROM engine_wanted_attempts").fetchone()[0] == 1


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


def test_handing_over_an_imported_grab_whose_delete_waited_finishes_the_delete(conn, lib, show):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def fails(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    _importer(conn, delete=fails).import_job(_job(), str(job))
    assert state.get_grab(conn, gid)["state"] == "imported"
    assert _importer(conn).import_job(_job(), "").result is Result.IMPORTED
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
    # The eviction no longer tracks the old file, so it goes rather than stay for good.
    assert list((root / "Example Show" / "Season 1").iterdir()) == []
    assert store.get_episode_file(conn, old) is None
    assert _steps(conn, gid) == ["failed"]
    assert state.get_grab(conn, gid)["state"] == "cancelled"


def _evicted_during_import(conn, series, eps, root, job):
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def evict_then_place(src, dest, **kw):
        wanted.mark_evicted(conn, "series", series, 1, NOW)
        return transfer(src, dest, **kw)

    return old, evict_then_place


def test_an_old_file_an_evicted_import_could_not_delete_is_deleted_by_the_sweep(
    conn, lib, show, tmp_path, monkeypatch
):
    root, job = lib
    series, eps = show
    old, move = _evicted_during_import(conn, series, eps, root, job)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    importer = _importer(conn, move=move)
    assert importer.import_job(_job(), str(job)).result is Result.STOPPED
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert store.get_episode_file(conn, old) is not None
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    importer.sweep_leftovers()
    assert not (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert store.get_episode_file(conn, old) is None


def test_the_sweep_keeps_the_old_file_of_a_failed_import_whose_title_is_not_evicted(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def fail(src, dest, **kw):
        raise OSError("disk full")

    importer = _importer(conn, move=fail)
    importer.import_job(_job(), str(job))
    importer.sweep_leftovers()
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    assert _current(conn, eps[0])["id"] == old


def _two_long(path):
    """An old file runs as long as one episode, a new one as two."""
    return 3000.0 if path.name.startswith("old") else 6000.0


def test_a_multi_episode_file_replaces_both_old_files(conn, lib, show):
    root, job = lib
    _, eps = show
    olds = [_old_file(conn, root, [e], f"Season 1/old{n}.mkv") for n, e in enumerate(eps)]
    release = "Example.Show.S01E01E02.1080p.WEB-DL.x264-GRP"
    _video(job / f"{release}.mkv")
    gid = _grab(conn, eps, release=release)
    assert _importer(conn, read=_two_long).import_job(_job(), str(job)).result is Result.IMPORTED
    new = _current(conn, eps[0])
    assert _current(conn, eps[1])["id"] == new["id"]
    assert [p.name for p in (root / "Example Show" / "Season 1").iterdir()] == [
        Path(new["relative_path"]).name
    ]
    assert [store.get_episode_file(conn, o) for o in olds] == [None, None]
    assert _steps(conn, gid) == ["done", "done"]


@pytest.mark.parametrize("name", ["readme.txt", "Example.Show.S01E01.exe", "sample.mkv"])
def test_a_download_with_no_video_or_only_a_sample_fails_and_its_folder_may_go(
    conn, lib, show, name
):
    _, job = lib
    _, eps = show
    (job / name).write_text("nothing here")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: 30.0, minutes=45).import_job(_job(), str(job))
    assert result.result is Result.FAILED and result.folder_removable
    grab = state.get_grab(conn, gid)
    assert grab["state"] == "failed" and grab["last_error"] == NO_VIDEO


@pytest.mark.parametrize("name", ["a.rar", "a.r00", "a.7z.001", "sub/a.ZIP"])
@pytest.mark.parametrize("unpacked", [False, True])
def test_archives_are_held_for_nzbget_to_unpack_and_fail_only_when_it_already_did(
    conn, lib, show, name, unpacked
):
    _, job = lib
    _, eps = show
    _video(job / name, b"x" * 100)
    _video(job / "sample.mkv")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: 30.0, minutes=45).import_job(
        _job(unpacked=unpacked), str(job)
    )
    assert result.result is (Result.FAILED if unpacked else Result.HELD)
    assert result.folder_removable is unpacked
    blocked = conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0]
    assert blocked == (1 if unpacked else 0)
    if not unpacked:
        assert state.get_grab(conn, gid)["last_error"] == "NZBGet did not unpack this download"


@pytest.mark.parametrize(("archive", "result"), [(500, Result.HELD), (5, Result.IMPORTED)])
def test_a_video_beside_larger_archives_still_packed_is_not_taken_for_the_episode(
    conn, lib, show, archive, result
):
    _, job = lib
    _, eps = show
    _video(job / "sample.mkv", b"x" * 50)
    _video(job / "a.rar", b"x" * archive)
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is result


def test_a_download_too_large_to_read_is_held_with_its_files(conn, lib, show, monkeypatch):
    _, job = lib
    _, eps = show
    monkeypatch.setattr(select, "MAX_ENTRIES", 1)
    for name in ("a.mkv", "b.mkv"):
        _video(job / name)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.HELD and not result.folder_removable
    grab = state.get_grab(conn, gid)
    assert grab["our_fault"] == 1 and "too many files" in plain_reason(grab["last_error"])
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_download_with_nothing_to_import_blocklists_counts_and_asks_for_the_next(conn, lib, show):
    _, job = lib
    series, eps = show
    (job / "readme.txt").write_text("nothing here")
    gid = _grab(conn, [eps[0]], guid="g-1")
    asked = []
    _importer(conn, next_release=asked.append).import_job(_job(), str(job))
    assert [r["guid"] for r in conn.execute("SELECT guid FROM engine_blocklist")] == ["g-1"]
    assert conn.execute("SELECT failures FROM engine_wanted_attempts").fetchone()[0] == 1
    assert [(u.title_id, u.season) for u in asked] == [(series, 1)]
    assert state.get_grab(conn, gid)["our_fault"] == 0


def test_unreadable_runtimes_hold_the_grab_as_our_fault(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: None, minutes=45).import_job(_job(), str(job))
    assert result.result is Result.HELD
    assert state.get_grab(conn, gid)["state"] == "held"
    assert (job / f"{RELEASE}.mkv").exists()


def _reads(by_name):
    """A runtime reader: seconds, None for unclear, or "bad" for a file that is no video."""

    def read(path):
        found = by_name.get(path.name)
        if found == "bad":
            raise NotAVideo(path)
        return found

    return read


@pytest.mark.parametrize(
    ("good", "result"),
    [(85, Result.IMPORTED), (40, Result.FAILED)],
    ids=["its size", "far smaller"],
)
def test_a_bad_file_left_in_the_folder_does_not_stand_for_a_good_one_of_its_size(
    conn, lib, show, good, result
):
    root, job = lib
    _, eps = show
    _video(job / "obfuscated1.mkv", b"0" * 90)
    _video(job / "obfuscated2.mkv", b"1" * good)
    _grab(conn, [eps[0]])
    read = _reads({"obfuscated1.mkv": "bad", "obfuscated2.mkv": 3000.0})
    done = _importer(conn, read=read, minutes=45).import_job(_job(), str(job))
    assert done.result is result
    if result is Result.IMPORTED:
        assert done.folder_removable
        assert [p.read_bytes() for p in (root / "Example Show").rglob("*.mkv")] == [b"1" * good]


def test_a_bad_video_beside_a_small_archive_is_a_bad_release_not_a_packed_one(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / "main.mp4", b"0" * 900)
    _video(job / "subs.zip", b"x" * 40)
    _grab(conn, [eps[0]])
    result = _importer(conn, read=_reads({"main.mp4": "bad"}), minutes=45).import_job(
        _job(), str(job)
    )
    assert result.result is Result.FAILED


def test_a_download_that_is_no_video_fails_its_release_like_any_failed_download(conn, lib, show):
    _, job = lib
    series, eps = show
    _video(job / "main.mp4", b"0" * 90)
    _video(job / "main-sample.mp4")
    gid = _grab(conn, [eps[0]])
    asked = []
    result = _importer(
        conn,
        read=_reads({"main.mp4": "bad", "main-sample.mp4": 30.0}),
        minutes=45,
        next_release=asked.append,
    ).import_job(_job(), str(job))
    assert result.result is Result.FAILED and result.folder_removable
    grab = state.get_grab(conn, gid)
    assert grab["state"] == "failed" and grab["our_fault"] == 0
    assert [r[0] for r in conn.execute("SELECT release_title FROM engine_blocklist")] == [RELEASE]
    assert conn.execute("SELECT failures FROM engine_wanted_attempts").fetchone()[0] == 1
    assert [(u.title_id, u.season) for u in asked] == [(series, 1)]


def test_one_bad_file_of_a_pack_does_not_cost_the_good_ones(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / "Example.Show.S01E01.mkv", b"good")
    _video(job / "Example.Show.S01E02.mkv", b"bad")
    gid = _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")
    read = _reads({"Example.Show.S01E01.mkv": 3000.0, "Example.Show.S01E02.mkv": "bad"})
    result = _importer(conn, read=read, minutes=45).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and result.folder_removable
    assert state.get_grab(conn, gid)["state"] == "imported"
    placed = root / "Example Show" / _current(conn, eps[0])["relative_path"]
    assert placed.read_bytes() == b"good"
    assert _current(conn, eps[1]) is None
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


@pytest.mark.parametrize(
    "files",
    [
        {"Example.Show.S01E01.mkv": "bad", "Example.Show.S01E02.mkv": None},
        {"Example.Show.S01E01.mkv": None, "Example.Show.S01E02-sample.mkv": None},
    ],
    ids=["beside a bad file", "beside a sample"],
)
def test_a_file_that_cannot_be_judged_holds_the_grab_whatever_lies_beside_it(
    conn, lib, show, files
):
    _, job = lib
    _, eps = show
    for name in files:
        _video(job / name, b"x" * (5 if "sample" in name else 50))
    gid = _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")
    result = _importer(conn, read=_reads(files), minutes=45).import_job(_job(), str(job))
    assert result.result is Result.HELD and not result.folder_removable
    assert state.get_grab(conn, gid)["our_fault"] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_bad_main_file_beside_a_small_extra_leaves_nothing_worth_keeping(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / "main.mp4", b"0" * 900)
    _video(job / "bonus.mkv", b"x" * 50)
    gid = _grab(conn, [eps[0]])
    read = _reads({"main.mp4": "bad", "bonus.mkv": 900.0})
    result = _importer(conn, read=read, minutes=45).import_job(_job(), str(job))
    assert result.result is Result.FAILED and result.folder_removable
    assert state.get_grab(conn, gid)["last_error"] == NOT_A_VIDEO


def test_a_good_film_beside_a_far_larger_bad_file_is_kept_where_no_runtime_is_known(conn, tmp_path):
    root = tmp_path / "movies"
    job = root / ".mediaman-incoming" / "mm-movies" / "Example.Film"
    (root / "Other Film").mkdir(parents=True)
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW, root_folder_id=root_id)
    _video(job / "main.mkv", b"0" * 900)
    good = _video(job / "Example.Film.2020.mkv", b"x" * 80)
    gid = _grab(conn, movie=movie, release="Example.Film.2020.2160p.BluRay.x265-GRP")
    read = _reads({"main.mkv": "bad", good.name: 6000.0})

    result = _importer(conn, read=read).import_job(_job(), str(job))

    assert not result.folder_removable and state.get_grab(conn, gid)["state"] == "held"


def test_a_failed_download_whose_folder_is_too_large_to_look_through_is_put_to_an_admin(
    conn, lib, show, monkeypatch
):
    _, job = lib
    _, eps = show
    gid = _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.FAILED
    monkeypatch.setattr(select, "MAX_ENTRIES", 1)
    for name in ("a.txt", "b.txt"):
        (job / name).write_text("x")

    result = _importer(conn).import_job(_job(), str(job))

    # Judged, so that it is not looked at again every hour, and never removed.
    assert result.folder is run.Folder.KEPT
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])
    assert plain_reason(grab["last_error"]).endswith(run.TOO_LARGE)


@pytest.mark.parametrize("episodes", [1, 2])
def test_a_failed_download_with_a_readable_file_left_in_it_is_held_for_a_person(
    conn, lib, show, episodes
):
    _, job = lib
    series, eps = show
    files = {"Example.Show.S01E01.mkv": "bad", "bonus.mkv": 3000.0}
    for name, size in zip(files, (90, 50), strict=True):
        _video(job / name, b"x" * size)
    gid = _grab(conn, eps[:episodes], release="Example.Show.S01.1080p.WEB-DL.x264-GRP", guid="g-1")
    asked = []
    result = _importer(conn, read=_reads(files), minutes=45, next_release=asked.append).import_job(
        _job(), str(job)
    )
    assert result.result is Result.FAILED and not result.folder_removable
    # Its release failed like any other, and another is fetched.
    assert [r["guid"] for r in conn.execute("SELECT guid FROM engine_blocklist")] == ["g-1"]
    assert [(u.title_id, u.season) for u in asked] == [(series, 1)]
    grab = state.get_grab(conn, gid)
    assert (grab["state"], grab["our_fault"], grab["size_bytes"]) == ("held", 1, None)
    assert is_not_placed(grab["state"], grab["last_error"]) and "50 B" in grab["last_error"]
    # What it was for is free for that other release.
    _grab(conn, eps[:episodes], tracking="trk-2")
    assert (job / "bonus.mkv").exists()


@pytest.mark.parametrize(
    ("archive", "beside", "result"),
    [
        (100, "setup.exe", Result.FAILED),
        (100, "read me.SCR", Result.FAILED),
        (100, "notes.txt", Result.HELD),
        (60 * 1024 * 1024, "setup.exe", Result.HELD),
    ],
)
def test_a_program_beside_a_small_pack_and_no_video_fails_at_once(
    conn, lib, show, archive, beside, result
):
    _, job = lib
    _, eps = show
    with (job / "pack.zip").open("wb") as pack:
        pack.truncate(archive)
    (job / beside).write_bytes(b"x")
    gid = _grab(conn, [eps[0]], guid="g-1")
    done = _importer(conn).import_job(_job(), str(job))
    assert done.result is result and done.folder_removable is (result is Result.FAILED)
    if result is Result.FAILED:
        assert state.get_grab(conn, gid)["last_error"] == NO_VIDEO


@pytest.mark.parametrize(
    "release", [RELEASE, "Example.Show.S01.1080p.WEB-DL.x264-GRP"], ids=["episode", "pack"]
)
def test_the_second_copy_of_an_episode_goes_with_the_folder(conn, lib, show, release):
    _, job = lib
    _, eps = show
    _video(job / "Example.Show.S01E01.mkv", b"x" * 97)
    _video(job / "Example.Show.S01E01.duplicate1.mkv", b"x" * 100)
    wanted = eps[:1] if release == RELEASE else eps
    if release != RELEASE:
        _video(job / "Example.Show.S01E02.mkv")
    _grab(conn, wanted, release=release)
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and result.folder_removable
    assert _current(conn, eps[0])["size_bytes"] == 100


@pytest.mark.parametrize(
    ("left", "goes"),
    [
        ("Example.Show.S01E01.mkv", True),
        ("Example.Show.S01E01.duplicate2.mkv", True),
        # Another name (another cut, another episode, a part), or a later posting than the
        # library's file.
        ("Example.Show.S01E01.Extended.mkv", False),
        ("Example.Show.S01E01.720p.HDTV.mkv", False),
        ("Example.Show.S01E02.mkv", False),
        ("Example.Show.S01E01.cd2.mkv", False),
        ("Example.Show.S01E01.PROPER.mkv", False),
    ],
)
def test_a_file_left_by_a_past_import_goes_only_when_the_library_has_it(
    conn, lib, show, left, goes
):
    _, job = lib
    _, eps = show
    _video(job / "Example.Show.S01E01.duplicate1.mkv", b"x" * 100)
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    _video(job / left, b"x" * 100)
    again = _importer(conn).import_job(_job(), str(job))
    assert again.result is Result.IMPORTED and again.folder_removable is goes


def test_another_cut_beside_an_episode_is_kept_at_import_and_at_the_next_start(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    cut = _video(job / "Example.Show.S01E01.Extended.mkv", b"x" * 90)
    _grab(conn, [eps[0]])
    for _ in range(2):
        result = _importer(conn, minutes=45).import_job(_job(), str(job))
        assert result.result is Result.IMPORTED and not result.folder_removable
    assert cut.exists()


@pytest.mark.parametrize("now", ["worse", "unreadable"])
def test_a_copy_stays_when_it_may_be_better_than_what_the_library_has_now(conn, lib, show, now):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    _video(job / f"{RELEASE}.duplicate1.mkv", b"x" * 100)
    read = None
    if now == "worse":
        # Another copy, of a lower quality, has taken its place since.
        conn.execute(
            "UPDATE engine_episode_files SET quality_name = 'SDTV', imported_from_grab_id = NULL"
        )
        conn.commit()
        read = 3000.0
    again = _importer(conn, read=lambda _p: read, minutes=45).import_job(_job(), str(job))
    assert not again.folder_removable


def test_a_copy_stays_when_the_library_file_is_gone(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    # As a copy to another disk leaves it: the file it was copied from still in the folder.
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    assert _importer(conn).import_job(_job(), str(job)).folder_removable
    (root / "Example Show" / _current(conn, eps[0])["relative_path"]).unlink()
    assert not _importer(conn).import_job(_job(), str(job)).folder_removable


def test_a_root_holding_only_mediamans_own_folders_counts_as_not_mounted(conn, lib, show):
    root, job = lib
    _, eps = show
    presence.note_seen(conn, mark_root)
    (root / ".mediaman-root").unlink()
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


def _listed(conn, key, library, tmdb, show_key=None):
    """A title the library sync holds: a season of show *show_key*, or a film."""
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " show_rating_key, added_at, file_path, file_size_bytes, tmdb_id)"
        " VALUES (?, 'x', 'tv', ?, ?, ?, ?, '/p', 1, ?)",
        (key, library, key, show_key, NOW, tmdb),
    )
    conn.commit()


def _marked(conn):
    row = conn.execute("SELECT value FROM settings WHERE key = 'library_sync_reread'").fetchone()
    return {lib: sorted(keys) for lib, keys in json.loads(row[0]).items()} if row else {}


def test_an_imported_episode_has_the_library_sync_read_its_show_again(conn, lib, show):
    _, job = lib
    series, eps = show
    _listed(conn, "S1", 3, 1, show_key="S")
    _listed(conn, "T1", 3, 2, show_key="T")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert _marked(conn) == {"3": ["S"]}


def test_an_imported_film_has_the_library_sync_read_it_again_in_its_own_library_only(
    conn, tmp_path
):
    root = tmp_path / "movies"
    job = root / ".mediaman-incoming" / "mm-movies" / "job"
    (root / "Other Film (2001)").mkdir(parents=True)
    release = "Example.Film.2020.2160p.BluRay.x265-GRP"
    _video(job / f"{release}.mkv", b"film")
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=NOW,
                            root_folder_id=root_id, plex_library_id="7")  # fmt: skip
    _listed(conn, "F7", 7, 9)
    _listed(conn, "F8", 8, 9)
    _grab(conn, movie=movie, release=release)
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert _marked(conn) == {"7": ["F7"]}


def test_a_film_in_a_library_whose_id_is_not_a_number_is_imported_and_scanned(conn, tmp_path):
    root = tmp_path / "movies"
    job = root / ".mediaman-incoming" / "mm-movies" / "job"
    (root / "Other Film (2001)").mkdir(parents=True)
    release = "Example.Film.2020.2160p.BluRay.x265-GRP"
    _video(job / f"{release}.mkv", b"film")
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=NOW,
                            root_folder_id=root_id, plex_library_id="abc")  # fmt: skip
    _listed(conn, "F7", 7, 9)
    _grab(conn, movie=movie, release=release)
    scans: list[str] = []
    result = _importer(conn, request_scan=scans.append).import_job(_job(), str(job))
    assert (result.result, len(scans)) == (Result.IMPORTED, 1)


def test_an_import_cut_short_once_recorded_still_asks_plex_and_the_library_sync_once(
    conn, lib, show, monkeypatch
):
    root, job = lib
    _, eps = show
    _listed(conn, "S1", 3, 1, show_key="S")
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    advance = state.advance_import_step

    def stop_once_recorded(conn_, step_id, step, now, **kw):
        advance(conn_, step_id, step, now, **kw)
        if step == "recorded":
            raise _Crash

    monkeypatch.setattr(state, "advance_import_step", stop_once_recorded)
    with pytest.raises(_Crash):
        _importer(conn).import_job(_job(), str(job))
    monkeypatch.setattr(state, "advance_import_step", advance)
    assert _marked(conn) == {}

    def waits(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    scans: list[str] = []
    importer = _importer(conn, request_scan=scans.append, delete=waits)
    importer.resume(gid)
    importer.resume(gid)

    assert _steps(conn, gid) == ["recorded"]
    assert (len(scans), _marked(conn)) == (1, {"3": ["S"]})


def test_a_title_the_library_sync_does_not_hold_is_marked_for_nothing(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert _marked(conn) == {}


class _Client:
    def __init__(self, queued=(), finished=(), down=False):
        self.queued, self.finished, self.down = list(queued), list(finished), down
        self.removed: list[str] = []

    def queue(self):
        if self.down:
            raise DownloadNoAnswerError("no answer")
        return self.queued

    def history(self):
        return self.finished

    def categories(self):
        return [ClientCategory("mm-tv", "/downloads/.mediaman-incoming/mm-tv")]

    def remove(self, job):
        self.removed.append(job.tracking_id)


def _client_job(tracking, in_history, path=None):
    return DownloadJob(
        client_id="9", tracking_id=tracking, name="job", status=JobStatus.COMPLETED,
        category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=in_history,
        output_path=path,
    )  # fmt: skip


def _mapper(root):
    return PathMapper([("/downloads", str(root))])


def test_stopping_for_an_eviction_removes_the_jobs_and_folders_of_the_grabs_it_cancels(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    done = _grab(conn, [eps[0]], tracking="a")
    queued = state.begin_grab(
        conn, tracking_id="b", kind="tv", title_id=show[0], release_title=RELEASE,
        origin="press", now=NOW, episode_ids=[eps[1]],
    )  # fmt: skip
    state.set_grab_state(conn, queued, "queued", NOW)
    client = _Client(
        queued=[_client_job("b", False)],
        finished=[_client_job("a", True, f"/downloads/.mediaman-incoming/mm-tv/{job.name}")],
    )
    left = stop_for_eviction(conn, [done, queued], NOW, client=client, mapper=_mapper(root))
    assert left == []
    assert [state.get_grab(conn, g)["state"] for g in (done, queued)] == ["cancelled"] * 2
    assert sorted(client.removed) == ["a", "b"]
    assert not job.exists()


def test_stopping_for_an_eviction_leaves_a_grab_being_imported_and_cancels_one_being_sent(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    importing = _grab(conn, [eps[0]], tracking="a")
    state.set_grab_state(conn, importing, "importing", NOW)
    sending = state.begin_grab(
        conn, tracking_id="b", kind="tv", title_id=show[0], release_title=RELEASE,
        origin="press", now=NOW, episode_ids=[eps[1]],
    )  # fmt: skip
    client = _Client(
        queued=[_client_job("b", False)],
        finished=[_client_job("a", True, f"/downloads/.mediaman-incoming/mm-tv/{job.name}")],
    )
    left = stop_for_eviction(conn, [importing, sending], NOW, client=client, mapper=_mapper(root))
    assert left == [importing]
    assert state.get_grab(conn, importing)["state"] == "importing"
    assert state.get_grab(conn, sending)["state"] == "cancelled"
    assert client.removed == ["b"] and (job / f"{RELEASE}.mkv").exists()


def test_stopping_for_an_eviction_keeps_the_folder_of_a_grab_whose_import_is_open(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]], tracking="a")
    state.begin_import_step(conn, gid, str(job / f"{RELEASE}.mkv"), NOW, target_path="/x.mkv")
    state.set_grab_state(conn, gid, "held", NOW)
    client = _Client(
        finished=[_client_job("a", True, f"/downloads/.mediaman-incoming/mm-tv/{job.name}")]
    )
    assert stop_for_eviction(conn, [gid], NOW, client=client, mapper=_mapper(root)) == []
    assert state.get_grab(conn, gid)["state"] == "cancelled"
    assert client.removed == [] and (job / f"{RELEASE}.mkv").exists()


def test_stopping_for_an_eviction_cancels_the_grabs_when_the_client_does_not_answer(
    conn, lib, show
):
    root, _ = lib
    _, eps = show
    gid = _grab(conn, [eps[0]], tracking="a")
    left = stop_for_eviction(conn, [gid], NOW, client=_Client(down=True), mapper=_mapper(root))
    assert left == []
    assert state.get_grab(conn, gid)["state"] == "cancelled"


def test_a_short_file_of_a_title_whose_runtime_is_not_known_is_imported(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: 300.0).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED


def test_a_file_that_is_no_video_never_replaces_one_though_the_runtime_is_not_known(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / "main.mp4")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=_reads({"main.mp4": "bad"})).import_job(_job(), str(job))
    assert result.result is Result.FAILED
    assert state.get_grab(conn, gid)["state"] == "failed"
    assert (root / "Example Show" / "Season 1" / "old.mkv").read_bytes() == b"old video"


def test_an_unchecked_file_is_imported_where_there_is_none_and_held_where_it_would_replace_one(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    read = _reads({"main.mkv": None})
    _video(job / "main.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn, read=read).import_job(_job(), str(job)).result is Result.IMPORTED
    first = _current(conn, eps[0])

    _video(job / "main.mkv", b"newer video")
    again = _grab(conn, [eps[0]], tracking="trk-2")
    result = _importer(conn, read=read).import_job(_job("trk-2"), str(job))
    assert result.result is Result.HELD and (job / "main.mkv").exists()
    assert state.get_grab(conn, again)["our_fault"] == 1
    assert _current(conn, eps[0])["id"] == first["id"]
    assert (root / "Example Show" / first["relative_path"]).read_bytes() == b"new video"


def test_a_file_known_only_by_its_header_fills_a_gap_but_never_replaces_a_file(conn, lib, show):
    root, job = lib
    _, eps = show

    def put():
        with (job / "main.avi").open("wb") as file:
            file.write(b"RIFF\x00\x00\x00\x00AVI ")
            file.truncate(300 * 1024 * 1024)

    importer = _importer(conn, read=lambda _p: None, minutes=45)
    put()
    _grab(conn, [eps[0]])
    assert importer.import_job(_job(), str(job)).result is Result.IMPORTED

    old = _old_file(conn, root, [eps[1]], "Season 1/old.mkv")
    put()
    _grab(conn, [eps[1]], tracking="trk-2")
    assert importer.import_job(_job("trk-2"), str(job)).result is Result.HELD
    assert _current(conn, eps[1])["id"] == old and (job / "main.avi").exists()
    assert (root / "Example Show" / "Season 1" / "old.mkv").read_bytes() == b"old video"


def test_an_unchecked_file_of_a_pack_that_would_replace_one_does_not_stop_the_others(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    names = ("Example.Show.S01E01.mkv", "Example.Show.S01E02.mkv")
    for name in names:
        _video(job / name)
    _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")
    result = _importer(conn, read=_reads(dict.fromkeys(names))).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and not result.folder_removable
    assert _current(conn, eps[0])["id"] == old and _current(conn, eps[1]) is not None
    assert (job / names[0]).exists()


def test_a_new_empty_root_marked_when_added_takes_its_first_import(conn, tmp_path):
    root = tmp_path / "new-tv"
    root.mkdir()
    assert mark_root(str(root))
    job = root / ".mediaman-incoming" / "mm-tv" / "job"
    _video(job / f"{RELEASE}.mkv")
    root_id = store.add_root_folder(conn, "tv", str(root), NOW)
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW,
                              root_folder_id=root_id)  # fmt: skip
    _grab(conn, [store.add_episode(conn, series, 1, 1)])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED


def test_a_missing_root_is_never_marked(tmp_path):
    root = tmp_path / "tv"
    assert not mark_root(str(root))
    assert not root.exists()


def test_a_root_seen_with_content_is_marked_and_counts_as_mounted_once_emptied(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]], tracking="trk-0")
    assert _importer(conn).import_job(_job("trk-0"), str(job)).result is Result.IMPORTED
    assert (root / ROOT_MARKER).is_file()
    shutil.rmtree(root / "Example Show")
    (root / "Other Show").rmdir()
    second = RELEASE.replace("E01", "E02")
    _video(job / f"{second}.mkv")
    _grab(conn, [eps[1]], release=second, tracking="trk-1")
    assert _importer(conn).import_job(_job("trk-1"), str(job)).result is Result.IMPORTED


_EPOCH_NOW = datetime.fromisoformat(NOW).timestamp()


def _aged(path: Path, hours: float) -> Path:
    path.write_bytes(b"part")
    os.utime(path, (_EPOCH_NOW - hours * 3600, _EPOCH_NOW - hours * 3600))
    return path


def test_the_sweep_removes_old_copy_temp_files_from_the_folders_imports_wrote_to(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    folder = root / "Example Show" / "Season 1"
    old = _aged(folder / ".mediaman-part-abcd1234", 7)
    fresh = _aged(folder / ".mediaman-part-efgh5678", 1)
    _importer(conn).sweep_leftovers()
    assert not old.exists() and fresh.exists()


def _left_aside(conn, root, eps, step_reached):
    """An old file moved aside by an upgrade's step that failed or got to recorded."""
    old = _old_file(conn, root, [eps[0]], "Season 1/Example Show - S01E01.mkv")
    target = str(root / "Example Show" / "Season 1" / "Example Show - S01E01.mkv")
    aside = aside_path(target)
    os.rename(target, aside)
    gid = _grab(conn, [eps[0]])
    step = state.begin_import_step(
        conn, gid, "/downloads/x.mkv", NOW, temp_path=aside, target_path=target, old_file_id=old
    )
    path = ["failed"] if step_reached == "failed" else ["transferring", "verified", "recorded"]
    for reached in path:
        state.advance_import_step(conn, step, reached, NOW)
    return old, Path(target), Path(aside)


def test_the_sweep_puts_back_an_old_file_a_failed_import_left_aside(conn, lib, show):
    root, _ = lib
    _, eps = show
    _, target, aside = _left_aside(conn, root, eps, "failed")
    _importer(conn).sweep_leftovers()
    assert target.read_bytes() == b"old video" and not aside.exists()


def test_the_sweep_deletes_an_old_file_left_aside_once_nothing_has_it_as_current(conn, lib, show):
    root, _ = lib
    _, eps = show
    old, target, aside = _left_aside(conn, root, eps, "failed")
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (old,))
    conn.commit()
    _importer(conn).sweep_leftovers()
    assert not aside.exists() and not target.exists()


def test_the_sweep_leaves_an_old_file_aside_that_an_open_step_still_names(conn, lib, show):
    root, _ = lib
    _, eps = show
    old, _, aside = _left_aside(conn, root, eps, "recorded")
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (old,))
    conn.commit()
    _importer(conn).sweep_leftovers()
    assert aside.read_bytes() == b"old video"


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
        _importer(conn, read=_two_long).import_job(_job(), str(job))
    _allow_step_insert(conn)
    _importer(conn, read=_two_long).resume(gid)
    _importer(conn, read=_two_long).import_job(_job(), str(job))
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


def test_an_eviction_before_a_failed_transfer_deletes_the_old_file_the_eviction_kept(
    conn, lib, show
):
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


def test_the_sweep_leaves_the_folders_of_imports_finished_long_ago(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    conn.execute(
        "UPDATE engine_import_steps SET updated_at = '2025-11-01T12:00:00+00:00' WHERE grab_id = ?",
        (gid,),
    )
    conn.commit()
    left = _aged(root / "Example Show" / "Season 1" / ".mediaman-part-abcd1234", 7)
    _importer(conn).sweep_leftovers()
    assert left.exists()


def test_a_file_whose_episodes_are_all_gone_from_the_library_holds_the_grab(
    conn, lib, show, monkeypatch
):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    monkeypatch.setattr(store, "get_episode", lambda _conn, _id: None)
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.HELD and "episodes" in result.detail
    assert state.get_grab(conn, gid)["state"] == "held"


def test_a_scan_request_that_fails_on_the_database_leaves_the_import_recorded(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def locked(_folder):
        raise sqlite3.OperationalError("database is locked")

    result = _importer(conn, request_scan=locked).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert _steps(conn, gid) == ["done"]


@pytest.mark.parametrize("left", [False, True], ids=["nothing-left", "a-file-left"])
def test_an_imported_grab_handed_over_again_tells_whether_its_folder_may_go(conn, lib, show, left):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    if left:
        _video(job / "Example.Show.S01E07.mkv")
    again = _importer(conn).import_job(_job(), str(job))
    assert again.result is Result.IMPORTED
    assert again.folder_removable is not left
    assert _steps(conn, gid) == ["done"]


# --- the whole of what was asked for ---


def _download(job, files):
    """Files of a finished job, each a name with its size and how many minutes it runs; returns
    what reads their lengths."""
    lengths = {}
    for name, (size, minutes) in files.items():
        with _video(job / name).open("wb") as file:
            file.truncate(size * 1024 * 1024)
        # By size too, as an imported file has another name.
        lengths[name.rsplit("/", 1)[-1]] = lengths[size] = minutes

    def read(path):
        found = lengths.get(path.name, lengths.get(path.stat().st_size // 1024 // 1024))
        return None if found is None else found * 60.0

    return read


@pytest.fixture
def library_film(conn, tmp_path):
    root = tmp_path / "movies"
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=NOW,
                            root_folder_id=root_id, path="Example Film (2020)")  # fmt: skip
    old = _video(root / "Example Film (2020)" / "old.mkv", b"the whole film")
    store.add_movie_file(conn, movie, old.name, NOW, quality_name="HDTV-720p")
    job = root / ".mediaman-incoming" / "mm-movies" / "job"
    job.mkdir(parents=True)
    return movie, old, job


def _film_now(conn, movie):
    row = store.get_movie_file(conn, store.get_movie(conn, movie)["file_id"])
    return Path(store.get_title_path(conn, "movie", movie)) / row["relative_path"]


@pytest.mark.parametrize(
    ("release", "runtime", "files"),
    [
        ("Example.Film.2020.Part.1.1080p.WEB-DL-GRP", 100,
         {"Example.Film.2020.Part.1.1080p.WEB-DL-GRP.mkv": (90, 50)}),
        ("Example.Film.2020.1of2.1080p.WEB-DL-GRP", 100,
         {"Example.Film.2020.1of2.1080p.WEB-DL-GRP.mkv": (90, 50)}),
        ("Example.Film.2020.1of2.1080p.WEB-DL-GRP", None,
         {"Example.Film.2020.1of2.1080p.WEB-DL-GRP.mkv": (90, 50)}),
        ("Example.Film.2020.1080p.WEB-DL-GRP", 100, {"a8f3k2.mkv": (90, 50)}),
    ],
)  # fmt: skip
def test_half_a_film_never_replaces_the_whole_one_and_a_person_is_told_why(
    conn, library_film, release, runtime, files
):
    movie, old, job = library_film
    read = _download(job, files)
    gid = _grab(conn, movie=movie, release=release)
    result = _importer(conn, read=read, minutes=runtime).import_job(_job(), str(job))
    assert result.result is Result.FAILED and not result.folder_removable
    assert _film_now(conn, movie) == old and old.read_bytes() == b"the whole film"
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])
    assert ("runs 50 of 100 minutes" if runtime else "only a part") in grab["last_error"]


def test_a_copy_far_shorter_than_the_library_file_is_refused_saying_which_is_longer(
    conn, library_film
):
    movie, old, job = library_film
    release = "Example.Film.2020.1080p.WEB-DL-GRP"
    read = _download(job, {f"{release}.mkv": (90, 82)})
    gid = _grab(conn, movie=movie, release=release)

    def longer(path):
        return 130 * 60.0 if path == old else read(path)

    _importer(conn, read=longer, minutes=90).import_job(_job(), str(job))

    error = state.get_grab(conn, gid)["last_error"]
    assert "82 minutes, less than the file in the library (130 minutes)" in error


@pytest.mark.parametrize(("proper", "runtime"), [(50, 100), (11, 100), (1, None)])
def test_a_proper_that_is_not_the_whole_film_does_not_win_over_one_that_is(
    conn, library_film, proper, runtime
):
    movie, _old, job = library_film
    read = _download(job, {
        "Example.Film.2020.1080p.WEB-DL-GRP.mkv": (90, 100),
        "Example.Film.2020.PROPER.1080p.WEB-DL-GRP.mkv": (40, proper),
    })  # fmt: skip
    _grab(conn, movie=movie, release="Example.Film.2020.1080p.WEB-DL-GRP")
    result = _importer(conn, read=read, minutes=runtime).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert _film_now(conn, movie).stat().st_size == 90 * 1024 * 1024


PACK = "Example.Show.S01.1080p.WEB-DL.x264-GRP"


@pytest.mark.parametrize(
    ("files", "taken"),
    [
        # The pilot runs twice as long as the others.
        ({"Example.Show.S01E01.mkv": (200, 90),
          "Example.Show.S01E02.The.Storm.Part.1.mkv": (90, 44)}, {1: 200, 2: 90}),
        ({"Example.Show.S01E01.mkv": (200, 90),
          "Example Show - S01E02 - Exit-Interview.mkv": (90, 44)}, {1: 200, 2: 90}),
        ({"Example.Show.S01E01.1080p-SCENE.mkv": (200, 90),
          "Example.Show.S01E02.1080p-SCENE.mkv": (90, 44)}, {1: 200, 2: 90}),
        # A later posting of any group and kind of mark.
        ({"Example.Show.S01E01.mkv": (200, 90), "Example.Show.S01E02.1080p-GRP.mkv": (90, 44),
          "Example.Show.S01E02.PROPER.1080p-OTHER.mkv": (80, 44)}, {1: 200, 2: 80}),
        ({"Example.Show.S01E01.mkv": (200, 90), "Example.Show.S01E02.PROPER-GRP.mkv": (90, 44),
          "Example.Show.S01E02.REAL.PROPER-GRP.mkv": (80, 44)}, {1: 200, 2: 80}),
        ({"Example.Show.S01E01.mkv": (200, 90), "Example.Show.S01E02-GRP.mkv": (90, 44),
          "Example.Show.S01E02v2-GRP.mkv": (80, 44)}, {1: 200, 2: 80}),
    ],
)  # fmt: skip
def test_every_whole_episode_of_a_pack_is_imported_whatever_its_name(conn, lib, show, files, taken):
    _, job = lib
    series, _eps = show
    pilot, second = (store.add_episode(conn, series, 3, n) for n in (1, 2))
    conn.execute("UPDATE engine_episodes SET runtime_minutes = 90 WHERE id = ?", (pilot,))
    conn.commit()
    read = _download(job, {name.replace("S01", "S03"): file for name, file in files.items()})
    _grab(conn, [pilot, second], release=PACK.replace("S01", "S03"))
    result = _importer(conn, read=read, minutes=45).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    placed = {n: _current(conn, e) for n, e in ((1, pilot), (2, second))}
    assert {n: row and row["size_bytes"] // 1024 // 1024 for n, row in placed.items()} == taken


@pytest.mark.parametrize(
    ("files", "runtime"),
    [
        ({"vid1.mkv": (90, 22), "vid2.mkv": (80, 22)}, 45),
        ({"exs101-1.mkv": (90, 22), "exs101-2.mkv": (80, 22)}, 45),
        (
            {"Example.Show.S01E01.1of2.mkv": (90, 22), "Example.Show.S01E01.2of2.mkv": (40, 22)},
            None,
        ),
        (
            {
                "Example.Show.S01E01.Part.1.mkv": (90, 22),
                "Example.Show.S01E01.Part.2.mkv": (80, 22),
            },
            None,
        ),
        ({"vid1.mkv": (90, 22), "vid2.mkv": (80, 22)}, None),
    ],
)
def test_half_an_episode_is_never_filed_as_the_episode_and_its_folder_stays(
    conn, lib, show, files, runtime
):
    _, job = lib
    _, eps = show
    conn.execute("UPDATE engine_episodes SET title = 'Pilot'")
    conn.commit()
    read = _download(job, files)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=read, minutes=runtime).import_job(_job(), str(job))
    assert _current(conn, eps[0]) is None and not result.folder_removable
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"]) and "): " in grab["last_error"]


def _asked(conn, tracking="trk-1"):
    grab = conn.execute("SELECT * FROM engine_grabs WHERE tracking_id = ?", (tracking,)).fetchone()
    return reads.kept_copy(conn, grab)


def test_a_video_far_shorter_than_listed_goes_in_only_once_a_person_says_to_use_it(conn, lib, show):
    _, job = lib
    _, eps = show
    read = _download(job, {f"{RELEASE}.mkv": (90, 50)})
    _grab(conn, [eps[0]])
    importer = _importer(conn, read=read, minutes=100)

    for _ in range(2):  # Looked at again, it still waits.
        importer.import_job(_job(), str(job))
        assert _current(conn, eps[0]) is None
        assert (_asked(conn).videos, _asked(conn).why) == (1, "it runs 50 of 100 minutes")

    actions.use_kept(
        conn, "on", "trk-1", replace=(), now=datetime.fromisoformat(NOW), client=None,
        mapper=PathMapper([]),
    )  # fmt: skip
    assert importer.import_job(_job(), str(job)).result is Result.IMPORTED
    assert _current(conn, eps[0]) is not None


def test_a_video_far_shorter_than_listed_stays_unasked_about_once_another_copy_came_in(
    conn, lib, show
):
    _, job = lib
    _, eps = show
    short = _video(job / f"{RELEASE}.mkv", b"short")
    gid = _grab(conn, [eps[0]])
    other = job.with_name("other")
    whole = _video(other / "Example.Show.S01E01.1080p.WEB-DL-OTHER.mkv")
    importer = _importer(conn, read=_reads({short.name: 50 * 60.0}), minutes=100)
    importer.import_job(_job(), str(job))
    assert _asked(conn) is not None
    _grab(conn, [eps[0]], release=whole.stem, tracking="trk-2")

    importer = _importer(conn, read=lambda path: 3000.0 if path == short else 6000.0)
    assert importer.import_job(_job("trk-2"), str(other)).result is Result.IMPORTED

    assert state.get_grab(conn, gid)["state"] == "held" and short.exists()
    assert _asked(conn) is None


@pytest.mark.parametrize("minutes", [2, 8])
@pytest.mark.parametrize("name", ["Example.Show.S01E02.mkv", "Example.Show.S01E02.sample.mkv"])
def test_to_use_a_short_episode_files_no_sample_beside_it_as_another(
    conn, lib, show, name, minutes
):
    _, job = lib
    _, eps = show
    whole = "Example.Show.S01E01.mkv"
    read = _download(job, {whole: (90, 50), name: (9, minutes)})
    _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")
    importer = _importer(conn, read=read, minutes=100)
    importer.import_job(_job(), str(job))
    assert (_asked(conn).file, _asked(conn).videos) == (whole, 1)

    actions.use_kept(
        conn, "on", "trk-1", replace=(), now=datetime.fromisoformat(NOW), client=None,
        mapper=PathMapper([]),
    )  # fmt: skip
    importer.import_job(_job(), str(job))

    assert _current(conn, eps[0]) is not None and _current(conn, eps[1]) is None


def test_a_file_named_a_sample_is_not_asked_about_however_long_it_runs(conn, lib, show):
    _, job = lib
    _, eps = show
    read = _download(job, {"Example.Show.S01E01.sample.mkv": (90, 50)})
    gid = _grab(conn, [eps[0]])
    _importer(conn, read=read, minutes=100).import_job(_job(), str(job))
    assert _current(conn, eps[0]) is None and state.get_grab(conn, gid)["in_doubt"] == 0


def test_a_film_far_shorter_than_listed_replaces_a_file_like_it_only_where_a_person_was_told(
    conn, library_film
):
    movie, old, job = library_film
    download = _download(job, {"Example.Film.2020.1080p.WEB-DL-GRP.mkv": (90, 50)})
    gid = _grab(conn, movie=movie, release="Example.Film.2020.1080p.WEB-DL-GRP")
    conn.execute("UPDATE engine_grabs SET origin = 'upgrade' WHERE id = ?", (gid,))
    read = lambda path: 60 * 60.0 if path == old else download(path)  # noqa: E731
    importer = _importer(conn, read=read, minutes=100)
    importer.import_job(_job(), str(job))
    assert _film_now(conn, movie) == old and len(_asked(conn).replaces) == 1

    actions.use_kept(
        conn, "on", "trk-1", replace=_asked(conn).replaces, now=datetime.fromisoformat(NOW),
        client=None, mapper=PathMapper([]),
    )  # fmt: skip
    assert importer.import_job(_job(), str(job)).result is Result.IMPORTED
    assert _film_now(conn, movie) != old and not old.exists()


@pytest.mark.parametrize(
    ("name", "there"),
    [("1of2", None), ("1080p", 90), ("1080p", 0)],
    ids=["named as a part", "half of the file there", "beside a file nobody can measure"],
)
def test_what_more_than_the_listed_runtime_shows_to_be_a_part_cannot_be_used(
    conn, lib, show, name, there
):
    root, job = lib
    _, eps = show
    if there is not None:
        _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    half = f"Example.Show.S01E01.{name}.WEB-DL-GRP.mkv"
    _video(job / half)
    gid = _grab(conn, [eps[0]])
    read = _reads({half: 50 * 60.0, "old.mkv": (there or 0) * 60.0})

    _importer(conn, read=read, minutes=100).import_job(_job(), str(job))

    assert state.get_grab(conn, gid)["state"] == "held" and _asked(conn) is None


@pytest.mark.parametrize("name", ["Part.1", "Pt1", "1of2"])
@pytest.mark.parametrize("known", ["a file", "a runtime"])
def test_a_lone_half_is_told_by_how_long_the_shows_other_episodes_run(conn, lib, show, name, known):
    root, job = lib
    _, eps = show
    conn.execute("UPDATE engine_episodes SET title = 'Pilot'")
    conn.commit()
    if known == "a file":
        _old_file(conn, root, [eps[1]], "Season 1/other.mkv")
    else:
        conn.execute("UPDATE engine_episodes SET runtime_minutes = 45 WHERE id = ?", (eps[1],))
        conn.commit()
    half = f"Example.Show.S01E01.{name}.mkv"
    _video(job / half)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=_reads({half: 22 * 60.0, "other.mkv": 2640.0})).import_job(
        _job(), str(job)
    )
    assert _current(conn, eps[0]) is None and not result.folder_removable
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])


@pytest.mark.parametrize("name", ["Part.1", "1of2", "cd1"])
@pytest.mark.parametrize("runtime", [None, 18], ids=["no runtime", "one far too low"])
def test_a_part_never_replaces_a_file_whose_length_cannot_be_read(conn, lib, show, name, runtime):
    root, job = lib
    _, eps = show
    conn.execute("UPDATE engine_episodes SET title = 'Pilot'")
    conn.commit()
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    half, extra = f"Example.Show.S01E01.{name}.mkv", "Example.Show.S01E01.Making.Of.mkv"
    _video(job / half, b"x" * 100)
    _video(job / extra)  # nor does what lies beside it
    gid = _grab(conn, [eps[0]])
    read = _reads({half: 22 * 60.0, extra: 25 * 60.0})

    result = _importer(conn, read=read, minutes=runtime).import_job(_job(), str(job))

    assert _current(conn, eps[0])["id"] == old and not result.folder_removable
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])


@pytest.fixture
def lengths():
    """The minutes of each file by its size, whatever its name, and what reads them."""
    known = {}

    def read(path):
        minutes = known[path.stat().st_size]
        return None if minutes is None else minutes * 60.0

    return known, read


@pytest.mark.parametrize(
    ("name", "minutes", "taken"),
    [
        ("a8f3k2.mkv", 42.5, True),
        ("a8f3k2.mkv", 40, False),
        ("a8f3k2.mkv", 21, False),
        ("Example.Show.S01E01.1of2.mkv", 42, False),
    ],
)
def test_an_upgrade_as_long_as_the_library_file_is_whole_though_the_stored_runtime_is_wrong(
    conn, lib, show, lengths, name, minutes, taken
):
    root, job = lib
    _, eps = show
    known, read = lengths
    known |= {9: 42, 100: minutes}
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    conn.execute("UPDATE engine_episodes SET title = NULL")
    conn.commit()
    _video(job / name, b"x" * 100)
    _grab(conn, [eps[0]])
    result = _importer(conn, read=read, minutes=88).import_job(_job(), str(job))
    assert result.result is (Result.IMPORTED if taken else Result.FAILED)
    assert (_current(conn, eps[0])["id"] != old) is taken


def test_a_short_upgrade_is_not_judged_while_the_library_file_is_away(conn, lib, show, lengths):
    root, job = lib
    _, eps = show
    known, read = lengths
    known |= {9: 42, 100: 42}
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / "a8f3k2.mkv", b"x" * 100)
    gid = _grab(conn, [eps[0]])
    for name in ("Other Show", "Example Show"):
        (root / name).rename(root.parent / name)
    result = _importer(conn, read=read, minutes=88).import_job(_job(), str(job))
    assert result.result is Result.HELD and "not mounted" in result.detail
    assert state.get_grab(conn, gid)["state"] == "held"


def _short_one(conn, lib, ep, read, release, tracking, name, size):
    """Imports a release of one file of *size*, its folder kept as the watcher records it."""
    folder = lib[0] / ".mediaman-incoming" / "mm-tv" / tracking
    names = [name] if isinstance(name, str) else name
    for n, one in enumerate(names):
        _video(folder / one, b"x" * (size + n))
    gid = _grab(conn, [ep], release=release, tracking=tracking)
    result = _importer(conn, read=read, minutes=120).import_job(_job(tracking), str(folder))
    if result.folder is run.Folder.KEPT:
        watcher._keep_folder(conn, str(folder), {"videos": [], "bytes": size, "by": [tracking]})
    return gid, folder, result.result


@pytest.mark.parametrize(
    ("release", "name", "size", "minutes", "taken"),
    [
        ("Example.Show.S01E01.720p.WEB-DL-OTHER", "b.mkv", 200, 41.5, True),
        ("Example.Show.S01E01.720p.WEB-DL-OTHER", "b.mkv", 200, 39, False),
        ("Example.Show.S01E01.720p.WEB-DL-GRP", "b.mkv", 200, 42, False),
        ("Example.Show.S01E01.720p.WEB-DL", "b.mkv", 200, 42, False),
        # The first group's file under another name, and the same bytes.
        ("Example.Show.S01E01.720p.WEB-DL-OTHER", "Example.Show.S01E01-GRP.mkv", 200, 42, False),
        ("Example.Show.S01E01.720p.WEB-DL-OTHER", "b.mkv", 100, 42, False),
        ("Example.Show.S01E01.720p.WEB-DL-OTHER", "Example.Show.S01E01.cd1.mkv", 200, 42, False),
        # Two of one length may be two halves.
        ("Example.Show.S01E01.720p.WEB-DL-OTHER", ["b.mkv", "c.mkv"], 200, 42, False),
    ],
)
def test_a_second_video_of_one_length_by_another_group_is_whole_and_no_other_is(
    conn, lib, show, lengths, release, name, size, minutes, taken
):
    _, eps = show
    known, read = lengths
    known |= {100: 42, 200: minutes, 201: minutes}
    conn.execute("UPDATE engine_episodes SET title = NULL")
    conn.commit()
    first = ("Example.Show.S01E01.1080p.WEB-DL-GRP", "trk-a", "a.mkv", 100)
    held, folder, result = _short_one(conn, lib, eps[0], read, *first)
    assert result is Result.FAILED
    result = _short_one(conn, lib, eps[0], read, release, "trk-b", name, size)[2]
    assert result is (Result.IMPORTED if taken else Result.FAILED)
    assert (_current(conn, eps[0]) is not None) is taken
    # The first stays where a person sees it.
    grab = state.get_grab(conn, held)
    assert is_not_placed(grab["state"], grab["last_error"]) and (folder / "a.mkv").exists()


@pytest.mark.parametrize(("first", "library"), [("cd1.mkv", None), (["a.mkv", "b.mkv"], None),
                                                ("a.mkv", 110), ("a.mkv", "unread")])  # fmt: skip
def test_two_halves_of_one_length_are_no_whole_where_anything_says_they_are_halves(
    conn, lib, show, lengths, first, library
):
    root, _job_folder = lib
    _, eps = show
    known, read = lengths
    known |= {100: 55, 101: 55, 200: 55, 9: None if library == "unread" else library}
    if library is not None:
        old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _short_one(conn, lib, eps[0], read, "Example.Show.S01E01.1080p.WEB-DL-GRP", "trk-a", first, 100)
    second = ("Example.Show.S01E01.1080p.WEB-DL-OTHER", "trk-b", "d.mkv", 200)
    assert _short_one(conn, lib, eps[0], read, *second)[2] is Result.FAILED
    assert library is None or _current(conn, eps[0])["id"] == old


@pytest.mark.parametrize(
    ("runtime", "library", "files"),
    [
        # Discs of a longer cut than the stored runtime is of.
        (179, 179, {"Example.Film.Disc.1.mkv": (90, 106), "Example.Film.Disc.2.mkv": (110, 129)}),
        (179, 179, {"Example.Film.cd2.mkv": (110, 129)}),
        (179, 179, {"vid1.mkv": (90, 106), "vid2.mkv": (110, 129)}),
        # No runtime is known, but the library's file tells.
        (None, 100, {"a8f3k2.mkv": (90, 3)}),
        (None, 100, {"a8f3k2.mkv": (90, 64)}),
        (None, 100, {"Example.Film.cd2.mkv": (90, 70)}),
        # The stored runtime is about that of a part.
        (100, 190, {"Example.Film.2020.1080p.cd1.mkv": (90, 95)}),
        (70, 190, {"a8f3k2.mkv": (90, 66)}),
        (100, 140, {"Example.Film.2020.1080p.cd1.mkv": (90, 95)}),
        # The library's file is only a half, and so is the new one.
        (190, 95, {"Example.Film.2020.1080p.cd1.mkv": (90, 95)}),
    ],
)
def test_a_part_that_runs_long_or_against_no_known_runtime_never_replaces_the_film(
    conn, library_film, lengths, runtime, library, files
):
    movie, old, job = library_film
    read = _download(job, files)
    old.write_bytes(b"x" * 15)
    _grab(conn, movie=movie, release="Example.Film.2020.1080p.WEB-DL-GRP")

    def reads(path):
        return library * 60.0 if path == old else read(path)

    result = _importer(conn, read=reads, minutes=runtime).import_job(_job(), str(job))
    assert result.result is Result.FAILED and not result.folder_removable
    assert _film_now(conn, movie) == old and old.exists()
    [(why,)] = conn.execute("SELECT last_error FROM engine_grabs").fetchall()
    assert "it runs " in why


@pytest.mark.parametrize(("runtime", "library"), [(100, 130), (130, 130), (None, 130), (100, 50)])
def test_a_shorter_cut_replaces_a_longer_one_and_a_whole_film_replaces_a_half(
    conn, library_film, lengths, runtime, library
):
    movie, old, job = library_film
    read = _download(job, {"a8f3k2.mkv": (900, 101)})
    old.write_bytes(b"x" * 15)
    _grab(conn, movie=movie, release="Example.Film.2020.1080p.WEB-DL-GRP")
    _importer(
        conn, read=lambda p: library * 60.0 if p == old else read(p), minutes=runtime
    ).import_job(_job(), str(job))
    assert _film_now(conn, movie).stat().st_size == 900 * 1024 * 1024 and not old.exists()


def test_a_file_named_as_two_episodes_never_replaces_a_far_longer_one_of_the_first(conn, lib, show):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/first.mkv")
    read = _download(job, {"Example.Show.S01E01E02.mkv": (90, 25)})
    _grab(conn, eps)
    result = _importer(
        conn, read=lambda path: 2640.0 if path.name == "first.mkv" else read(path)
    ).import_job(_job(), str(job))
    assert result.result is Result.FAILED and _current(conn, eps[0])["id"] == old


@pytest.mark.parametrize(
    ("runtime", "files"),
    [
        (100, {"film.mkv": (900, 100), "Film.Making.Of.1080p.BluRay.mkv": (100, 68)}),
        (100, {"Film.720p.mkv": (900, 100), "Film.Documentary.1080p.mkv": (100, 68)}),
        (None, {"film.mkv": (900, 100), "Film.Making.Of.1080p.BluRay.mkv": (100, 68)}),
        (100, {"film.mkv": (900, 100), "Film.Making.Of.1080p.mkv": (100, 97)}),
        (140, {"film.mkv": (900, 100), "Film.Making.Of.1080p.BluRay.mkv": (100, 95)}),
    ],
)
def test_an_extra_whose_name_states_a_better_quality_is_not_the_film(
    conn, library_film, runtime, files
):
    movie, _old, job = library_film
    read = _download(job, files)
    _grab(conn, movie=movie, release="Example.Film.2020.1080p.WEB-DL-GRP")
    result = _importer(conn, read=read, minutes=runtime).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert _film_now(conn, movie).stat().st_size == 900 * 1024 * 1024
    assert not result.folder_removable


def test_a_part_of_an_episode_that_runs_most_of_its_slot_is_not_the_episode(conn, lib, show):
    _, job = lib
    _, eps = show
    conn.execute("UPDATE engine_episodes SET title = 'Pilot'")
    conn.commit()
    files = {"Example.Show.S01E01.Part.1.mkv": (90, 42), "Example.Show.S01E01.Part.2.mkv": (90, 40)}
    read = _download(job, files)
    _grab(conn, [eps[0]])
    result = _importer(conn, read=read, minutes=60).import_job(_job(), str(job))
    assert result.result is Result.FAILED and _current(conn, eps[0]) is None


def test_a_library_file_of_two_episodes_says_nothing_of_how_long_one_runs(conn, lib, show):
    root, job = lib
    _, eps = show
    _old_file(conn, root, eps, "Season 1/both.mkv")
    read = _download(job, {"Example.Show.S01E01.mkv": (90, 44)})
    _grab(conn, [eps[0]])
    result = _importer(
        conn, read=lambda path: 5280.0 if path.name == "both.mkv" else read(path)
    ).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED


def test_what_a_download_left_of_an_episode_it_gave_is_no_second_video_of_it(
    conn, lib, show, lengths
):
    root, _job_folder = lib
    _, eps = show
    known, read = lengths
    known |= {300: 110, 301: 55, 200: 55}
    names = ["Example.Show.S01E01.mkv", "Example.Show.S01E01.PROPER.mkv"]
    first = ("Example.Show.S01E01.1080p.WEB-DL-GRP", "trk-a", names, 300)
    assert _short_one(conn, lib, eps[0], read, *first)[2] is Result.IMPORTED
    (root / "Example Show" / _current(conn, eps[0])["relative_path"]).unlink()
    conn.execute("UPDATE engine_episodes SET file_id = NULL")
    conn.commit()
    second = ("Example.Show.S01E01.1080p.WEB-DL-OTHER", "trk-b", "d.mkv", 200)
    assert _short_one(conn, lib, eps[0], read, *second)[2] is Result.FAILED


def test_a_language_and_its_channels_are_no_part_of_an_episode(conn, lib, show):
    _, job = lib
    _, eps = show
    read = _download(job, {"Example.Show.S01E01.1080p.WEB-DL.DUAL.PT5.1-GRP.mkv": (90, 44)})
    _grab(conn, [eps[0]])
    assert _importer(conn, read=read).import_job(_job(), str(job)).result is Result.IMPORTED


def test_a_file_that_goes_while_the_folder_is_looked_through_does_not_make_it_empty(
    conn, lib, show, monkeypatch
):
    _, job = lib
    _, eps = show
    read = _download(job, {"a.mkv": (90, 22)})
    _grab(conn, [eps[0]])
    importer = _importer(conn, read=read, minutes=45)
    importer.import_job(_job(), str(job))

    def gone(root):
        raise FileNotFoundError(root / "a.nfo")

    monkeypatch.setattr(run, "video_files", gone)
    state_now = "UPDATE engine_grabs SET state = 'failed', our_fault = 0"
    conn.execute(state_now)
    conn.commit()
    assert not importer.import_job(_job(), str(job)).folder_removable
    shutil.rmtree(job)
    assert importer.import_job(_job(), str(job)).folder_removable


def test_a_failed_download_judged_only_later_is_then_held_for_a_person(conn, lib, show):
    root, job = lib
    _, eps = show
    read = _download(job, {"a.mkv": (90, 22)})
    gid = _grab(conn, [eps[0]])
    presence.note_seen(conn, lambda _: False)
    (root / "Other Show").rename(root.parent / "away")
    importer = _importer(conn, read=read, minutes=45)
    assert importer.import_job(_job(), str(job)).folder is run.Folder.UNJUDGED
    assert state.get_grab(conn, gid)["state"] == "failed"
    (root.parent / "away").rename(root / "Other Show")
    importer.import_job(_job(), str(job))
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])
    assert "runs 22 of 45 minutes" in grab["last_error"]


@pytest.mark.parametrize(("left", "goes"), [(8000, False), (100, True)])
def test_archives_far_larger_than_what_came_out_of_an_unpacked_download_keep_its_folder(
    conn, lib, show, left, goes
):
    _, job = lib
    _, eps = show
    read = _download(job, {"a.mkv": (90, 44), "sample.mkv": (5, 1)})
    if not goes:
        (job / "a.mkv").unlink()
    with (job / "inner.rar").open("wb") as archive:
        archive.truncate(left * 1024 * 1024)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=read, minutes=45).import_job(_job(unpacked=True), str(job))
    assert result.folder_removable is goes
    if not goes:
        assert "archives" in state.get_grab(conn, gid)["last_error"]


FILM = "Example.Film.2020.2160p.BluRay.x265-GRP"


@pytest.fixture
def film(conn, tmp_path):
    """A movie whose current file sits where its upgrade will go: movie names carry no
    quality, so every movie upgrade takes the old file's name."""
    root = tmp_path / "movies"
    root_id = store.add_root_folder(conn, "movie", str(root), NOW)
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", year=2020, now=NOW,
                            root_folder_id=root_id, path="Example Film (2020)")  # fmt: skip
    old = _video(root / "Example Film (2020)" / "Example Film 2020.mkv", b"old film")
    old_id = store.add_movie_file(conn, movie, old.name, NOW, quality_name="HDTV-720p")
    job = root / ".mediaman-incoming" / "mm-movies" / "job"
    _video(job / f"{FILM}.mkv", b"new film")
    gid = _grab(conn, movie=movie, release=FILM)
    return gid, movie, old_id, old, job


def _needs_copy(*_a, **_k):
    return Failed(Failure.NEEDS_COPY, "another disk")


def test_a_same_name_upgrade_waiting_for_its_copy_leaves_the_old_file_in_place(conn, film):
    gid, _, _, old, job = film
    result = _importer(conn, move=_needs_copy).import_job(_job(), str(job))
    assert result.result is Result.COPYING
    assert old.read_bytes() == b"old film"
    assert not Path(aside_path(str(old))).exists()
    (step_id, _, target, aside) = result.copies[0]
    assert (target, aside) == (str(old), aside_path(str(old)))


def test_a_same_name_upgrade_whose_copy_is_made_swaps_the_files_and_deletes_the_old(conn, film):
    gid, movie, old_id, old, job = film
    copying = _importer(conn, move=_needs_copy).import_job(_job(), str(job))
    ((step_id, src, target, aside),) = copying.copies
    made = transfer(src, target, keep_source=True, aside=aside)
    result = _importer(conn).resume(gid, {step_id: made})
    assert result.result is Result.IMPORTED
    assert old.read_bytes() == b"new film"
    assert not Path(aside).exists()
    assert store.get_movie(conn, movie)["file_id"] != old_id


def test_a_same_name_upgrade_whose_download_vanished_keeps_the_old_file_at_its_name(conn, film):
    gid, movie, old_id, old, job = film
    _importer(conn, move=_needs_copy).import_job(_job(), str(job))
    (job / f"{FILM}.mkv").unlink()
    result = _importer(conn).resume(gid)
    assert result.result is Result.HELD
    assert old.read_bytes() == b"old film"
    assert not (job / f"{FILM}.mkv").exists()
    assert store.get_movie(conn, movie)["file_id"] == old_id


def test_an_old_file_still_holding_another_episode_is_kept_with_its_subtitles(conn, lib, show):
    root, job = lib
    _, eps = show
    _old_file(conn, root, eps, "Season 1/Example Show - S01E01-E02.mkv")
    subtitle = _video(root / "Example Show" / "Season 1" / "Example Show - S01E01-E02.en.srt")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED and not result.old_files_waiting
    kept = root / "Example Show" / _current(conn, eps[1])["relative_path"]
    assert kept.read_bytes() == b"old video" and subtitle.exists()


def test_an_old_file_of_the_new_files_name_still_holding_another_episode_stays_in_sight(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    name = "Season 1/Example Show - S01E01 - Part 1 WEBDL-1080p.mkv"
    _old_file(conn, root, eps, name)
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    _importer(conn).sweep_leftovers()
    new = root / "Example Show" / _current(conn, eps[0])["relative_path"]
    kept = root / "Example Show" / _current(conn, eps[1])["relative_path"]
    assert new.read_bytes() == b"new video" and kept.read_bytes() == b"old video"
    assert not kept.name.startswith(".")


def test_the_sweep_brings_back_a_current_old_file_whose_name_is_taken_under_a_free_one(
    conn, lib, show
):
    root, _ = lib
    _, eps = show
    _, target, aside = _left_aside(conn, root, eps, "failed")
    target.write_bytes(b"another file")
    _importer(conn).sweep_leftovers()
    kept = root / "Example Show" / _current(conn, eps[0])["relative_path"]
    assert kept.read_bytes() == b"old video" and not aside.exists()
    assert target.read_bytes() == b"another file"


def test_an_imported_grab_whose_old_file_still_waits_keeps_a_folder_with_a_file_left(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def busy(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    first = _importer(conn, delete=busy).import_job(_job(), str(job))
    assert first.result is Result.IMPORTED and first.old_files_waiting
    _video(job / "Example.Show.S01E07.mkv")
    again = _importer(conn, delete=busy).import_job(_job(), str(job))
    assert again.result is Result.IMPORTED and not again.folder_removable


def test_an_import_held_for_room_goes_through_when_handed_over_again(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    full = _importer(conn, move=lambda *_a, **_k: Failed(Failure.NO_ROOM, "full"))
    assert full.import_job(_job(), str(job)).result is Result.HELD
    assert state.get_grab(conn, gid)["last_error"].startswith("no_room:")

    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED

    assert state.get_grab(conn, gid)["state"] == "imported"
    assert _current(conn, eps[0]) is not None


def test_a_copy_beside_a_file_nothing_can_be_told_of_does_not_fail_its_release(conn, lib, show):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    for name in (f"{RELEASE}.mkv", f"{RELEASE}.duplicate1.mkv"):
        _video(job / name, b"x" * 100)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: None).import_job(_job(), str(job))
    assert result.result is Result.HELD
    assert state.get_grab(conn, gid)["last_error"] == UNREAD_RUNTIME
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_smaller_file_of_an_imported_name_stays_at_the_next_start(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    _video(job / f"{RELEASE}.duplicate1.mkv", b"x" * 40)
    assert not _importer(conn).import_job(_job(), str(job)).folder_removable


@pytest.mark.parametrize(
    "files",
    [
        ["film.iso"],
        ["disc.img", "setup.exe", "pack.zip"],
        ["VIDEO_TS/VTS_01_1.VOB"],
        ["film.bin", "film.cue"],
        ["film.nrg"],
        ["film.mdf"],
        ["film.evo"],
        ["Film/BDMV/STREAM/00001.m2ts"],
    ],
)
def test_a_disc_is_held_for_a_person_and_never_removed_by_itself(conn, lib, show, files):
    _, job = lib
    _, eps = show
    for name in files:
        _video(job / name, b"x" * (5 if name == "pack.zip" else 90))
    gid = _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.FAILED and not result.folder_removable
    grab = state.get_grab(conn, gid)
    assert is_not_placed(grab["state"], grab["last_error"])
    assert _current(conn, eps[0]) is None


def test_a_disc_beside_the_episode_keeps_the_folder_of_the_import(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    _video(job / "extras.iso")
    _grab(conn, [eps[0]])
    for _ in range(2):
        result = _importer(conn).import_job(_job(), str(job))
        assert result.result is Result.IMPORTED and not result.folder_removable


@pytest.mark.parametrize("how", ["evicted", "unwanted", "its episodes unwanted"])
def test_dropping_what_a_held_download_was_for_drops_it_too(conn, lib, show, how):
    _, job = lib
    series, eps = show
    _video(job / "film.iso")
    gid = _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    if how == "evicted":
        dropped = wanted.mark_evicted(conn, "series", series, 1, NOW)
    elif how == "unwanted":
        dropped = wanted.unmonitor(conn, "series", series, None, NOW)
    else:
        dropped = wanted.set_episodes_wanted(conn, series, [(1, 1)], False)
    assert dropped == [gid]


def test_nothing_is_judged_while_the_library_is_not_mounted(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    shutil.rmtree(root / "Example Show")
    (root / "Other Show").rmdir()
    (root / ".mediaman-root").unlink(missing_ok=True)
    assert not _importer(conn).import_job(_job(), str(job)).folder_removable


def test_an_import_whose_old_file_waits_keeps_its_folder_while_the_library_is_not_mounted(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def busy(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    assert _importer(conn, delete=busy).import_job(_job(), str(job)).old_files_waiting
    _video(job / "Example.Show.S01E07.mkv")
    shutil.rmtree(root / "Example Show")
    (root / "Other Show").rmdir()
    (root / ".mediaman-root").unlink()
    assert not _importer(conn).import_job(_job(), str(job)).folder_removable


def test_a_folder_that_cannot_be_read_stays(conn, lib, show, monkeypatch):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    _importer(conn).import_job(_job(), str(job))
    monkeypatch.setattr(select, "MAX_ENTRIES", 0)
    _video(job / "left.mkv")
    assert not _importer(conn).import_job(_job(), str(job)).folder_removable


@pytest.mark.parametrize(
    "left", [".hidden/film.mkv", "x7f3a9", "film.wtv", "rest.rar", "Other/Example.Show.S01E07.mkv"]
)
def test_what_may_hold_a_video_nobody_looked_at_keeps_the_folder_of_an_import(
    conn, lib, show, left
):
    _, job = lib
    _, eps = show
    for name, size in ((f"{RELEASE}.mkv", 100), (left, 60)):
        with _video(job / name).open("wb") as file:
            file.truncate(size * 1024 * 1024)
    _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(unpacked=left != "rest.rar"), str(job))
    assert result.result is Result.IMPORTED and not result.folder_removable


def test_a_kept_pack_goes_only_once_none_of_its_seasons_is_wanted(conn, lib, show):
    _, job = lib
    series, eps = show
    other = store.add_episode(conn, series, 2, 1)
    _video(job / "disc.iso")
    gid = _grab(conn, [eps[0], other])
    _importer(conn).import_job(_job(), str(job))
    assert wanted.mark_evicted(conn, "series", series, 1, NOW) == []
    assert wanted.unmonitor(conn, "series", series, [2], NOW) == [gid]


def test_only_a_finished_grab_with_no_step_open_is_a_look_through_its_folder(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    importer = _importer(conn)
    assert not importer.is_look_over("trk-1")
    importer.import_job(_job(), str(job))
    assert importer.is_look_over("trk-1")


@pytest.mark.parametrize("disk", ["sound", "failing"])
def test_the_old_file_goes_only_once_the_new_one_and_its_folder_are_on_the_disk(
    conn, film, monkeypatch, disk
):
    gid, _movie, _old_id, old, job = film
    new = (job / f"{FILM}.mkv").stat().st_ino
    synced: set[int] = set()
    real = os.fsync

    def fsync(fd):
        inode = os.fstat(fd).st_ino
        if disk == "failing" and inode == new:
            raise OSError(errno.EIO, "Input/output error")
        real(fd)
        synced.add(inode)

    monkeypatch.setattr(os, "fsync", fsync)
    at_delete: list[set[int]] = []

    def delete(items, **kw):
        at_delete.append(set(synced))
        return delete_tracked_files(items, **kw)

    result = _importer(conn, delete=delete).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    if disk == "sound":
        assert {new, old.parent.stat().st_ino} <= at_delete[0] and not result.old_files_waiting
    else:
        assert at_delete == [] and result.old_files_waiting
        assert Path(aside_path(str(old))).read_bytes() == b"old film"
        monkeypatch.setattr(os, "fsync", real)
        _importer(conn, delete=delete).resume(gid)
        assert len(at_delete) == 1 and not Path(aside_path(str(old))).exists()
