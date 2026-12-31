"""The order titles leave a disk in, what holds each back, and the Available figure."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import QueueItem, QueueStatus, TitleKey
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import reads
from mediaman.domain.eviction import aside, run
from mediaman.domain.eviction import line as line_module
from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.line import (
    GB,
    available,
    eviction_day,
    left_today,
    line_for,
    scan_zone,
)
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.eviction.removed import note_removal
from mediaman.platform.storage import deletion, disk_reads, mounts
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
NOBODY = PlayingNow(frozenset(), frozenset(), True)
ON = EvictionConfig("on", 20, 250, True, False)
CHECKED = EvictionConfig("on", 20, 250, True, True)


def _ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


class _HoldsEveryTitle:
    """A running engine that holds every title and downloads nothing."""

    def title_for(self, kind, *, tmdb_id=None, tvdb_id=None, path=None):
        return SimpleNamespace(key=TitleKey(kind, tmdb_id or 999_999), tvdb_id=tvdb_id)

    def titles_for(self, asks):
        return tuple(self.title_for(kind, tmdb_id=t, tvdb_id=v) for kind, t, v, _ in asks)

    def states(self, keys):
        return dict.fromkeys(keys)


@pytest.fixture(autouse=True)
def _downloads_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [_HoldsEveryTitle()])


#: The library's folder, where the titles' files are: the test's root.
FOLDER = "/media"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    monkeypatch.setitem(globals(), "FOLDER", str(tmp_path))
    return tmp_path


def _disk(free: int = 100 * GB, total: int = 1000 * GB, trusted: bool = True) -> LibraryDisk:
    return LibraryDisk("/media", ("1",), (FOLDER,), total, free, trusted)


def _give_id(conn, media_id):
    """Plex's id for the title, each its own: with none, only a file on record makes it
    the engine's."""
    conn.execute("UPDATE media_items SET tmdb_id = 1000 + rowid WHERE id = ?", (media_id,))
    conn.commit()


def _movie(conn, root, key, *, added=100, watched=None, size=10 * GB, **extra):
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=key,
        added_at=_ago(added),
        last_watched_at=_ago(watched) if watched is not None else None,
        file_path=f"{root}/{key}",
        file_size_bytes=size,
        **extra,
    )
    _give_id(conn, key)


def _season(conn, root, show, number, *, added=100, watched=None, size=10 * GB, **extra):
    key = f"{show}-s{number}"
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=f"Season {number}",
        media_type="tv_season",
        show_title=show,
        show_rating_key=show,
        season_number=number,
        added_at=_ago(added),
        last_watched_at=_ago(watched) if watched is not None else None,
        file_path=f"{root}/{show}/Season {number}",
        file_size_bytes=size,
        **extra,
    )
    _give_id(conn, key)


def _line(conn, *, playing=NOBODY, queue=(), cfg=ON):
    return line_for(conn, _disk(), playing=playing, queue=queue, cfg=cfg, now=NOW)


def _status(conn, **kw) -> dict[str, tuple[str, str | None]]:
    return {c.media_item_id: (c.status, c.reason) for c in _line(conn, **kw)}


def test_longest_untouched_leaves_first_and_a_show_leaves_last_season_first(conn, root):
    _movie(conn, root, "watched-long-ago", added=400, watched=300)
    _movie(conn, root, "never-watched", added=200)
    # Its first season was watched recently: the whole show waits behind both films.
    _season(conn, root, "show", 1, added=500, watched=30)
    _season(conn, root, "show", 2, added=450)
    _movie(conn, root, "watched-lately", added=400, watched=5)

    order = [c.media_item_id for c in _line(conn)]

    assert order == ["watched-long-ago", "never-watched", "show-s2", "show-s1", "watched-lately"]


def test_a_never_watched_show_is_placed_by_its_newest_season(conn, root):
    _season(conn, root, "show", 1, added=500)
    _season(conn, root, "show", 2, added=50)
    _movie(conn, root, "film", added=100)

    assert [c.media_item_id for c in _line(conn)] == ["film", "show-s2", "show-s1"]


def test_a_title_that_arrived_again_after_its_last_watch_goes_to_the_back(conn, root):
    _movie(conn, root, "back-again", added=10, watched=600)
    _movie(conn, root, "old", added=300)

    assert [c.media_item_id for c in _line(conn)] == ["old", "back-again"]


def test_a_play_in_mediaman_counts_as_a_watch(conn, root):
    _movie(conn, root, "played-here", added=400)
    _movie(conn, root, "other", added=300)
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('a', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, credited_at, updated_at)"
        " VALUES ('a', 'played-here', 'played-here', ?, ?)",
        (_ago(2), _ago(2)),
    )

    assert [c.media_item_id for c in _line(conn)] == ["other", "played-here"]


