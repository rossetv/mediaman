"""The import run: place, record, then remove what was replaced, and resume after a crash."""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from mediaman.domain.disks import faults
from mediaman.domain.engine import failures, state
from mediaman.domain.engine.clients.base import (
    DownloadJob,
    JobStatus,
)
from mediaman.domain.engine.failures import UNREAD_RUNTIME
from mediaman.domain.engine.importing import run, sample, select
from mediaman.domain.engine.importing.run import (
    NO_VIDEO,
    NOT_A_VIDEO,
    ROOT_MARKER,
    Importer,
    Result,
    aside_path,
    mark_root,
)
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.transfer import Failed, Failure, copy_whole, transfer
from mediaman.domain.engine.library import presence, store, wanted
from mediaman.domain.engine.reasons import plain_reason
from mediaman.domain.eviction.removed import removals
from mediaman.platform.storage import TrackedFilesResult, delete_tracked_files
from tests.helpers.factories import insert_media_item
from tests.helpers.import_steps import begin_step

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


@pytest.mark.parametrize("lost", ["its disk", "the library's disk", "a bad sector"])
def test_a_disk_lost_as_a_video_is_read_blames_no_release(conn, lib, show, monkeypatch, lost):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    if lost == "the library's disk":
        job = root.parent / "downloads" / "Example.Show.S01E01"
        shutil.move(root / ".mediaman-incoming" / "mm-tv" / "Example.Show.S01E01", job)

    def read(path):
        if lost == "a bad sector":
            monkeypatch.setattr(run, "read_parts", _no_answer)
        elif not root.with_name("unplugged").exists():
            root.rename(root.with_name("unplugged"))
            root.mkdir()
        return None

    done = _importer(conn, minutes=50, read=read).import_job(_job(), str(job))

    assert done.result is Result.HELD
    how = "waits" if lost != "a bad sector" else "again"
    assert run.ending(state.get_grab(conn, gid)["last_error"]) == how
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def _no_answer(path):
    raise OSError(errno.EIO, "Input/output error", str(path))


@pytest.mark.parametrize("unread", [1, 9], ids=["once", "each time"])
def test_a_video_that_cannot_be_read_is_read_once_more_before_its_release_is_blamed(
    conn, lib, show, unread
):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    says = [None] * unread + [3000.0] * 9

    importer = _importer(conn, minutes=50, read=lambda _p: says.pop(0))
    done = importer.import_job(_job(), str(job))

    assert done.result is (Result.IMPORTED if unread == 1 else Result.FAILED)
    assert state.get_grab(conn, gid)["last_error"] == (None if unread == 1 else UNREAD_RUNTIME)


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
    assert seen == [(["done"], True)]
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
def test_a_pack_nobody_can_tell_apart_goes_and_is_not_taken_again(
    conn, lib, show, names, alike, wanted, reason
):
    result, grab, asked = _scrambled(conn, lib, show, *names, alike=alike, wanted=wanted)

    assert (grab["state"], grab["last_error"]) == ("failed", reason)
    assert result.folder_removable
    assert conn.execute("SELECT failures FROM engine_wanted_attempts").fetchone()[0] == 1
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


def test_an_old_file_whose_folder_looks_unmounted_is_kept_and_waits(conn, lib, show):
    root, job = lib
    _, eps = show
    (root / "Example Show" / "Mount").mkdir(parents=True)
    old = store.add_episode_file(conn, [eps[0]], "Mount/Season 1/old.mkv", NOW)
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert store.get_episode_file(conn, old)["replaced_by"] == _current(conn, eps[0])["id"]


