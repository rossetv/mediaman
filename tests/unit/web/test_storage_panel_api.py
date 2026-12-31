"""The storage meter's and panel's JSON: Available and what it is made of, each kind, the line on
each disk, the heaviest titles, what was evicted, the notices, and the admin's two actions.

Disks are folders in a temporary directory whose sizes the test sets; what plays on Plex is none.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import disk_name, library_disks
from mediaman.domain.eviction.line import GB, eviction_day
from mediaman.domain.eviction.removed import CLIENT_SILENT, FILES_STAY
from mediaman.domain.eviction.run import CLIENT_KEY, LimitState, allow_more_today
from mediaman.platform.db import open_thread_connection
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.evicted import GONE_DETAIL
from mediaman.shared.time import now_utc
from mediaman.web.routes.dashboard import _data, _lists, _one_read
from mediaman.web.routes.dashboard import router as dashboard_router
from tests.helpers.factories import (
    insert_admin_user,
    insert_audit_log,
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

PATHS = [
    "/api/dashboard/stats",
    "/api/dashboard/reclaimable",
    "/api/dashboard/heaviest?kind=movie",
    "/api/dashboard/evicted",
]


class _HoldsEveryTitle:
    """A running engine that holds every title and downloads nothing."""

    def title_for(self, kind, *, tmdb_id=None, tvdb_id=None, path=None):
        return SimpleNamespace(key=TitleKey(kind, tmdb_id or 999_999), tvdb_id=tvdb_id)

    def titles_for(self, asks):
        return tuple(self.title_for(kind, tmdb_id=t, tvdb_id=v) for kind, t, v, _ in asks)

    def states(self, keys):
        return dict.fromkeys(keys)

    def queue(self):
        return ()


@pytest.fixture(autouse=True)
def _downloads_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [_HoldsEveryTitle()])


@pytest.fixture
def app(app_factory, conn, db_path):
    return app_factory(dashboard_router, conn=conn, state_extras={"db_path": str(db_path)})


@pytest.fixture
def client(app, authed_client, conn):
    return authed_client(app, conn)


@pytest.fixture
def get(app, client):
    def _get(path: str):
        app.state.storage_answer = None  # what the test changed since is read, not the kept
        resp = client.get(path)
        assert resp.status_code == 200, resp.text
        return resp.json()

    return _get


@pytest.fixture
def post(client):
    return lambda path, **kw: client.post(path, **kw)


@pytest.fixture
def world(conn, tmp_path, monkeypatch):
    """Two library disks, /movies (library 1) and /tv (library 2), read as the test sets them."""
    readings: dict[str, tuple[int, int] | None] = {}

    def fake(path):
        reading = readings.get(path.rsplit("/", 1)[-1])
        if reading is None:
            raise OSError("stale mount")
        total, free = reading
        return SimpleNamespace(total=total, used=total - free, free=free)

    monkeypatch.setattr(shutil, "disk_usage", fake)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    monkeypatch.setattr(_data, "_sessions", lambda conn, key: lambda: [])
    for name in ("movies", "tv"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a-file").write_text("x")
    readings["movies"] = (700 * GB, 25 * GB)
    readings["tv"] = (938 * GB, 20 * GB)
    insert_settings(conn, eviction_mode="on", evict_only_recoverable="false")
    insert_settings(
        conn,
        plex_libraries=json.dumps(["1", "2"]),
        disk_thresholds=json.dumps(
            {"1": {"path": str(tmp_path / "movies")}, "2": {"path": str(tmp_path / "tv")}}
        ),
    )
    return SimpleNamespace(
        readings=readings,
        root=tmp_path,
        movies=str(tmp_path / "movies"),
        tv=str(tmp_path / "tv"),
        # What a person is shown for the disk holding *folder*, read as the panel reads it.
        name=lambda folder: disk_name(folder, library_disks(conn)),
    )


def _ago(days: float) -> datetime:
    return now_utc() - timedelta(days=days)


def _give_id(conn, media_id):
    """Plex's id for the title, each its own: with none, only a file on record makes it
    the engine's."""
    conn.execute("UPDATE media_items SET tmdb_id = 1000 + rowid WHERE id = ?", (media_id,))
    conn.commit()


def _film(conn, world, key, gb, *, added=400, watched=None, **extra):
    insert_media_item(
        conn,
        id=key,
        title=key,
        plex_rating_key=key,
        plex_library_id=1,
        added_at=_ago(added),
        last_watched_at=_ago(watched) if watched is not None else None,
        file_path=f"{world.movies}/{key}",
        file_size_bytes=gb * GB,
        **extra,
    )
    _give_id(conn, key)


def _season(conn, world, show, number, gb, *, kind="tv_season", added=400, watched=None):
    insert_media_item(
        conn,
        id=f"{show}-s{number}",
        title=show,
        media_type=kind,
        show_title=show,
        show_rating_key=f"{show}-rk",
        season_number=number,
        plex_rating_key=f"{show}-s{number}-rk",
        plex_library_id=2,
        added_at=_ago(added),
        last_watched_at=_ago(watched) if watched is not None else None,
        file_path=f"{world.tv}/{show}/S{number}",
        file_size_bytes=gb * GB,
    )
    _give_id(conn, f"{show}-s{number}")


def _keep(conn, media_id):
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at)"
        " VALUES (?, 'protected_forever', 'x')",
        (media_id,),
    )
    conn.commit()


def _notice(conn, disk, kind, detail=None, need=None, title=None, at="2026-01-01T00:00:00+00:00"):
    conn.execute(
        "INSERT OR REPLACE INTO eviction_notices"
        " (disk_key, kind, detail, need_bytes, for_title, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (disk, kind, detail, need, title, at),
    )
    conn.commit()


def _set(conn, **settings):
    for key, value in settings.items():
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, 'x')",
            (key, value),
        )
    conn.commit()


def _mode(conn, mode):
    _set(conn, eviction_mode=mode)


@pytest.mark.parametrize("path", PATHS)
class TestAdminsOnly:
    def test_a_viewer_gets_none_of_it(self, app, viewer_client, conn, path):
        assert viewer_client(app, conn).get(path).status_code == 403

    def test_nobody_signed_in_gets_none_of_it(self, app, path):
        assert TestClient(app).get(path).status_code == 401


