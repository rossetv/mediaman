"""Which of several disks gives up titles."""

from __future__ import annotations

import json
import os
import shutil
from collections import namedtuple
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import QueueItem, QueueStatus, TitleKey
from mediaman.domain.engine.library import places, store
from mediaman.domain.eviction import across
from mediaman.domain.eviction import disks as disks_module
from mediaman.domain.eviction.playing import PlayingNow
from tests.helpers.factories import insert_media_item, insert_settings

GB = 1 << 30
_Usage = namedtuple("_Usage", "total used free")


class _HoldsEveryTitle:
    def title_for(self, kind, *, tmdb_id=None, tvdb_id=None, path=None):
        return SimpleNamespace(key=TitleKey(kind, tmdb_id or 999_999), tvdb_id=tvdb_id)

    def titles_for(self, asks):
        return tuple(self.title_for(kind, tmdb_id=t, tvdb_id=v) for kind, t, v, _ in asks)

    def queue(self):
        return ()

    def temp_room(self):
        return None

    def way_in(self, root, kind):
        return None


@pytest.fixture(autouse=True)
def _engine(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [_HoldsEveryTitle()])
    disks_module._reads.reset()
    yield
    disks_module._reads.reset()


@pytest.fixture
def library(conn, tmp_path, monkeypatch):
    """Makes a disk with a film folder, its free space as given."""
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    free: dict[str, int] = {}

    def usage(path):
        for folder, left in free.items():
            if str(path) == folder or str(path).startswith(folder + "/"):
                return _Usage((1000 + list(free).index(folder)) * GB, 0, left)
        return real_usage(path)

    def statvfs(path):
        found = usage(path)
        return SimpleNamespace(f_bavail=found.free, f_frsize=1)

    real_usage = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", usage)
    monkeypatch.setattr(os, "statvfs", statvfs)
    insert_settings(
        conn,
        plex_libraries=json.dumps(["1"]),
        eviction_mode="on",
        keep_free_gb="20",
        daily_limit_gb="100",
    )

    def make(name, *, free_gb=20, titles=()):
        folder = tmp_path / name / "films"
        folder.mkdir(parents=True)
        free[str(folder)] = free_gb * GB
        root = store.add_root_folder(conn, "movie", str(folder), "2026-01-01T00:00:00+00:00")
        disk_id = conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, 'x')",
            (name, str(folder.parent)),
        ).lastrowid
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1' WHERE id = ?",
            (disk_id, root),
        )
        for key, days, gb in titles:
            (folder / key).write_bytes(b"x")
            insert_media_item(
                conn,
                id=key,
                plex_rating_key=key,
                title=key,
                added_at=(datetime.now(UTC) - timedelta(days=days)).isoformat(),
                file_path=str(folder / key),
                file_size_bytes=gb * GB,
            )
            conn.execute(
                "UPDATE media_items SET tmdb_id = rowid, tracked_files = ? WHERE id = ?",
                (json.dumps([{"path": str(folder / key), "size": gb * GB}]), key),
            )
            conn.execute(
                "INSERT INTO copy_checks (media_item_id, checked_at, found) VALUES (?, ?, 1)",
                (key, datetime.now(UTC).isoformat()),
            )
        conn.commit()
        return places.disk(conn, disk_id)

    return make


def _set(conn, key, value):
    conn.execute("UPDATE settings SET value = ? WHERE key = ?", (value, key))
    conn.commit()


def _name(found):
    return found and found.name


def test_the_disk_whose_last_title_to_go_is_older_gives_up(conn, library):
    # Flash's first title is older than Media's, but it takes two, the second a recent one.
    flash = library("flash", titles=[("oldest", 500, 5), ("recent", 30, 5)])
    media = library("media", titles=[("older", 200, 10)])

    assert _name(across.gives_up(conn, [flash, media], 10 * GB)) == "media"