def test_a_failed_delete_waits_and_the_next_tidy_finishes_it(conn, lib, show):
    root, job = lib
    _, eps = show
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def fails(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    _importer(conn, delete=fails).import_job(_job(), str(job))
    assert state.get_grab(conn, gid)["state"] == "imported"
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
    _importer(conn).sweep_leftovers()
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


def _evicted_during_import(conn, series, eps, root, job, name="old.mkv"):
    old = _old_file(conn, root, [eps[0]], f"Season 1/{name}")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def evict_then_place(src, dest, **kw):
        wanted.mark_evicted(conn, "series", series, 1, NOW)
        return transfer(src, dest, **kw)

    return old, evict_then_place


@pytest.mark.parametrize("name", ["old.mkv", "Example Show - S01E01 - Part 1 WEBDL-1080p.mkv"])
def test_an_old_file_an_evicted_import_could_not_delete_is_deleted_by_the_sweep(
    conn, lib, show, tmp_path, monkeypatch, name
):
    root, job = lib
    series, eps = show
    old, move = _evicted_during_import(conn, series, eps, root, job, name)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    importer = _importer(conn, move=move)
    assert importer.import_job(_job(), str(job)).result is Result.STOPPED
    [kept] = (root / "Example Show" / "Season 1").iterdir()
    assert kept.read_bytes() == b"old video" and store.get_episode_file(conn, old) is not None
    assert (kept.name == name) is (name == "old.mkv")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    importer.sweep_leftovers()
    assert not kept.exists()
    assert store.get_episode_file(conn, old) is None


def test_an_old_file_left_aside_by_a_kill_goes_once_its_title_was_evicted(
    conn, lib, show, tmp_path, monkeypatch
):
    root, job = lib
    series, eps = show
    gid = _same_name_upgrade(conn, job, eps)

    def dies(_src, dest, *, aside, **_kw):
        os.rename(dest, aside)
        raise _Crash

    with pytest.raises(_Crash):
        _importer(conn, move=dies).import_job(_job("trk-1"), str(job))
    wanted.mark_evicted(conn, "series", series, 1, NOW)
    state.set_grab_state(conn, gid, "held", NOW)
    state.set_grab_state(conn, gid, "cancelled", NOW)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "elsewhere"))
    importer = _importer(conn)
    assert importer.resume(gid).result is Result.STOPPED
    [kept] = (root / "Example Show" / "Season 1").iterdir()
    assert kept.read_bytes() == b"old video"

    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    importer.sweep_leftovers()

    assert not kept.exists()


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
    assert _steps(conn, gid) == ["done"]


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


def test_a_download_too_large_to_read_goes(conn, lib, show, monkeypatch):
    _, job = lib
    _, eps = show
    monkeypatch.setattr(select, "MAX_ENTRIES", 1)
    for name in ("a.mkv", "b.mkv"):
        _video(job / name)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.FAILED and result.folder_removable
    grab = state.get_grab(conn, gid)
    assert grab["our_fault"] == 0 and "too many files" in grab["last_error"]
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 1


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


