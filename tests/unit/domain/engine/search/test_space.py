"""Free space on the disk a title lands on, less the downloads already heading there."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import DiskUse, Way
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search import space

GB = 1024**3
NOW = "2026-03-01T12:00:00+00:00"
FREE = {"/media/tv": 500 * GB, "/media/film": 80 * GB}


@pytest.fixture(autouse=True)
def _disks(monkeypatch):
    space._free_reads.reset()

    def free(path):
        if path not in FREE:
            raise FileNotFoundError(path)
        return FREE[path]

    monkeypatch.setattr(unwritten, "free_on", free)
    monkeypatch.setattr(unwritten, "_usage", lambda path: (10**13, free(path)))
    monkeypatch.setattr(unwritten, "same_source", lambda path, other: path == other)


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


def _engine(monkeypatch, *, uses=None, ways=None, temp=None, wishes=()):
    """Run an engine whose downloads do *uses* and go *ways*."""
    engine = FakeEngine(now=datetime.fromisoformat(NOW))
    monkeypatch.setattr(engine, "still_to_write", lambda: uses or {})
    monkeypatch.setattr(engine, "way_in", lambda root, kind: ways or (Way(root),))
    monkeypatch.setattr(engine, "temp_room", lambda: temp)
    monkeypatch.setattr(engine, "wishes", lambda: wishes)
    monkeypatch.setattr(space.current, "engine", lambda: engine)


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


def test_a_disk_that_does_not_answer_has_no_room_and_a_title_with_no_folder_no_answer(conn):
    gone = store.add_root_folder(conn, "tv", "/media/unmounted", NOW)
    on_gone, _ = _show(conn, 1, gone)
    unplaced, _ = _show(conn, 2)

    assert space.free_bytes_for(conn, Unit("tv", on_gone)) == 0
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
    _engine(monkeypatch, uses=uses)

    assert space.free_bytes_for(conn, Unit("tv", sid)) == 472 * GB


def test_the_room_of_a_library_leaves_out_what_is_still_to_be_written_there(conn, monkeypatch):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    sid, eps = _show(conn, 1, tv)
    _grab(conn, sid, eps, 30 * GB, "pack")

    assert space.room_in(conn, "/media/tv") == 470 * GB
    assert space.room_in(conn, "/media/unmounted") is None
    _engine(monkeypatch, temp=7 * GB)
    assert space.room_in(conn, "/media/tv") == 7 * GB


def test_a_release_must_fit_every_disk_it_goes_through_as_often_as_it_lies_there(conn, monkeypatch):
    tv = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    store.add_root_folder(conn, "movie", "/media/film", NOW)
    sid, _ = _show(conn, 1, tv)
    through = Way("/media/film", times=2, passing=True)
    room = Unit("tv", sid)

    _engine(monkeypatch, ways=(Way("/media/tv", margin=GB), through))
    assert space.free_bytes_for(conn, room) == 40 * GB
    _engine(monkeypatch, ways=(Way("/media/tv", margin=GB),))
    assert space.free_bytes_for(conn, room) == 499 * GB
    _engine(monkeypatch, ways=(Way("/media/tv"), through), temp=7 * GB)
    assert space.free_bytes_for(conn, room) == 7 * GB
    # What the client says nothing of holds back an upgrade alone.
    _engine(monkeypatch, ways=(Way("/media/tv"), replace(through, unsure=True)))
    assert space.free_bytes_for(conn, room) == 500 * GB
    assert space.Rooms(conn, upgrade=True).for_title(room) == 40 * GB