def test_kept_titles_and_kept_shows_stay_in_the_line_but_are_never_evictable(conn, root):
    _movie(conn, root, "kept-film")
    _movie(conn, root, "snooze-over")
    _season(conn, root, "kept-show", 1)
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at)"
        " VALUES ('kept-film', 'protected_forever', 'x')"
    )
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at)"
        " VALUES ('snooze-over', 'snoozed', 'x', ?)",
        (_ago(1),),
    )
    conn.execute(
        "INSERT INTO kept_shows (show_rating_key, show_title, action, execute_at, created_at)"
        " VALUES ('kept-show', 'Kept Show', 'snoozed', ?, 'x')",
        ((NOW + timedelta(days=3)).isoformat(),),
    )

    status = _status(conn)

    assert status["kept-film"][0] == "kept"
    assert status["kept-show-s1"][0] == "kept"
    assert status["snooze-over"][0] == "reclaimable"


def test_a_season_being_watched_holds_its_whole_show(conn, root):
    _season(conn, root, "show", 1)
    _season(conn, root, "show", 2)
    _movie(conn, root, "film")
    playing = PlayingNow(frozenset({"show-s1"}), frozenset({"show"}), True)

    status = _status(conn, playing=playing)

    assert status["show-s1"][0] == status["show-s2"][0] == "playing"
    assert status["film"][0] == "reclaimable"


def test_when_plex_sessions_cannot_be_read_titles_are_still_counted_reclaimable(conn, root):
    _movie(conn, root, "film")
    playing = PlayingNow(frozenset(), frozenset(), False)

    assert _status(conn, playing=playing)["film"] == ("reclaimable", None)


def test_when_plex_sessions_cannot_be_read_titles_known_to_play_stay_protected(conn, root):
    _movie(conn, root, "film")
    playing = PlayingNow(frozenset({"film"}), frozenset(), False)

    assert _status(conn, playing=playing)["film"] == ("playing", None)


def test_a_title_being_replaced_is_held(conn, root):
    _movie(conn, root, "swapping")
    _movie(conn, root, "idle")
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " pressed_at, updated_at) VALUES ('swapping', 'a', 'n', 'swapping', 'radarr', 9,"
        " 'downloading', 'x', 'x')"
    )

    status = _status(conn)

    assert status["swapping"][0] == "downloading"
    assert status["idle"][0] == "reclaimable"


def test_an_unread_queue_holds_every_title(conn, root):
    _movie(conn, root, "film")

    assert _status(conn, queue=None)["film"] == ("downloading", "queue_unreadable")


def test_a_title_that_arrived_in_the_last_day_is_held(conn, root):
    _movie(conn, root, "new", added=0.9)
    _movie(conn, root, "yesterday", added=1.1)

    status = _status(conn)

    assert status["new"][0] == "arrived_today"
    assert status["yesterday"][0] == "reclaimable"


def test_a_title_whose_dates_cannot_be_read_holds_its_show(conn, root):
    _movie(conn, root, "bad-watch")
    _season(conn, root, "show", 1)
    _season(conn, root, "show", 2)
    conn.execute("UPDATE media_items SET added_at = 'garbage' WHERE id = 'show-s2'")
    conn.execute("UPDATE media_items SET last_watched_at = 'not a date' WHERE id = 'bad-watch'")
    _movie(conn, root, "fine")

    line = _line(conn)
    status = {c.media_item_id: c.status for c in line}

    assert {k for k, v in status.items() if v == "unreadable"} == {
        "bad-watch",
        "show-s1",
        "show-s2",
    }
    assert line[0].media_item_id == "fine"


def test_dates_that_cannot_be_read_are_said_only_where_the_files_say_nothing(
    conn, root, tmp_path_factory, monkeypatch
):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.setitem(globals(), "FOLDER", str(elsewhere.parent))
    _movie(conn, elsewhere, "outside")
    _movie(conn, root, "inside")
    conn.execute("UPDATE media_items SET added_at = 'garbage'")

    assert _status(conn) == {
        "outside": ("outside_folders", None),
        "inside": ("unreadable", "dates_unread"),
    }


def test_a_season_held_by_a_link_says_so_though_its_show_has_unread_dates(conn, root, tmp_path):
    _season(conn, root, "show", 1)
    _season(conn, root, "show", 2)
    episode = root / "show" / "e1.mkv"
    episode.parent.mkdir(exist_ok=True)
    episode.write_bytes(b"x")
    os.link(episode, tmp_path / "other-link.mkv")
    _track(conn, "show-s1", str(episode))
    conn.execute("UPDATE media_items SET added_at = 'garbage' WHERE id = 'show-s2'")

    assert _status(conn)["show-s1"] == ("unreadable", "hardlinked")


def test_a_title_whose_file_list_cannot_be_read_is_unreadable(conn, root):
    _movie(conn, root, "film")
    conn.execute("UPDATE media_items SET tracked_files = '{'")

    assert _status(conn) == {"film": ("unreadable", None)}