def test_a_download_whose_runtime_cannot_be_read_goes(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: None, minutes=45).import_job(_job(), str(job))
    assert result.result is Result.FAILED and result.folder_removable
    assert state.get_grab(conn, gid)["last_error"] == UNREAD_RUNTIME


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
def test_a_file_that_cannot_be_judged_goes_whatever_lies_beside_it(conn, lib, show, files):
    _, job = lib
    _, eps = show
    for name in files:
        _video(job / name, b"x" * (5 if "sample" in name else 50))
    gid = _grab(conn, eps, release="Example.Show.S01.1080p.WEB-DL.x264-GRP")
    result = _importer(conn, read=_reads(files), minutes=45).import_job(_job(), str(job))
    assert result.result is Result.FAILED and result.folder_removable
    assert state.get_grab(conn, gid)["our_fault"] == 0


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
    record = store.record_episode_file

    def stop_once_recorded(*a, **kw):
        record(*a, **kw)
        raise _Crash

    monkeypatch.setattr(store, "record_episode_file", stop_once_recorded)
    with pytest.raises(_Crash):
        _importer(conn).import_job(_job(), str(job))
    monkeypatch.setattr(store, "record_episode_file", record)
    assert _marked(conn) == {}

    def waits(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    scans: list[str] = []
    importer = _importer(conn, request_scan=scans.append, delete=waits)
    importer.resume(gid)
    importer.resume(gid)

    assert _steps(conn, gid) == ["done"]
    assert (len(scans), _marked(conn)) == (1, {"3": ["S"]})


def test_plex_and_the_library_sync_are_asked_before_the_step_ends(conn, lib, show, monkeypatch):
    _, job = lib
    _, eps = show
    _listed(conn, "S1", 3, 1, show_key="S")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    advance = state.advance_import_step

    def stop_as_it_ends(conn_, step_id, step, now, **kw):
        advance(conn_, step_id, step, now, **kw)
        if step == "done":
            raise _Crash

    monkeypatch.setattr(state, "advance_import_step", stop_as_it_ends)
    scans: list[str] = []
    with pytest.raises(_Crash):
        _importer(conn, request_scan=scans.append).import_job(_job(), str(job))
    assert (len(scans), _marked(conn)) == (1, {"3": ["S"]})


def test_a_title_the_library_sync_does_not_hold_is_marked_for_nothing(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert _marked(conn) == {}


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


def test_an_unchecked_file_is_imported_where_there_is_none_and_goes_where_it_would_replace_one(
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
    assert result.result is Result.FAILED and result.folder_removable
    assert state.get_grab(conn, again)["last_error"] == UNREAD_RUNTIME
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
    assert importer.import_job(_job("trk-2"), str(job)).result is Result.FAILED
    assert _current(conn, eps[1])["id"] == old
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
    assert result.result is Result.IMPORTED and result.folder_removable
    assert _current(conn, eps[0])["id"] == old and _current(conn, eps[1]) is not None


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


def test_a_root_whose_last_title_was_removed_still_takes_a_download(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]], tracking="trk-0")
    assert _importer(conn).import_job(_job("trk-0"), str(job)).result is Result.IMPORTED
    assert (root / ROOT_MARKER).is_file()
    shutil.rmtree(root / "Example Show")
    (root / "Other Show").rmdir()
    conn.execute("UPDATE engine_episodes SET file_id = NULL")
    conn.commit()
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
    """An old file moved aside by an upgrade's step that failed, or is on its way in."""
    old = _old_file(conn, root, [eps[0]], "Season 1/Example Show - S01E01.mkv")
    target = str(root / "Example Show" / "Season 1" / "Example Show - S01E01.mkv")
    aside = aside_path(target, old)
    os.rename(target, aside)
    gid = _grab(conn, [eps[0]])
    step = begin_step(
        conn, gid, "/downloads/x.mkv", NOW, temp_path=aside, target_path=target, old_file_id=old
    )
    state.advance_import_step(conn, step, step_reached, NOW)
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
    old, _, aside = _left_aside(conn, root, eps, "transferring")
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (old,))
    conn.commit()
    _importer(conn).sweep_leftovers()
    assert aside.read_bytes() == b"old video"


