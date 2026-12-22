"""Free space on the disk a title lands on, less the downloads already heading there."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import DiskUse
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.domain.engine.search import space
from mediaman.platform.storage import disk_reads

GB = 1024**3
NOW = "2026-03-01T12:00:00+00:00"
FREE = {"/media/tv": 500 * GB, "/media/film": 80 * GB}


@pytest.fixture(autouse=True)
def _disks(monkeypatch):
    def statvfs(path):
        if path not in FREE:
            raise FileNotFoundError(path)
        return SimpleNamespace(f_bavail=FREE[path] // 4096, f_frsize=4096)

    monkeypatch.setattr(space.os, "statvfs", statvfs)
    space._room_reads.reset()


def _show(conn, tmdb_id, root=None):
    sid = store.add_series(conn, tmdb_id=tmdb_id, title=f"Example Show {tmdb_id}", now=NOW)
    if root is not None:
        store.set_title_path(conn, "series", sid, root, f"Show {tmdb_id}")
    store.refresh_episodes(
        conn,
        sid,
        [{"tmdb_episode_id": tmdb_id * 10 + n, "season_number": 1, "episode_number": n}
         for n in (1, 2)],
        NOW,
    )  # fmt: skip
    return sid, [e["id"] for e in store.list_episodes(conn, sid)]


def _grab(conn, sid, episodes, size, name):
    return state.begin_grab(
        conn, tracking_id=name, kind="tv", title_id=sid, release_title=name, origin="backlog",
        now=NOW, episode_ids=episodes, size_bytes=size,
    )  # fmt: skip


def test_free_space_is_the_root_less_the_active_grabs_heading_to_it(conn):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    film = store.add_root_folder(conn, "movie", "/media/film", NOW)
    here, here_eps = _show(conn, 1, tv)
    other, other_eps = _show(conn, 2, tv)
    _grab(conn, other, other_eps, 30 * GB, "pack")  # two episodes, one grab: counted once
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    store.set_title_path(conn, "movie", movie, film, "Example Film")
    state.begin_grab(
        conn, tracking_id="film", kind="movie", title_id=movie, release_title="film",
        origin="backlog", now=NOW, movie_id=movie, size_bytes=50 * GB,
    )  # fmt: skip

    assert space.free_bytes_for(conn, Unit("tv", here)) == 470 * GB
    assert space.free_bytes_for(conn, Unit("movie", movie)) == 30 * GB


def test_a_finished_grab_no_longer_takes_room(conn):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    sid, eps = _show(conn, 1, tv)
    grab = _grab(conn, sid, eps, 30 * GB, "done")
    conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab,))
    conn.execute("UPDATE engine_grabs SET state = 'imported' WHERE id = ?", (grab,))
    conn.commit()

    assert space.free_bytes_for(conn, Unit("tv", sid)) == 500 * GB


def test_a_root_that_is_missing_or_unset_has_no_answer(conn):
    gone = store.add_root_folder(conn, "tv", "/media/unmounted", NOW)
    on_gone, _ = _show(conn, 1, gone)
    unplaced, _ = _show(conn, 2)

    assert space.free_bytes_for(conn, Unit("tv", on_gone)) is None
    assert space.free_bytes_for(conn, Unit("tv", unplaced)) is None


def test_a_download_under_way_takes_only_what_it_has_still_to_write(conn, monkeypatch):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    sid, eps = _show(conn, 1, tv)
    _grab(conn, sid, eps[:1], 30 * GB, "begun")
    _grab(conn, sid, eps[1:], 20 * GB, "unreadable")
    other, other_eps = _show(conn, 2, tv)
    _grab(conn, other, other_eps, 30 * GB, "unpacked")
    uses = {
        "begun": (
            DiskUse("/media/tv", 8 * GB, leaving=3 * GB),
            DiskUse("/media/film", 9 * GB, passing=True),
        ),
        "unpacked": (DiskUse("/media/tv", 0, leaving=30 * GB),),
        "unreadable": None,
    }
    monkeypatch.setattr(
        space.current,
        "engine",
        lambda: SimpleNamespace(still_to_write=lambda: uses, temp_disk=lambda: None),
    )

    assert space.free_bytes_for(conn, Unit("tv", sid)) == 472 * GB


def test_a_library_whose_disk_hangs_is_waited_for_no_longer_than_the_deadline(conn, monkeypatch):
    released = threading.Event()
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(space, "_free", lambda root: released.wait(10) and 1)

    try:
        assert space.room_in("/media/tv") is None
    finally:
        released.set()


def test_the_room_of_a_library_leaves_out_what_is_still_to_be_written_there(conn):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    sid, eps = _show(conn, 1, tv)
    _grab(conn, sid, eps, 30 * GB, "pack")

    assert space.room_in("/media/tv") == 470 * GB
    assert space.room_in("/media/unmounted") is None