def test_a_title_outside_the_delete_folders_is_held(conn, root, tmp_path_factory, monkeypatch):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    # The library holds both folders on one disk; only the root may be deleted from.
    monkeypatch.setitem(globals(), "FOLDER", str(elsewhere.parent))
    _movie(conn, elsewhere, "outside")
    _movie(conn, root, "inside")
    insert_media_item(
        conn,
        id="one-file-out",
        plex_rating_key="one-file-out",
        added_at=_ago(100),
        file_path=f"{root}/one-file-out",
    )
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'one-file-out'",
        (json.dumps([{"path": f"{elsewhere}/x.mkv"}]),),
    )

    status = _status(conn)

    assert status["outside"][0] == status["one-file-out"][0] == "outside_folders"
    assert status["inside"][0] == "reclaimable"


def test_with_no_delete_folders_nothing_is_evictable(conn, root, monkeypatch):
    _movie(conn, root, "film")
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS")

    assert _status(conn)["film"][0] == "outside_folders"


def test_only_titles_with_a_fresh_found_copy_check_are_reclaimable_when_asked(conn, root):
    for key in ("found", "none", "hand", "stale", "week-old", "unchecked"):
        _movie(conn, root, key)
    for key, at, found, reason in (
        ("found", _ago(1), 1, None),
        ("none", _ago(1), 0, "none_found"),
        ("hand", _ago(6), 0, "hand_picked"),
        ("stale", _ago(8), 0, "none_found"),
        ("week-old", _ago(7), 1, None),
    ):
        conn.execute(
            "INSERT INTO copy_checks (media_item_id, checked_at, found, reason)"
            " VALUES (?, ?, ?, ?)",
            (key, at, found, reason),
        )

    assert _status(conn, cfg=CHECKED) == {
        "found": ("reclaimable", None),
        "none": ("not_reclaimable", "none_found"),
        "hand": ("not_reclaimable", "hand_picked"),
        "stale": ("not_reclaimable", "none_found"),
        "week-old": ("unchecked", None),
        "unchecked": ("unchecked", None),
    }
    assert _status(conn, cfg=ON)["none"] == ("reclaimable", None)


def _storage(conn, *, cfg=ON, disk=None):
    return available(conn, playing=NOBODY, disks=[disk or _disk()], cfg=cfg, now=NOW)


@pytest.fixture
def mixed(conn, root):
    """On a 1000 GB disk with 100 GB free: a 10 GB film, a 30 GB show and a kept 5 GB anime."""
    _movie(conn, root, "film", size=10 * GB)
    _season(conn, root, "show", 1, size=30 * GB)
    insert_media_item(
        conn,
        id="anime",
        plex_rating_key="anime",
        media_type="anime_season",
        show_rating_key="anime-show",
        season_number=1,
        added_at=_ago(100),
        file_path=f"{root}/anime",
        file_size_bytes=5 * GB,
    )
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at)"
        " VALUES ('anime', 'protected_forever', 'x')"
    )
    return conn


def test_available_is_free_above_keep_free_plus_reclaimable(mixed):
    storage = _storage(mixed)
    disk = storage.disks[0]

    assert disk.reclaimable_bytes == 40 * GB
    assert storage.available_bytes == (100 - 20 + 40) * GB
    assert disk.stays_bytes == (900 - 40) * GB
    assert disk.other_bytes == (900 - 45) * GB
    assert disk.by_kind["anime"].size_bytes == 5 * GB
    assert disk.by_kind["anime"].reclaimable_bytes == 0
    assert disk.by_kind["tv"].reclaimable_bytes == 30 * GB
    assert disk.by_kind["other"].reclaimable_bytes == 0
    assert storage.would_be is False


def test_free_below_keep_free_counts_only_what_eviction_would_leave_above_it(mixed):
    storage = _storage(mixed, disk=_disk(free=5 * GB))

    assert storage.available_bytes == (5 + 40 - 20) * GB


def test_available_is_zero_when_free_space_is_below_keep_free_and_nothing_can_be_evicted(mixed):
    storage = _storage(mixed, disk=_disk(free=5 * GB, trusted=False))

    assert storage.available_bytes == 0


@pytest.mark.parametrize("mode", ["trial", "off"])
def test_in_trial_run_and_off_available_is_the_whole_free_space(mixed, mode):
    storage = _storage(mixed, cfg=EvictionConfig(mode, 20, 250, True, False))

    assert storage.available_bytes == 100 * GB
    assert storage.reclaimable_bytes == 40 * GB
    assert storage.would_be is True


def test_an_untrusted_disk_has_nothing_reclaimable(mixed):
    disk = _storage(mixed, disk=_disk(free=0, total=0, trusted=False)).disks[0]

    assert (disk.reclaimable_bytes, disk.available_bytes, disk.held_by) == (0, 0, "untrusted")