class TestAvailable:
    def test_a_disk_holding_two_libraries_is_shown_by_their_common_parent(self, get, world):
        world.readings["tv"] = world.readings["movies"]

        [disk] = get("/api/dashboard/stats")["storage"]["disks"]

        assert disk["path"] == world.name(world.movies)
        assert disk["key"] == min(world.movies, world.tv)

    def test_it_is_the_free_space_above_each_disks_keep_free_plus_what_is_reclaimable(
        self, get, conn, world
    ):
        _film(conn, world, "old-1", 30)
        _film(conn, world, "old-2", 12)
        _season(conn, world, "show", 1, 50)

        storage = get("/api/dashboard/stats")["storage"]

        movies, tv = storage["disks"]
        assert (movies["path"], movies["above_keep_free_bytes"]) == (
            world.name(world.movies),
            5 * GB,
        )
        assert (tv["path"], tv["above_keep_free_bytes"]) == (world.name(world.tv), 0)
        assert movies["reclaimable_bytes"] == 42 * GB
        assert tv["reclaimable_bytes"] == 50 * GB
        assert storage["available_bytes"] == 5 * GB + 92 * GB
        assert storage["total_bytes"] == 1638 * GB
        assert storage["free_bytes"] == 45 * GB
        assert storage["keep_free_bytes"] == 40 * GB
        assert storage["stays_bytes"] == 1638 * GB - 45 * GB - 92 * GB

    def test_what_is_short_of_keep_free_is_what_makes_the_parts_add_up_to_available(
        self, get, conn, world
    ):
        world.readings["movies"] = (700 * GB, 5 * GB)
        _film(conn, world, "old", 40)

        storage = get("/api/dashboard/stats")["storage"]

        assert storage["above_keep_free_bytes"] == 0
        assert storage["available_bytes"] == 25 * GB
        assert storage["short_of_keep_free_bytes"] == 15 * GB
        assert (
            storage["above_keep_free_bytes"]
            + storage["reclaimable_bytes"]
            - storage["short_of_keep_free_bytes"]
            == storage["available_bytes"]
        )

    def test_a_kept_title_and_one_that_arrived_today_are_not_reclaimable(self, get, conn, world):
        _film(conn, world, "old", 10)
        _film(conn, world, "kept", 20)
        _keep(conn, "kept")
        _film(conn, world, "new", 30, added=0.1)

        storage = get("/api/dashboard/stats")["storage"]

        assert storage["reclaimable_bytes"] == 10 * GB
        movie = storage["kinds"]["movie"]
        assert (movie["size_bytes"], movie["reclaimable_bytes"]) == (60 * GB, 10 * GB)
        # Every title is counted once, under one tag.
        assert (movie["titles"], movie["kept"], movie["reclaimable_titles"]) == (3, 1, 1)
        assert (movie["arrived_today"], movie["not_reclaimable"]) == (1, 0)

    def test_the_space_no_title_holds_is_other_and_is_never_reclaimable(self, get, conn, world):
        _film(conn, world, "old", 10)
        _season(conn, world, "anime-show", 1, 40, kind="anime_season")

        kinds = get("/api/dashboard/stats")["storage"]["kinds"]

        # The movies disk holds 675 GB, the tv disk 918: all but the two titles is other.
        assert kinds["other"]["size_bytes"] == (675 + 918 - 50) * GB
        assert kinds["other"]["reclaimable_bytes"] == 0
        assert (kinds["anime"]["size_bytes"], kinds["anime"]["reclaimable_bytes"]) == (
            40 * GB,
            40 * GB,
        )
        assert kinds["anime"]["disks"] == [world.tv]
        assert kinds["tv"]["titles"] == 0

    def test_each_disk_says_what_every_kind_holds_and_frees_on_it(self, get, conn, world):
        _film(conn, world, "old", 10)
        _season(conn, world, "anime-show", 1, 40, kind="anime_season")

        movies, tv = get("/api/dashboard/stats")["storage"]["disks"]

        def held(size, reclaimable=0):
            return {"size_bytes": size * GB, "reclaimable_bytes": reclaimable * GB}

        assert movies["kinds"] == {
            "movie": held(10, 10),
            "tv": held(0),
            "anime": held(0),
            "other": held(675 - 10),
        }
        assert tv["kinds"] == {
            "movie": held(0),
            "tv": held(0),
            "anime": held(40, 40),
            "other": held(918 - 40),
        }

    @pytest.mark.parametrize("mode", ["off", "trial"])
    def test_with_eviction_off_nothing_is_held_back_and_all_that_is_free_is_available(
        self, get, conn, world, mode
    ):
        _film(conn, world, "old", 10)
        _mode(conn, mode)

        body = get("/api/dashboard/stats")

        assert body["storage"]["available_bytes"] == 45 * GB
        assert body["storage"]["would_be"] is True
        assert body["storage"]["above_keep_free_bytes"] == 45 * GB
        assert [n["kind"] for n in body["notices"] if n["kind"] in ("trial", "off")] == ["off"]

    def test_a_disk_that_cannot_be_trusted_loses_nothing_and_counts_none_of_its_reclaimable(
        self, get, conn, world
    ):
        _film(conn, world, "old", 10)
        _season(conn, world, "show", 1, 50)
        world.readings["tv"] = None

        body = get("/api/dashboard/stats")

        tv = next(d for d in body["storage"]["disks"] if d["path"] == world.name(world.tv))
        assert (tv["state"], tv["readable"], tv["reclaimable_bytes"]) == ("untrusted", False, 0)
        assert body["storage"]["available_bytes"] == 5 * GB + 10 * GB
        assert body["storage"]["level"] == "bad"
        assert body["foot"] == {"state": "stopped", "disk": world.tv, "name": world.name(world.tv)}
        assert [n["kind"] for n in body["notices"]] == ["untrusted"]

    def test_with_no_library_folder_set_the_media_folder_is_read_and_all_of_its_free_space_is_available(
        self, get, conn, monkeypatch
    ):
        monkeypatch.setattr(
            _data,
            "_media_root_usage",
            lambda path: {"total_bytes": 100 * GB, "used_bytes": 60 * GB, "free_bytes": 40 * GB},
        )
        insert_media_item(conn, id="m", media_type="movie", file_size_bytes=30 * GB)

        storage = get("/api/dashboard/stats")["storage"]

        assert storage["configured"] is False
        assert (storage["available_bytes"], storage["reclaimable_bytes"]) == (40 * GB, 0)
        assert storage["disks"] == []
        assert storage["kinds"]["movie"]["size_bytes"] == 30 * GB


class TestMeterLevel:
    def test_it_is_calm_while_there_is_room(self, get, conn, world):
        _set(conn, daily_limit_on="false")
        _film(conn, world, "old", 300)
        assert get("/api/dashboard/stats")["storage"]["level"] == ""

    def test_it_warns_when_a_download_waits_for_space(self, get, conn, world):
        _set(conn, daily_limit_on="false")
        _notice(conn, world.tv, "waiting", "for:Paper Lanterns", 38 * GB, "Paper Lanterns")
        _film(conn, world, "old", 600)

        assert get("/api/dashboard/stats")["storage"]["level"] == "warn"

    def test_it_is_judged_by_what_is_available_not_by_what_is_free(self, get, conn, world):
        # Disks are 97% full, but nearly all of that can be made into room.
        _set(conn, daily_limit_on="false")
        _film(conn, world, "big", 600)
        assert get("/api/dashboard/stats")["storage"]["level"] == ""
        _keep(conn, "big")
        # Kept: nothing can be made, and 5 GB of 1.6 TB is nearly out.
        assert get("/api/dashboard/stats")["storage"]["level"] == "bad"