@pytest.mark.parametrize("same_name", [False, True], ids=["new-name", "same-name"])
@pytest.mark.parametrize(
    "crash_after", ["transferring", "verified", "the record", "the scan", "done", "the delete"]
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

    def crash_scan(_folder):
        raise _Crash

    def crash_delete(files, **kw):
        delete_tracked_files(files, **kw)
        raise _Crash

    monkeypatch.setattr(state, "advance_import_step", crash_advance)
    if crash_after == "the record":
        monkeypatch.setattr(store, "record_episode_file", crash_record)
    dies = {"the scan": {"request_scan": crash_scan}, "the delete": {"delete": crash_delete}}
    with pytest.raises(_Crash):
        _importer(conn, **dies.get(crash_after, {})).import_job(_job(), str(job))
    monkeypatch.setattr(state, "advance_import_step", advance)
    monkeypatch.setattr(store, "record_episode_file", record)
    olds = list(old_path.parent.glob(".mediaman-old-*")) + [p for p in [old_path] if p.exists()]
    if crash_after in ("transferring", "verified"):
        assert b"old video" in [p.read_bytes() for p in olds]
    after = _importer(conn)
    assert after.unfinished() == [(gid, "trk-1")]
    after.resume(gid)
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
    _grab(conn, [eps[0]])
    result = _importer(conn).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert (root / "Example Show" / "Season 1" / "old.mkv").exists()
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


def test_a_download_that_failed_part_way_through_its_import_has_its_open_step_closed(
    conn, lib, show
):
    root, job = lib
    _, eps = show
    source = _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    state.set_grab_state(conn, gid, "importing", NOW)
    target = root / "Example Show" / "Season 1" / "new.mkv"
    step = begin_step(conn, gid, str(source), NOW, target_path=str(target))
    state.advance_import_step(conn, step, "transferring", NOW)
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    state.set_grab_state(conn, gid, "failed", NOW)
    _importer(conn).import_job(_job(), str(job))
    assert _steps(conn, gid) == ["failed"] and not target.exists()


@pytest.mark.parametrize("request_", ["request_scan", "note_credits"])
def test_a_request_to_plex_that_fails_on_the_database_leaves_the_import_recorded(
    conn, lib, show, request_
):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def locked(_path):
        raise sqlite3.OperationalError("database is locked")

    result = _importer(conn, **{request_: locked}).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert _steps(conn, gid) == ["done"]


def test_an_import_hands_over_its_new_file_for_its_credits(conn, lib, show):
    root, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv", b"new video")
    _grab(conn, [eps[0]])
    noted: list[str] = []
    result = _importer(conn, note_credits=noted.append).import_job(_job(), str(job))
    assert result.result is Result.IMPORTED
    assert [Path(file).read_bytes() for file in noted] == [b"new video"]
    assert Path(noted[0]).parent == root / "Example Show" / "Season 1"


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
        ("a8f3k2.mkv", 36, False),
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
    assert result.result is Result.FAILED and result.folder_removable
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


def test_a_language_and_its_channels_are_no_part_of_an_episode(conn, lib, show):
    _, job = lib
    _, eps = show
    read = _download(job, {"Example.Show.S01E01.1080p.WEB-DL.DUAL.PT5.1-GRP.mkv": (90, 44)})
    _grab(conn, [eps[0]])
    assert _importer(conn, read=read).import_job(_job(), str(job)).result is Result.IMPORTED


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
    _, _, _, old, job = film
    result = _importer(conn, move=_needs_copy).import_job(_job(), str(job))
    assert result.result is Result.COPYING
    assert old.read_bytes() == b"old film"
    ((_, _, target, aside),) = result.copies
    assert target == str(old) and not Path(aside).exists()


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
    assert result.result is Result.IMPORTED
    assert _current(conn, eps[1])["replaced_by"] is None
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


def test_a_copy_beside_a_file_nothing_can_be_told_of_does_not_take_its_place(conn, lib, show):
    root, job = lib
    _, eps = show
    _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    for name in (f"{RELEASE}.mkv", f"{RELEASE}.duplicate1.mkv"):
        _video(job / name, b"x" * 100)
    gid = _grab(conn, [eps[0]])
    result = _importer(conn, read=lambda _p: None).import_job(_job(), str(job))
    assert result.result is Result.FAILED
    assert state.get_grab(conn, gid)["last_error"] == UNREAD_RUNTIME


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
    old = _old_file(conn, root, [eps[0]], "Season 1/old.mkv")
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])

    def busy(files, **_kw):
        return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])

    _importer(conn, delete=busy).import_job(_job(), str(job))
    assert store.get_episode_file(conn, old) is not None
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

    def unreadable(_path):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "scandir", unreadable)
    assert not _importer(conn).import_job(_job(), str(job)).folder_removable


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
    gid, _movie, old_id, old, job = film
    aside = Path(aside_path(str(old), old_id))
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
        assert {new, old.parent.stat().st_ino} <= at_delete[0]
    else:
        assert at_delete == []
        assert aside.read_bytes() == b"old film"
        monkeypatch.setattr(os, "fsync", real)
        _importer(conn, delete=delete).resume(gid)
        assert len(at_delete) == 1 and not aside.exists()


def test_a_special_numbered_as_another_source_numbers_it_is_filed_by_its_title(conn, lib, show):
    _, job = lib
    series, _eps = show
    store.add_episode(conn, series, 0, 1, title="Behind the Door")
    supper = store.add_episode(conn, series, 0, 3, title="The Frost Supper")
    release = "Example.Show.S00E01.The.Frost.Supper.1080p.WEB-DL.x264-GRP"
    _video(job / f"{release}.mkv")
    _grab(conn, [supper], release=release)
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert _current(conn, supper) is not None


# --- the disk a grab was sent to -------------------------------------------------


@pytest.fixture
def second(conn, tmp_path, lib, show):
    """A second tv folder, on a disk of its own; the show's home stays the first."""
    root = tmp_path / "Archive" / "tv"
    root.mkdir(parents=True)
    (root / "Other Show").mkdir()
    return root, store.add_root_folder(conn, "tv", str(root), NOW)