def _evicted_today(conn, evicted_gb, allowed_gb=0):
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes, allowed_bytes)"
        " VALUES ('/media', ?, ?, ?)",
        (eviction_day(NOW), evicted_gb * GB, allowed_gb * GB),
    )


def test_a_disk_that_reached_todays_limit_has_nothing_reclaimable(mixed):
    _evicted_today(mixed, 250)

    disk = _storage(mixed).disks[0]

    assert (disk.reclaimable_bytes, disk.held_by) == (0, "limit")
    assert disk.available_bytes == 80 * GB


def test_allowing_more_today_or_switching_the_limit_off_lets_reclaimable_count(mixed):
    _evicted_today(mixed, 250, allowed_gb=250)
    assert _storage(mixed).disks[0].reclaimable_bytes == 40 * GB

    mixed.execute("UPDATE eviction_days SET allowed_bytes = 0")
    assert _storage(mixed, cfg=EvictionConfig("on", 20, 250, False, False)).reclaimable_bytes == (
        40 * GB
    )


def test_a_download_held_by_todays_limit_stops_reclaimable(mixed):
    mixed.execute("INSERT INTO eviction_notices (disk_key, kind) VALUES ('/media', 'limit')")

    assert _storage(mixed).disks[0].held_by == "limit"


def test_a_disk_where_eviction_stopped_has_nothing_reclaimable(mixed):
    mixed.execute("INSERT INTO eviction_notices (disk_key, kind) VALUES ('/media', 'stopped')")

    disk = _storage(mixed).disks[0]

    assert (disk.reclaimable_bytes, disk.held_by) == (0, "stopped")
    assert disk.available_bytes == 80 * GB


def test_earlier_seasons_stay_while_a_later_one_cannot_go(conn, root):
    for number in (1, 2, 3, 4):
        _season(conn, root, "show", number)
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at)"
        " VALUES ('show-s3', 'protected_forever', 'x')"
    )

    status = _status(conn)

    assert status["show-s4"] == ("reclaimable", None)
    assert status["show-s3"][0] == "kept"
    assert status["show-s2"] == status["show-s1"] == ("not_reclaimable", "later_season_stays")
    assert _storage(conn).reclaimable_bytes == 10 * GB


def test_a_title_kept_under_its_earlier_key_is_not_reclaimable(conn, root):
    _movie(conn, root, "old-key")
    insert_media_item(
        conn,
        id="new-key",
        plex_rating_key="new-key",
        title="old-key",
        added_at=_ago(100),
        file_path=f"{root}/old-key",
        file_size_bytes=10 * GB,
    )
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at)"
        " VALUES ('old-key', 'protected_forever', 'x')"
    )

    assert _status(conn)["new-key"][0] == "kept"


def test_a_title_the_library_no_longer_lists_is_not_in_the_line(conn, root):
    _movie(conn, root, "listed")
    _movie(conn, root, "gone")
    conn.execute("UPDATE media_items SET unlisted = 1 WHERE id = 'gone'")

    assert set(_status(conn)) == {"listed"}


def test_a_title_already_evicted_but_still_listed_is_neither_in_the_line_nor_reclaimable(
    conn, root
):
    _movie(conn, root, "kept-on-disk", size=10 * GB)
    _movie(conn, root, "evicted", size=30 * GB)
    conn.execute(
        "INSERT INTO audit_log (media_item_id, action, detail, created_at)"
        " VALUES ('evicted', 'evicted', '', ?)",
        (_ago(1),),
    )

    assert set(_status(conn)) == {"kept-on-disk"}
    assert _storage(conn).disks[0].reclaimable_bytes == 10 * GB


def test_a_download_naming_no_episode_holds_every_season_of_its_show(conn, root):
    _season(conn, root, "show", 1)
    _season(conn, root, "show", 2)
    _season(conn, root, "other", 1)
    conn.execute("UPDATE media_items SET tmdb_id = 3 WHERE show_title = 'show'")
    conn.commit()
    queue = [QueueItem("ref", TitleKey("tv", 3), "Show", QueueStatus.DOWNLOADING)]

    status = _status(conn, queue=queue)

    assert status["show-s1"][0] == status["show-s2"][0] == "downloading"
    assert status["other-s1"][0] == "reclaimable"


def test_a_hand_picked_copy_is_not_reclaimable_unchecked(conn, root):
    _movie(conn, root, "swapped")
    _movie(conn, root, "language")
    _movie(conn, root, "plain")
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " done_count, pressed_at, updated_at) VALUES ('swapped', 'a', 'n', 'swapped', 'radarr',"
        " 9, 'done', 1, 'x', 'x')"
    )
    conn.commit()
    insert_admin_user(conn, username="a")
    conn.execute(
        "INSERT INTO language_copies (username, rating_key, scope, language, service, arr_id,"
        " release_languages, quality, asked_at, state)"
        " VALUES ('a', 'language', 'movie', 'fr', 'radarr', 2, '[]', 'HD', 'x', 'ready')"
    )

    status = _status(conn, cfg=CHECKED)

    assert status["swapped"] == status["language"] == ("not_reclaimable", "hand_picked")
    assert status["plain"] == ("unchecked", None)
    assert _storage(conn, cfg=CHECKED).reclaimable_bytes == 10 * GB