class TestNotices:
    def test_making_room_says_what_is_needed_and_how_much_has_been_freed(self, get, conn, world):
        _notice(
            conn,
            world.tv,
            "making_room",
            "for:Brightwater",
            30 * GB,
            "Brightwater",
            at=_ago(1).isoformat(),
        )
        for title, gb in (("Dockside", 11), ("Iron Petal", 9)):
            log_audit(conn, title, "evicted", "for:Brightwater", space_bytes=gb * GB)
        log_audit(conn, "other", "evicted", "keep_free:/elsewhere", space_bytes=5 * GB)
        conn.commit()

        notices = get("/api/dashboard/stats")["notices"]

        (making,) = notices
        assert making["kind"] == "making_room"
        assert (making["disk"], making["title"], making["need_bytes"]) == (
            world.tv,
            "Brightwater",
            30 * GB,
        )
        assert (making["evicted"], making["freed_bytes"]) == (2, 20 * GB)
        assert making["tabs"] == ["storage", "reclaimable"]

    def test_that_making_room_waits_for_nzbget_is_said_once_and_in_place_of_making_room(
        self, get, conn, world
    ):
        _notice(conn, world.tv, "making_room", FILES_STAY, 30 * GB, "Brightwater")
        _notice(conn, world.movies, "making_room", CLIENT_SILENT, 30 * GB, "Paper Lanterns")
        _notice(conn, CLIENT_KEY, "waits", CLIENT_SILENT)

        assert get("/api/dashboard/stats")["notices"] == [
            {
                "kind": "waits",
                "tabs": ["storage", "reclaimable"],
                "say": "Making room waits for NZBGet to answer.",
            }
        ]

    def test_a_download_that_waits_names_the_title_the_disk_and_how_much_is_needed(
        self, get, conn, world
    ):
        _notice(conn, world.movies, "waiting", "for:Paper Lanterns", 38 * GB, "Paper Lanterns")

        (waiting,) = get("/api/dashboard/stats")["notices"]

        assert (waiting["kind"], waiting["disk"], waiting["title"], waiting["need_bytes"]) == (
            "waiting",
            world.movies,
            "Paper Lanterns",
            38 * GB,
        )

    @pytest.mark.parametrize("kind", ["waiting", "limit"])
    def test_a_notice_lists_the_downloads_held_on_its_disk_or_none(self, get, conn, world, kind):
        _notice(conn, world.tv, kind, f"keep_free:{world.tv}", GB)
        (short,) = get("/api/dashboard/stats")["notices"]
        held = json.dumps([{"title": "Brightwater · Season 2", "kind": kind, "need": GB}])
        conn.execute("UPDATE eviction_notices SET held = ?", (held,))
        conn.commit()
        (waits,) = get("/api/dashboard/stats")["notices"]

        assert (short["title"], short["waiting"]) == (None, [])
        assert waits["waiting"] == ["Brightwater · Season 2"]

    def test_a_disk_held_by_the_daily_limit_offers_to_allow_that_much_more(self, get, conn, world):
        _notice(conn, world.tv, "limit", "for:The Hollow Archive", 262 * GB, "The Hollow Archive")
        _film(conn, world, "old", 10)
        _season(conn, world, "show", 1, 50)

        body = get("/api/dashboard/stats")

        (limit,) = body["notices"]
        assert (limit["kind"], limit["disk"], limit["allow_gb"]) == ("limit", world.tv, 250)
        # More than a whole day's limit: a new day does not cover it.
        assert limit["goes_on"] is False
        # What is held does not count as available.
        assert body["storage"]["available_bytes"] == 5 * GB + 10 * GB
        assert body["foot"] == {"state": "limit", "disk": world.tv, "name": world.name(world.tv)}

    def test_a_limit_that_was_reached_with_no_download_held_still_offers_to_allow_more(
        self, get, conn, world
    ):
        conn.execute(
            "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES (?, ?, ?)",
            (world.tv, eviction_day(datetime.now(UTC)), 250 * GB),
        )
        conn.commit()

        (limit,) = get("/api/dashboard/stats")["notices"]

        assert (limit["kind"], limit["disk"], limit["title"]) == ("limit", world.tv, None)
        assert limit["goes_on"] is True

    def test_a_disk_where_free_space_did_not_rise_says_which_title_was_evicted(
        self, get, conn, world
    ):
        _notice(conn, world.tv, "stopped", "no_rise", None, "Dockside · Season 2")

        body = get("/api/dashboard/stats")

        (stopped,) = body["notices"]
        assert (stopped["kind"], stopped["title"], stopped["reason"]) == (
            "stopped",
            "Dockside · Season 2",
            "no_rise",
        )
        assert body["storage"]["level"] == "bad"

    def test_a_stopped_disk_lists_the_downloads_waiting_on_it(self, get, conn, world):
        _notice(conn, world.tv, "stopped", "no_rise", None, "Dockside · Season 2")
        held = json.dumps([{"title": "Brightwater · Season 2", "kind": "waiting", "need": GB}])
        conn.execute("UPDATE eviction_notices SET held = ?", (held,))
        conn.commit()

        (stopped,) = get("/api/dashboard/stats")["notices"]

        assert stopped["waiting"] == ["Brightwater · Season 2"]

    def test_downloads_whose_disk_cannot_be_told_are_noticed_apart_from_any_disk(
        self, get, conn, world
    ):
        _notice(conn, "*", "cannot_tell", "Two Disks: same_size", None, "Two Disks")

        (note,) = get("/api/dashboard/stats")["notices"]

        assert (note["kind"], note["title"], note["tabs"]) == (
            "cannot_tell",
            "Two Disks",
            ["storage"],
        )

    def test_a_ticked_library_with_no_folder_is_named_as_never_evicted(self, get, conn, world):
        _set(conn, plex_libraries=json.dumps(["1", "2", "3"]))
        insert_media_item(conn, id="f3", plex_library_id=3, file_path="/elsewhere/f3")

        (note,) = get("/api/dashboard/stats")["notices"]

        assert (note["kind"], note["libraries"]) == ("no_folder", [{"id": "3", "kind": "movie"}])

    def test_eviction_switched_off_is_said(self, get, conn, world):
        assert get("/api/dashboard/stats")["notices"] == []
        _mode(conn, "off")

        assert [n["kind"] for n in get("/api/dashboard/stats")["notices"]] == ["off"]

    def test_the_foot_names_the_state_of_eviction(self, get, conn, world):
        assert get("/api/dashboard/stats")["foot"] == {"state": "idle", "disk": None}
        _notice(conn, world.movies, "waiting", "for:X", 1, "X")
        assert get("/api/dashboard/stats")["foot"] == {
            "state": "waiting",
            "disk": world.movies,
            "name": world.name(world.movies),
        }
        _mode(conn, "off")
        assert get("/api/dashboard/stats")["foot"] == {"state": "off", "disk": None}

    def test_the_latest_eviction_and_what_it_was_for_are_told(self, get, conn, world):
        audit_id = log_audit(conn, "w", "evicted", f"keep_free:{world.movies}", space_bytes=20 * GB)
        record_deleted_media(
            conn,
            audit_id,
            media_type="movie",
            tmdb_id=1,
            tvdb_id=None,
            season_number=None,
            title="Windward",
        )
        conn.commit()

        last = get("/api/dashboard/stats")["last_evicted"]

        assert (last["title"], last["keep_free_disk"], last["for_title"]) == (
            "Windward",
            world.name(world.movies),
            None,
        )
        assert last["size_bytes"] == 20 * GB
        assert last["keep_free_bytes"] is None
        conn.execute(
            "INSERT INTO eviction_facts (audit_id, keep_free_bytes) VALUES (?, ?)",
            (audit_id, 30 * GB),
        )
        conn.commit()
        # What was kept free then, not today's setting of 20 GB.
        assert get("/api/dashboard/stats")["last_evicted"]["keep_free_bytes"] == 30 * GB

    def test_a_title_that_left_with_its_disk_was_not_evicted(self, get, conn, world):
        audit_id = log_audit(conn, "g", "evicted", GONE_DETAIL, space_bytes=20 * GB)
        record_deleted_media(
            conn,
            audit_id,
            media_type="movie",
            tmdb_id=2,
            tvdb_id=None,
            season_number=None,
            title="Glasswater",
        )
        conn.commit()

        assert get("/api/dashboard/stats")["last_evicted"] is None