def test_a_disk_whose_line_cannot_cover_it_is_out(conn, library):
    small = library("flash", titles=[("oldest", 500, 5)])
    media = library("media", titles=[("newer", 100, 10)])

    assert _name(across.gives_up(conn, [small, media], 10 * GB)) == "media"
    assert across.gives_up(conn, [small], 10 * GB) is None


def test_what_is_short_counts_the_keep_free_amount(conn, library):
    # 15 GB free of the 20 to keep: 5 GB for the film and 5 to get back.
    media = library("media", free_gb=15, titles=[("first", 500, 5), ("second", 400, 5)])
    flash = library("flash", titles=[("third", 450, 5)])

    assert _name(across.gives_up(conn, [media, flash], 5 * GB)) == "flash"


def test_a_disk_over_its_daily_limit_is_out(conn, library):
    _set(conn, "daily_limit_gb", "10")
    flash = library("flash", titles=[("oldest", 500, 12)])
    media = library("media", titles=[("newer", 100, 5), ("newest", 50, 5)])

    assert _name(across.gives_up(conn, [flash, media], 10 * GB)) == "media"


def test_only_the_disks_asked_about_give_up(conn, library):
    library("flash", titles=[("oldest", 500, 10)])
    media = library("media", titles=[("newer", 100, 10)])

    assert _name(across.gives_up(conn, [media], 10 * GB)) == "media"


def test_nothing_gives_up_with_eviction_off(conn, library):
    media = library("media", titles=[("oldest", 500, 10)])
    _set(conn, "eviction_mode", "off")

    assert across.gives_up(conn, [media], 10 * GB) is None


def _plays(*titles):
    return PlayingNow(frozenset(titles), frozenset(), True)


def test_a_disk_whose_title_is_being_watched_leaves_it_to_another(conn, library):
    flash = library("flash", titles=[("watched", 500, 10)])
    media = library("media", titles=[("newer", 100, 10)])
    lines = across.Lines(conn, playing=_plays("watched"), queue=())

    found = across.pick(conn, [flash, media], 10 * GB, lines=lines)

    assert found is not None and (found.disk.name, found.covers) == ("media", True)


def test_a_title_that_got_another_link_since_the_last_look_leaves_it_to_another_disk(
    conn, library, tmp_path
):
    flash = library("flash", titles=[("linked", 500, 10)])
    media = library("media", titles=[("newer", 100, 10)])
    assert _name(across.gives_up(conn, [flash, media], 10 * GB)) == "flash"

    os.link(tmp_path / "flash" / "films" / "linked", tmp_path / "another")

    assert _name(across.gives_up(conn, [flash, media], 10 * GB)) == "media"


def test_what_waits_for_room_does_not_give_up_its_own_file(conn, library):
    flash = library("flash", titles=[("mine", 500, 10)])
    media = library("media", titles=[("newer", 100, 10)])
    [tmdb] = conn.execute("SELECT tmdb_id FROM media_items WHERE id = 'mine'").fetchone()
    lines = across.Lines(conn)
    lines.waiting = [QueueItem("wish", TitleKey("movie", tmdb), "mine", QueueStatus.QUEUED)]

    found = across.pick(conn, [flash, media], 10 * GB, lines=lines)

    assert found is not None and found.disk.name == "media"


def test_what_only_the_limit_of_today_holds_waits_on_that_disk(conn, library):
    _set(conn, "daily_limit_gb", "10")
    flash = library("flash", titles=[("small", 500, 4)])
    media = library("media", titles=[("newer", 100, 12)])

    found = across.pick(conn, [flash, media], 10 * GB)

    assert found is not None and (found.disk.name, found.covers) == ("media", False)


def test_where_no_disk_has_enough_that_may_go_it_waits_on_the_one_that_lacks_least(conn, library):
    flash = library("flash", titles=[("small", 500, 4)])
    media = library("media", titles=[("smaller", 100, 2)])

    found = across.pick(conn, [flash, media], 10 * GB)

    assert found is not None and (found.disk.name, found.covers) == ("flash", False)