def test_a_title_stored_on_another_disk_than_its_librarys_folder_is_not_in_its_line(
    conn, root, tmp_path_factory
):
    other_disk = tmp_path_factory.mktemp("other-disk")
    _movie(conn, root, "here")
    _movie(conn, other_disk, "there")

    assert [c.media_item_id for c in _line(conn)] == ["here"]
    assert _storage(conn).reclaimable_bytes == 10 * GB


def test_a_title_stored_at_the_library_folder_itself_is_on_its_disk_but_a_sibling_name_is_not(
    conn, root
):
    for key, path in (("itself", str(root)), ("sibling", f"{root}2/x"), ("inside", f"{root}/x")):
        insert_media_item(
            conn, id=key, plex_rating_key=key, title=key, file_path=path, file_size_bytes=GB
        )

    assert sorted(c.media_item_id for c in _line(conn)) == ["inside", "itself"]


def test_a_title_whose_files_are_hardlinked_elsewhere_is_not_reclaimable(conn, root):
    (root / "linked").mkdir()
    (root / "linked" / "a.mkv").write_bytes(b"x")
    os.link(root / "linked" / "a.mkv", root / "seeding.mkv")
    (root / "single").mkdir()
    (root / "single" / "a.mkv").write_bytes(b"x")
    for key in ("linked", "single"):
        _movie(conn, root, key)
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = ?",
            (json.dumps([{"path": f"{root}/{key}/a.mkv"}]), key),
        )

    status = _status(conn)

    assert status["linked"] == ("not_reclaimable", "hardlinked")
    assert status["single"] == ("reclaimable", None)


def test_a_title_whose_every_file_another_item_tracks_is_not_reclaimable(conn, root):
    files = {"twin": ["a.mkv"], "other": ["a.mkv"], "part": ["a.mkv", "own.mkv"]}
    for key, names in files.items():
        _movie(conn, root, key)
        conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = ?",
            (json.dumps([{"path": f"{root}/{name}"} for name in names]), key),
        )

    status = _status(conn)

    assert status["twin"] == status["other"] == ("not_reclaimable", "shared_file")
    assert status["part"] == ("reclaimable", None)


def test_reclaimable_is_not_capped_by_what_todays_limit_still_lets_go(conn, root):
    for n, key in enumerate(("first", "second", "third")):
        _movie(conn, root, key, added=300 - n, size=30 * GB)
    _evicted_today(conn, 200)

    disk = _storage(conn).disks[0]

    # Only 50 GB is left of today's 250, yet all 90 GB could be made room for.
    assert disk.reclaimable_bytes == 90 * GB
    assert disk.by_kind["movie"].reclaimable_bytes == 90 * GB
    assert disk.available_bytes == 100 * GB + 90 * GB - 20 * GB


def test_a_title_whose_links_are_not_read_in_time_is_unreadable_never_reclaimable(
    conn, root, monkeypatch
):
    from mediaman.domain.eviction import line

    _movie(conn, root, "slow")
    monkeypatch.setattr(line, "linked_titles", lambda key, titles: dict.fromkeys(titles))

    assert _status(conn)["slow"] == ("unreadable", None)


def test_an_untrusted_disk_adds_its_keep_free_to_the_total_as_its_available_takes_it_off(
    conn, root
):
    storage = available(
        conn, playing=NOBODY, disks=[_disk(), _disk(0, 0, trusted=False)], cfg=ON, now=NOW
    )

    assert storage.keep_free_bytes == 40 * GB


# 02:00 UTC on 2 June is still 1 June in New York.
NEW_YORK_LATE = datetime(2026, 6, 2, 2, 0, tzinfo=UTC)


def test_the_daily_limit_turns_over_at_midnight_in_the_scan_time_zone(conn, utc_process):
    insert_settings(conn, scan_timezone="America/New_York")
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES ('/media', ?, ?)",
        ("2026-06-01", 10 * GB),
    )

    assert left_today(conn, "/media", ON, NEW_YORK_LATE) == 240 * GB


@pytest.mark.parametrize("zone", [None, "Not/AZone"], ids=["unset", "invalid"])
def test_the_daily_limit_turns_over_at_utc_midnight_without_a_usable_scan_time_zone(
    conn, utc_process, zone
):
    if zone:
        insert_settings(conn, scan_timezone=zone)

    assert eviction_day(NEW_YORK_LATE, scan_zone(conn)) == "2026-06-02"