class TestReclaimable:
    def test_each_disk_lists_its_titles_longest_untouched_first_and_marks_the_first_next(
        self, get, conn, world
    ):
        _film(conn, world, "watched-lately", 5, added=900, watched=10)
        _film(conn, world, "never-watched", 6, added=500)
        _film(conn, world, "watched-long-ago", 7, added=900, watched=600)

        disk = get("/api/dashboard/reclaimable")["disks"][0]

        assert [i["media_item_id"] for i in disk["items"]] == [
            "watched-long-ago",
            "never-watched",
            "watched-lately",
        ]
        assert [i["next"] for i in disk["items"]] == [True, False, False]
        assert disk["items"][0]["last_watched_at"] is not None
        assert disk["items"][1]["last_watched_at"] is None
        assert disk["items"][1]["added_at"] is not None

    def test_a_returned_film_is_last_watched_when_its_set_aside_place_says(self, get, conn, world):
        _film(conn, world, "returned", 6, added=500)
        conn.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = 'returned'")
        conn.commit()
        insert_admin_user(conn, username="bob", role="viewer")
        conn.execute(
            "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s,"
            " duration_s, watched, updated_at, file_path, pruned_at, tmdb_id) VALUES"
            " ('bob', 'old', 'old-1', 2460, 6720, 0, '2026-11-21T20:00:00+00:00', '/f',"
            " '2026-12-11T03:00:00+00:00', 77)"
        )
        conn.commit()

        (item,) = get("/api/dashboard/reclaimable")["disks"][0]["items"]

        assert item["last_watched_at"] == "2026-11-21T20:00:00+00:00"

    def test_the_summary_counts_titles_once_and_the_line_says_how_many_more_follow(
        self, get, conn, world
    ):
        for n in range(4):
            _film(conn, world, f"film-{n}", 10, added=500 - n)
        _season(conn, world, "show", 1, 10)
        _season(conn, world, "show", 2, 10)

        body = get("/api/dashboard/reclaimable?limit=2")

        assert body["summary"]["titles"] == 5
        assert body["summary"]["bytes"] == 60 * GB
        movies, tv = body["disks"]
        assert (len(movies["items"]), movies["more"]) == (2, 2)
        assert (len(tv["items"]), tv["more"], tv["titles"]) == (2, 0, 1)

    def test_the_summary_leaves_out_a_disk_whose_eviction_is_held(self, get, conn, world):
        _film(conn, world, "old", 12)
        _season(conn, world, "show", 1, 50)
        _notice(conn, world.tv, "limit")

        body = get("/api/dashboard/reclaimable")

        assert (body["summary"]["titles"], body["summary"]["bytes"]) == (1, 12 * GB)
        assert (
            body["summary"]["bytes"] == get("/api/dashboard/stats")["storage"]["reclaimable_bytes"]
        )
        # The held disk still lists what it would evict.
        assert body["disks"][1]["titles"] == 1

    def test_a_shows_seasons_go_last_season_first_each_saying_what_it_goes_after(
        self, get, conn, world
    ):
        _season(conn, world, "show", 1, 10)
        _season(conn, world, "show", 2, 10)
        _season(conn, world, "show", 3, 10)

        tv = get("/api/dashboard/reclaimable")["disks"][1]

        assert [(i["title"], i["after_season"]) for i in tv["items"]] == [
            ("show · Season 3", None),
            ("show · Season 2", 3),
            ("show · Season 1", 2),
        ]

    def test_titles_the_copy_check_skipped_are_listed_apart_with_why(self, get, conn, world):
        _film(conn, world, "gone", 10)
        _film(conn, world, "by-hand", 11)
        _film(conn, world, "fine", 12, added=300)
        _set(conn, evict_only_recoverable="true")
        for key, found, reason in (
            ("gone", 0, "none_found"),
            ("by-hand", 0, "hand_picked"),
            ("fine", 1, None),
        ):
            conn.execute(
                "INSERT INTO copy_checks VALUES (?, ?, ?, ?)",
                (key, now_utc().isoformat(), found, reason),
            )
        conn.commit()

        body = get("/api/dashboard/reclaimable")

        assert {(i["media_item_id"], i["reason"]) for i in body["not_reclaimable"]} == {
            ("gone", "none_found"),
            ("by-hand", "hand_picked"),
        }
        assert [i["media_item_id"] for i in body["disks"][0]["items"]] == ["fine"]
        assert body["disks"][0]["items"][0]["copy_found_at"] is not None
        assert body["summary"]["bytes"] == 12 * GB

    def test_the_disk_that_is_making_room_comes_first(self, get, conn, world):
        _film(conn, world, "old", 10)
        _notice(conn, world.tv, "making_room", "for:X", 10, "X")

        disks = get("/api/dashboard/reclaimable")["disks"]

        assert [d["path"] for d in disks] == [world.name(world.tv), world.name(world.movies)]
        assert disks[0]["state"] == "making_room"


class TestHeaviest:
    def test_a_title_asked_after_is_listed_though_it_is_not_among_the_heaviest(
        self, get, conn, world
    ):
        _film(conn, world, "huge", 60)
        _film(conn, world, "big", 40)
        _film(conn, world, "small", 5)

        body = get("/api/dashboard/heaviest?kind=movie&limit=1&also=small&also=huge&also=gone")

        assert [i["media_item_id"] for i in body["items"]] == ["huge", "small"]

    def test_the_titles_of_a_kind_come_heaviest_first_each_tagged(self, get, conn, world):
        _film(conn, world, "small", 5)
        _film(conn, world, "kept", 40)
        _keep(conn, "kept")
        _film(conn, world, "new", 30, added=0.1)
        _film(conn, world, "swap", 20, added=500)
        conn.execute(
            "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
            " pressed_at, updated_at) VALUES ('swap', 'x', 'swap', 'swap', 'radarr', 1, 'downloading',"
            " 'x', 'x')"
        )
        _film(conn, world, "huge", 60, added=700)

        body = get("/api/dashboard/heaviest?kind=movie")

        assert [(i["media_item_id"], i["tag"]) for i in body["items"]] == [
            ("huge", "reclaimable"),
            ("kept", "kept"),
            ("new", "arrived_today"),
            ("swap", "not_reclaimable"),
            ("small", "reclaimable"),
        ]
        assert body["titles"] == 5
        assert body["items"][3]["why"] == "downloading"
        assert body["items"][0]["reclaimable_bytes"] == 60 * GB
        assert body["items"][1]["reclaimable_bytes"] == 0

    def test_a_show_is_one_title_with_all_its_seasons_and_the_limit_cuts_the_list(
        self, get, conn, world
    ):
        _season(conn, world, "big-show", 1, 30)
        _season(conn, world, "big-show", 2, 30)
        _season(conn, world, "small-show", 1, 10)
        _season(conn, world, "tiny-show", 1, 1)

        body = get("/api/dashboard/heaviest?kind=tv&limit=2")

        assert [(i["title"], i["seasons"], i["size_bytes"]) for i in body["items"]] == [
            ("big-show", 2, 60 * GB),
            ("small-show", 1, 10 * GB),
        ]
        assert body["titles"] == 3
        assert body["items"][0]["poster_url"] == "/api/poster/big-show-rk?w=100"
        assert len(set(body["items"][0]["media_ids"])) == 2

    def test_a_part_keeps_only_the_titles_with_some_of_them_in_it(self, get, conn, world):
        _film(conn, world, "small", 5)
        _film(conn, world, "kept", 40)
        _keep(conn, "kept")
        _film(conn, world, "huge", 60, added=700)

        def ids(part):
            body = get(f"/api/dashboard/heaviest?kind=movie&part={part}")
            return [i["media_item_id"] for i in body["items"]], body["titles"]

        assert ids("room") == (["huge", "small"], 2)
        assert ids("stays") == (["kept"], 1)

    def test_a_title_on_a_disk_where_eviction_is_held_is_reclaimable_but_does_not_count_as_such(
        self, get, conn, world
    ):
        _film(conn, world, "old", 10)
        world.readings["movies"] = None

        (item,) = get("/api/dashboard/heaviest?kind=movie")["items"]

        assert (item["tag"], item["reclaimable_bytes"]) == ("reclaimable", 0)

    def test_other_is_not_a_kind_to_list(self, app, authed_client, conn, world):
        resp = authed_client(app, conn).get("/api/dashboard/heaviest?kind=other")

        assert resp.status_code == 422