def _sent_to(conn, root_id, episodes, **kw):
    gid = _grab(conn, episodes, **kw)
    conn.execute("UPDATE engine_grabs SET root_folder_id = ? WHERE id = ?", (root_id, gid))
    conn.commit()
    return gid


def test_a_download_goes_to_the_disk_it_was_sent_to(conn, lib, show, second):
    _, job = lib
    _, eps = show
    root, root_id = second
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    _sent_to(conn, root_id, [eps[0]])
    scans = []

    result = _importer(conn, request_scan=scans.append).import_job(_job(), str(job))

    assert result.result is Result.IMPORTED
    row = _current(conn, eps[0])
    placed = root / "Example Show" / row["relative_path"]
    assert row["root_folder_id"] == root_id and placed.read_bytes() == b"x" * 100
    assert scans == [str(placed.parent)]


def test_a_better_copy_on_another_disk_replaces_the_old_file_there(conn, lib, show, second):
    home, job = lib
    _, eps = show
    root, root_id = second
    old = _old_file(conn, home, [eps[0]], "old.mkv")
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    _sent_to(conn, root_id, [eps[0]])

    result = _importer(conn, trash_stays=lambda: True).import_job(_job(), str(job))

    assert result.result is Result.IMPORTED
    assert not (home / "Example Show" / "old.mkv").exists()
    assert store.get_episode_file(conn, old) is None
    assert (root / "Example Show" / _current(conn, eps[0])["relative_path"]).exists()


def test_the_old_file_of_a_disk_that_is_away_stays_on_record(conn, lib, show, second, tmp_path):
    home, job = lib
    _, eps = show
    _, root_id = second
    old = _old_file(conn, home, [eps[0]], "old.mkv")
    kept = tmp_path / "Archive" / "job"
    shutil.move(job, kept)
    _video(kept / f"{RELEASE}.mkv", b"x" * 100)
    away = tmp_path / "unplugged"
    home.rename(away)
    home.mkdir()
    _sent_to(conn, root_id, [eps[0]])

    result = _importer(conn, trash_stays=lambda: True).import_job(_job(), str(kept))

    assert result.result is Result.IMPORTED
    assert store.get_episode_file(conn, old)["replaced_by"] == _current(conn, eps[0])["id"]
    assert (away / "Example Show" / "old.mkv").exists()


def test_a_download_waits_for_the_disk_it_was_sent_to(conn, lib, show, second, tmp_path):
    _, job = lib
    _, eps = show
    root, root_id = second
    mark_root(str(root))
    _video(job / f"{RELEASE}.mkv", b"x" * 100)
    gid = _sent_to(conn, root_id, [eps[0]])
    away = tmp_path / "unplugged"
    root.rename(away)
    root.mkdir()
    importer = _importer(conn)

    held = importer.import_job(_job(), str(job))

    assert held.result is Result.HELD and _current(conn, eps[0]) is None
    grab = state.get_grab(conn, gid)
    assert run.waits_for_disk(grab["state"], grab["last_error"])

    root.rmdir()
    away.rename(root)
    assert importer.import_job(_job(), str(job)).result is Result.IMPORTED
    assert _current(conn, eps[0])["root_folder_id"] == root_id


@pytest.mark.parametrize("how", ["renamed", "renamed with an error", "copied"])
def test_a_file_placed_as_its_disk_goes_is_recorded_once_the_disk_is_back(
    conn, lib, show, tmp_path, how
):
    root, job = lib
    _, eps = show
    if how == "copied":
        job = Path(shutil.move(job, tmp_path / "downloads"))
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    away = tmp_path / "unplugged"

    def unplug():
        root.rename(away)
        root.mkdir()

    def move(src, dest, **kw):
        if how == "copied":
            return Failed(Failure.NEEDS_COPY, src)
        placed = transfer(src, dest, **kw)
        unplug()
        return placed if how == "renamed" else Failed(Failure.IO_ERROR, "the disk went")

    importer = _importer(conn, move=move)
    held = importer.import_job(_job(), str(job))
    if how == "copied":
        ((step_id, src, target, _aside),) = held.copies
        made = copy_whole(src, target, progress=lambda *_: None, stop=lambda: False)
        unplug()
        held = importer.resume(gid, {step_id: made})

    grab = state.get_grab(conn, gid)
    assert held.result is Result.HELD and run.waits_for_disk(grab["state"], grab["last_error"])
    assert _current(conn, eps[0]) is None

    root.rmdir()
    away.rename(root)
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    row = _current(conn, eps[0])
    assert (root / "Example Show" / row["relative_path"]).read_bytes() == b"new video"
    assert _steps(conn, gid) == ["done"]