def test_a_title_on_another_disk_than_its_delete_root_is_outside_the_folders(
    conn, root, monkeypatch
):
    _movie(conn, root, "same-disk")
    _movie(conn, root, "mounted")
    (root / "mounted").mkdir()
    mounted = os.path.realpath(root / "mounted")
    real = os.lstat

    def lstat(path, *a, **k):
        st = real(path, *a, **k)
        if os.fspath(path) != mounted:
            return st
        fields = list(st)
        fields[2] += 1
        return os.stat_result(fields)

    monkeypatch.setattr(os, "lstat", lstat)

    status = _status(conn)

    assert status["mounted"] == ("unreadable", "cannot_delete")
    assert status["same-disk"][0] == "reclaimable"


def test_a_disk_that_cannot_be_read_has_its_available_worked_from_the_mark_it_reports(conn):
    from mediaman.domain.eviction.line import _figures

    disk = LibraryDisk("/d", ("1",), ("/d",), 500 * GB, 60 * GB, trusted=False, reason="stale")
    figures = _figures(conn, disk, [], ON, NOW)
    assert figures.keep_free_bytes == 20 * GB
    assert figures.available_bytes == figures.free_bytes - figures.keep_free_bytes


def test_files_a_slow_disk_has_yet_to_give_back_are_not_other(conn, root):
    disk = _disk()
    other = available(conn, disks=[disk], playing=NOBODY, cfg=ON, now=NOW).other_bytes
    waiting = root / deletion.ASIDE / ("0" * 32)
    waiting.parent.mkdir()
    waiting.write_bytes(b"x" * 1000)
    note_removal(conn, str(waiting), 1000, at=NOW)

    storage = available(conn, disks=[disk], playing=NOBODY, cfg=ON, now=NOW)

    assert storage.other_bytes == other - 1000
    parts = storage.stays_bytes + storage.reclaimable_bytes + storage.free_bytes
    assert storage.leaving_bytes == 1000
    assert parts + storage.leaving_bytes == storage.total_bytes


def test_silent_folders_of_a_removal_are_waited_for_together_and_an_untrusted_disk_not_asked(
    conn, root, monkeypatch
):
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.3)
    note_removal(conn, f"{root}/{deletion.ASIDE}/{'0' * 32}", 1000, at=NOW)
    silent = {f"{root}/silent-{n}" for n in range(3)}
    monkeypatch.setattr(aside, "folders", lambda _conn: {str(root), "/gone/films", *silent})
    release, asked = threading.Event(), []

    def waiting(folder):
        asked.append(folder)
        if folder in silent:
            release.wait(5)
        return {f"{folder}/one": 1000}

    monkeypatch.setattr(aside, "waiting", waiting)
    gone = LibraryDisk("/gone", ("2",), ("/gone",), 0, 0, False, "no answer")

    started = time.monotonic()
    storage = available(conn, disks=[_disk(), gone], playing=NOBODY, cfg=ON, now=NOW)
    took = time.monotonic() - started
    release.set()

    assert took < 0.7
    assert storage.leaving_bytes == 1000
    assert "/gone/films" not in asked


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("hand_picked", "hand_picked"),
        ("not_tracked", "not_tracked"),
        ("none_found", "none_found"),
        ("error", "dates_unread"),
    ],
)
def test_unread_dates_never_hide_why_a_title_could_not_come_back(
    conn, root, monkeypatch, why, reason
):
    _movie(conn, root, "m")
    conn.execute("UPDATE media_items SET added_at = 'garbage'")
    if why == "hand_picked":
        monkeypatch.setattr(line_module, "hand_picked_ids", lambda _conn: {"m"})
    elif why == "not_tracked":
        monkeypatch.setattr(line_module, "_engine_keys", lambda _engine, _rows: ({}, set()))
    else:
        conn.execute(
            "INSERT INTO copy_checks (media_item_id, checked_at, found, reason)"
            " VALUES ('m', ?, 0, ?)",
            (_ago(1), why),
        )
    cfg = replace(ON, evict_only_recoverable=True)

    assert _status(conn, cfg=cfg)["m"] == ("unreadable", reason)


def _track(conn, media_id, *paths):
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = ?",
        (json.dumps([{"path": path} for path in paths]), media_id),
    )


def test_the_delete_roots_and_the_mounts_are_read_as_often_however_many_files_there_are(
    conn, root, monkeypatch
):
    reads: list[str] = []
    for module, name in ((deletion, "_validate_delete_roots"), (mounts, "_mounts")):
        real = getattr(module, name)

        def counted(*args, name=name, real=real):
            reads.append(name)
            return real(*args)

        monkeypatch.setattr(module, name, counted)

    def add(show):
        _season(conn, root, show, 1)
        _track(conn, f"{show}-s1", *(f"{root}/{show}/Season 1/e{n}.mkv" for n in range(20)))

    add("one")
    _line(conn)
    for_one = len(reads)
    reads.clear()
    for show in ("two", "three", "four"):
        add(show)
    line = _line(conn)
    assert [(c.status, len(c.paths)) for c in line] == [("reclaimable", 21)] * 4

    assert len(reads) == for_one <= 2