def _evict(
    conn,
    title,
    *,
    at,
    size_gb,
    detail,
    media_type="movie",
    season=None,
    tmdb=None,
    tvdb=None,
    media_id=None,
):
    audit_id = insert_audit_log(
        conn,
        media_item_id=media_id or title,
        action="evicted",
        detail=detail,
        space_reclaimed_bytes=size_gb * GB,
        created_at=at,
    )
    record_deleted_media(
        conn,
        audit_id,
        media_type=media_type,
        tmdb_id=tmdb,
        tvdb_id=tvdb,
        season_number=season,
        title=title,
    )
    conn.commit()
    return audit_id


NOON = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


class TestEvicted:
    def _list(self, conn, **kw):
        return _lists.evicted_list(conn, "key", read_eviction_config(conn), "alex", now=NOON, **kw)

    def test_what_left_with_its_disk_stays_to_be_got_again_and_says_why(self, conn, world):
        _evict(
            conn, "Windward", at=NOON - timedelta(hours=8), size_gb=20, detail="disk_gone", tmdb=1
        )

        [group] = self._list(conn)["groups"]

        assert group["reason"] == "Its disk counted as gone"
        assert (group["for_title"], group["keep_free_disk"]) == (None, None)
        assert group["items"][0]["redownload"]

    def test_the_last_seven_days_are_grouped_by_day_and_by_what_the_room_was_for(self, conn, world):
        _evict(
            conn,
            "Windward",
            at=NOON - timedelta(hours=8),
            size_gb=20,
            detail=f"keep_free:{world.movies}",
            tmdb=1,
        )
        _evict(
            conn,
            "Lantern",
            at=NOON - timedelta(days=1),
            size_gb=14,
            detail="for:Quiet Engines",
            tmdb=2,
        )
        _evict(
            conn,
            "Sundial",
            at=NOON - timedelta(days=1, hours=1),
            size_gb=9,
            detail="for:Quiet Engines",
            tmdb=3,
        )
        _evict(
            conn,
            "Tallow",
            at=NOON - timedelta(days=6, hours=20),
            size_gb=17,
            detail=f"keep_free:{world.movies}",
            tmdb=4,
        )
        _evict(conn, "Too Old", at=NOON - timedelta(days=8), size_gb=99, detail="for:X", tmdb=5)

        body = self._list(conn)

        assert [
            (g["day"], g["for_title"], g["keep_free_disk"], g["count"]) for g in body["groups"]
        ] == [
            ("2026-12-12", None, world.name(world.movies), 1),
            ("2026-12-11", "Quiet Engines", None, 2),
            ("2026-12-05", None, world.name(world.movies), 1),
        ]
        assert [i["title"] for i in body["groups"][1]["items"]] == ["Lantern", "Sundial"]
        assert body["groups"][1]["size_bytes"] == 23 * GB
        assert (body["titles"], body["size_bytes"], body["days"], body["keep_free_gb"]) == (
            4,
            60 * GB,
            7,
            20,
        )

    def test_a_keep_free_group_says_what_was_kept_free_then_not_what_is_set_now(self, conn, world):
        then = _evict(
            conn, "Windward", at=NOON - timedelta(hours=8), size_gb=20,
            detail=f"keep_free:{world.movies}", tmdb=1,
        )  # fmt: skip
        _evict(
            conn, "Tallow", at=NOON - timedelta(days=2), size_gb=17,
            detail=f"keep_free:{world.tv}", tmdb=4,
        )  # fmt: skip
        conn.execute(
            "INSERT INTO eviction_facts (audit_id, keep_free_bytes) VALUES (?, ?)", (then, 30 * GB)
        )
        conn.commit()

        groups = self._list(conn)["groups"]

        # Today's setting is 20 GB: the group says what it was at the time, and nothing when unknown.
        assert [g["keep_free_bytes"] for g in groups] == [30 * GB, None]

    def test_a_title_an_admin_deleted_is_not_among_them(self, conn, world):
        audit_id = insert_audit_log(
            conn,
            media_item_id="By Hand",
            action="deleted",
            space_reclaimed_bytes=GB,
            created_at=NOON,
        )
        record_deleted_media(
            conn,
            audit_id,
            media_type="movie",
            tmdb_id=9,
            tvdb_id=None,
            season_number=None,
            title="By Hand",
        )
        conn.commit()

        assert self._list(conn)["groups"] == []

    def test_each_row_carries_what_download_again_needs_and_a_season_its_name(self, conn, world):
        _evict(conn, "Film", at=NOON, size_gb=1, detail="for:X", tmdb=77)
        _evict(
            conn,
            "Show",
            at=NOON,
            size_gb=1,
            detail="for:X",
            media_type="tv_season",
            season=2,
            tvdb=88,
        )
        _evict(conn, "No Ids", at=NOON, size_gb=1, detail="for:X")

        items = {i["title"]: i for g in self._list(conn)["groups"] for i in g["items"]}

        assert items["Film"]["redownload"] == {"title": "Film", "tmdb_id": 77}
        assert items["Show · Season 2"]["redownload"] == {
            "title": "Show",
            "tvdb_id": 88,
            "season_number": 2,
        }
        assert items["Show · Season 2"]["kind"] == "tv"
        assert items["No Ids"]["redownload"] is None

    def test_a_title_downloaded_again_leaves_the_list_and_one_evicted_again_after_that_is_back(
        self, conn, world
    ):
        _evict(conn, "Film", at=NOON - timedelta(days=3), size_gb=1, detail="for:X", tmdb=77)
        _evict(conn, "Other", at=NOON - timedelta(days=3), size_gb=1, detail="for:X", tmdb=78)
        insert_audit_log(
            conn,
            media_item_id="tmdb:77",
            action="re_downloaded",
            created_at=NOON - timedelta(days=2),
        )
        assert [i["title"] for g in self._list(conn)["groups"] for i in g["items"]] == ["Other"]

        _evict(conn, "Film", at=NOON - timedelta(days=1), size_gb=1, detail="for:Y", tmdb=77)

        assert sorted(i["title"] for g in self._list(conn)["groups"] for i in g["items"]) == [
            "Film",
            "Other",
        ]

    def test_the_viewer_s_kept_place_and_the_last_watch_come_with_the_row(self, conn, world):
        insert_media_item(conn, id="lantern", title="Lantern")
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('alex', 'x', 'x')"
        )
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('sam', 'x', 'x')"
        )
        # Sam's was updated later, so a place taken from the newest row would be his.
        for who, pos, updated in (
            ("alex", 41 * 60 + 5, "2026-11-01T10:00:00+00:00"),
            ("sam", 10 * 60, "2026-11-02T10:00:00+00:00"),
        ):
            conn.execute(
                "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
                " watched, credited_at, updated_at, pruned_at, file_path)"
                " VALUES (?, 'rk', 'lantern', ?, 7200, 0, ?, ?, ?, '/f')",
                (who, pos, "2026-11-01T10:00:00+00:00", updated, updated),
            )
        conn.execute("DELETE FROM media_items")
        _evict(conn, "Lantern", at=NOON, size_gb=14, detail="for:X", tmdb=2, media_id="lantern")

        (item,) = self._list(conn)["groups"][0]["items"]

        assert item["minutes_in"] == 41
        assert item["last_watched_at"] == "2026-11-01T10:00:00+00:00"

    def test_records_made_during_an_old_trial_run_are_not_listed_as_evictions(self, conn, world):
        _film(conn, world, "still-here", 10)
        for days in (1, 2):
            insert_audit_log(
                conn,
                media_item_id="still-here",
                action="evicted_trial",
                detail="for:X",
                space_reclaimed_bytes=10 * GB,
                created_at=NOON - timedelta(days=days),
            )
        _mode(conn, "trial")

        body = self._list(conn)

        assert "trial" not in body
        assert [i for g in body["groups"] for i in g["items"]] == []

    def test_the_api_lists_it_for_an_admin(self, get, conn, world):
        _evict(
            conn, "Windward", at=now_utc() - timedelta(hours=1), size_gb=20, detail="for:X", tmdb=1
        )

        body = get("/api/dashboard/evicted")

        assert [i["title"] for g in body["groups"] for i in g["items"]] == ["Windward"]