@pytest.mark.parametrize("left", [b"new", b""], ids=["cut short", "emptied"])
@pytest.mark.parametrize("old_name", ["the same name", "another name"])
@pytest.mark.parametrize("how", ["renamed", "copied"])
def test_a_new_file_its_disk_broke_as_it_went_is_taken_away_and_the_old_one_stays(
    conn, lib, show, tmp_path, left, old_name, how
):
    root, job = lib
    _, eps = show
    if how == "copied":
        job = Path(shutil.move(job, tmp_path / "downloads"))
    name = "Season 1/Example Show - S01E01 - Part 1 WEBDL-1080p.mkv"
    _old_file(conn, root, [eps[0]], name if old_name == "the same name" else "Season 1/old.mkv")
    old = _current(conn, eps[0])
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])
    away = tmp_path / "unplugged"

    def unplug(target):
        Path(target).write_bytes(left)
        root.rename(away)
        root.mkdir()

    def move(src, dest, **kw):
        if how == "copied":
            return Failed(Failure.NEEDS_COPY, src)
        placed = transfer(src, dest, **kw)
        unplug(dest)
        return placed

    importer = _importer(conn, move=move)
    held = importer.import_job(_job(), str(job))
    if how == "copied":
        ((step_id, src, target, aside),) = held.copies
        made = transfer(src, target, copy=True, aside=aside)
        unplug(target)
        held = importer.resume(gid, {step_id: made})
    assert held.result is Result.HELD
    root.rmdir()
    away.rename(root)

    after = _importer(conn).import_job(_job(), str(job))

    assert after.result is Result.HELD
    why = state.get_grab(conn, gid)["last_error"]
    assert run.ending(why) == "again" and "didn’t match" in plain_reason(why)
    assert dict(_current(conn, eps[0])) == dict(old)
    folder = root / "Example Show" / "Season 1"
    assert [p.name for p in folder.iterdir()] == [Path(old["relative_path"]).name]
    assert (root / "Example Show" / old["relative_path"]).read_bytes() == b"old video"
    # Its place is free for the next one, and for the whole one where the download has it still.
    _video(job / f"{RELEASE}.mkv")
    assert _importer(conn).import_job(_job(), str(job)).result is Result.IMPORTED
    assert [p.read_bytes() for p in folder.iterdir()] == [b"new video"]


def test_a_cut_off_rename_does_not_take_another_file_that_is_at_its_place(conn, lib, show):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    gid = _grab(conn, [eps[0]])

    def rename_then_crash(src, dest, **kw):
        transfer(src, dest, **kw)
        Path(dest).write_bytes(b"half")
        raise _Crash

    with pytest.raises(_Crash):
        _importer(conn, move=rename_then_crash).import_job(_job(), str(job))

    assert _importer(conn).import_job(_job(), str(job)).result is Result.HELD
    assert _current(conn, eps[0]) is None
    assert state.get_grab(conn, gid)["state"] == "held"


def test_a_disk_error_met_by_a_transfer_is_noted_for_the_disk(conn, lib, show, monkeypatch):
    _, job = lib
    _, eps = show
    _video(job / f"{RELEASE}.mkv")
    _grab(conn, [eps[0]])
    noted: list[tuple[str, int | None]] = []
    monkeypatch.setattr(faults, "note", lambda conn, path, exc: noted.append((path, exc.errno)))
    broken = Failed(Failure.IO_ERROR, "read error", errno.EIO, "source")

    _importer(conn, move=lambda *_a, **_k: broken).import_job(_job(), str(job))

    assert noted == [(str(job / f"{RELEASE}.mkv"), errno.EIO)]