def test_a_title_whose_path_goes_round_in_a_loop_of_links_holds_back_only_itself(conn, root):
    for name in ("kept", "other"):
        (root / name).symlink_to(root / f"{name}-back")
        (root / f"{name}-back").symlink_to(root / name)
    _movie(conn, root, "kept")
    _movie(conn, root, "other")
    _movie(conn, root, "inside")
    _track(conn, "inside", f"{root}/other/film.mkv")
    _movie(conn, root, "sound")
    insert_scheduled_action(conn, media_item_id="kept", action="protected_forever", token="k")

    assert _status(conn) == {
        "kept": ("kept", None),
        "other": ("unreadable", "cannot_delete"),
        "inside": ("unreadable", "cannot_delete"),
        "sound": ("reclaimable", None),
    }


@pytest.mark.parametrize("mode", ["off"])
def test_with_downloads_off_no_disk_has_anything_reclaimable(mixed, monkeypatch, mode):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    disk = _storage(mixed).disks[0]
    assert (disk.reclaimable_bytes, disk.available_bytes, disk.held_by) == (
        0,
        80 * GB,
        "downloads_off",
    )


def test_a_reading_of_many_titles_asks_the_engine_for_them_at_once(conn, root, monkeypatch):
    stamp = _ago(100)
    folder = store.add_root_folder(conn, "movie", str(root), stamp)
    for number in range(350):
        key = f"film-{number}"
        _movie(conn, root, key)
        tmdb_id = conn.execute("SELECT tmdb_id FROM media_items WHERE id = ?", (key,)).fetchone()[0]
        film = store.add_movie(conn, tmdb_id=tmdb_id, title=key, now=stamp)
        store.set_title_path(conn, "movie", film, folder, key)
    engine = SimpleNamespace(
        title_for=partial(reads.title_for, conn),
        titles_for=lambda asks: reads.titles_for(conn, asks),
    )
    monkeypatch.setattr(current, "_published", [engine])
    statements: list[str] = []
    conn.set_trace_callback(statements.append)

    line = _line(conn, cfg=CHECKED)
    conn.set_trace_callback(None)

    assert [c.status for c in line] == ["unchecked"] * 350
    assert len(statements) <= 60


def test_a_notice_keeps_when_it_began_until_it_says_something_else(conn, monkeypatch):
    now = ["first"]
    monkeypatch.setattr(run, "now_iso", lambda: now[0])

    def written() -> tuple:
        return tuple(conn.execute("SELECT updated_at, need_bytes FROM eviction_notices").fetchone())

    run._set_notice(conn, "/d", "waiting", None, need=1)
    now[0] = "second"
    run._set_notice(conn, "/d", "waiting", None, need=2)
    assert written() == ("first", 2)
    run._set_notice(conn, "/d", "waiting", "for:Dune", need=3)
    assert written() == ("second", 3)


@pytest.mark.parametrize(("evicted_gb", "stopped"), [(249, False), (250, True)])
def test_the_limit_has_stopped_eviction_once_todays_is_used_up(conn, evicted_gb, stopped):
    limited = EvictionConfig("on", 20, 250, True, True)
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes, allowed_bytes) "
        "VALUES ('/d', ?, ?, 0)",
        (eviction_day(NOW, scan_zone(conn)), evicted_gb * GB),
    )

    assert line_module.limit_stopped(conn, "/d", limited, NOW) is stopped


def _split_season(conn, root):
    """A season with 4 GB in the library folder here and 6 GB in another disk's."""
    here, there = root / "here", root / "there"
    for folder, name in ((here, "e1.mkv"), (there, "e2.mkv")):
        (folder / "Show" / "Season 1").mkdir(parents=True)
        (folder / "Show" / "Season 1" / name).write_bytes(b"x")
        store.add_root_folder(conn, "tv", str(folder), "2026-01-01T00:00:00+00:00")
    conn.execute("UPDATE engine_root_folders SET plex_library_id = '1'")
    insert_settings(
        conn,
        plex_libraries=json.dumps(["1"]),
        disk_thresholds=json.dumps({"1": {"path": str(here)}}),
    )
    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('Garage', ?, 1, 'x')",
        (str(there),),
    )
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = (SELECT id FROM engine_disks) WHERE path = ?",
        (str(there),),
    )
    _season(conn, here, "show", 1, size=10 * GB)
    files = [
        {"path": f"{here}/Show/Season 1/e1.mkv", "size": 4 * GB},
        {"path": f"{there}/Show/Season 1/e2.mkv", "size": 6 * GB},
    ]
    conn.execute(
        "UPDATE media_items SET file_path = ?, tracked_files = ?",
        (f"{here}/Show/Season 1", json.dumps(files)),
    )
    conn.commit()
    return (
        LibraryDisk(str(here), ("1",), (str(here),), 1000 * GB, 100 * GB, True),
        LibraryDisk(str(there), ("1",), (str(there),), 1000 * GB, 100 * GB, True),
        there,
    )