class TestAllowMoreToday:
    #: For a press refused before what the page showed is looked at.
    _SEEN = {"day": "2020-01-01", "allowed_bytes": 0, "allow_gb": 250}

    def _held(self, conn, world):
        _notice(conn, world.tv, "limit", "for:The Hollow Archive", 262 * GB, "The Hollow Archive")

    def _allowed(self, conn):
        return conn.execute("SELECT COALESCE(SUM(allowed_bytes), 0) FROM eviction_days").fetchone()[
            0
        ]

    def _press(self, get, world):
        """What the button of the notice now drawn sends."""
        (limit,) = [n for n in get("/api/dashboard/stats")["notices"] if n["kind"] == "limit"]
        return {"disk_key": world.tv, "seen": limit["seen"]}

    def test_it_lets_one_more_daily_limit_go_clears_the_notice_and_records_who_allowed_it(
        self, post, get, conn, world
    ):
        self._held(conn, world)

        resp = post("/api/eviction/allow", json=self._press(get, world))

        assert resp.json() == {
            "ok": True,
            "disk": world.tv,
            "allowed_bytes": 250 * GB,
            "allowed_gb": 250,
        }
        row = conn.execute(
            "SELECT allowed_bytes FROM eviction_days WHERE disk_key = ?", (world.tv,)
        ).fetchone()
        assert row["allowed_bytes"] == 250 * GB
        audit = conn.execute(
            "SELECT actor FROM audit_log WHERE action = 'eviction_allowed'"
        ).fetchone()
        assert audit["actor"]
        assert get("/api/dashboard/stats")["notices"] == []

    def test_a_path_that_is_no_library_disk_is_refused_and_writes_nothing(self, post, conn, world):
        resp = post("/api/eviction/allow", json={"disk_key": "/etc", "seen": self._SEEN})

        assert resp.status_code == 404
        assert conn.execute("SELECT COUNT(*) FROM eviction_days").fetchone()[0] == 0

    def test_with_the_daily_limit_off_there_is_nothing_to_allow(self, post, conn, world):
        _set(conn, daily_limit_on="false")

        resp = post("/api/eviction/allow", json={"disk_key": world.tv, "seen": self._SEEN})

        assert resp.status_code == 409
        assert conn.execute("SELECT COUNT(*) FROM eviction_days").fetchone()[0] == 0

    def test_a_viewer_cannot_allow_more(self, app, viewer_client, conn, world):
        press = {"disk_key": world.tv, "seen": self._SEEN}
        resp = viewer_client(app, conn).post("/api/eviction/allow", json=press)

        assert resp.status_code == 403
        assert conn.execute("SELECT COUNT(*) FROM eviction_days").fetchone()[0] == 0

    def test_the_same_press_twice_allows_once_and_a_new_one_allows_again(
        self, post, get, conn, world
    ):
        self._held(conn, world)
        press = self._press(get, world)

        assert post("/api/eviction/allow", json=press).status_code == 200
        again = post("/api/eviction/allow", json=press)

        assert (again.status_code, again.json()["error"]) == (409, "limit_changed")
        assert again.json()["held"] is False
        assert self._allowed(conn) == 250 * GB
        self._held(conn, world)
        assert post("/api/eviction/allow", json=self._press(get, world)).status_code == 200
        assert self._allowed(conn) == 500 * GB

    def test_a_notice_read_as_another_allows_more_does_not_let_a_second_limit_go(
        self, post, get, conn, world, db_path, monkeypatch
    ):
        self._held(conn, world)
        real = _data.available

        def pressed_meanwhile(*args, **kwargs):
            with contextlib.closing(open_thread_connection(str(db_path))) as own:
                allow_more_today(own, world.tv)
            return real(*args, **kwargs)

        monkeypatch.setattr(_data, "available", pressed_meanwhile)
        resp = post("/api/eviction/allow", json=self._press(get, world))

        assert resp.status_code == 409
        assert "250 GB more was already allowed" in resp.json()["message"]
        assert self._allowed(conn) == 250 * GB

    def test_two_presses_at_once_allow_once(self, get, conn, world, db_path):
        self._held(conn, world)
        seen = LimitState(**self._press(get, world)["seen"])
        together = threading.Barrier(2)

        def press():
            with contextlib.closing(open_thread_connection(str(db_path))) as own:
                together.wait(10)
                return allow_more_today(own, world.tv, seen=seen)

        with ThreadPoolExecutor(2) as pool:
            got = [f.result(20) for f in [pool.submit(press) for _ in range(2)]]
        assert sorted(got, key=str) == [250 * GB, None]
        assert self._allowed(conn) == 250 * GB

    @pytest.mark.parametrize("since", ["day", "limit"])
    def test_a_press_drawn_with_another_day_or_limit_allows_nothing(
        self, post, get, conn, world, since
    ):
        self._held(conn, world)
        press = self._press(get, world)
        if since == "day":
            press["seen"]["day"] = "2020-01-01"
        else:
            _set(conn, daily_limit_gb="500")

        resp = post("/api/eviction/allow", json=press)

        assert (resp.status_code, resp.json()["held"]) == (409, True)
        assert self._allowed(conn) == 0

    def test_a_press_that_says_nothing_of_what_the_page_showed_allows_nothing(
        self, post, conn, world
    ):
        self._held(conn, world)

        resp = post("/api/eviction/allow", json={"disk_key": world.tv})

        assert resp.status_code == 422
        assert self._allowed(conn) == 0

    def test_too_many_presses_are_refused(self, post, conn, world):
        from mediaman.web.routes.dashboard.eviction import _ALLOW_LIMITER

        _ALLOW_LIMITER.reset()
        press = {"disk_key": world.tv, "seen": self._SEEN}
        codes = [post("/api/eviction/allow", json=press).status_code for _ in range(6)]
        _ALLOW_LIMITER.reset()

        assert codes == [409] * 5 + [429]


class TestCheckTheDiskAgain:
    def test_it_clears_the_stop_and_records_who_asked(self, post, get, conn, world):
        _notice(conn, world.tv, "stopped", "no_rise", title="Dockside")

        resp = post("/api/eviction/check-again", json={"disk_key": world.tv})

        assert resp.json() == {"ok": True, "disk": world.tv, "rise_bytes": None}
        assert get("/api/dashboard/stats")["notices"] == []
        audit = conn.execute(
            "SELECT media_item_id, actor FROM audit_log WHERE action = 'eviction_resumed'"
        ).fetchone()
        assert audit["media_item_id"] == f"_disk:{world.tv}" and audit["actor"]

    def test_it_says_how_far_free_space_has_risen_since_the_stop(self, post, conn, world):
        _notice(conn, world.tv, "stopped", "no_rise", title="Dockside")
        conn.execute("UPDATE eviction_notices SET free_bytes = ?", (9 * GB,))
        conn.commit()

        resp = post("/api/eviction/check-again", json={"disk_key": world.tv})

        assert resp.json()["rise_bytes"] == 11 * GB

    def test_a_disk_that_has_not_stopped_is_refused_and_keeps_its_notice(self, post, conn, world):
        _notice(conn, world.tv, "waiting", "for:X", 10 * GB, "X")

        resp = post("/api/eviction/check-again", json={"disk_key": world.tv})

        assert (resp.status_code, resp.json()["error"]) == (409, "not_stopped")
        kind = conn.execute("SELECT kind FROM eviction_notices").fetchone()["kind"]
        assert kind == "waiting"

    def test_a_path_that_is_no_library_disk_is_refused(self, post, conn, world):
        _notice(conn, "/etc", "stopped", "no_rise")

        resp = post("/api/eviction/check-again", json={"disk_key": "/etc"})

        assert (resp.status_code, resp.json()["error"]) == (404, "unknown_disk")
        assert conn.execute("SELECT COUNT(*) FROM eviction_notices").fetchone()[0] == 1

    def test_a_viewer_cannot_have_it_checked_again(self, app, viewer_client, conn, world):
        _notice(conn, world.tv, "stopped", "no_rise")

        resp = viewer_client(app, conn).post(
            "/api/eviction/check-again", json={"disk_key": world.tv}
        )

        assert resp.status_code == 403
        assert conn.execute("SELECT COUNT(*) FROM eviction_notices").fetchone()[0] == 1

    def test_too_many_presses_are_refused(self, post, conn, world):
        from mediaman.web.routes.dashboard.eviction import _CHECK_LIMITER

        _CHECK_LIMITER.reset()
        codes = [
            post("/api/eviction/check-again", json={"disk_key": world.tv}).status_code
            for _ in range(6)
        ]
        _CHECK_LIMITER.reset()

        assert codes == [409] * 5 + [429]


def _plays(monkeypatch, *rating_keys: str) -> None:
    sessions = [
        SimpleNamespace(rating_key=key, season_key=None, show_key=None) for key in rating_keys
    ]
    monkeypatch.setattr(_data, "_sessions", lambda conn, secret_key: lambda: sessions)


class TestOneReadingForTheWholePanel:
    """The panel's figures and lists, asked as the page asks: with the reading kept between."""

    @pytest.fixture
    def films(self, conn, world):
        _film(conn, world, "old-film", 10, added=400)
        _film(conn, world, "new-film", 10, added=200)

    @pytest.fixture
    def readings(self, monkeypatch):
        """Counts the readings of the disks; ``go`` cleared, the next one hangs."""
        state = SimpleNamespace(n=0, go=threading.Event())
        state.go.set()
        real = _data.available

        def read(*args, **kwargs):
            state.n += 1
            assert state.go.wait(10)
            return real(*args, **kwargs)

        monkeypatch.setattr(_data, "available", read)
        yield state
        state.go.set()

    @pytest.fixture
    def ask(self, client):
        def _ask(path: str):
            resp = client.get(f"/api/dashboard/{path}")
            assert resp.status_code == 200, resp.text
            return resp.json()

        return _ask

    @staticmethod
    def line(ask) -> list[str]:
        disks = ask("reclaimable")["disks"]
        return [i["media_item_id"] for d in disks for i in d["items"]]

    @staticmethod
    def keep(conn, media_id: str) -> None:
        insert_scheduled_action(
            conn, media_item_id=media_id, action="protected_forever", token=media_id
        )
        username = conn.execute("SELECT username FROM admin_users").fetchone()[0]
        insert_audit_log(conn, media_item_id=media_id, action="kept", actor=username)
        conn.commit()

    def test_the_figures_and_every_list_come_of_one_reading(self, ask, films, readings):
        ask("stats")
        ask("reclaimable")
        for kind in ("movie", "tv"):
            ask(f"heaviest?kind={kind}")
        ask("heaviest?kind=movie&part=room")

        assert readings.n == 1

    def test_a_list_after_ones_own_keep_is_of_a_reading_that_shows_it(
        self, ask, conn, films, readings, monkeypatch
    ):
        monkeypatch.setattr(_one_read, "HOLD_S", 0)  # what the figures wait, not the lists
        assert self.line(ask) == ["old-film", "new-film"]
        self.keep(conn, "old-film")
        readings.go.clear()
        with ThreadPoolExecutor(1) as pool:
            after = pool.submit(self.line, ask)
            with pytest.raises(TimeoutError):
                after.result(0.1)
            readings.go.set()

            assert after.result(10) == ["new-film"]

    def test_a_list_is_not_told_from_before_a_keep_that_no_reading_shows_in_time(
        self, client, ask, conn, films, readings, monkeypatch
    ):
        self.line(ask)
        self.keep(conn, "old-film")
        readings.go.clear()
        monkeypatch.setattr(_one_read, "WAIT_S", 0.05)

        assert client.get("/api/dashboard/reclaimable").status_code == 503

    def test_a_change_nobody_here_pressed_gives_the_kept_list_and_says_so(
        self, ask, conn, world, films, readings
    ):
        assert ask("reclaimable")["reading"] is False
        readings.go.clear()
        _film(conn, world, "scanned-in", 10, added=500)

        body = ask("reclaimable")

        assert (body["reading"], body["summary"]["titles"]) == (True, 2)

    def test_what_starts_and_stops_playing_shows_in_the_next_list(self, ask, films, monkeypatch):
        assert self.line(ask) == ["old-film", "new-film"]
        _plays(monkeypatch, "old-film")
        assert self.line(ask) == ["new-film"]
        _plays(monkeypatch)
        assert self.line(ask) == ["old-film", "new-film"]

    def test_a_title_past_its_first_day_is_in_the_next_list(self, ask, conn, world):
        _film(conn, world, "just-in", 10, added=0.5)
        assert self.line(ask) == []
        # as the clock passing its day would, with nothing counted or summed changing
        conn.execute("UPDATE media_items SET added_at = ?", (_ago(2).isoformat(),))
        conn.commit()

        assert self.line(ask) == ["just-in"]

    def test_a_reading_nobody_asks_after_keeps_only_the_figures(
        self, app, ask, films, readings, monkeypatch
    ):
        monkeypatch.setattr(_one_read, "DROP_S", 0.05)
        ask("stats")
        kept = app.state.storage_answer
        for _ in range(1000):
            if kept._kept[4].lines is None:
                break
            time.sleep(0.005)

        assert kept._kept[4].lines is None
        ask("stats")
        assert readings.n == 1
        assert self.line(ask) == ["old-film", "new-film"]
        assert readings.n == 2

    def test_no_titles_files_are_kept(self, app, ask, films):
        ask("stats")

        disks = app.state.storage_answer._kept[4].lines.disks
        assert {c.paths for d in disks for c in d.line} == {()}

    def test_a_reading_that_hangs_ends_the_other_asks_with_the_error(
        self, client, films, readings, monkeypatch
    ):
        readings.go.clear()
        monkeypatch.setattr(_one_read, "WAIT_S", 0.05)

        codes = [client.get(path).status_code for path in PATHS[:3]]

        assert (codes, readings.n) == ([503, 503, 503], 1)