def test_a_season_on_two_disks_counts_on_each_with_what_it_has_there(conn, root):
    one, other, _ = _split_season(conn, root)

    found = [line_for(conn, disk, playing=NOBODY, cfg=ON, now=NOW) for disk in (one, other)]

    assert [[(c.size_bytes, c.status) for c in line] for line in found] == [
        [(4 * GB, "reclaimable")],
        [(6 * GB, "reclaimable")],
    ]
    assert all(path.startswith(one.disk_key) for path in found[0][0].paths)


def test_a_season_with_a_file_on_a_disk_that_is_away_stays(conn, root):
    one, _, there = _split_season(conn, root)
    shutil.rmtree(there)

    [title] = line_for(conn, one, playing=NOBODY, cfg=ON, now=NOW)

    assert title.status == "unreadable"


def _show_on_two_disks(conn, root, *, watched_third=None):
    """Season 1 of a show in one disk's library folder, season 3 in another's, and a film
    beside season 1."""
    disks = []
    for name in ("here", "there"):
        folder = root / name
        folder.mkdir()
        (folder / "x").write_bytes(b"x")
        store.add_root_folder(conn, "tv", str(folder), "2026-01-01T00:00:00+00:00")
        disks.append(LibraryDisk(str(folder), ("1",), (str(folder),), 1000 * GB, 100 * GB, True))
    conn.execute("UPDATE engine_root_folders SET plex_library_id = '1'")
    insert_settings(
        conn,
        plex_libraries=json.dumps(["1"]),
        disk_thresholds=json.dumps({"1": {"path": str(root / "here")}}),
    )
    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('Garage', ?, 1, 'x')",
        (str(root / "there"),),
    )
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = (SELECT id FROM engine_disks) WHERE path = ?",
        (str(root / "there"),),
    )
    _season(conn, root / "here", "show", 1, added=500)
    _season(conn, root / "there", "show", 3, added=400, watched=watched_third)
    _movie(conn, root / "here", "film", added=200)
    conn.execute(
        "UPDATE media_items SET tracked_files = json_array(json_object("
        "'path', file_path || '/a.mkv', 'size', file_size_bytes))"
    )
    conn.commit()
    return disks


def _statuses(conn, disk):
    line = line_for(conn, disk, playing=NOBODY, cfg=ON, now=NOW)
    return [(c.media_item_id, c.status, c.reason) for c in line]


def test_a_folder_of_a_library_not_ticked_inside_a_ticked_one_takes_nothing_out_of_line(conn, root):
    kids = root / "kids"
    kids.mkdir()
    insert_settings(
        conn,
        plex_libraries=json.dumps(["1"]),
        disk_thresholds=json.dumps({"1": {"path": str(root)}, "2": {"path": str(kids)}}),
    )
    _season(conn, root, "show", 1)
    _season(conn, kids, "show", 2)
    conn.execute(
        "UPDATE media_items SET tracked_files = json_array(json_object("
        "'path', file_path || '/a.mkv', 'size', file_size_bytes))"
    )
    conn.commit()

    assert [c.media_item_id for c in _line(conn)] == ["show-s2", "show-s1"]
    assert _status(conn)["show-s1"] == ("reclaimable", None)


def test_a_season_stays_while_a_later_one_is_on_another_disk(conn, root):
    one, other = _show_on_two_disks(conn, root)

    assert _statuses(conn, one) == [
        ("show-s1", "not_reclaimable", "later_season_stays"),
        ("film", "reclaimable", None),
    ]
    assert _statuses(conn, other) == [("show-s3", "reclaimable", None)]


def test_a_season_is_free_to_go_once_the_later_one_has_gone(conn, root):
    one, _ = _show_on_two_disks(conn, root)
    conn.execute("DELETE FROM media_items WHERE id = 'show-s3'")

    assert _statuses(conn, one)[0] == ("show-s1", "reclaimable", None)


def test_a_watch_of_a_season_on_another_disk_holds_the_shows_place_back(conn, root):
    one, _ = _show_on_two_disks(conn, root, watched_third=1)

    assert [media_id for media_id, *_ in _statuses(conn, one)] == ["film", "show-s1"]


def test_a_season_is_not_held_by_a_later_one_on_a_disk_that_is_away(conn, root):
    one, _ = _show_on_two_disks(conn, root)
    shutil.rmtree(root / "there")

    assert ("show-s1", "reclaimable", None) in _statuses(conn, one)