class TestTheQuestionBeforeADelete:
    @staticmethod
    def season(conn, world, number: int, gb: int):
        _season(conn, world, "Dockside", number, gb)

    def test_it_counts_what_the_library_holds_now_whatever_the_panel_keeps(
        self, client, conn, world
    ):
        self.season(conn, world, 1, 5)
        assert client.get("/api/dashboard/stats").status_code == 200
        self.season(conn, world, 2, 7)
        conn.execute("UPDATE media_items SET file_size_bytes = 9 WHERE season_number = 1")
        conn.commit()

        (show,) = conn.execute("SELECT DISTINCT show_rating_key FROM media_items").fetchone()
        items = client.get(f"/api/dashboard/delete-question?show={show}").json()["items"]

        assert [(i["season"], i["bytes"]) for i in items] == [(1, 9), (2, 7 * GB)]

    def test_it_says_what_is_kept(self, get, conn, world):
        _film(conn, world, "kept", 5)
        _film(conn, world, "not-kept", 5)
        _keep(conn, "kept")
        self.season(conn, world, 1, 5)
        (show,) = conn.execute(
            "SELECT show_rating_key FROM media_items WHERE season_number = 1"
        ).fetchone()
        insert_kept_show(conn, show_rating_key=show, action="protected_forever")
        conn.commit()

        answers = [
            get(f"/api/dashboard/delete-question?{of}")
            for of in ("media_id=kept", "media_id=not-kept", f"show={show}")
        ]

        def label(keep):
            return keep and keep["label"]

        said = [(label(a["items"][0]["keep"]), label(a["show_keep"])) for a in answers]
        assert said == [("Kept forever", None), (None, None), (None, "Kept forever")]

    def test_what_has_left_the_library_is_not_counted(self, get, conn, world):
        _film(conn, world, "evicted", 5)
        _film(conn, world, "unlisted", 5)
        _film(conn, world, "here", 5)
        insert_audit_log(conn, media_item_id="evicted", action="evicted")
        conn.execute("UPDATE media_items SET unlisted = 1 WHERE id = 'unlisted'")
        conn.commit()

        left = {
            media_id: len(get(f"/api/dashboard/delete-question?media_id={media_id}")["items"])
            for media_id in ("evicted", "unlisted", "never-there", "here")
        }

        assert left == {"evicted": 0, "unlisted": 0, "never-there": 0, "here": 1}

    def test_a_viewer_is_not_told(self, app, viewer_client, conn, world):
        resp = viewer_client(app, conn).get("/api/dashboard/delete-question?media_id=a-film")

        assert resp.status_code == 403


def test_the_figures_answer_changes_when_a_line_does_though_no_figure_moves(conn, world, get):
    _film(conn, world, "a-film", 10, added=300, watched=100)
    before = get("/api/dashboard/stats")
    conn.execute("UPDATE media_items SET last_watched_at = ?", (_ago(1).isoformat(),))
    conn.commit()
    after = get("/api/dashboard/stats")

    assert before.pop("lines") != after.pop("lines")
    assert before == after


def test_with_downloads_off_the_panel_says_so_and_drops_what_the_last_pass_said(
    conn, world, get, monkeypatch
):
    _film(conn, world, "old-film", 10)
    for disk, kind in ((world.movies, "waiting"), (world.tv, "stopped")):
        conn.execute(
            "INSERT INTO eviction_notices (disk_key, kind, for_title, updated_at)"
            " VALUES (?, ?, 'A Film', '2026-01-01')",
            (str(disk), kind),
        )
    conn.commit()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    stats = get("/api/dashboard/stats")

    assert [n["kind"] for n in stats["notices"]] == ["downloads_off"]
    assert stats["foot"]["state"] == "downloads_off"
    assert stats["storage"]["reclaimable_bytes"] == 0


@pytest.mark.parametrize("step", ["not_in_arr", "looking"])
def test_an_old_file_held_apart_is_named_to_the_admin_on_both_tabs(conn, world, get, step):
    link = world.root / "held.mkv"
    link.write_bytes(b"only copy")
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " old_path, safety_link, pressed_at, updated_at) VALUES ('1', 'u', 'A Film', '1',"
        " 'radarr', -7, ?, ?, ?, '2026-01-01', '2026-01-01')",
        (step, str(world.root / "gone" / "Film.mkv"), str(link)),
    )
    conn.commit()

    held = [n for n in get("/api/dashboard/stats")["notices"] if n["kind"] == "held_file"]

    assert [n["files"] for n in held] == [[{"title": "A Film", "path": str(link)}]]
    assert set(held[0]["tabs"]) == {"storage", "reclaimable"}


def test_a_limit_a_new_day_covers_is_told_as_going_on_by_itself(conn, world, get):
    _film(conn, world, "old-film", 10)
    _notice(conn, world.movies, "limit", "for:A Film", 6 * GB, "A Film")

    (notice,) = [n for n in get("/api/dashboard/stats")["notices"] if n["kind"] == "limit"]

    assert notice["goes_on"] is True


def test_a_limit_notice_says_how_big_the_title_in_the_way_is(conn, world, get):
    _film(conn, world, "old-film", 10)
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, need_bytes, next_bytes,"
        " updated_at) VALUES (?, 'limit', 'A Film', ?, ?, '2026-01-01')",
        (world.movies, 6 * GB, 900 * GB),
    )
    conn.commit()

    (notice,) = [n for n in get("/api/dashboard/stats")["notices"] if n["kind"] == "limit"]

    assert (notice["need_bytes"], notice["next_bytes"]) == (6 * GB, 900 * GB)


def test_a_plex_that_is_another_server_is_told_with_nothing_being_deleted(get, conn, world):
    _set(conn, setup_plex_other="other")

    notes = get("/api/dashboard/stats")["notices"]

    (note,) = [n for n in notes if n["kind"] == "plex_server"]
    assert "another server" in note["reason"]


def _used_today(conn, disk, gb):
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES (?, ?, ?)",
        (disk, eviction_day(datetime.now(UTC)), gb * GB),
    )
    conn.commit()


def test_a_wait_no_allowance_would_end_stays_a_wait_once_today_is_used_up(conn, world, get):
    _film(conn, world, "old-film", 10)
    _notice(conn, world.movies, "waiting", "for:A Film", 33 * GB, "A Film")
    _used_today(conn, world.movies, 250)

    body = get("/api/dashboard/stats")

    assert [n["kind"] for n in body["notices"]] == ["waiting"]
    assert body["foot"]["state"] == "waiting"


def test_a_limit_notice_says_what_is_left_of_todays_allowance(conn, world, get):
    _film(conn, world, "old-film", 10)
    _notice(conn, world.movies, "limit", "for:A Film", 33 * GB, "A Film")
    _used_today(conn, world.movies, 238)

    (notice,) = [n for n in get("/api/dashboard/stats")["notices"] if n["kind"] == "limit"]

    assert notice["left_bytes"] == 12 * GB
