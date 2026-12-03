"""Tests that a kept title keeps its keep, its files and its progress when Plex gives it a new key."""

from __future__ import annotations

import contextlib
import functools
import itertools
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.core.audit import log_audit
from mediaman.db import init_db, open_thread_connection
from mediaman.scanner import repository
from mediaman.scanner.engine import ScanEngine
from mediaman.scanner.phases import delete
from mediaman.scanner.repository import rekeyed
from mediaman.scanner.repository._protection import fetch_replaced_keep
from mediaman.scanner.repository.watch_credit import carry_last_watched
from mediaman.services.infra.storage import disk_reads
from mediaman.web.auth.password_hash import delete_user
from mediaman.web.repository.kept import upsert_kept_show
from mediaman.web.repository.library_api import apply_keep_in_tx
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.routes import kept as kept_routes
from tests.helpers.factories import insert_kept_show, insert_media_item, insert_scheduled_action

# ============================================================================
# Keep beside a new key: a kept film or season, with its other key listed beside it
# ============================================================================


class _Library:
    """A Plex with five other films, where *kind* "film" or "season" is listed as *keys* say."""

    def __init__(self, conn, root, kind):
        self._conn, self._root, self.kind = conn, root, kind
        self.ids = {}
        self.elsewhere = set()
        self.places = {}
        self.names = {}
        self.watched = {}
        self.failing = set()
        self.down = set()

    def file(self, key):
        name = "film.mkv" if self.kind == "film" else "E1.mkv"
        return self.folder(key) / self.names.get(key, name)

    def folder(self, key):
        return self._root / self.places.get(key, "Title")

    def _item(self, key):
        file = self.file(key)
        item = {
            "plex_rating_key": key,
            "title": "Title",
            "added_at": datetime(2020, 1, 1, tzinfo=UTC),
            "file_path": str(file if self.kind == "film" else file.parent),
            "file_size_bytes": 4,
            "tracked_files": [{"path": str(file), "size": 4}],
        }
        if self.kind == "season":
            item |= {"show_title": "Title", "season_number": 1, "show_rating_key": f"show-{key}"}
        return item | self.ids.get(key, {})

    def _history(self, key):
        if key in self.failing:
            raise requests.ConnectionError
        return [{"viewed_at": self.watched[key]}] if key in self.watched else []

    def _run(self, run, keys, **options):
        plex = MagicMock()
        items = [self._item(key) for key in keys]
        others = [
            {
                "plex_rating_key": f"x{n}",
                "title": "x",
                "added_at": _NOW + timedelta(days=3650),
                "file_path": f"/elsewhere/{n}.mkv",
                "file_size_bytes": 1,
            }
            for n in range(5)
        ]
        here = [i for i in items if i["plex_rating_key"] not in self.elsewhere]
        there = [i for i in items if i["plex_rating_key"] in self.elsewhere]
        films = (here, there) if self.kind == "film" else ([], [])
        seasons = (here, there) if self.kind == "season" else ([], [])
        listed = {"1": others + films[0], "2": seasons[0], "3": films[1], "4": seasons[1]}

        def items(beside_lib):
            if beside_lib in self.down:
                raise requests.ConnectionError
            return listed[beside_lib]

        plex.get_movie_items.side_effect = plex.get_show_seasons.side_effect = items
        plex.get_watch_history.side_effect = self._history
        plex.get_season_watch_history.side_effect = self._history
        engine = ScanEngine(
            conn=self._conn,
            plex_client=plex,
            library_types={"1": "movie", "2": "show", "3": "movie", "4": "show"},
            secret_key="0123456789abcdef" * 4,
            **{"library_ids": ["1", "2", "3", "4"]} | options,
        )
        getattr(engine, run)()

    def sync(self, *keys):
        # As the app builds a sync's engine, whatever the person's own dry-run setting.
        self._run("sync_library", keys, dry_run=True)

    def scan(self, *keys, **options):
        self._run("run_scan", keys, **options)

    def delete(self):
        self._run("execute_deletions", ())


@pytest.fixture
def conn(db_path, monkeypatch, freezer):
    freezer.move_to(_NOW)
    monkeypatch.setattr("mediaman.scanner.engine._send_newsletter", lambda **k: None)
    monkeypatch.setattr("mediaman.scanner.engine._refresh_recommendations", lambda *a, **k: None)
    return init_db(str(db_path))


@pytest.fixture(params=["film", "season"])
def beside_lib(request, conn, tmp_path, monkeypatch):
    root = tmp_path / "media"
    for folder in ("Title", "Another"):
        (root / folder).mkdir(parents=True)
        for name in ("film.mkv", "E1.mkv"):
            (root / folder / name).write_bytes(b"data")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) "
        'VALUES (\'plex_libraries\', \'["1", "2", "3", "4"]\', \'2026\')'
    )
    conn.commit()
    return _Library(conn, root, request.param)


def _keep(conn, media_id, *, action="protected_forever", days=None):
    apply_keep_in_tx(
        conn,
        media_id=media_id,
        action=action,
        execute_at=days and (_NOW + timedelta(days=days)).isoformat(),
        now_iso=datetime.now(UTC).isoformat(),
        snooze_label="forever",
        new_token=f"tok-{media_id}",
        audit_detail="Kept",
        actor="admin",
    )


def _remove_keep(conn, media_id, monkeypatch):
    monkeypatch.setattr(kept_routes, "get_db", lambda: conn)
    assert kept_routes.api_unprotect(media_id, username="admin").status_code == 200


def _schedule(conn, media_id, **kwargs):
    insert_scheduled_action(
        conn,
        media_item_id=media_id,
        action="scheduled_deletion",
        token=f"due-{media_id}",
        execute_at="2020-01-01",
        **{"delete_status": "pending", "token_used": False} | kwargs,
    )
    conn.commit()


def _actions(conn, media_id):
    return [
        r["action"]
        for r in conn.execute(
            "SELECT action FROM scheduled_actions WHERE media_item_id = ? ORDER BY id", (media_id,)
        )
    ]


def _dry_run(conn):
    conn.execute("INSERT INTO settings (key, value, updated_at) VALUES ('dry_run', 'true', '2026')")
    conn.commit()


def _strand(conn, beside_lib):
    """Leave the keep of the old key where an older mediaman left it, beside the new key."""
    beside_lib.sync("old", "new")
    _keep(conn, "old")
    with conn:
        conn.execute(
            "INSERT INTO pruned_keeps (media_item_id, file_path, season_number, action, "
            "scheduled_at, token_used, snoozed_at) SELECT mi.id, mi.file_path, mi.season_number, "
            "sa.action, sa.scheduled_at, 0, sa.snoozed_at "
            "FROM media_items mi JOIN scheduled_actions sa ON sa.media_item_id = mi.id"
        )
        conn.execute("DELETE FROM scheduled_actions")
        conn.execute("DELETE FROM media_items WHERE id = 'old'")


class TestKeptFilesStay:
    @pytest.mark.parametrize("both", [("old", "new"), ("new", "old")])
    def test_through_the_old_key_going(self, conn, freezer, beside_lib, both):
        beside_lib.sync("old")
        _keep(conn, "old")

        beside_lib.scan(*both)
        beside_lib.scan("new")
        freezer.tick(timedelta(days=40))
        beside_lib.scan("new")
        beside_lib.scan("new")

        assert beside_lib.file("new").exists()
        assert _actions(conn, "new") == ["protected_forever"]

    def test_when_the_new_key_was_already_due(self, conn, freezer, beside_lib):
        beside_lib.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new")

        freezer.tick(60)
        beside_lib.scan("new")

        assert beside_lib.file("new").exists()
        assert _actions(conn, "new") == ["protected_forever"]

    def test_when_the_old_key_went_under_an_older_mediaman(self, conn, freezer, beside_lib):
        _strand(conn, beside_lib)
        _schedule(conn, "new")

        freezer.tick(60)
        beside_lib.scan("new")

        assert beside_lib.file("new").exists()
        assert _actions(conn, "new") == ["protected_forever"]


@pytest.mark.parametrize("beside_lib", ["season"], indirect=True)
@pytest.mark.parametrize("beside", [True, False])
def test_a_kept_shows_files_stay_when_it_is_renamed_under_its_new_key(
    conn, freezer, beside_lib, beside
):
    beside_lib.ids = {"new": {"show_title": "Title (2020)"}}
    beside_lib.sync("old")
    insert_kept_show(
        conn,
        show_rating_key="show-old",
        show_title="Title",
        action="protected_forever",
        created_at=_NOW.isoformat(),
    )
    if beside:
        beside_lib.scan("old", "new")

    for days in (0, 1, 40, 1):
        freezer.tick(timedelta(days=days))
        beside_lib.scan("new")

    assert beside_lib.file("new").exists()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"tmdb_id": 1}, {"tmdb_id": 2}),
        ({"tvdb_id": 1}, {"tvdb_id": 2, "show_title": "Another"}),
        ({"tmdb_id": 1, "tracked_files": []}, {"tmdb_id": 2}),
    ],
)
def test_kept_files_stay_when_plex_corrects_the_match_under_a_new_key(
    conn, freezer, beside_lib, old, new
):
    beside_lib.ids = {"old": old, "new": new}
    beside_lib.sync("old")
    _keep(conn, "old")

    beside_lib.scan("old", "new")
    beside_lib.scan("new")
    for days in (40, 1):
        freezer.tick(timedelta(days=days))
        beside_lib.scan("new")

    assert beside_lib.file("new").exists()
    assert _actions(conn, "new") == ["protected_forever"]


def test_files_watched_lately_stay_when_the_watch_could_not_be_read_at_first(
    conn, freezer, beside_lib
):
    beside_lib.sync("old")
    beside_lib.failing = {"old"}
    beside_lib.scan("old", "new")
    beside_lib.failing, beside_lib.watched = set(), {"old": datetime.now(UTC)}
    beside_lib.scan("old", "new")

    beside_lib.scan("new")
    for days in (15, 1):
        freezer.tick(timedelta(days=days))
        beside_lib.scan("new")

    assert beside_lib.file("new").exists()
    assert _actions(conn, "new") == []


@pytest.mark.parametrize("gone", [0, 1])
def test_files_watched_lately_stay_when_plex_renames_them_under_a_new_key(
    conn, freezer, beside_lib, gone
):
    if gone and beside_lib.kind == "season":
        beside_lib.ids = {"new": {"show_title": "Another"}}
    else:
        beside_lib.ids = {"old": {"tmdb_id": 1}, "new": {"tmdb_id": 2}}
    beside_lib.watched = {"old": datetime.now(UTC)}
    beside_lib.sync("old")
    for _ in range(gone):
        freezer.tick(60)
        beside_lib.sync()

    beside_lib.scan("new")
    for days in (15, 1):
        freezer.tick(timedelta(days=days))
        beside_lib.scan("new")

    assert beside_lib.file("new").exists()


class TestKeyBesideAKeptOne:
    @pytest.mark.parametrize("both", [("old", "new"), ("new", "old")])
    def test_is_not_scheduled(self, conn, beside_lib, both):
        beside_lib.sync("old")
        _keep(conn, "old")

        beside_lib.scan(*both)

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("beside_lib", ["season"], indirect=True)
    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ({"season_number": 1}, {"season_number": 2}),
            ({"tmdb_id": 1}, {"tmdb_id": 2}),
            ({"tvdb_id": 1}, {"tvdb_id": 2}),
            ({"tmdb_id": 3, "tvdb_id": 1}, {"tmdb_id": 4, "tvdb_id": 2}),
            ({}, {"show_title": "Another"}),
        ],
    )
    def test_is_scheduled_and_given_no_keep_when_it_is_another_title_there(
        self, conn, freezer, beside_lib, old, new
    ):
        beside_lib.ids = {"old": old, "new": new}
        beside_lib.names = {"new": "Other E1.mkv"}
        beside_lib.file("new").write_bytes(b"data")
        beside_lib.sync("old")
        _keep(conn, "old")

        beside_lib.scan("old", "new")
        assert _actions(conn, "new") == ["scheduled_deletion"]
        freezer.tick(60)
        beside_lib.scan("new")
        beside_lib.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("beside_lib", ["season"], indirect=True)
    def test_is_kept_with_it_when_it_has_the_same_tvdb_id(self, conn, freezer, beside_lib):
        beside_lib.ids = {"old": {"tmdb_id": 1, "tvdb_id": 3}, "new": {"tmdb_id": 2, "tvdb_id": 3}}
        beside_lib.names = {"new": "Other E1.mkv"}
        beside_lib.file("new").write_bytes(b"data")
        beside_lib.sync("old")
        _keep(conn, "old")

        beside_lib.scan("old", "new")
        assert _actions(conn, "new") == []
        freezer.tick(60)
        beside_lib.scan("new")

        assert _actions(conn, "new") == ["protected_forever"]

    def test_is_scheduled_and_given_no_keep_when_it_is_elsewhere(self, conn, freezer, beside_lib):
        beside_lib.places = {"new": "Another"}
        beside_lib.sync("old")
        _keep(conn, "old")

        beside_lib.scan("old", "new")
        assert _actions(conn, "new") == ["scheduled_deletion"]
        freezer.tick(60)
        beside_lib.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_is_scheduled_once_the_keep_ends(self, conn, freezer, beside_lib):
        beside_lib.sync("old")
        _keep(conn, "old", action="snoozed", days=9)
        beside_lib.scan("old", "new")
        assert _actions(conn, "new") == []

        freezer.tick(timedelta(days=10))
        beside_lib.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]


class TestKeepGivenAsTheOldKeyGoes:
    @pytest.mark.parametrize("beside_lib", ["film", "season"], indirect=True)
    def test_a_shorter_one_is_not_added_to_one_forever(self, conn, freezer, beside_lib):
        beside_lib.sync("old", "new")
        _keep(conn, "old", action="snoozed", days=9)
        _keep(conn, "new")

        freezer.tick(60)
        beside_lib.sync("new")

        assert _actions(conn, "new") == ["protected_forever"]

    @pytest.mark.parametrize("own", [5, 20])
    def test_the_longer_of_two_stays(self, conn, freezer, beside_lib, own):
        beside_lib.sync("old", "new")
        _keep(conn, "old", action="snoozed", days=9)
        _keep(conn, "new", action="snoozed", days=own)

        freezer.tick(60)
        beside_lib.sync("new")

        rows = conn.execute("SELECT execute_at FROM scheduled_actions").fetchall()
        until = (_NOW + timedelta(days=max(own, 9))).isoformat()
        assert [r["execute_at"] for r in rows] == [until]

    def test_one_removed_from_the_new_key_is_not_given_again(
        self, conn, freezer, beside_lib, monkeypatch
    ):
        beside_lib.sync("old")
        _keep(conn, "old")
        beside_lib.sync("old", "new")
        _keep(conn, "new")
        freezer.tick(60)
        _remove_keep(conn, "new", monkeypatch)

        freezer.tick(60)
        beside_lib.scan("new")
        beside_lib.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_one_removed_from_the_new_key_is_not_given_to_the_next(
        self, conn, freezer, beside_lib, monkeypatch
    ):
        beside_lib.sync("old", "new")
        _keep(conn, "old")
        _keep(conn, "new")
        freezer.tick(60)
        _remove_keep(conn, "new", monkeypatch)
        freezer.tick(60)
        beside_lib.sync("new")

        freezer.tick(60)
        beside_lib.sync("newer")

        assert _actions(conn, "newer") == []

    def test_one_made_after_the_new_key_lost_its_own_is_given(
        self, conn, freezer, beside_lib, monkeypatch
    ):
        beside_lib.sync("old", "new")
        _keep(conn, "new")
        freezer.tick(60)
        _remove_keep(conn, "new", monkeypatch)
        freezer.tick(60)
        _keep(conn, "old")

        freezer.tick(60)
        beside_lib.sync("new")

        assert _actions(conn, "new") == ["protected_forever"]

    def test_an_undone_keep_of_the_new_key_does_not_count_as_removed(
        self, conn, freezer, beside_lib
    ):
        beside_lib.sync("old", "new")
        _keep(conn, "old")
        freezer.tick(60)
        with conn:
            log_audit(conn, "new", "unprotected", "Keep undone by amy", actor="amy")

        beside_lib.sync("new")

        assert _actions(conn, "new") == ["protected_forever"]

    def test_a_deletion_being_carried_out_keeps_its_row_for_the_pass(
        self, conn, freezer, beside_lib
    ):
        beside_lib.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new", delete_status="deleting")

        freezer.tick(60)
        beside_lib.sync("new")

        assert _actions(conn, "new") == ["scheduled_deletion", "protected_forever"]

    def test_what_the_cancelled_deletion_removed_is_booked(self, conn, freezer, beside_lib):
        beside_lib.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new")
        with conn:
            conn.execute(
                "UPDATE scheduled_actions SET removed_files = ? WHERE media_item_id = 'new'",
                ('{"paths": ["/gone.mkv"], "bytes": 4}',),
            )

        freezer.tick(60)
        beside_lib.sync("new")

        booked = conn.execute(
            "SELECT space_reclaimed_bytes FROM audit_log WHERE action = 'deleted'"
        ).fetchall()
        assert [r[0] for r in booked] == [4]

    def test_the_old_key_is_kept_again_if_it_comes_back(self, conn, freezer, beside_lib):
        beside_lib.sync("old", "new")
        _keep(conn, "old")
        freezer.tick(60)
        beside_lib.sync("new")

        beside_lib.sync("old", "new")

        assert _actions(conn, "old") == ["protected_forever"]


class TestKeepStrandedByAnOlderMediaman:
    def test_one_removed_since_stays_removed(self, conn, freezer, beside_lib, monkeypatch):
        _strand(conn, beside_lib)
        freezer.tick(60)
        _keep(conn, "new")
        _remove_keep(conn, "new", monkeypatch)

        beside_lib.sync("new")

        assert _actions(conn, "new") == []

    def test_one_given_is_not_given_again(self, conn, freezer, beside_lib):
        _strand(conn, beside_lib)
        beside_lib.sync("new")
        with conn:
            conn.execute("DELETE FROM scheduled_actions")

        beside_lib.sync("new")

        assert _actions(conn, "new") == []

    def test_it_still_goes_to_a_new_key_too(self, conn, freezer, beside_lib):
        _strand(conn, beside_lib)
        beside_lib.sync("new")
        freezer.tick(60)
        beside_lib.sync("new")

        beside_lib.sync("new", "newer")

        assert _actions(conn, "newer") == ["protected_forever"]

    def test_another_season_is_not_kept(self, conn, freezer, beside_lib):
        _strand(conn, beside_lib)
        with conn:
            conn.execute("UPDATE media_items SET season_number = 2 WHERE id = 'new'")

        beside_lib.sync("new")

        assert _actions(conn, "new") == []


_FILM = pytest.mark.parametrize("beside_lib", ["film"], indirect=True)


@pytest.fixture
def two_files(beside_lib):
    """The film's other key has a file of its own, of the same match."""
    beside_lib.ids = {key: {"tmdb_id": 7} for key in ("old", "new", "newer")}
    beside_lib.names = {"new": "film 4K.mkv", "newer": "film remux.mkv"}
    for key in ("new", "newer"):
        beside_lib.file(key).write_bytes(b"data")
    return beside_lib


def _until(conn, media_id):
    return [
        r["execute_at"]
        for r in conn.execute(
            "SELECT execute_at FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
        )
    ]


@_FILM
class TestFilmReplacedByAnotherFile:
    @pytest.mark.parametrize("gone", [0, 2])
    def test_a_keep_for_a_while_ends_when_it_did(self, conn, freezer, two_files, gone):
        two_files.sync("old")
        _keep(conn, "old", action="snoozed", days=9)
        for _ in range(gone):
            freezer.tick(60)
            two_files.sync()

        freezer.tick(60)
        two_files.scan("new")

        assert _until(conn, "new") == [(_NOW + timedelta(days=9)).isoformat()]
        freezer.tick(timedelta(days=10))
        two_files.scan("new")
        assert "scheduled_deletion" in _actions(conn, "new")

    def test_a_keep_that_ended_meanwhile_is_not_given(self, conn, freezer, two_files):
        two_files.sync("old")
        _keep(conn, "old", action="snoozed", days=9)
        freezer.tick(60)
        two_files.sync()
        freezer.tick(timedelta(days=10))

        two_files.sync("new")

        assert _actions(conn, "new") == []

    def test_it_is_kept_in_a_dry_run_too(self, conn, freezer, two_files):
        _dry_run(conn)
        two_files.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        two_files.sync()

        two_files.scan("new", dry_run=True)

        assert _actions(conn, "new") == ["protected_forever"]

    def test_it_is_kept_though_another_copy_went_with_the_kept_one(self, conn, freezer, two_files):
        two_files.sync("old", "new")
        _keep(conn, "old")
        for keys in ([], ["newer"]):
            freezer.tick(60)
            two_files.sync(*keys)

        assert _actions(conn, "newer") == ["protected_forever"]

    @pytest.mark.parametrize("lists", [[], [["new"]], [["new"], ["new"]]], ids=str)
    def test_it_is_kept_though_another_copy_lost_its_own_keep_to_a_person(
        self, conn, freezer, two_files, monkeypatch, lists
    ):
        two_files.sync("old", "new")
        _keep(conn, "old")
        _keep(conn, "new")
        freezer.tick(60)
        _remove_keep(conn, "new", monkeypatch)
        for keys in [*lists, ["new", "newer"]]:
            freezer.tick(60)
            two_files.sync(*keys)

        freezer.tick(60)
        two_files.scan("new", "newer")

        assert _actions(conn, "newer") == ["protected_forever"]
        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_an_expired_keep_of_another_copy_does_not_stop_it(self, conn, freezer, two_files):
        two_files.sync("old", "new")
        _keep(conn, "old")
        _keep(conn, "new", action="snoozed", days=1)
        freezer.tick(timedelta(days=2))

        two_files.sync("new")

        assert "protected_forever" in _actions(conn, "new")

    @pytest.mark.parametrize("loses", ["old", "new"])
    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    def test_it_is_kept_though_plex_lost_a_match_meanwhile(
        self, conn, freezer, two_files, loses, lists
    ):
        two_files.sync("old")
        _keep(conn, "old")
        matched = two_files.ids
        if loses == "old":
            freezer.tick(60)
            two_files.ids = matched | {"old": {"tmdb_id": None}}
            two_files.sync("old")
            two_files.sync("old")
        for keys in lists:
            freezer.tick(60)
            two_files.scan(*keys)
            assert _actions(conn, "new") == []
        if loses == "new":
            freezer.tick(60)
            two_files.sync("new", "old")
            two_files.ids = matched | {"new": {"tmdb_id": None}}
            two_files.scan("new", "old")
            assert _actions(conn, "new") == []

        freezer.tick(60)
        two_files.scan("new")

        assert _actions(conn, "new") == ["protected_forever"]

    def test_it_is_kept_though_plex_lost_the_match_a_database_from_before_held(
        self, conn, freezer, two_files
    ):
        two_files.sync("old")
        _keep(conn, "old")
        with conn:
            conn.execute("UPDATE media_items SET last_tmdb_id = NULL")
        matched = two_files.ids
        two_files.ids = matched | {"old": {"tmdb_id": None}}
        freezer.tick(60)
        two_files.sync("old")

        freezer.tick(60)
        two_files.sync("new")

        assert _actions(conn, "new") == ["protected_forever"]

    @pytest.mark.parametrize("lost", [7, None])
    def test_the_match_plex_corrected_to_counts_and_not_the_one_before(
        self, conn, freezer, two_files, lost
    ):
        two_files.ids["old"] = {"tmdb_id": 8}
        two_files.sync("old")
        for tmdb_id in (7, lost):
            two_files.ids["old"] = {"tmdb_id": tmdb_id}
            two_files.sync("old")
        _keep(conn, "old")
        two_files.ids["newer"] = {"tmdb_id": 8}

        freezer.tick(60)
        two_files.scan("new", "newer")

        assert _actions(conn, "new") == ["protected_forever"]
        assert _actions(conn, "newer") == ["scheduled_deletion"]

    def test_a_film_plex_has_not_matched_again_is_not_given_its_last_match(
        self, conn, freezer, two_files
    ):
        two_files.sync("old")
        two_files.ids["old"] = {"tmdb_id": None}

        two_files.sync("old")

        row = conn.execute("SELECT tmdb_id FROM media_items WHERE id = 'old'").fetchone()
        assert row["tmdb_id"] is None

    def test_it_is_kept_once_plex_matches_it(self, conn, freezer, two_files):
        matched, two_files.ids["new"] = two_files.ids["new"], {}
        two_files.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        two_files.scan("new")
        assert _actions(conn, "new") == ["scheduled_deletion"]

        two_files.ids["new"] = matched
        freezer.tick(60)
        two_files.sync("new")

        assert _actions(conn, "new") == ["protected_forever"]

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @pytest.mark.parametrize("other", ["id", "unmatched"])
    def test_another_title_is_not_kept(self, conn, freezer, two_files, lists, other):
        two_files.ids["new"] = {"tmdb_id": 8 if other == "id" else None}
        two_files.sync("old")
        _keep(conn, "old")
        for keys in lists:
            freezer.tick(60)
            two_files.scan(*keys)
            if "new" in keys:
                assert _actions(conn, "new") == ["scheduled_deletion"]

        freezer.tick(60)
        two_files.scan("new")
        two_files.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_the_old_path_is_kept_under_a_key_listed_later(self, conn, freezer, two_files):
        two_files.sync("old")
        _keep(conn, "old")
        two_files.names["newer"] = two_files.file("old").name
        for keys in ([], ["new"], ["new", "newer"]):
            freezer.tick(60)
            two_files.sync(*keys)

        assert _actions(conn, "newer") == ["protected_forever"]

    def test_a_keep_set_aside_by_an_older_mediaman_waits_for_its_path(
        self, conn, freezer, two_files
    ):
        two_files.sync("old")
        with conn:
            conn.execute(
                "INSERT INTO pruned_keeps (media_item_id, file_path, season_number, action, "
                "scheduled_at, execute_at, token_used, snoozed_at, snooze_duration) "
                "VALUES ('gone', ?, NULL, 'protected_forever', '2026', NULL, 0, NULL, NULL)",
                (str(two_files.file("newer")),),
            )

        two_files.sync("old", "new")
        assert _actions(conn, "new") == []

        two_files.sync("old", "new", "newer")
        assert _actions(conn, "newer") == ["protected_forever"]


@_FILM
class TestOtherCopyOfAKeptFilm:
    @pytest.mark.parametrize("both", [("old", "new"), ("new", "old")])
    def test_is_not_scheduled_and_given_no_keep(self, conn, two_files, both):
        two_files.sync("old")
        _keep(conn, "old")

        two_files.scan(*both)

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("run", ["sync", "scan"])
    def test_does_not_stay_scheduled(self, conn, freezer, two_files, run):
        two_files.scan("old", "new")
        assert _actions(conn, "new") == ["scheduled_deletion"]
        freezer.tick(60)
        _keep(conn, "old")

        getattr(two_files, run)("old", "new")

        assert _actions(conn, "new") == []

    def test_that_is_due_is_not_deleted(self, conn, freezer, two_files):
        two_files.sync("old", "new")
        _schedule(conn, "new")
        _keep(conn, "old")

        two_files.delete()

        assert two_files.file("new").exists()
        assert _actions(conn, "new") == []

    def test_that_is_due_is_not_deleted_before_a_database_from_before_is_synced(
        self, conn, two_files
    ):
        two_files.sync("old", "new")
        with conn:
            conn.execute("UPDATE media_items SET last_tmdb_id = NULL")
        _schedule(conn, "new")
        _keep(conn, "old")

        two_files.delete()

        assert two_files.file("new").exists()
        assert _actions(conn, "new") == []

    def test_that_took_its_keep_uses_it_up_though_another_was_refused_it(
        self, conn, freezer, two_files, monkeypatch
    ):
        two_files.ids["newest"] = {"tmdb_id": 7}
        two_files.names["newest"] = "film 8K.mkv"
        two_files.sync("old", "new", "newer")
        for key in ("old", "new"):
            _keep(conn, key)
        freezer.tick(60)
        _remove_keep(conn, "new", monkeypatch)
        two_files.sync("new", "newer")
        assert _actions(conn, "newer") == ["protected_forever"]
        freezer.tick(60)
        _remove_keep(conn, "newer", monkeypatch)

        two_files.sync("new", "newer", "newest")

        assert _actions(conn, "newest") == []

    def test_that_lost_its_own_keep_to_a_person_is_scheduled(
        self, conn, freezer, two_files, monkeypatch
    ):
        two_files.sync("old", "new")
        _keep(conn, "old")
        _keep(conn, "new")
        freezer.tick(60)
        _remove_keep(conn, "new", monkeypatch)

        two_files.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_is_scheduled_once_the_keep_ends(self, conn, freezer, two_files):
        two_files.sync("old", "new")
        _keep(conn, "old", action="snoozed", days=9)
        freezer.tick(timedelta(days=10))

        two_files.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_has_its_keep_until_the_same_day_once_the_kept_one_is_gone(
        self, conn, freezer, two_files
    ):
        two_files.sync("old", "new")
        _keep(conn, "old", action="snoozed", days=9)
        two_files.file("old").unlink()
        freezer.tick(60)

        two_files.sync("new")

        assert _until(conn, "new") == [(_NOW + timedelta(days=9)).isoformat()]

    def test_at_the_kept_ones_path_under_a_new_key_is_kept_though_another_was_given_it(
        self, conn, freezer, two_files
    ):
        two_files.sync("old", "new")
        _keep(conn, "old")
        freezer.tick(60)
        two_files.sync("new")
        two_files.names["newer"] = two_files.file("old").name

        two_files.sync("new", "newer")

        assert _actions(conn, "newer") == ["protected_forever"]


@pytest.mark.parametrize("run", ["sync", "scan"])
def test_a_key_of_the_kept_files_does_not_stay_scheduled(conn, freezer, beside_lib, run):
    beside_lib.scan("old", "new")
    freezer.tick(60)
    _keep(conn, "old")

    getattr(beside_lib, run)("old", "new")

    assert _actions(conn, "new") == []


@pytest.mark.parametrize("beside_lib", ["season"], indirect=True)
class TestOtherKeyOfAKeptShow:
    @staticmethod
    def _keep_show(conn, **kwargs):
        insert_kept_show(
            conn,
            show_rating_key="show-old",
            show_title="Title",
            created_at=datetime.now(UTC).isoformat(),
            **{"action": "protected_forever"} | kwargs,
        )

    @pytest.mark.parametrize("both", [("old", "new"), ("new", "old")])
    def test_is_not_scheduled(self, conn, beside_lib, both):
        beside_lib.sync("old")
        self._keep_show(conn)

        beside_lib.scan(*both)

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("run", ["sync", "scan"])
    def test_does_not_stay_scheduled(self, conn, freezer, beside_lib, run):
        beside_lib.scan("old", "new")
        freezer.tick(60)
        self._keep_show(conn)

        getattr(beside_lib, run)("old", "new")

        assert _actions(conn, "new") == []

    def test_that_is_due_is_not_left_waiting(self, conn, beside_lib):
        beside_lib.sync("old", "new")
        _schedule(conn, "new")
        self._keep_show(conn)

        beside_lib.delete()

        assert beside_lib.file("new").exists()
        assert _actions(conn, "new") == []

    def test_that_is_due_stays_so_once_the_keep_ended(self, conn, freezer, beside_lib):
        beside_lib.sync("old", "new")
        _schedule(conn, "new")
        self._keep_show(conn, action="snoozed", execute_at=_NOW.isoformat())
        freezer.tick(60)

        beside_lib.delete()

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_is_scheduled_when_it_is_another_show_there(self, conn, beside_lib):
        beside_lib.ids = {"old": {"tvdb_id": 1}, "new": {"tvdb_id": 2}}
        beside_lib.names = {"new": "Other E1.mkv"}
        beside_lib.file("new").write_bytes(b"data")
        beside_lib.sync("old")
        self._keep_show(conn)

        beside_lib.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]


def test_a_deletion_of_a_key_of_the_kept_files_being_carried_out_is_left_to_the_pass(
    conn, beside_lib
):
    beside_lib.sync("old", "new")
    _schedule(conn, "new", delete_status="deleting")
    _keep(conn, "old")

    beside_lib.sync("old", "new")

    assert _actions(conn, "new") == ["scheduled_deletion"]
    refused = conn.execute("SELECT 1 FROM audit_log WHERE action = 'delete_refused'")
    assert refused.fetchall() == []


@pytest.mark.parametrize("run", ["sync", "scan"])
def test_a_dry_run_cancels_no_deletion_of_a_key_of_the_kept_files(conn, beside_lib, run):
    _dry_run(conn)
    beside_lib.sync("old", "new")
    _schedule(conn, "new")
    _keep(conn, "old")

    if run == "sync":
        beside_lib.sync("old", "new")
    else:
        beside_lib.scan("old", "new", dry_run=True)

    assert _actions(conn, "new") == ["scheduled_deletion"]


def test_a_used_deletion_of_a_key_of_the_kept_files_is_left(conn, beside_lib):
    beside_lib.sync("old", "new")
    _schedule(conn, "new", token_used=True)
    _keep(conn, "old")

    beside_lib.sync("old", "new")

    assert _actions(conn, "new") == ["scheduled_deletion"]


def test_a_cancelled_deletion_of_a_key_of_the_kept_files_is_in_the_history(conn, beside_lib):
    beside_lib.sync("old", "new")
    _schedule(conn, "new")
    _keep(conn, "old")

    beside_lib.sync("old", "new")
    beside_lib.sync("old", "new")

    refused = conn.execute("SELECT media_item_id FROM audit_log WHERE action = 'delete_refused'")
    assert [r["media_item_id"] for r in refused] == ["new"]


def test_what_a_cancelled_deletion_already_removed_is_booked(conn, freezer, beside_lib):
    beside_lib.sync("old", "new")
    _schedule(conn, "new")
    with conn:
        conn.execute(
            "UPDATE scheduled_actions SET removed_files = ?",
            ('{"paths": ["/gone.mkv"], "bytes": 4}',),
        )
    _keep(conn, "old")

    beside_lib.sync("old", "new")

    booked = conn.execute("SELECT space_reclaimed_bytes FROM audit_log WHERE action = 'deleted'")
    assert [r[0] for r in booked] == [4]


def test_a_cancelled_deletion_whose_removal_was_cut_off_says_so_in_the_history(conn, beside_lib):
    beside_lib.sync("old", "new")
    _schedule(conn, "new")
    with conn:
        conn.execute(
            "UPDATE scheduled_actions SET removed_files = ?",
            ('{"paths": [], "bytes": 0, "intent": {"/cut.mkv": [1, 1, 1]}}',),
        )
    _keep(conn, "old")

    beside_lib.sync("old", "new")

    lost = conn.execute("SELECT media_item_id FROM audit_log WHERE action = 'delete_incomplete'")
    assert [r["media_item_id"] for r in lost] == ["new"]
    assert _actions(conn, "new") == []


@pytest.mark.parametrize("beside_lib", ["season"], indirect=True)
@pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
def test_another_season_of_the_show_of_a_kept_one_is_not_kept(conn, freezer, beside_lib, lists):
    beside_lib.ids = {
        "old": {"tmdb_id": 7, "season_number": 1},
        "new": {"tmdb_id": 7, "season_number": 2},
    }
    beside_lib.places = {"new": "Another"}
    beside_lib.sync("old")
    _keep(conn, "old")
    for keys in lists:
        freezer.tick(60)
        beside_lib.scan(*keys)
        assert _actions(conn, "new") == (["scheduled_deletion"] if "new" in keys else [])

    freezer.tick(60)
    beside_lib.scan("new")
    beside_lib.scan("new")

    assert _actions(conn, "new") == ["scheduled_deletion"]


class TestWhileSomeoneElseWrites:
    """Between the deletions being read and cancelled."""

    @pytest.fixture
    def meanwhile(self, conn, beside_lib, monkeypatch):
        beside_lib.sync("old", "new")
        _schedule(conn, "new")
        _keep(conn, "old")
        is_kept = rekeyed.is_kept_under_another_key

        def run(write):
            def asked(*args):
                kept = is_kept(*args)
                write()
                return kept

            monkeypatch.setattr(rekeyed, "is_kept_under_another_key", asked)
            beside_lib.sync("old", "new")

        return run

    def test_a_deletion_is_still_cancelled(self, conn, db_path, meanwhile):
        other = sqlite3.connect(db_path, timeout=0)

        def write():
            with contextlib.suppress(sqlite3.OperationalError), other:
                other.execute("INSERT INTO settings VALUES ('k', 'v', 0, '2026')")

        meanwhile(write)

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("change", ["action = 'protected_forever'", "token_used = 1"])
    def test_a_row_that_is_no_open_deletion_any_more_is_left(self, conn, meanwhile, change):
        meanwhile(
            lambda: conn.execute(
                f"UPDATE scheduled_actions SET {change} WHERE media_item_id = 'new'"
            )
        )

        assert len(_actions(conn, "new")) == 1
        refused = conn.execute("SELECT 1 FROM audit_log WHERE action = 'delete_refused'")
        assert refused.fetchall() == []


# ============================================================================
# Keep follows ids: a kept title found by its ids at a new key and path
# ============================================================================


@pytest.fixture(params=["film", "season"])
def library(request, conn, tmp_path, monkeypatch):
    """A title whose keys each have a path of their own, with the ids of one match."""
    root = tmp_path / "media"
    kind, _, where = request.param.partition(" ")
    library = _Library(conn, root, kind)
    library.places = {key: key for key in ("old", "new", "newer")}
    for key in library.places:
        library.folder(key).mkdir(parents=True)
        library.file(key).write_bytes(b"data")
        library.ids[key] = {"tmdb_id": 7} if kind == "film" else {"tmdb_id": 7, "tvdb_id": 8}
    if where:
        library.elsewhere = {where}
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) "
            'VALUES (\'plex_libraries\', \'["1", "2", "3", "4"]\', \'2026\')'
        )
    return library


def _keep_show(conn, **kwargs):
    insert_kept_show(
        conn,
        show_rating_key="show-old",
        show_title="Title",
        created_at=_NOW.isoformat(),
        **{"action": "protected_forever"} | kwargs,
    )


def _keep_either(conn, library, kept):
    if kept == "show":
        _keep_show(conn)
    else:
        _keep(conn, "old")


def _is_kept(conn, kept, key):
    if kept == "show":
        row = conn.execute("SELECT 1 FROM kept_shows WHERE show_rating_key = ?", (f"show-{key}",))
        return row.fetchone() is not None
    return "protected_forever" in _actions(conn, key)


def _season(*params):
    return pytest.mark.parametrize("library", params or ["season"], indirect=True)


# The key in the second library of its kind, which is read last, if any.
_MOVES = ["season", "season new", "season old"]
_FILM_MOVES = ["film", "film new", "film old"]
_SEQUENCES = pytest.mark.parametrize(
    "lists", [[], [["old", "new"]], [["new", "old"]], [[]], [[], []]], ids=str
)
_EVERY_KEEP = pytest.mark.parametrize(
    ("library", "kept"),
    [("season", "season"), ("season", "show"), ("film", "film")],
    indirect=["library"],
)
_KEPT = pytest.mark.parametrize("kept", ["season", "show"])


def _run_until_settled(conn, freezer, library, run, key="new"):
    for days in (0, 1, 40, 1):
        freezer.tick(timedelta(days=days, seconds=60))
        getattr(library, run)(key)
        assert "scheduled_deletion" not in _actions(conn, key)
    library.scan(key)


class TestKeptTitleMoves:
    @pytest.mark.parametrize("run", ["sync", "scan"])
    @_SEQUENCES
    @_KEPT
    @_season(*_MOVES)
    def test_a_kept_season_or_show_is_kept_under_its_new_key_at_its_new_path(
        self, conn, freezer, library, kept, lists, run
    ):
        library.sync("old")
        _keep_either(conn, library, kept)
        for keys in lists:
            freezer.tick(60)
            library.sync(*keys)
        library.file("old").unlink()

        _run_until_settled(conn, freezer, library, run)

        assert library.file("new").exists()
        assert _is_kept(conn, kept, "new")

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @_SEQUENCES
    @_season(*_FILM_MOVES)
    def test_a_kept_film_is_kept_in_the_library_it_moved_to(
        self, conn, freezer, library, lists, run
    ):
        library.sync("old")
        _keep(conn, "old")
        for keys in lists:
            freezer.tick(60)
            library.sync(*keys)
        library.file("old").unlink()

        _run_until_settled(conn, freezer, library, run)

        assert library.file("new").exists()
        assert _actions(conn, "new") == ["protected_forever"]

    @_KEPT
    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ({"tmdb_id": None}, {}),
            ({"tvdb_id": None}, {}),
            ({}, {"tvdb_id": None}),
            ({"tmdb_id": 6}, {}),
            ({}, {"show_title": "Title (2020)"}),
        ],
    )
    @_season()
    def test_the_tvdb_id_tells_the_show_and_else_the_tmdb_id(
        self, conn, freezer, library, kept, old, new
    ):
        library.ids["old"] |= old
        library.ids["new"] |= new
        library.sync("old")
        _keep_either(conn, library, kept)
        freezer.tick(60)
        library.sync()

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") in ([], ["protected_forever"])
        assert _is_kept(conn, kept, "new")

    @_season()
    def test_a_match_plex_lost_still_tells_the_season(self, conn, freezer, library):
        library.sync("old")
        _keep(conn, "old")
        library.ids["old"] = {}
        for keys in (["old"], []):
            freezer.tick(60)
            library.sync(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["protected_forever"]

    @_SEQUENCES
    @_KEPT
    @_season(*_MOVES)
    def test_a_tvdb_id_plex_lost_still_tells_a_show_that_never_had_another(
        self, conn, freezer, library, kept, lists
    ):
        library.ids["old"] = {"tvdb_id": 8}
        library.sync("old")
        library.ids["old"] = {}
        library.sync("old")
        library.sync("old")
        _keep_either(conn, library, kept)
        for keys in lists:
            freezer.tick(60)
            library.sync(*keys)

        freezer.tick(60)
        library.scan("new")

        assert "scheduled_deletion" not in _actions(conn, "new")
        assert _is_kept(conn, kept, "new")

    @_season()
    def test_a_tvdb_id_lost_beside_a_tmdb_id_does_not_hide_that_one(self, conn, freezer, library):
        """The TVDB id may be of the match before, so the TMDB id alone tells the season."""
        library.ids["old"] = {"tvdb_id": 18}
        library.sync("old")
        for ids in ({"tmdb_id": 7}, {}):
            library.ids["old"] = ids
            library.sync("old")
        _keep(conn, "old")

        library.scan("old", "new")
        assert _actions(conn, "new") == []
        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["protected_forever"]

    @_KEPT
    @_season()
    def test_a_season_plex_matches_later_is_kept_then(self, conn, freezer, library, kept):
        ids, library.ids["new"] = library.ids["new"], {}
        library.sync("old")
        _keep_either(conn, library, kept)
        freezer.tick(60)
        library.scan("new")
        assert _actions(conn, "new") == ["scheduled_deletion"]

        library.ids["new"] = ids
        freezer.tick(60)
        library.sync("new")

        assert "scheduled_deletion" not in _actions(conn, "new")
        assert _is_kept(conn, kept, "new")

    @pytest.mark.parametrize("kind", ["item", "show"])
    @_season("season", "season new")
    def test_a_keep_for_a_while_ends_when_it_did(self, conn, freezer, library, kind):
        until = (_NOW + timedelta(days=9)).isoformat()
        library.sync("old")
        if kind == "show":
            _keep_show(conn, action="snoozed", execute_at=until)
        else:
            _keep(conn, "old", action="snoozed", days=9)
        for keys in ([], ["new"]):
            freezer.tick(60)
            library.sync(*keys)

        rows = conn.execute(
            "SELECT execute_at FROM kept_shows WHERE show_rating_key = 'show-new' "
            "UNION ALL SELECT execute_at FROM scheduled_actions WHERE media_item_id = 'new'"
        ).fetchall()
        assert [r["execute_at"] for r in rows] == [until]
        freezer.tick(timedelta(days=10))
        library.scan("new")
        assert "scheduled_deletion" in _actions(conn, "new")

    @_season()
    def test_a_whole_show_keep_follows_the_show_though_its_new_key_lists_another_season(
        self, conn, freezer, library
    ):
        library.ids["new"]["season_number"] = 2
        library.sync("old")
        _keep_show(conn)
        freezer.tick(60)
        library.sync()

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == []
        assert _is_kept(conn, "show", "new")

    @_season()
    def test_a_show_with_no_path_is_still_found_by_its_ids(self, conn, freezer, library):
        for key in ("old", "newer"):
            library.ids[key]["file_path"] = ""
        library.ids["newer"] |= {"tmdb_id": 17, "tvdb_id": 18}
        library.sync("old", "newer")
        _keep_show(conn)
        insert_kept_show(
            conn, show_rating_key="show-newer", show_title="Title", created_at=_NOW.isoformat()
        )
        for keys in (["newer"], ["newer"], ["newer", "new"]):
            freezer.tick(60)
            library.sync(*keys)

        assert _is_kept(conn, "show", "new")

    @_KEPT
    @_season(*_MOVES)
    def test_one_due_is_not_deleted_while_the_unlisted_key_is_not_removed(
        self, conn, freezer, library, kept, not_removed
    ):
        library.sync("old", "new")
        _keep_either(conn, library, kept)
        _schedule(conn, "new")

        freezer.tick(60)
        library.scan("new")

        assert library.file("new").exists()

    @_season(*_MOVES, *_FILM_MOVES)
    def test_one_already_due_is_not_deleted(self, conn, freezer, library):
        library.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new")

        freezer.tick(60)
        library.scan("new")

        assert library.file("new").exists()
        assert _actions(conn, "new") == ["protected_forever"]

    @_season(*_MOVES, *_FILM_MOVES)
    def test_the_old_key_is_kept_again_if_it_comes_back(self, conn, freezer, library):
        library.sync("old")
        _keep(conn, "old")
        for keys in ([], ["new"], ["old", "new"]):
            freezer.tick(60)
            library.sync(*keys)

        assert _actions(conn, "old") == ["protected_forever"]

    @_EVERY_KEEP
    def test_a_copy_in_another_library_does_not_use_the_keep_up(self, conn, freezer, library, kept):
        """Nothing tells it from the moved title, which may be listed only later."""
        library.elsewhere = {"newer"}
        library.sync("old", "newer")
        _keep_either(conn, library, kept)
        for keys in (["newer"], ["newer", "new"]):
            freezer.tick(60)
            library.sync(*keys)

        assert _is_kept(conn, kept, "new")


@_season("season new")
class TestSeasonOfAKeptShowMoves:
    """One season goes to another library, under a new key of its show; another stays."""

    @pytest.fixture
    def show(self, conn, library):
        library.places["stays"] = "stays"
        library.folder("stays").mkdir()
        library.file("stays").write_bytes(b"data")
        library.ids["stays"] = library.ids["old"] | {
            "show_rating_key": "show-old",
            "season_number": 2,
        }
        return library

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @pytest.mark.parametrize("lists", [[], [["stays"]]], ids=str)
    def test_its_files_stay_and_its_new_show_gets_no_keep(self, conn, freezer, show, lists, run):
        show.sync("old", "stays")
        _keep_show(conn)
        for keys in lists:
            freezer.tick(60)
            show.sync(*keys)
        show.file("old").unlink()

        for days in (0, 1, 40, 1, 0):
            freezer.tick(timedelta(days=days, seconds=60))
            getattr(show, "scan" if not days else run)("stays", "new")
            assert "scheduled_deletion" not in _actions(conn, "new")

        assert show.file("new").exists()
        assert not _is_kept(conn, "show", "new")

    def test_one_already_due_is_not_deleted_once_plex_lists_the_old_one_no_more(
        self, conn, freezer, show, not_removed
    ):
        show.sync("old", "stays", "new")
        _keep_show(conn)
        _schedule(conn, "new")

        freezer.tick(60)
        show.scan("stays", "new")

        assert show.file("new").exists()

    def test_one_listed_beside_the_old_one_is_scheduled(self, conn, freezer, show):
        show.sync("old", "stays")
        _keep_show(conn)

        for _ in range(2):
            freezer.tick(60)
            show.scan("old", "stays", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_another_season_of_its_new_show_is_scheduled(self, conn, freezer, show):
        show.elsewhere.add("newer")
        show.ids["newer"] |= {"show_rating_key": "show-new", "season_number": 3}
        show.sync("old", "stays")
        _keep_show(conn)

        for _ in range(2):
            freezer.tick(60)
            show.scan("stays", "new", "newer")

        assert _actions(conn, "new") == []
        assert _actions(conn, "newer") == ["scheduled_deletion"]

    def test_it_is_scheduled_once_the_old_one_is_back_in_its_library(self, conn, freezer, show):
        show.sync("old", "stays")
        _keep_show(conn)
        freezer.tick(60)
        show.scan("stays", "new")
        show.ids["newer"] |= {"show_rating_key": "show-old"}

        for _ in range(2):
            freezer.tick(60)
            show.scan("newer", "stays", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_it_is_scheduled_once_the_shows_keep_is_removed(self, conn, freezer, show):
        show.sync("old", "stays")
        _keep_show(conn)
        freezer.tick(60)
        show.scan("stays", "new")
        with conn:
            conn.execute("DELETE FROM kept_shows")
            log_audit(conn, "show-old", "removed_show_keep", "removed", actor="admin")

        freezer.tick(60)
        show.scan("stays", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]


class TestRemovedKeep:
    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_season("season", "film new", "season new")
    def test_one_removed_from_the_new_key_is_not_given_to_the_next(
        self, conn, freezer, library, monkeypatch, lists
    ):
        if library.elsewhere:
            library.elsewhere.add("newer")
        library.sync("old")
        _keep(conn, "old")
        for keys in [*lists, ["new"]]:
            freezer.tick(60)
            library.scan(*keys)
        assert _actions(conn, "new") == ["protected_forever"]
        _remove_keep(conn, "new", monkeypatch)

        freezer.tick(60)
        library.scan("new", "newer")

        assert _actions(conn, "new") == ["scheduled_deletion"]
        assert _actions(conn, "newer") == ["scheduled_deletion"]

    @_season("season", "season new")
    def test_a_whole_show_keep_removed_from_the_new_key_is_not_given_to_the_next(
        self, conn, freezer, library
    ):
        if library.elsewhere:
            library.elsewhere.add("newer")
        library.sync("old")
        _keep_show(conn)
        freezer.tick(60)
        library.scan("new")
        with conn:
            conn.execute("DELETE FROM kept_shows WHERE show_rating_key = 'show-new'")
            log_audit(conn, "show-new", "removed_show_keep", "removed", actor="admin")

        freezer.tick(60)
        library.scan("new", "newer")

        assert _actions(conn, "new") == ["scheduled_deletion"]
        assert _actions(conn, "newer") == ["scheduled_deletion"]

    @pytest.mark.parametrize("beside", [True, False])
    @pytest.mark.parametrize("still_listed", [True, False])
    @_season("film new", "season new")
    def test_one_removed_from_a_copy_in_another_library_is_still_given_in_its_own(
        self, conn, freezer, library, monkeypatch, beside, still_listed
    ):
        library.sync("old", *(["new"] if beside else []))
        _keep(conn, "old")
        for _ in range(2):
            freezer.tick(60)
            library.sync("new")
        assert _actions(conn, "new") == ["protected_forever"]
        _remove_keep(conn, "new", monkeypatch)

        for days in (0, 1, 40, 1, 1):
            freezer.tick(timedelta(days=days, seconds=60))
            library.scan(*(["new"] if still_listed else []), "newer")

        assert _actions(conn, "newer") == ["protected_forever"]
        assert library.file("newer").exists()

    @pytest.mark.parametrize("removed", [True, False])
    @_season("film new", "season new")
    def test_one_removed_from_the_key_it_was_given_to_is_given_to_none_in_a_third_library(
        self, conn, freezer, library, monkeypatch, removed
    ):
        library.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        library.scan("new")
        with conn:
            # As if the kept title had been in a library that is neither of the two.
            conn.execute("UPDATE pruned_keeps SET plex_library_id = 5")
        if removed:
            _remove_keep(conn, "new", monkeypatch)

        for _ in range(2):
            freezer.tick(60)
            library.scan("newer")

        assert ("protected_forever" not in _actions(conn, "newer")) is removed

    @pytest.mark.parametrize("still_listed", [True, False])
    @_season("season new")
    def test_a_whole_show_keep_removed_from_a_copy_in_another_library_is_still_given_in_its_own(
        self, conn, freezer, library, still_listed
    ):
        library.sync("old")
        _keep_show(conn)
        freezer.tick(60)
        library.scan("new")
        assert _is_kept(conn, "show", "new")
        with conn:
            conn.execute("DELETE FROM kept_shows WHERE show_rating_key = 'show-new'")
            log_audit(conn, "show-new", "removed_show_keep", "removed", actor="admin")

        for days in (0, 1, 40, 1, 1):
            freezer.tick(timedelta(days=days, seconds=60))
            library.scan(*(["new"] if still_listed else []), "newer")

        assert _is_kept(conn, "show", "newer")
        assert library.file("newer").exists()

    @pytest.mark.parametrize("removed", [True, False])
    @_season("season new")
    def test_a_whole_show_keep_removed_from_the_key_it_was_given_to_is_given_to_none_in_a_third_library(
        self, conn, freezer, library, removed
    ):
        library.sync("old")
        _keep_show(conn)
        freezer.tick(60)
        library.scan("new")
        with conn:
            # As if the kept show had been in a library that is neither of the two.
            conn.execute("UPDATE pruned_show_seasons SET plex_library_id = 5")
            if removed:
                conn.execute("DELETE FROM kept_shows WHERE show_rating_key = 'show-new'")
                log_audit(conn, "show-new", "removed_show_keep", "removed", actor="admin")

        for _ in range(2):
            freezer.tick(60)
            library.scan("newer")

        assert _is_kept(conn, "show", "newer") is not removed

    @_season("season")
    def test_nobody_can_remove_it_while_it_is_given(
        self, conn, db_path, freezer, library, monkeypatch
    ):
        ids, library.ids["new"] = library.ids["new"], {}
        library.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        library.sync("new")
        library.ids["new"] = ids
        other = sqlite3.connect(db_path, timeout=0)
        locked = []

        def asked(*_args):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("DELETE FROM scheduled_actions")
            locked.append(True)
            return False

        monkeypatch.setattr(rekeyed, "_keep_removed_since", asked)

        library.sync("new")

        assert locked


class TestAnotherTitle:
    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_KEPT
    @pytest.mark.parametrize("matches", [[18, 9], [8, 18], [8, 18, None], [0], [""]], ids=str)
    @_season()
    def test_is_scheduled_though_its_tvdb_id_was_that_of_an_earlier_match(
        self, conn, freezer, library, kept, matches, lists
    ):
        library.ids["new"] = {"tvdb_id": 8 if matches[-1] not in (0, "") else matches[-1]}
        for tvdb_id in matches:
            library.ids["old"] = {"tvdb_id": tvdb_id}
            library.sync("old")
        library.ids["old"] = {}
        library.sync("old")
        _keep_either(conn, library, kept)
        for keys in lists:
            freezer.tick(60)
            library.scan(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_KEPT
    @pytest.mark.parametrize("after", [{"tmdb_id": 17}, None])
    @_season()
    def test_is_scheduled_though_its_tvdb_id_was_had_before_another_tmdb_id(
        self, conn, freezer, library, kept, after, lists
    ):
        library.ids["new"] = {"tvdb_id": 8}
        for ids in ({"tvdb_id": 8}, {"tmdb_id": 17}, after or {}):
            library.ids["old"] = ids
            library.sync("old")
        _keep_either(conn, library, kept)
        for keys in lists:
            freezer.tick(60)
            library.scan(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_KEPT
    @pytest.mark.parametrize(
        ("old", "new"),
        [
            pytest.param({}, {"tmdb_id": 17, "tvdb_id": 18}, id="another_show"),
            pytest.param({}, {"tvdb_id": 18}, id="another_tvdb_id"),
            pytest.param({}, {"tmdb_id": None, "tvdb_id": None}, id="no_ids"),
            pytest.param({"tmdb_id": None}, {"tvdb_id": None}, id="no_id_in_common"),
            pytest.param({"tmdb_id": 8, "tvdb_id": None}, {"tmdb_id": None}, id="ids_of_two_kinds"),
            *(
                pytest.param(empty, empty, id=f"both_{name}")
                for name, empty in {
                    "none": {"tmdb_id": None, "tvdb_id": None},
                    "zero": {"tmdb_id": 0, "tvdb_id": 0},
                    "empty": {"tmdb_id": "", "tvdb_id": ""},
                }.items()
            ),
        ],
    )
    @_season()
    def test_is_scheduled_and_given_no_keep(self, conn, freezer, library, kept, old, new, lists):
        library.ids["old"] |= old
        library.ids["new"] |= new
        library.sync("old")
        _keep_either(conn, library, kept)
        for keys in lists:
            freezer.tick(60)
            library.scan(*keys)

        freezer.tick(60)
        library.scan("new")
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]
        assert not _is_kept(conn, kept, "new")

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @pytest.mark.parametrize("empty", [None, 0, ""])
    @_season("film", "film new")
    def test_films_without_an_id_are_not_one(self, conn, freezer, library, empty, lists):
        for key in ("old", "new"):
            library.ids[key] = {"tmdb_id": empty}
        library.sync("old")
        _keep(conn, "old")
        for keys in lists:
            freezer.tick(60)
            library.scan(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_season("season", "season new")
    def test_another_season_of_the_show_of_a_kept_one_is_scheduled(
        self, conn, freezer, library, lists
    ):
        library.ids["new"]["season_number"] = 0
        library.sync("old")
        _keep(conn, "old")
        for keys in lists:
            freezer.tick(60)
            library.scan(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @_season("season")
    def test_a_film_with_the_tmdb_id_of_a_kept_seasons_show_is_scheduled(
        self, conn, freezer, library
    ):
        """TMDB numbers its films and its shows apart."""
        library.sync("old")
        _keep(conn, "old")
        _keep_show(conn)
        freezer.tick(60)
        library.sync()
        library.kind, library.ids["new"] = "film", {"tmdb_id": 7}

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @_season("season")
    def test_a_film_with_the_tmdb_id_of_the_show_of_a_kept_season_without_a_number_is_scheduled(
        self, conn, freezer, library
    ):
        library.ids["old"]["season_number"] = None
        library.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        library.sync()
        library.kind, library.ids["new"] = "film", {"tmdb_id": 7}

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("number", [1, None])
    @pytest.mark.parametrize("gone", [0, 1])
    @_season("film")
    def test_a_season_of_a_show_with_the_tmdb_id_of_a_kept_film_is_scheduled(
        self, conn, freezer, library, number, gone
    ):
        library.sync("old")
        _keep(conn, "old")
        for _ in range(gone):
            freezer.tick(60)
            library.sync()
        library.kind = "season"
        library.ids["new"]["season_number"] = number

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]


class TestBothListed:
    """A copy Plex lists beside the kept one is kept with it in its library, and not in another."""

    @_KEPT
    @_season()
    @pytest.mark.parametrize("both", [("old", "new"), ("new", "old")])
    def test_in_one_library_is_not_scheduled_and_given_no_keep(
        self, conn, freezer, library, kept, both
    ):
        library.sync("old")
        _keep_either(conn, library, kept)
        for _ in range(2):
            freezer.tick(60)
            library.scan(*both)

        assert _actions(conn, "new") == []
        assert not _is_kept(conn, kept, "new")

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @pytest.mark.parametrize(
        ("library", "failing"),
        [
            *((f"{kind} {key}", set()) for kind in ("season", "film") for key in ("new", "old")),
            # Its watches are not known, but Plex lists it.
            *((f"{kind} {key}", {"old"}) for kind in ("season", "film") for key in ("new", "old")),
        ],
        indirect=["library"],
    )
    def test_in_another_library_is_scheduled_and_given_no_keep(
        self, conn, freezer, library, run, failing
    ):
        kept = ["season", "show"] if library.kind == "season" else ["film"]
        library.sync("old")
        _keep(conn, "old")
        if library.kind == "season":
            _keep_show(conn)
        library.failing = failing
        for _ in range(2):
            freezer.tick(60)
            getattr(library, run)("old", "new")
        freezer.tick(60)
        library.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]
        assert not any(_is_kept(conn, k, "new") for k in kept)

    @_season("season new", "film new")
    def test_in_another_library_is_deleted_when_due(self, conn, freezer, library):
        library.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new")

        freezer.tick(60)
        library.scan("old", "new")

        assert not library.file("new").exists()
        assert library.file("old").exists()

    @_season("season", "season new")
    def test_a_show_with_a_season_still_listed_gives_another_key_no_keep(
        self, conn, freezer, library
    ):
        library.ids["newer"]["show_rating_key"] = "show-old"
        library.ids["newer"]["season_number"] = 2
        library.sync("old", "newer")
        _keep_show(conn)

        for _ in range(2):
            freezer.tick(60)
            library.sync("newer", "new")

        assert not _is_kept(conn, "show", "new")

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @_EVERY_KEEP
    def test_in_another_library_is_given_no_keep_that_one_of_its_own_library_takes(
        self, conn, freezer, library, kept, run
    ):
        library.elsewhere = {"newer"}
        library.sync("old", "newer")
        _keep_either(conn, library, kept)
        for _ in range(2):
            freezer.tick(60)
            getattr(library, run)("new", "newer")

        assert _is_kept(conn, kept, "new")
        assert not _is_kept(conn, kept, "newer")


def _without(how, library, kept_in):
    """Make a scan that does not read the library *kept_in*, as *how* says."""
    if how == "down":
        library.down = {kept_in}
        return library.scan
    left = [lib for lib in ("1", "2", "3", "4") if lib != kept_in]
    return functools.partial(library.scan, library_ids=left)


@pytest.mark.parametrize("how", ["left_out", "down"])
@pytest.mark.parametrize(
    ("library", "kept_in"), [("film new", "1"), ("season new", "2")], indirect=["library"]
)
class TestLibraryNotRead:
    """That Plex lists a title no more is known only of a library that was read."""

    def test_a_copy_seen_beside_the_kept_one_is_deleted_when_due(
        self, conn, freezer, library, kept_in, how
    ):
        library.sync("old", "new")
        _keep(conn, "old")
        if library.kind == "season":
            _keep_show(conn)
        _schedule(conn, "new")

        freezer.tick(60)
        _without(how, library, kept_in)("old", "new")

        assert not library.file("new").exists()

    def test_a_copy_seen_beside_the_watched_one_is_scheduled(
        self, conn, freezer, library, kept_in, how
    ):
        library.watched = {"old": _NOW - timedelta(days=1)}
        library.sync("old", "new")

        freezer.tick(60)
        _without(how, library, kept_in)("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    def test_one_never_seen_beside_the_kept_one_may_be_it_and_is_not_scheduled(
        self, conn, freezer, library, kept_in, how
    ):
        library.sync("old")
        _keep(conn, "old")

        freezer.tick(60)
        _without(how, library, kept_in)("new")

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("listed", [True, False])
    def test_the_next_read_tells(self, conn, freezer, library, kept_in, how, listed):
        library.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        _without(how, library, kept_in)("new")
        library.down = set()

        freezer.tick(60)
        library.scan(*(["old"] if listed else []), "new")

        assert _actions(conn, "new") == ["scheduled_deletion" if listed else "protected_forever"]

    def test_one_last_read_as_gone_stays_gone(
        self, conn, freezer, library, kept_in, how, not_removed
    ):
        library.sync("old", "new")
        _keep(conn, "old")
        freezer.tick(60)
        library.sync("new")
        _schedule(conn, "new")

        freezer.tick(60)
        _without(how, library, kept_in)("new")

        assert library.file("new").exists()


@pytest.mark.parametrize(
    ("library", "kept_in"), [("film new", "1"), ("season new", "2")], indirect=["library"]
)
def test_one_an_older_version_stored_is_not_deleted_while_the_kept_ones_library_is_not_read(
    conn, db_path, freezer, library, kept_in
):
    library.sync("old")
    _keep(conn, "old")
    library.down = {kept_in}
    freezer.tick(60)
    library.scan("new")
    with conn:
        conn.execute("UPDATE media_items SET first_listed_at = NULL")
    _schedule(conn, "new")
    init_db(str(db_path)).close()

    freezer.tick(60)
    library.scan("new")

    assert library.file("new").exists()


@pytest.fixture
def not_removed(conn, monkeypatch):
    """What a list lacks stays, as an item does whose deletion is not booked yet."""
    monkeypatch.setattr(
        delete.repository,
        "fetch_unbooked_media_ids",
        lambda _: {row["id"] for row in conn.execute("SELECT id FROM media_items")},
    )


class TestUnlistedButNotRemoved:
    @_season("film new", "season new")
    def test_one_listed_again_is_another_title(self, conn, freezer, library, not_removed):
        library.sync("old", "new")
        _keep(conn, "old")
        freezer.tick(60)
        library.sync("new")

        freezer.tick(60)
        library.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @_season("season new")
    def test_any_season_of_a_kept_shows_other_key_is_not_scheduled(
        self, conn, freezer, library, not_removed
    ):
        library.ids["new"]["season_number"] = 2
        library.sync("old", "new")
        _keep_show(conn)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == []

    @_season("season new")
    def test_a_season_new_to_a_copy_of_a_kept_show_in_a_library_not_read_is_scheduled(
        self, conn, freezer, library
    ):
        library.elsewhere.add("newer")
        library.ids["newer"] |= {"show_rating_key": "show-new", "season_number": 2}
        library.sync("old", "new")
        _keep_show(conn)

        freezer.tick(60)
        library.scan("new", "newer", library_ids=["4"])

        assert _actions(conn, "newer") == ["scheduled_deletion"]

    @_season("film new", "season new")
    def test_one_kept_while_the_list_was_made_is_not_known_to_be_gone(self, conn, freezer, library):
        library.sync("old", "new")
        since = datetime.now(UTC).isoformat()
        _keep(conn, "old")

        delete.remove_orphans(conn, set(), {1, 2}, listed_since=since)

        assert not rekeyed.is_kept_under_another_key(conn, "new")

    @_season("film new")
    def test_a_list_too_short_to_trust_tells_of_no_title_that_plex_lists_it_no_more(
        self, conn, freezer, library
    ):
        library.sync("old", "new")
        _keep(conn, "old")
        freezer.tick(60)

        delete.remove_orphans(conn, set(), {1}, listed_since=datetime.now(UTC).isoformat())

        assert not rekeyed.is_kept_under_another_key(conn, "new")

    @_season("film new", "season new")
    def test_a_deletion_of_an_earlier_scan_stays_scheduled(self, conn, freezer, library):
        library.scan("old", "new")
        for _ in range(2):
            freezer.tick(60)
            library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]
        scheduled = conn.execute("SELECT scheduled_at FROM scheduled_actions").fetchall()
        assert [r["scheduled_at"] for r in scheduled] == [_NOW.isoformat()]


@_season("film new", "film old", "season new", "season old")
@pytest.mark.parametrize("why", ["kept", "watched"])
def test_a_copy_new_beside_it_in_another_library_is_scheduled_by_the_scan_that_first_sees_both(
    conn, freezer, library, monkeypatch, why
):
    library.watched = {"old": _NOW - timedelta(days=1)} if why == "watched" else {}
    library.sync("old")
    if why == "kept":
        _keep(conn, "old")
    history = library._history

    def slow(key):
        freezer.tick(1)
        return history(key)

    monkeypatch.setattr(library, "_history", slow)

    library.scan("old", "new")

    assert _actions(conn, "new") == ["scheduled_deletion"]


_TWO_LIBRARIES = ("film new", "film old", "season new", "season old")


class TestListedWithoutItsFiles:
    """Plex still lists the title where it was, with none of its files there."""

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @pytest.mark.parametrize("why", ["kept", "watched"])
    @_season(*_TWO_LIBRARIES)
    def test_what_it_moved_to_in_another_library_is_not_scheduled_and_takes_no_keep(
        self, conn, freezer, library, why, run
    ):
        library.watched = {"old": _NOW - timedelta(days=1)} if why == "watched" else {}
        library.sync("old")
        if why == "kept":
            _keep(conn, "old")
        library.file("old").unlink()

        for days in (0, 1, 40, 1) if why == "kept" else (0, 1, 1):
            freezer.tick(timedelta(days=days, seconds=60))
            getattr(library, run if days else "scan")("old", "new")
            assert _actions(conn, "new") == []

        assert library.file("new").exists()
        assert _actions(conn, "old") == (["protected_forever"] if why == "kept" else [])
        # Only the scan that found the files gone took it for one of two.
        scheduled = conn.execute(
            "SELECT COUNT(*) FROM audit_log "
            "WHERE media_item_id = 'new' AND action = 'scheduled_deletion'"
        ).fetchone()[0]
        assert scheduled == 1

    @_season(*_TWO_LIBRARIES)
    def test_a_copy_already_due_is_not_deleted(self, conn, freezer, library):
        library.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new")
        library.file("old").unlink()

        freezer.tick(60)
        library.scan("old", "new")

        assert library.file("new").exists()

    @_season("film new", "season new")
    def test_the_copy_is_scheduled_by_the_second_scan_after_a_file_is_back(
        self, conn, freezer, library
    ):
        """The scan that sees the file again tells that there are two; the next acts on it."""
        library.sync("old")
        _keep(conn, "old")
        library.file("old").unlink()
        freezer.tick(60)
        library.scan("old", "new")
        library.file("old").write_bytes(b"data")

        scheduled = []
        for _ in range(2):
            freezer.tick(60)
            library.scan("old", "new")
            scheduled.append(_actions(conn, "new"))

        assert scheduled == [[], ["scheduled_deletion"]]
        assert _actions(conn, "old") == ["protected_forever"]

    @_season("film new", "season new")
    @pytest.mark.parametrize("seen", [False, True])
    def test_a_file_outside_the_delete_folders_counts_as_there_only_while_it_is_seen(
        self, conn, freezer, library, monkeypatch, seen
    ):
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(library.folder("new")))
        library.sync("old")
        _keep(conn, "old")
        if not seen:
            library.file("old").unlink()

        for _ in range(2):
            freezer.tick(60)
            library.scan("old", "new")

        assert _actions(conn, "new") == (["scheduled_deletion"] if seen else [])

    @pytest.mark.parametrize("read", ["fails", "hangs"])
    @_season("film new", "season new")
    def test_a_disk_that_does_not_answer_keeps_the_copy(
        self, conn, freezer, library, monkeypatch, read
    ):
        library.sync("old")
        _keep(conn, "old")
        freezer.tick(60)
        library.scan("old", "new")
        assert _actions(conn, "new") == ["scheduled_deletion"]
        answered = threading.Event()

        def is_there(*_):
            if read == "fails":
                raise OSError
            return answered.wait(5)

        monkeypatch.setattr(delete, "_is_there", is_there)
        monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
        _schedule_due(conn, "new")

        freezer.tick(60)
        library.scan("old", "new")
        answered.set()

        assert library.file("new").exists()

    @_season("film new")
    def test_after_three_titles_the_disk_does_not_answer_for_no_other_is_looked_for(
        self, conn, freezer, library, monkeypatch
    ):
        twins = [f"{where}{n}" for n in range(5) for where in ("here", "there")]
        for n, key in enumerate(twins):
            library.places[key] = key
            library.folder(key).mkdir()
            library.file(key).write_bytes(b"data")
            library.ids[key] = {"tmdb_id": 100 + n // 2}
        library.elsewhere = {key for key in twins if key.startswith("there")}
        library.sync(*twins)
        answered = threading.Event()
        asked = []

        def is_there(path):
            asked.append(path)
            return answered.wait(5)

        monkeypatch.setattr(delete, "_is_there", is_there)
        monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)

        delete.remove_orphans(conn, set(twins), {1})
        answered.set()

        assert len(asked) == 3
        without = conn.execute("SELECT id FROM media_items WHERE unlisted = 2 ORDER BY id")
        assert [row["id"] for row in without] == [f"here{n}" for n in range(5)]

    @_season("film new", "season new")
    def test_the_disk_is_read_while_anyone_may_write(self, conn, db_path, library, monkeypatch):
        written = []

        def is_there(*_):
            other = sqlite3.connect(db_path, timeout=0)
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            other.close()
            written.append(True)
            return True

        monkeypatch.setattr(delete, "_is_there", is_there)

        library.sync("old", "new")

        assert written

    @pytest.mark.parametrize(
        ("watched_days_ago", "left"),
        [(10, []), (2, ["scheduled_deletion"]), (45, ["scheduled_deletion"])],
    )
    @pytest.mark.parametrize("gone", ["unlisted", "without files"])
    @_season("film new", "season new")
    def test_an_older_deletion_of_the_copy_is_cancelled_only_for_a_watch_before_it_that_still_counts(
        self, conn, freezer, library, watched_days_ago, left, gone
    ):
        library.watched = {"old": _NOW - timedelta(days=watched_days_ago)}
        library.sync("old", "new")
        insert_scheduled_action(
            conn,
            media_item_id="new",
            action="scheduled_deletion",
            token="t",
            token_used=False,
            scheduled_at=(_NOW - timedelta(days=5)).isoformat(),
            execute_at=(_NOW + timedelta(days=9)).isoformat(),
        )
        if gone == "without files":
            library.file("old").unlink()

        freezer.tick(60)
        library.sync(*(["old"] if gone == "without files" else []), "new")

        assert _actions(conn, "new") == left


def _schedule_due(conn, media_id):
    with conn:
        conn.execute(
            "UPDATE scheduled_actions SET execute_at = '2020-01-01' WHERE media_item_id = ?",
            (media_id,),
        )


@pytest.fixture
def same_files(library):
    """Two files that each key lists in another order, so under another path, with no id."""
    one, two = library.file("old"), library.file("new")
    for key, files in (("old", [one, two]), ("new", [two, one])):
        library.ids[key] = {
            "file_path": str(files[0] if library.kind == "film" else files[0].parent),
            "tracked_files": [{"path": str(file), "size": 4} for file in files],
            "tmdb_id": None,
            "tvdb_id": None,
        }
    return library


def _both_files_exist(library):
    return library.file("old").exists() and library.file("new").exists()


class TestSameFilesUnderAnotherPath:
    @pytest.mark.parametrize("run", ["sync", "scan"])
    @_SEQUENCES
    @_season(*_MOVES, *_FILM_MOVES)
    def test_a_kept_title_is_kept_under_its_new_key(self, conn, freezer, same_files, lists, run):
        same_files.sync("old")
        _keep(conn, "old")
        for keys in lists:
            freezer.tick(60)
            same_files.sync(*keys)

        _run_until_settled(conn, freezer, same_files, run)

        assert _both_files_exist(same_files)
        assert _actions(conn, "new") == ["protected_forever"]

    @pytest.mark.parametrize("gone", ["removed", "unlisted"])
    @_season("season new", "film new")
    def test_one_already_due_is_not_deleted(self, conn, freezer, same_files, gone, request):
        if gone == "unlisted":
            request.getfixturevalue("not_removed")
        same_files.sync("old", "new")
        _keep(conn, "old")
        _schedule(conn, "new")

        freezer.tick(60)
        same_files.scan("new")

        assert _both_files_exist(same_files)

    @_season("season new", "film new")
    def test_one_listed_beside_the_kept_one_is_not_scheduled(self, conn, freezer, same_files):
        same_files.sync("old")
        _keep(conn, "old")

        for _ in range(2):
            freezer.tick(60)
            same_files.scan("old", "new")

        assert _actions(conn, "new") == []

    @_SEQUENCES
    @_season("season", "season new")
    def test_a_kept_shows_season_is_kept_under_its_new_key(self, conn, freezer, same_files, lists):
        same_files.sync("old")
        _keep_show(conn)
        for keys in lists:
            freezer.tick(60)
            same_files.sync(*keys)

        _run_until_settled(conn, freezer, same_files, "scan")

        assert _both_files_exist(same_files)
        assert _is_kept(conn, "show", "new")

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_season(*_MOVES, *_FILM_MOVES)
    def test_one_watched_lately_is_not_scheduled(self, conn, freezer, same_files, lists):
        same_files.watched = {"old": _NOW - timedelta(days=1)}
        same_files.sync("old")
        for keys in lists:
            freezer.tick(60)
            same_files.sync(*keys)

        for _ in range(2):
            freezer.tick(60)
            same_files.scan("new")

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("why", ["kept", "watched"])
    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_season("season", "season new")
    def test_another_season_with_one_of_its_files_is_scheduled(
        self, conn, freezer, same_files, lists, why
    ):
        same_files.ids["new"]["season_number"] = 2
        same_files.watched = {"old": _NOW - timedelta(days=1)} if why == "watched" else {}
        same_files.sync("old")
        if why == "kept":
            _keep(conn, "old")
        for keys in lists:
            freezer.tick(60)
            same_files.sync(*keys)

        for _ in range(2):
            freezer.tick(60)
            same_files.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("gone_first", [True, False])
    @pytest.mark.parametrize("like", ["old", "new"])
    @_season("film new", "season new")
    def test_a_keep_removed_from_the_new_key_is_not_given_to_the_next(
        self, conn, freezer, same_files, monkeypatch, gone_first, like
    ):
        same_files.ids["newer"] = dict(same_files.ids[like])
        same_files.sync("old")
        _keep(conn, "old")
        if gone_first:
            freezer.tick(60)
            same_files.sync()
        freezer.tick(60)
        same_files.scan("new")
        assert _actions(conn, "new") == ["protected_forever"]
        _remove_keep(conn, "new", monkeypatch)

        for _ in range(2):
            freezer.tick(60)
            same_files.scan("newer")

        assert _actions(conn, "newer") == ["scheduled_deletion"]

    @_season("season", "season new")
    def test_a_kept_shows_season_listed_beside_its_old_key_is_not_scheduled(
        self, conn, freezer, same_files
    ):
        same_files.sync("old")
        _keep_show(conn)

        for _ in range(2):
            freezer.tick(60)
            same_files.scan("old", "new")

        assert _actions(conn, "new") == []


class TestWatchedLately:
    @pytest.mark.parametrize("run", ["sync", "scan"])
    @_SEQUENCES
    @_season(*_MOVES, *_FILM_MOVES)
    def test_a_title_is_not_scheduled_after_it_moved(self, conn, freezer, library, lists, run):
        library.watched = {"old": _NOW - timedelta(days=1)}
        library.sync("old")
        for keys in lists:
            freezer.tick(60)
            library.sync(*keys)

        freezer.tick(60)
        getattr(library, run)("new")
        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize(
        ("library", "ids"),
        [("season", {}), ("season", {"tmdb_id": None, "tvdb_id": 8}), ("film", {})],
        indirect=["library"],
    )
    def test_a_match_plex_lost_still_tells_the_title(self, conn, freezer, library, ids):
        library.ids["old"] |= ids
        library.watched = {"old": _NOW - timedelta(days=1)}
        library.sync("old")
        library.ids["old"] = {}
        for keys in (["old"], []):
            freezer.tick(60)
            library.sync(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == []

    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ({}, {"tmdb_id": 17, "tvdb_id": 18}),
            ({}, {"season_number": 2}),
            ({}, {"tmdb_id": None, "tvdb_id": None}),
            *(
                ({"tmdb_id": empty, "tvdb_id": empty}, {"tmdb_id": empty, "tvdb_id": empty})
                for empty in (None, 0, "")
            ),
        ],
    )
    @_season("season", "season new")
    def test_another_season_is_scheduled(self, conn, freezer, library, old, new, lists):
        library.ids["old"] |= old
        library.ids["new"] |= new
        library.watched = {"old": _NOW - timedelta(days=1)}
        library.sync("old")
        for keys in lists:
            freezer.tick(60)
            library.sync(*keys)

        freezer.tick(60)
        library.scan("new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @_season("season new", "season old", "film new", "film old")
    def test_a_copy_listed_beside_it_in_another_library_is_scheduled(
        self, conn, freezer, library, run
    ):
        library.watched = {"old": _NOW - timedelta(days=1)}
        for _ in range(2):
            freezer.tick(60)
            getattr(library, run)("old", "new")

        freezer.tick(60)
        library.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @_season("season new", "film new")
    def test_a_copy_in_another_library_is_scheduled_once_the_watched_one_is_back(
        self, conn, freezer, library
    ):
        library.watched = {"old": _NOW - timedelta(days=1)}
        for keys in (["old"], [], ["old"]):
            freezer.tick(60)
            library.sync(*keys)

        library.scan("old", "new")

        assert _actions(conn, "new") == ["scheduled_deletion"]

    @_season("season")
    def test_looking_for_it_does_not_read_the_library(self, conn, library):
        library.sync("old", "new")
        queries = []
        conn.set_trace_callback(queries.append)
        carry_last_watched(conn, "new")
        conn.set_trace_callback(None)

        plan = [
            row["detail"]
            for query in queries
            if query.startswith("SELECT")
            for row in conn.execute(f"EXPLAIN QUERY PLAN {query}")
        ]
        assert plan
        assert not [s for s in plan if s.startswith("SCAN") and "subquery" not in s.lower()]


class TestPlacesFollowTheTitle:
    @pytest.fixture
    def played(self, conn, library):
        with conn:
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, created_at) "
                "VALUES ('amy', 'h', '2020')"
            )
        if library.kind == "season":
            for key, ids in library.ids.items():
                ids["episodes"] = [
                    {"key": f"{key}-e{n}", "number": n, "path": f"/{key}/E{n}"} for n in (1, 2)
                ]
        library.sync("old")
        save_progress(
            conn,
            username="amy",
            rating_key="old" if library.kind == "film" else "old-e2",
            media_item_id="old",
            show_rating_key=None if library.kind == "film" else "show-old",
            position_s=600.0,
            duration_s=6000.0,
            played_s=600.0,
            now=_NOW,
        )
        return library

    @staticmethod
    def _progress(conn):
        return [
            (r["rating_key"], r["media_item_id"], r["show_rating_key"], r["position_s"])
            for r in conn.execute("SELECT * FROM watch_progress")
        ]

    @pytest.mark.parametrize("run", ["sync", "scan"])
    @pytest.mark.parametrize("lists", [[], [["old", "new"]], [[]]], ids=str)
    @_season(*_MOVES, *_FILM_MOVES)
    def test_a_place_follows_the_title(self, conn, freezer, played, lists, run):
        for keys in lists:
            freezer.tick(60)
            played.sync(*keys)
        freezer.tick(60)
        getattr(played, run)("new")
        freezer.tick(60)
        getattr(played, run)("new")

        key, show = ("new", None) if played.kind == "film" else ("new-e2", "show-new")
        assert self._progress(conn) == [(key, "new", show, 600.0)]

    @pytest.mark.parametrize("ids", [{"tmdb_id": 17, "tvdb_id": 18}, {"season_number": 2}])
    @_season("season")
    def test_a_place_does_not_go_to_another_title(self, conn, freezer, played, ids):
        played.ids["new"] |= ids
        freezer.tick(60)
        played.sync("new")

        assert self._progress(conn) == []

    @_season("season")
    def test_a_place_waits_when_two_episodes_have_its_number(self, conn, freezer, played):
        for episode in played.ids["new"]["episodes"]:
            episode["number"] = 2
        freezer.tick(60)
        played.sync("new")

        assert self._progress(conn) == []


# ============================================================================
# Orphan keeps: kept films when Plex's list is short or older than the keep
# ============================================================================


_FILMS = [f"o{i}" for i in range(6)]


class _FilmPlex:
    """A movie library listing *films*; *on_history* runs once, after the list was read."""

    def __init__(self, films, on_history=None):
        self._films = films
        self._on_history = on_history

    def get_movie_items(self, _library_id):
        return [
            {
                "plex_rating_key": key,
                "title": key,
                "added_at": _OLD,
                "file_path": f"/media/{key.removeprefix('new-').removeprefix('new-')}.mkv",
                "file_size_bytes": 1,
                "season_number": None,
            }
            for key in self._films
        ]

    def get_watch_history(self, _key):
        hook, self._on_history = self._on_history, None
        if hook:
            hook()
        return []


@pytest.fixture
def film_conn(db_path, monkeypatch):
    monkeypatch.setattr("mediaman.scanner.engine._send_newsletter", lambda **k: None)
    monkeypatch.setattr("mediaman.scanner.engine._refresh_recommendations", lambda *a, **k: None)
    return init_db(str(db_path))


def _film_engine(film_conn, plex, library_ids=("1",)):
    return ScanEngine(
        conn=film_conn,
        plex_client=plex,
        library_ids=list(library_ids),
        library_types=dict.fromkeys(library_ids, "movie"),
        secret_key="0123456789abcdef" * 4,
    )


def _film_keep(film_conn, media_id, *, action="protected_forever", execute_at=None):
    apply_keep_in_tx(
        film_conn,
        media_id=media_id,
        action=action,
        execute_at=execute_at,
        now_iso=datetime.now(UTC).isoformat(),
        snooze_label="forever",
        new_token=f"tok-{media_id}",
        audit_detail="Kept",
        actor="admin",
    )


def _film_actions(film_conn, media_id):
    return [
        r[0]
        for r in film_conn.execute(
            "SELECT action FROM scheduled_actions WHERE media_item_id = ?", (media_id,)
        )
    ]


class TestListOlderThanAKeep:
    @pytest.mark.parametrize("run", ["sync_library", "run_scan"])
    def test_a_film_that_came_and_was_kept_during_the_run_stays_kept(self, film_conn, db_path, run):
        def film_arrives_and_is_kept():
            other = open_thread_connection(str(db_path))
            _film_engine(other, _FilmPlex([*_FILMS, "new"])).sync_library()
            _film_keep(other, "new")
            other.close()

        getattr(_film_engine(film_conn, _FilmPlex(_FILMS, film_arrives_and_is_kept)), run)()

        assert _film_actions(film_conn, "new") == ["protected_forever"]

    def test_a_film_kept_during_the_run_stays_though_only_the_keep_is_new(self, film_conn, db_path):
        _film_engine(film_conn, _FilmPlex([*_FILMS, "new"])).sync_library()

        def kept():
            other = open_thread_connection(str(db_path))
            _film_keep(other, "new")
            other.close()

        _film_engine(film_conn, _FilmPlex(_FILMS, kept)).sync_library()

        assert _film_actions(film_conn, "new") == ["protected_forever"]

    def test_a_film_plex_dropped_goes_with_the_next_run(self, film_conn):
        _film_engine(film_conn, _FilmPlex([*_FILMS, "gone"])).sync_library()

        _film_engine(film_conn, _FilmPlex(_FILMS)).sync_library()

        assert film_conn.execute("SELECT 1 FROM media_items WHERE id = 'gone'").fetchone() is None


def _film_live_actions(film_conn):
    return {
        r["media_item_id"]: (r["action"], r["execute_at"])
        for r in film_conn.execute(
            "SELECT media_item_id, action, execute_at FROM scheduled_actions"
        )
    }


@pytest.fixture
def kept_films(film_conn):
    _film_engine(film_conn, _FilmPlex(_FILMS)).sync_library()
    until = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    for media_id in _FILMS[:-1]:
        _film_keep(film_conn, media_id)
    _film_keep(film_conn, _FILMS[-1], action="snoozed", execute_at=until)
    return until


class TestListShorterThanTheLibrary:
    """Plex lists nothing while its media is unmounted, then everything again."""

    @pytest.mark.parametrize("key", ["{}", "new-{}"], ids=["same_key", "new_key"])
    @pytest.mark.parametrize("back", ["run_scan", "sync_library"])
    def test_kept_films_listed_again_are_still_kept(self, film_conn, kept_films, key, back):
        _film_engine(film_conn, _FilmPlex([])).sync_library()
        _film_engine(film_conn, _FilmPlex([])).sync_library()
        assert _film_live_actions(film_conn) == {}

        getattr(_film_engine(film_conn, _FilmPlex([key.format(f) for f in _FILMS])), back)()
        _film_engine(film_conn, _FilmPlex([key.format(f) for f in _FILMS])).run_scan()

        assert _film_live_actions(film_conn) == {
            **{key.format(f): ("protected_forever", None) for f in _FILMS[:-1]},
            key.format(_FILMS[-1]): ("snoozed", kept_films),
        }

    def test_a_kept_film_missing_from_one_list_is_still_kept(self, film_conn, kept_films):
        _film_engine(film_conn, _FilmPlex(_FILMS[1:])).sync_library()

        _film_engine(film_conn, _FilmPlex(_FILMS)).run_scan()

        assert _film_actions(film_conn, "o0") == ["protected_forever"]

    def test_a_kept_film_the_list_names_twice_is_still_kept(self, film_conn, kept_films):
        _film_engine(film_conn, _FilmPlex(_FILMS[1:])).sync_library()

        _film_engine(film_conn, _FilmPlex([*_FILMS, "o0"])).run_scan()

        assert _film_actions(film_conn, "o0") == ["protected_forever"]

    def test_a_film_whose_keep_ran_out_meanwhile_is_scheduled(self, film_conn, freezer, kept_films):
        freezer.tick(timedelta(hours=1))
        _film_engine(film_conn, _FilmPlex(_FILMS[:-1])).sync_library()
        assert _film_actions(film_conn, _FILMS[-1]) == []
        freezer.tick(timedelta(days=31))

        _film_engine(film_conn, _FilmPlex(_FILMS)).run_scan()

        assert _film_actions(film_conn, _FILMS[-1]) == ["scheduled_deletion"]

    def test_another_copy_still_listed_does_not_take_the_keep(self, film_conn, kept_films):
        """It is given the keep too, as its file is the kept one, and the old key keeps its own."""
        _film_engine(film_conn, _FilmPlex([*_FILMS, "new-o0"])).sync_library()
        assert _film_actions(film_conn, "new-o0") == []
        _film_engine(film_conn, _FilmPlex([*_FILMS[1:], "new-o0"])).sync_library()
        assert _film_actions(film_conn, "new-o0") == ["protected_forever"]

        _film_engine(film_conn, _FilmPlex([*_FILMS, "new-o0"])).sync_library()

        assert _film_actions(film_conn, "o0") == ["protected_forever"]
        assert _film_actions(film_conn, "new-o0") == ["protected_forever"]

    @pytest.mark.parametrize("key", ["o0", "new-o0"])
    def test_a_keep_given_back_is_in_the_history(self, film_conn, kept_films, key):
        _film_engine(film_conn, _FilmPlex(_FILMS[1:])).sync_library()

        _film_engine(film_conn, _FilmPlex([key, *_FILMS[1:]])).sync_library()

        given_back = film_conn.execute(
            "SELECT action FROM audit_log WHERE media_item_id = ? AND actor IS NULL", (key,)
        ).fetchall()
        assert [r["action"] for r in given_back] == ["kept"]

    def test_a_season_takes_back_only_its_own_keep_when_seasons_share_a_folder(self, film_conn):
        for media_id, season in (("s1", 1), ("s2", 2)):
            insert_media_item(
                film_conn,
                id=media_id,
                plex_rating_key=media_id,
                media_type="tv_season",
                season_number=season,
                file_path="/tv/Show",
            )
        _film_keep(film_conn, "s2")
        with film_conn:
            repository.save_pruned_keeps(film_conn, ["s1", "s2"])
            repository.delete_actions_for_media_items(film_conn, ["s1", "s2"])
            repository.delete_media_items(film_conn, ["s1", "s2"])

        assert repository.take_pruned_keeps(film_conn, "n1", "/tv/Show", 1) == []
        assert len(repository.take_pruned_keeps(film_conn, "n2", "/tv/Show", 2)) == 1

    def test_looking_for_a_keep_to_give_back_does_not_read_every_keep_set_aside(self, film_conn):
        queries = []
        film_conn.set_trace_callback(queries.append)
        repository.take_pruned_keeps(film_conn, "o0", "/media/o0.mkv", None)
        film_conn.set_trace_callback(None)

        plan = [
            r["detail"] for q in queries if q.startswith("SELECT") for r in _film_plan(film_conn, q)
        ]
        assert plan
        assert not [step for step in plan if step.startswith("SCAN")]


@pytest.mark.parametrize("run", ["sync_library", "run_scan"])
class TestNewKeyInTheListTheOldOneLeaves:
    """Plex gives a title a new key, and the old one is gone from the same list."""

    @staticmethod
    def _rekeyed(films):
        return [f"new-{f}" for f in films]

    def test_a_key_listed_only_in_an_earlier_run_of_the_engine_counts_as_gone(
        self, film_conn, kept_films, run
    ):
        plex = _FilmPlex(_FILMS)
        engine = _film_engine(film_conn, plex)
        getattr(engine, run)()
        plex._films = ["new-o0", *_FILMS[1:]]

        getattr(engine, run)()

        assert _film_actions(film_conn, "new-o0") == ["protected_forever"]

    @pytest.mark.parametrize("empty_lists", [0, 1])
    def test_kept_films_stay_kept_under_their_new_keys(
        self, film_conn, kept_films, run, empty_lists
    ):
        for _ in range(empty_lists):
            _film_engine(film_conn, _FilmPlex([])).sync_library()

        getattr(_film_engine(film_conn, _FilmPlex(self._rekeyed(_FILMS))), run)()
        _film_engine(film_conn, _FilmPlex(self._rekeyed(_FILMS))).run_scan()

        assert _film_live_actions(film_conn) == {
            **{f"new-{f}": ("protected_forever", None) for f in _FILMS[:-1]},
            f"new-{_FILMS[-1]}": ("snoozed", kept_films),
        }

    def test_both_keys_stay_kept_while_the_list_is_too_short_to_trust(
        self, film_conn, kept_films, run
    ):
        getattr(_film_engine(film_conn, _FilmPlex(["new-o0"])), run)()

        assert _film_actions(film_conn, "new-o0") == ["protected_forever"]
        assert _film_actions(film_conn, "o0") == ["protected_forever"]

        _film_engine(film_conn, _FilmPlex(["new-o0"])).run_scan()
        _film_engine(film_conn, _FilmPlex(["new-o0"])).run_scan()

        assert _film_live_actions(film_conn) == {"new-o0": ("protected_forever", None)}

    def test_a_film_that_moved_to_a_library_scanned_earlier_stays_kept(
        self, film_conn, kept_films, run
    ):
        plex = _FilmPlex([])
        listed = {"2": _FilmPlex(["new-o0"]), "1": _FilmPlex(_FILMS[1:])}
        plex.get_movie_items = lambda library: listed[library].get_movie_items(library)

        getattr(_film_engine(film_conn, plex, ("2", "1")), run)()

        assert _film_actions(film_conn, "new-o0") == ["protected_forever"]

    def test_a_new_copy_listed_before_the_kept_one_does_not_take_its_keep(
        self, film_conn, kept_films, run
    ):
        getattr(_film_engine(film_conn, _FilmPlex(["new-o0", *_FILMS])), run)()

        assert _film_actions(film_conn, "o0") == ["protected_forever"]
        assert _film_actions(film_conn, "new-o0") == []

    def test_a_new_copy_does_not_take_the_keep_of_one_whose_history_failed(
        self, film_conn, kept_films, run
    ):
        plex = _FilmPlex([*_FILMS, "new-o0"])

        def history(key):
            if key == "o0":
                raise requests.ConnectionError
            return []

        plex.get_watch_history = history
        getattr(_film_engine(film_conn, plex), run)()

        assert "protected_forever" not in _film_actions(film_conn, "new-o0")

    def test_the_old_key_is_kept_again_if_it_comes_back(self, film_conn, kept_films, run):
        getattr(_film_engine(film_conn, _FilmPlex(["new-o0", *_FILMS[1:]])), run)()

        _film_engine(film_conn, _FilmPlex(["new-o0", *_FILMS])).run_scan()

        assert _film_actions(film_conn, "o0") == ["protected_forever"]
        assert _film_actions(film_conn, "new-o0") == ["protected_forever"]

    def test_a_keep_removed_from_the_new_key_is_not_given_to_the_next_one(
        self, film_conn, kept_films, run
    ):
        getattr(_film_engine(film_conn, _FilmPlex(["new-o0", *_FILMS[1:]])), run)()
        with film_conn:
            film_conn.execute("DELETE FROM scheduled_actions WHERE media_item_id = 'new-o0'")

        _film_engine(film_conn, _FilmPlex(["new-new-o0", *_FILMS[1:]])).sync_library()

        assert _film_actions(film_conn, "new-new-o0") == []


def test_a_season_under_a_new_key_takes_only_its_own_keep_when_seasons_share_a_folder(film_conn):
    for media_id, season in (("s1", 1), ("s2", 2)):
        insert_media_item(
            film_conn,
            id=media_id,
            plex_rating_key=media_id,
            media_type="tv_season",
            season_number=season,
            file_path="/tv/Show",
        )
    _film_keep(film_conn, "s2")

    assert fetch_replaced_keep(film_conn, "n1", "/tv/Show", 1, set()) == []
    assert len(fetch_replaced_keep(film_conn, "n2", "/tv/Show", 2, set())) == 1


def test_looking_for_the_key_a_new_one_replaces_does_not_read_the_library(film_conn):
    queries = []
    film_conn.set_trace_callback(queries.append)
    fetch_replaced_keep(film_conn, "n", "/media/o0.mkv", None, set())
    film_conn.set_trace_callback(None)

    plan = [r["detail"] for q in queries for r in _film_plan(film_conn, q)]
    assert plan
    assert not [step for step in plan if step.startswith("SCAN")]


def _film_plan(film_conn, query):
    return film_conn.execute(f"EXPLAIN QUERY PLAN {query}").fetchall()


# ============================================================================
# Rekeyed show: a whole-show keep, progress and last watched under a new key
# ============================================================================


_OLD = datetime(2020, 1, 1, tzinfo=UTC)
_NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)


def _show_film(key, path=None):
    return {
        "plex_rating_key": key,
        "title": key,
        "added_at": _OLD,
        "file_path": f"/m/{path or key.removeprefix('new-')}.mkv",
        "file_size_bytes": 1,
    }


def _show_season(show, number, *, prefix="", folder=None, files="", episodes=(1, 2)):
    """Season *number* of *show*, with keys starting *prefix* and its files where *show* has them.

    *files* starts the name of each.
    """
    folder = f"/tv/{folder or show}/Season {number}"
    return {
        "plex_rating_key": f"{prefix}{show}-s{number}",
        "title": show,
        "show_title": show,
        "season_number": number,
        "added_at": _OLD,
        "file_path": folder,
        "file_size_bytes": 1,
        "show_rating_key": f"{prefix}{show}",
        "episode_count": len(episodes),
        "episodes": [
            {
                "key": f"{prefix}{show}-s{number}e{e}",
                "number": e,
                "path": f"{folder}/{files}E{e}.mkv",
            }
            for e in episodes
        ],
    }


class _ShowPlex:
    """Lists *films* and *seasons*; *watched* says when the plays of each key were."""

    def __init__(self, films=(), seasons=(), no_history=(), watched=()):
        self._films, self._seasons, self._no_history = films, seasons, no_history
        self._watched = dict(watched)

    def get_movie_items(self, _library_id):
        return list(self._films)

    def get_show_seasons(self, _library_id):
        return list(self._seasons)

    def get_watch_history(self, key):
        if key in self._no_history:
            raise requests.ConnectionError
        return [{"viewed_at": self._watched[key]}] if key in self._watched else []

    def get_season_watch_history(self, key):
        return self.get_watch_history(key)


@pytest.fixture
def show_conn(db_path, monkeypatch, freezer):
    freezer.move_to(_NOW)
    monkeypatch.setattr("mediaman.scanner.engine._send_newsletter", lambda **k: None)
    monkeypatch.setattr("mediaman.scanner.engine._refresh_recommendations", lambda *a, **k: None)
    show_conn = init_db(str(db_path))
    show_conn.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES (?, 'h', '2020')",
        [("amy",), ("bo",)],
    )
    show_conn.commit()
    return show_conn


def _show_engine(show_conn, plex, library_types=None):
    library_types = library_types or {"1": "movie", "2": "show"}
    return ScanEngine(
        conn=show_conn,
        plex_client=plex,
        library_ids=list(library_types),
        library_types=library_types,
        secret_key="0123456789abcdef" * 4,
    )


def _sync(show_conn, **plex):
    _show_engine(show_conn, _ShowPlex(**plex)).sync_library()


def _scan(show_conn, **plex):
    _show_engine(show_conn, _ShowPlex(**plex)).run_scan()


def _kept(show_conn):
    return {
        r["show_rating_key"]: (r["action"], r["execute_at"])
        for r in show_conn.execute("SELECT * FROM kept_shows")
    }


def _scheduled(show_conn):
    return {
        r["media_item_id"]
        for r in show_conn.execute(
            "SELECT media_item_id FROM scheduled_actions WHERE action = 'scheduled_deletion'"
        )
    }


def _show_schedule(show_conn, *media_ids, **kwargs):
    for media_id in media_ids:
        insert_scheduled_action(
            show_conn,
            media_item_id=media_id,
            action="scheduled_deletion",
            token=f"due-{media_id}",
            execute_at=(_NOW + timedelta(days=14)).isoformat(),
            token_used=False,
            **kwargs,
        )
    show_conn.commit()


def _show_keep(show_conn, show, *, action="protected_forever", execute_at=None):
    insert_kept_show(
        show_conn,
        show_rating_key=show,
        show_title=show,
        action=action,
        execute_at=execute_at,
        created_at=_NOW.isoformat(),
    )


def _show_remove_keep(show_conn, show):
    with show_conn:
        show_conn.execute("DELETE FROM kept_shows WHERE show_rating_key = ?", (show,))
        log_audit(show_conn, show, "removed_show_keep", "removed", actor="admin")


FOREVER = ("protected_forever", None)
_SHOW = [_show_season("show", 1)]
# A season nobody had before comes first, so it is evaluated before the one that is known.
_REKEYED = [_show_season("show", 2, prefix="new-"), _show_season("show", 1, prefix="new-")]

# What a season of a kept show and one of another show in its folder say they are.
_SHARED_FOLDER = pytest.mark.parametrize(
    ("kept", "other"),
    [
        ({}, {}),
        ({"tmdb_id": 1}, {"tmdb_id": 2, "show_title": "show"}),
        ({"tvdb_id": 1}, {"tvdb_id": 2, "show_title": "show"}),
    ],
)


def _keys_of(season):
    return {key: season[key] for key in ("plex_rating_key", "show_rating_key", "episodes")}


_RUNS = pytest.mark.parametrize("run", [_sync, _scan], ids=["sync", "scan"])


class TestWholeShowKeep:
    @_RUNS
    @pytest.mark.parametrize("empty_lists", [0, 1, 2])
    def test_no_season_of_a_kept_show_is_scheduled_under_its_new_key(
        self, show_conn, freezer, run, empty_lists
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        run(show_conn, seasons=_REKEYED)
        _scan(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == set()
        assert _kept(show_conn)["new-show"] == FOREVER

    @_RUNS
    def test_the_keep_reaches_a_new_key_listed_beside_the_old_one_at_first(
        self, show_conn, freezer, run
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        _sync(show_conn, seasons=[*_SHOW, _show_season("show", 1, prefix="new-")])
        assert "new-show" not in _kept(show_conn)

        freezer.tick(60)
        run(show_conn, seasons=[_show_season("show", 1, prefix="new-")])

        assert _kept(show_conn)["new-show"] == FOREVER

    @_RUNS
    def test_seasons_scheduled_beside_the_old_key_are_not_once_it_goes(
        self, show_conn, freezer, run
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        _sync(show_conn, seasons=[*_SHOW, *_REKEYED])
        _show_schedule(show_conn, "new-show-s1", "new-show-s2")

        freezer.tick(60)
        run(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == set()

    @_RUNS
    def test_a_season_scheduled_before_the_known_one_is_listed_is_not_after(
        self, show_conn, freezer, run
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        freezer.tick(60)
        _scan(show_conn, seasons=[_show_season("show", 2, prefix="new-")])
        assert _scheduled(show_conn) == {"new-show-s2"}

        freezer.tick(60)
        run(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == set()

    @_RUNS
    def test_a_keep_the_new_key_already_has_does_not_leave_its_seasons_scheduled(
        self, show_conn, freezer, run
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(
            show_conn, "show", action="snoozed", execute_at=(_NOW + timedelta(days=9)).isoformat()
        )
        _sync(show_conn, seasons=[*_SHOW, *_REKEYED])
        _show_keep(show_conn, "new-show")
        _show_schedule(show_conn, "new-show-s1", "new-show-s2")

        freezer.tick(60)
        run(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == set()

    def test_a_season_already_being_deleted_keeps_its_row_for_the_pass(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        _sync(show_conn, seasons=[*_SHOW, *_REKEYED])
        _show_schedule(show_conn, "new-show-s2", delete_status="deleting")

        freezer.tick(60)
        _sync(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == {"new-show-s2"}

    def test_a_season_scheduled_after_the_keep_was_removed_from_the_new_key_stays_so(
        self, show_conn, freezer
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        freezer.tick(60)
        _sync(show_conn, seasons=_REKEYED)
        freezer.tick(60)
        _show_remove_keep(show_conn, "new-show")
        freezer.tick(60)
        _scan(show_conn, seasons=[*_SHOW, *_REKEYED])
        assert _scheduled(show_conn) == {"new-show-s1", "new-show-s2"}

        freezer.tick(60)
        _scan(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == {"new-show-s1", "new-show-s2"}

    def test_the_other_seasons_stay_when_the_known_one_has_no_history(self, show_conn):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")

        _scan(show_conn, seasons=_REKEYED, no_history=["new-show-s1"])

        assert _scheduled(show_conn) == set()

    def test_the_keep_follows_a_season_plex_moves_to_another_show_key(self, show_conn):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")

        _scan(show_conn, seasons=[{**_SHOW[0], "show_rating_key": "merged"}])

        assert _scheduled(show_conn) == set()
        assert _kept(show_conn)["merged"] == FOREVER

    def test_the_same_season_of_another_show_is_not_kept(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        _sync(show_conn)
        freezer.tick(60)
        _sync(show_conn)

        _scan(show_conn, seasons=[_show_season("other", 1), _show_season("show", 3, prefix="x-")])

        assert _scheduled(show_conn) == {"other-s1", "x-show-s3"}

    @_RUNS
    @_SHARED_FOLDER
    def test_another_show_in_its_folder_is_not_kept_as_it_goes(
        self, show_conn, freezer, run, kept, other
    ):
        kept, other = (
            _show_season("show", 1) | kept,
            _show_season("other", 1, folder="show", files="o") | other,
        )
        _sync(show_conn, seasons=[kept])
        _show_keep(show_conn, "show")
        _scan(show_conn, seasons=[kept, other])
        assert _scheduled(show_conn) == {"other-s1"}

        freezer.tick(60)
        run(show_conn, seasons=[other])

        assert "other" not in _kept(show_conn)
        assert _scheduled(show_conn) == {"other-s1"}

    @_SHARED_FOLDER
    def test_another_show_new_in_its_folder_is_not_kept(self, show_conn, kept, other):
        _sync(show_conn, seasons=[_show_season("show", 1) | kept])
        _show_keep(show_conn, "show")

        _scan(show_conn, seasons=[_show_season("other", 1, folder="show", files="o") | other])

        assert "other" not in _kept(show_conn)
        assert _scheduled(show_conn) == {"other-s1"}

    def test_a_show_where_it_was_is_kept_once_nothing_tells_them_apart(self, show_conn, freezer):
        _sync(show_conn, seasons=[_show_season("show", 1) | {"tmdb_id": 1}])
        _set_watched(show_conn, "show-s1", _NOW)
        _show_keep(show_conn, "show")
        for _ in range(2):
            freezer.tick(60)
            _sync(show_conn)

        _scan(show_conn, seasons=[_show_season("other", 1, folder="show") | {"tmdb_id": 2}])

        assert _kept(show_conn)["other"] == FOREVER

    @_SHARED_FOLDER
    def test_a_show_in_its_folder_does_not_lose_it_the_keep_under_its_new_key(
        self, show_conn, freezer, kept, other
    ):
        kept, other = (
            _show_season("show", 1) | kept,
            _show_season("other", 1, folder="show", files="o") | other,
        )
        _sync(show_conn, seasons=[kept, other])
        _show_keep(show_conn, "show")
        for _ in range(2):
            freezer.tick(60)
            _sync(show_conn, seasons=[other])

        freezer.tick(60)
        _scan(show_conn, seasons=[other, kept | _keys_of(_show_season("show", 1, prefix="new-"))])

        assert _kept(show_conn)["new-show"] == FOREVER
        assert _scheduled(show_conn) == {"other-s1"}

    @_RUNS
    @pytest.mark.parametrize("beside", [True, False])
    @pytest.mark.parametrize(
        ("old", "new"),
        [
            pytest.param({}, {}, id="no_ids"),
            pytest.param({"tmdb_id": 1}, {"tmdb_id": 2}, id="match_corrected"),
            pytest.param({"episodes": []}, {}, id="old_files_unknown"),
            pytest.param({}, {"episodes": []}, id="new_files_unknown"),
            pytest.param(
                {"tmdb_id": 1},
                {"tmdb_id": 1, "episodes": _show_season("show", 1, files="new")["episodes"]},
                id="files_replaced",
            ),
            pytest.param(
                {"episodes": [], "tracked_files": [{"path": "/tv/E1.mkv", "size": 1}]},
                {"episodes": [], "tracked_files": [{"path": "/tv/E1.mkv", "size": 1}]},
                id="tracked_files_only",
            ),
        ],
    )
    def test_a_renamed_show_is_kept_under_its_new_key(
        self, show_conn, freezer, run, beside, old, new
    ):
        old = _show_season("show", 1) | old
        new = _show_season("show", 1, prefix="new-") | {"show_title": "Show (2020)"} | new
        _sync(show_conn, seasons=[old])
        _show_keep(show_conn, "show")
        if beside:
            _sync(show_conn, seasons=[old, new])

        freezer.tick(60)
        run(show_conn, seasons=[new])

        assert _kept(show_conn)["new-show"] == FOREVER
        assert _scheduled(show_conn) == set()

    @pytest.mark.parametrize("seasons", [[*_SHOW, *_REKEYED], [*_REKEYED, *_SHOW]])
    def test_another_key_listed_beside_it_is_neither_scheduled_nor_given_the_keep(
        self, show_conn, seasons
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")

        _scan(show_conn, seasons=seasons)

        assert _scheduled(show_conn) == set()
        assert "new-show" not in _kept(show_conn)

    def test_another_key_listed_beside_it_is_scheduled_once_the_keep_ends(self, show_conn, freezer):
        _sync(show_conn, seasons=[*_SHOW, *_REKEYED])
        _show_keep(
            show_conn, "show", action="snoozed", execute_at=(_NOW + timedelta(days=9)).isoformat()
        )
        freezer.tick(timedelta(days=10))

        _scan(show_conn, seasons=[*_SHOW, *_REKEYED])

        assert _scheduled(show_conn) >= {"new-show-s1", "new-show-s2"}

    def test_a_keep_for_a_while_ends_when_it_did(self, show_conn, freezer):
        until = (_NOW + timedelta(days=30)).isoformat()
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show", action="snoozed", execute_at=until)

        _sync(show_conn, seasons=_REKEYED)
        assert _kept(show_conn)["new-show"] == ("snoozed", until)

        freezer.tick(timedelta(days=31))
        _scan(show_conn, seasons=_REKEYED)
        assert _scheduled(show_conn) == {"new-show-s1", "new-show-s2"}

    def test_a_longer_keep_the_new_key_already_has_is_not_cut_short(self, show_conn):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(
            show_conn, "show", action="snoozed", execute_at=(_NOW + timedelta(days=9)).isoformat()
        )
        _show_keep(show_conn, "new-show")

        _sync(show_conn, seasons=_REKEYED)

        assert _kept(show_conn)["new-show"] == FOREVER

    def test_the_old_key_is_still_kept_if_it_comes_back(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        freezer.tick(60)
        _sync(show_conn, seasons=_REKEYED)

        freezer.tick(60)
        _scan(show_conn, seasons=[*_SHOW, *_REKEYED])

        assert _scheduled(show_conn) == set()

    def test_a_keep_removed_from_the_new_key_does_not_return_to_it(self, show_conn, freezer):
        others = [_show_season("other", n) for n in range(1, 6)]
        _sync(show_conn, seasons=[*_SHOW, _show_season("show", 2), *others])
        _show_keep(show_conn, "show")
        freezer.tick(60)
        _sync(show_conn, seasons=[_show_season("show", 1, prefix="new-"), *others])
        freezer.tick(60)
        _show_remove_keep(show_conn, "new-show")

        freezer.tick(60)
        _sync(show_conn, seasons=[*_REKEYED, *others])

        assert "new-show" not in _kept(show_conn)

    def test_a_keep_removed_from_the_new_key_is_not_given_to_the_next_one(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        for seasons in ([], [], [_show_season("show", 1, prefix="new-")]):
            freezer.tick(60)
            _sync(show_conn, seasons=seasons)
        freezer.tick(60)
        _show_remove_keep(show_conn, "new-show")

        _sync(show_conn, seasons=[_show_season("show", 1, prefix="newer-")])

        assert "newer-show" not in _kept(show_conn)

    def test_a_keep_a_returning_key_lost_before_is_not_given_to_the_next_one(
        self, show_conn, freezer
    ):
        _sync(show_conn, seasons=_SHOW)
        _show_keep(show_conn, "show")
        freezer.tick(60)
        _show_remove_keep(show_conn, "new-show")
        for seasons in ([], [], [_show_season("show", 1, prefix="new-")]):
            freezer.tick(60)
            _sync(show_conn, seasons=seasons)
        assert "new-show" not in _kept(show_conn)

        _sync(show_conn, seasons=[_show_season("show", 1, prefix="newer-")])

        assert "newer-show" not in _kept(show_conn)

    def test_a_show_kept_again_after_that_is_kept_under_the_new_key(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _show_remove_keep(show_conn, "new-show")
        freezer.tick(60)
        with show_conn:
            upsert_kept_show(
                show_conn,
                show_rating_key="show",
                show_title="show",
                action="protected_forever",
                execute_at=None,
                snooze_duration="forever",
                created_at=_OLD.isoformat(),
            )
            log_audit(show_conn, "show", "kept_show", "kept", actor="admin")

        _scan(show_conn, seasons=_REKEYED)

        assert _scheduled(show_conn) == set()


def _play(show_conn, rating_key, *, user="amy", media=None, show=None, at=_NOW, position=600.0):
    save_progress(
        show_conn,
        username=user,
        rating_key=rating_key,
        media_item_id=media or rating_key,
        show_rating_key=show,
        position_s=position,
        duration_s=6000.0,
        played_s=600.0,
        now=at,
    )


def _set_watched(show_conn, media_id, at):
    with show_conn:
        show_conn.execute(
            "UPDATE media_items SET last_watched_at = ? WHERE id = ?", (at.isoformat(), media_id)
        )


def _watched(show_conn, media_id):
    row = show_conn.execute(
        "SELECT last_watched_at FROM media_items WHERE id = ?", (media_id,)
    ).fetchone()
    return row["last_watched_at"]


def _progress(show_conn):
    return {
        (r["username"], r["rating_key"]): (
            r["media_item_id"],
            r["show_rating_key"],
            r["position_s"],
        )
        for r in show_conn.execute("SELECT * FROM watch_progress")
    }


_FILM_ROWS = [_show_film("f1")]
_NEW_FILM_ROWS = [_show_film("new-f1")]


class TestProgress:
    @_RUNS
    @pytest.mark.parametrize("empty_lists", [0, 1, 2])
    def test_everyone_keeps_their_place_in_a_film_under_its_new_key(
        self, show_conn, freezer, run, empty_lists
    ):
        _sync(show_conn, films=[*_FILM_ROWS, _show_film("f2")])
        _play(show_conn, "f1", position=100.0)
        _play(show_conn, "f1", user="bo", position=200.0)
        _play(show_conn, "f2", position=300.0)
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        run(show_conn, films=[*_NEW_FILM_ROWS, _show_film("f2")])

        assert _progress(show_conn) == {
            ("amy", "new-f1"): ("new-f1", None, 100.0),
            ("bo", "new-f1"): ("new-f1", None, 200.0),
            ("amy", "f2"): ("f2", None, 300.0),
        }

    @_RUNS
    @pytest.mark.parametrize("empty_lists", [0, 1, 2])
    def test_everyone_keeps_their_place_in_each_episode_under_its_new_key(
        self, show_conn, freezer, run, empty_lists
    ):
        _sync(show_conn, seasons=_SHOW)
        _play(show_conn, "show-s1e1", media="show-s1", show="show", position=100.0)
        _play(show_conn, "show-s1e2", media="show-s1", show="show", position=200.0)
        _play(show_conn, "show-s1e2", user="bo", media="show-s1", show="show", position=300.0)
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        run(show_conn, seasons=_REKEYED)

        home = ("new-show-s1", "new-show")
        assert _progress(show_conn) == {
            ("amy", "new-show-s1e1"): (*home, 100.0),
            ("amy", "new-show-s1e2"): (*home, 200.0),
            ("bo", "new-show-s1e2"): (*home, 300.0),
        }

    def test_the_old_key_listed_again_gets_its_progress_back(self, show_conn, freezer):
        _sync(show_conn, films=_FILM_ROWS, seasons=[{**_SHOW[0], "episodes": []}])
        _play(show_conn, "f1")
        _play(show_conn, "show-s1e1", media="show-s1", show="show")
        before = _progress(show_conn)
        freezer.tick(60)
        _sync(show_conn)
        _sync(show_conn)
        assert _progress(show_conn) == {}

        _sync(show_conn, films=_FILM_ROWS, seasons=_SHOW)

        assert _progress(show_conn) == before

    @pytest.mark.parametrize(
        ("old_at", "new_at", "position"),
        [(_NOW, _OLD, 100.0), (_OLD, _NOW, 200.0)],
        ids=["old_later", "new_later"],
    )
    def test_of_two_places_the_later_stays_with_the_mark_and_play_of_either(
        self, show_conn, freezer, old_at, new_at, position
    ):
        _sync(show_conn, films=[*_FILM_ROWS, *_NEW_FILM_ROWS])
        _play(show_conn, "f1", at=old_at, position=100.0)
        _play(show_conn, "new-f1", at=new_at, position=200.0)
        with show_conn:
            show_conn.execute(
                "UPDATE watch_progress SET seen_at = '2025-01-01', credited_at = NULL "
                "WHERE updated_at = ?",
                (min(old_at, new_at).isoformat(),),
            )
        freezer.tick(60)
        _sync(show_conn, films=_NEW_FILM_ROWS)

        [row] = show_conn.execute("SELECT * FROM watch_progress").fetchall()
        assert (row["rating_key"], row["position_s"]) == ("new-f1", position)
        assert row["updated_at"] == _NOW.isoformat()
        assert (row["seen_at"], row["credited_at"]) == ("2025-01-01", _NOW.isoformat())

    def test_the_mark_and_play_of_the_old_key_are_not_lost_to_a_later_place(
        self, show_conn, freezer
    ):
        _sync(show_conn, films=[*_FILM_ROWS, *_NEW_FILM_ROWS])
        _play(show_conn, "f1", at=_OLD)
        _play(show_conn, "new-f1")
        with show_conn:
            show_conn.execute(
                "UPDATE watch_progress SET credited_at = NULL WHERE rating_key = 'new-f1'"
            )
        freezer.tick(60)
        _sync(show_conn, films=_NEW_FILM_ROWS)

        [row] = show_conn.execute("SELECT credited_at FROM watch_progress").fetchall()
        assert row["credited_at"] == _OLD.isoformat()

    @pytest.mark.parametrize("empty_lists", [0, 2])
    def test_a_title_hidden_from_continue_watching_stays_hidden(
        self, show_conn, freezer, empty_lists
    ):
        _sync(show_conn, films=_FILM_ROWS, seasons=_SHOW)
        _play(show_conn, "f1")
        _play(show_conn, "show-s1e1", media="show-s1", show="show")
        with show_conn:
            show_conn.executemany(
                "INSERT INTO watch_dismissed VALUES (?, ?, ?)",
                [
                    ("amy", "f1", "2026-11-25"),
                    ("amy", "show", "2026-11-26"),
                    ("bo", "show", "2026-11-27"),
                    ("amy", "new-show", "2026-11-01"),
                ],
            )
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        _sync(show_conn, films=_NEW_FILM_ROWS, seasons=_REKEYED)

        hidden = show_conn.execute(
            "SELECT * FROM watch_dismissed WHERE username = 'amy'"
        ).fetchall()
        assert sorted((r["title_key"], r["dismissed_at"]) for r in hidden) == [
            ("new-f1", "2026-11-25"),
            ("new-show", "2026-11-26"),
        ]

    @pytest.mark.parametrize("empty_lists", [0, 2])
    def test_a_title_watched_together_stays_so_under_its_new_key(
        self, show_conn, freezer, empty_lists
    ):
        _sync(show_conn, films=[*_FILM_ROWS, _show_film("f2")], seasons=_SHOW)
        _play(show_conn, "f1")
        _play(show_conn, "show-s1e1", media="show-s1", show="show")
        _play(show_conn, "show-s1e1", user="bo", media="show-s1", show="show")
        with show_conn:
            show_conn.executemany(
                "INSERT INTO watch_together VALUES (?, 1, 2, '2026-11-25')",
                [("f1",), ("show",), ("f2",)],
            )
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn, films=[_show_film("f2")])

        freezer.tick(60)
        _sync(show_conn, films=[*_NEW_FILM_ROWS, _show_film("f2")], seasons=_REKEYED)

        tied = show_conn.execute("SELECT * FROM watch_together ORDER BY title_key").fetchall()
        assert [tuple(r) for r in tied] == [
            ("f2", 1, 2, "2026-11-25"),
            ("new-f1", 1, 2, "2026-11-25"),
            ("new-show", 1, 2, "2026-11-25"),
        ]

    @pytest.mark.parametrize("episode", [{"number": 7}, {"path": "/tv/show/Season 1/x.mkv"}])
    def test_an_episode_of_another_number_or_file_does_not_take_the_progress(
        self, show_conn, freezer, episode
    ):
        _sync(show_conn, seasons=_SHOW)
        _play(show_conn, "show-s1e1", media="show-s1", show="show")
        new = _show_season("show", 1, prefix="new-")
        new["episodes"][0].update(episode)

        freezer.tick(60)
        _sync(show_conn, seasons=[new])

        assert _progress(show_conn) == {}

    @pytest.mark.parametrize("empty_lists", [0, 2])
    def test_progress_two_titles_could_take_waits_for_one(self, show_conn, freezer, empty_lists):
        _sync(show_conn, films=_FILM_ROWS, seasons=_SHOW)
        _play(show_conn, "f1")
        _play(show_conn, "show-s1e1", media="show-s1", show="show")
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        copies = [_show_season("show", 1, prefix="a-"), _show_season("show", 1, prefix="b-")]
        films = [_show_film("a", "f1"), _show_film("b", "f1")]
        freezer.tick(60)
        _sync(show_conn, films=films, seasons=copies)
        assert _progress(show_conn) == {}
        freezer.tick(60)
        _sync(show_conn, films=films[:1], seasons=copies[:1])

        assert set(_progress(show_conn)) == {("amy", "a"), ("amy", "a-show-s1e1")}

    def test_an_episode_without_a_number_takes_nothing(self, show_conn, freezer):
        old, new = _show_season("show", 1), _show_season("show", 1, prefix="new-")
        old["episodes"][0]["number"] = new["episodes"][0]["number"] = None
        _sync(show_conn, seasons=[old])
        _play(show_conn, "show-s1e1", media="show-s1", show="show")

        freezer.tick(60)
        _sync(show_conn, seasons=[new])

        assert _progress(show_conn) == {}

    def test_two_episodes_of_one_number_and_file_take_nothing(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _play(show_conn, "show-s1e1", media="show-s1", show="show")
        new = _show_season("show", 1, prefix="new-")
        new["episodes"].append({**new["episodes"][0], "key": "twin"})

        freezer.tick(60)
        _sync(show_conn, seasons=[new])

        assert _progress(show_conn) == {}

    def test_an_episode_under_a_new_key_in_the_same_season_keeps_its_place(
        self, show_conn, freezer
    ):
        _sync(show_conn, seasons=_SHOW)
        _play(show_conn, "show-s1e1", media="show-s1", show="show", position=100.0)
        _play(show_conn, "e9", media="show-s1", show="show", at=_OLD, position=200.0)
        new = _show_season("show", 1)
        new["episodes"][0]["key"] = "e9"
        new["show_rating_key"] = "new-show"

        _sync(show_conn, seasons=[new])

        assert _progress(show_conn) == {("amy", "e9"): ("show-s1", "new-show", 100.0)}

    @_RUNS
    def test_a_film_that_is_gone_leaves_continue_watching(self, show_conn, freezer, run):
        _sync(show_conn, films=[*_FILM_ROWS, _show_film("f2")])
        _play(show_conn, "f1")
        freezer.tick(60)

        run(show_conn, films=[_show_film("f2")])

        assert _progress(show_conn) == {}

    def test_a_film_mediaman_deleted_comes_back_unwatched(self, show_conn, freezer):
        _sync(show_conn, films=[*_FILM_ROWS, _show_film("f2")])
        _play(show_conn, "f1")
        freezer.tick(60)
        with show_conn:
            log_audit(show_conn, "f1", "deleted", "Deleted: f1")
        _sync(show_conn, films=[_show_film("f2")])

        _sync(show_conn, films=[_show_film("f2"), *_NEW_FILM_ROWS])

        assert _progress(show_conn) == {}

    def test_a_film_whose_path_lists_another_key_after_a_removal_keeps_its_place(
        self, show_conn, freezer
    ):
        _sync(show_conn, films=_FILM_ROWS)
        _play(show_conn, "f1")
        freezer.tick(60)
        with show_conn:
            log_audit(show_conn, "f1", "deleted", "Deleted: f1")

        _sync(show_conn, films=_NEW_FILM_ROWS)

        assert set(_progress(show_conn)) == {("amy", "new-f1")}

    def test_a_film_gone_for_months_comes_back_unwatched(self, show_conn, freezer):
        _sync(show_conn, films=[*_FILM_ROWS, _show_film("f2")])
        _play(show_conn, "f1")
        freezer.tick(60)
        _sync(show_conn, films=[_show_film("f2")])
        freezer.tick(timedelta(days=91))
        _sync(show_conn, films=[_show_film("f3")])

        _sync(show_conn, films=[_show_film("f3"), *_NEW_FILM_ROWS])

        assert _progress(show_conn) == {}

    def test_what_is_set_aside_for_a_person_goes_with_them(self, show_conn, freezer):
        _sync(show_conn, films=[*_FILM_ROWS, _show_film("f2")])
        _play(show_conn, "f1", user="bo")
        freezer.tick(60)
        _sync(show_conn, films=[_show_film("f2")])
        assert delete_user(show_conn, 2, "amy")

        assert show_conn.execute("SELECT count(*) FROM pruned_progress").fetchone()[0] == 0


_YESTERDAY = _NOW - timedelta(days=1)
_LONG_AGO = _NOW - timedelta(days=200)


def _watched_in_plex(show_conn):
    _set_watched(show_conn, "f1", _YESTERDAY)
    _set_watched(show_conn, "show-s1", _YESTERDAY)


def _played_in_mediaman(show_conn):
    _play(show_conn, "f1", at=_YESTERDAY)
    _play(show_conn, "show-s1e2", media="show-s1", show="show", at=_YESTERDAY)


class TestLastWatched:
    @_RUNS
    @pytest.mark.parametrize("watch", [_watched_in_plex, _played_in_mediaman])
    @pytest.mark.parametrize("empty_lists", [0, 1, 2])
    def test_a_title_watched_lately_is_not_scheduled_under_its_new_key(
        self, show_conn, freezer, run, watch, empty_lists
    ):
        _sync(show_conn, films=_FILM_ROWS, seasons=_SHOW)
        watch(show_conn)
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        new = {"films": _NEW_FILM_ROWS, "seasons": [_show_season("show", 1, prefix="new-")]}
        run(show_conn, **new)

        assert _watched(show_conn, "new-f1") == _YESTERDAY.isoformat()
        assert _watched(show_conn, "new-show-s1") == _YESTERDAY.isoformat()
        _scan(show_conn, **new)
        assert _scheduled(show_conn) == set()

    def test_the_same_key_listed_again_is_still_watched(self, show_conn, freezer):
        _sync(show_conn, films=_FILM_ROWS)
        _set_watched(show_conn, "f1", _YESTERDAY)
        for films in ([], []):
            freezer.tick(60)
            _sync(show_conn, films=films)

        _scan(show_conn, films=_FILM_ROWS)

        assert _scheduled(show_conn) == set()

    def test_the_same_key_listed_again_at_another_path_is_still_watched(self, show_conn, freezer):
        _sync(show_conn, films=_FILM_ROWS)
        _set_watched(show_conn, "f1", _YESTERDAY)
        for films in ([], []):
            freezer.tick(60)
            _sync(show_conn, films=films)

        _scan(show_conn, films=[_show_film("f1", "moved")])

        assert _scheduled(show_conn) == set()

    def test_the_same_key_listed_again_under_a_corrected_match_is_still_watched(
        self, show_conn, freezer
    ):
        _sync(show_conn, seasons=[_SHOW[0] | {"tmdb_id": 7}])
        _set_watched(show_conn, "show-s1", _YESTERDAY)
        for seasons in ([], []):
            freezer.tick(60)
            _sync(show_conn, seasons=seasons)

        _scan(show_conn, seasons=[_SHOW[0] | {"tmdb_id": 8}])

        assert _scheduled(show_conn) == set()

    def test_a_new_key_first_listed_beside_the_old_one_is_not_scheduled(self, show_conn):
        _sync(show_conn, films=_FILM_ROWS)
        _set_watched(show_conn, "f1", _YESTERDAY)

        _scan(show_conn, films=[*_NEW_FILM_ROWS, *_FILM_ROWS])

        assert "new-f1" not in _scheduled(show_conn)

    @pytest.mark.parametrize("known", [True, False])
    @pytest.mark.parametrize("new_first", [True, False])
    def test_a_watch_of_the_old_key_listed_beside_it_counts_whichever_is_first(
        self, show_conn, known, new_first
    ):
        films = [*_FILM_ROWS, *_NEW_FILM_ROWS]
        seasons = [*_SHOW, _show_season("show", 1, prefix="new-")]
        if known:
            _sync(show_conn, films=films, seasons=seasons)

        _scan(
            show_conn,
            films=sorted(films, key=lambda f: f["plex_rating_key"], reverse=new_first),
            seasons=sorted(seasons, key=lambda s: s["plex_rating_key"], reverse=not new_first),
            watched={"f1": _YESTERDAY, "show-s1": _YESTERDAY},
        )

        assert _scheduled(show_conn) == set()

    def test_a_watch_of_the_old_key_in_a_library_scanned_later_counts(self, show_conn):
        plex = _ShowPlex(watched={"f1": _YESTERDAY})
        listed = {"1": _NEW_FILM_ROWS, "3": _FILM_ROWS}
        plex.get_movie_items = lambda library: listed[library]

        _show_engine(show_conn, plex, library_types={"1": "movie", "3": "movie"}).run_scan()

        assert _scheduled(show_conn) == set()

    @pytest.mark.parametrize("known", [True, False])
    def test_a_key_beside_one_whose_history_failed_waits_for_it(self, show_conn, known):
        films, seasons = (
            [*_NEW_FILM_ROWS, *_FILM_ROWS],
            [_show_season("show", 1, prefix="new-"), *_SHOW],
        )
        if known:
            _sync(show_conn, films=_FILM_ROWS, seasons=_SHOW)

        _scan(show_conn, films=films, seasons=seasons, no_history=["f1", "show-s1"])
        assert _scheduled(show_conn) == set()

        _scan(show_conn, films=films, seasons=seasons)
        assert _scheduled(show_conn) == {"f1", "new-f1", "show-s1", "new-show-s1"}

    def test_a_key_beside_one_whose_history_failed_in_a_later_library_waits_for_it(self, show_conn):
        plex = _ShowPlex(no_history=["f1"])
        listed = {"1": _NEW_FILM_ROWS, "3": _FILM_ROWS}
        plex.get_movie_items = lambda library: listed[library]

        _show_engine(show_conn, plex, library_types={"1": "movie", "3": "movie"}).run_scan()

        assert _scheduled(show_conn) == set()

    def test_a_key_waits_for_one_listed_without_its_path(self, show_conn):
        _sync(show_conn, films=_FILM_ROWS)

        _scan(
            show_conn, films=[*_NEW_FILM_ROWS, _FILM_ROWS[0] | {"file_path": ""}], no_history=["f1"]
        )

        assert _scheduled(show_conn) == set()

    def test_a_history_that_failed_holds_back_no_other_path_or_season(self, show_conn):
        first = _show_season("show", 1)
        _scan(
            show_conn,
            films=[*_FILM_ROWS, _show_film("f2")],
            seasons=[first, _show_season("show", 2) | {"file_path": first["file_path"]}],
            no_history=["f1", "show-s1"],
        )

        assert _scheduled(show_conn) == {"f2", "show-s2"}

    def test_a_history_that_failed_in_an_earlier_scan_of_the_engine_holds_back_nothing(
        self, show_conn
    ):
        plex = _ShowPlex(films=[*_NEW_FILM_ROWS, *_FILM_ROWS], no_history=["f1"])
        engine = _show_engine(show_conn, plex)
        engine.run_scan()
        plex._no_history = []

        engine.run_scan()

        assert _scheduled(show_conn) == {"f1", "new-f1"}

    def test_a_watch_of_the_old_key_cancels_no_deletion_already_scheduled(self, show_conn):
        _scan(show_conn, films=[*_FILM_ROWS, *_NEW_FILM_ROWS])

        _scan(show_conn, films=[*_FILM_ROWS, *_NEW_FILM_ROWS], watched={"f1": _YESTERDAY})

        assert _scheduled(show_conn) == {"f1", "new-f1"}

    @pytest.mark.parametrize("empty_lists", [0, 2])
    def test_an_earlier_watch_never_moves_a_later_one_back(self, show_conn, freezer, empty_lists):
        _sync(show_conn, films=[*_FILM_ROWS, *_NEW_FILM_ROWS])
        _set_watched(show_conn, "f1", _LONG_AGO)
        _set_watched(show_conn, "new-f1", _YESTERDAY)
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        _sync(show_conn, films=_NEW_FILM_ROWS)

        assert _watched(show_conn, "new-f1") == _YESTERDAY.isoformat()

    def test_a_title_last_watched_long_ago_is_still_scheduled(self, show_conn, freezer):
        _sync(show_conn, films=_FILM_ROWS)
        _set_watched(show_conn, "f1", _LONG_AGO)
        freezer.tick(60)

        _scan(show_conn, films=_NEW_FILM_ROWS)

        assert _scheduled(show_conn) == {"new-f1"}

    @pytest.mark.parametrize(
        ("empty_lists", "other"),
        [
            *itertools.product(
                [0, 2],
                [
                    {"season_number": 2},
                    {"season_number": 2, "tmdb_id": 7},
                    {"file_path": "/tv/elsewhere"},
                    {"file_path": ""},
                    {"tmdb_id": 8},
                    {"tvdb_id": 8},
                ],
            ),
            (0, {"show_title": "Another"}),
        ],
    )
    def test_a_season_not_surely_the_one_watched_takes_nothing(
        self, show_conn, freezer, empty_lists, other
    ):
        old = _show_season("show", 1)
        if "file_path" in other and not other["file_path"]:
            old |= other
        old |= {key: 7 for key in other if key.endswith("_id")}
        _sync(show_conn, seasons=[old])
        _set_watched(show_conn, "show-s1", _YESTERDAY)
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        _scan(show_conn, seasons=[_show_season("show", 1, prefix="new-", files="o") | other])

        assert _scheduled(show_conn) == {"new-show-s1"}

    @pytest.mark.parametrize("empty_lists", [0, 2])
    @pytest.mark.parametrize("ids", [{}, {"tmdb_id": 8}, {"tvdb_id": 8}])
    def test_a_film_whose_match_plex_corrects_is_still_watched(
        self, show_conn, freezer, empty_lists, ids
    ):
        _sync(show_conn, films=[_FILM_ROWS[0] | dict.fromkeys(ids, 7)])
        _set_watched(show_conn, "f1", _YESTERDAY)
        for _ in range(empty_lists):
            freezer.tick(60)
            _sync(show_conn)

        freezer.tick(60)
        _scan(show_conn, films=[_NEW_FILM_ROWS[0] | ids])

        assert _scheduled(show_conn) == set()

    @pytest.mark.parametrize("other", [{"show_title": "Another"}, {"tmdb_id": 8}, {"tvdb_id": 8}])
    @pytest.mark.parametrize("files", ["same", "unknown"])
    def test_a_season_whose_files_do_not_differ_is_still_watched(
        self, show_conn, freezer, other, files
    ):
        known = {} if files == "same" else {"episodes": []}
        _sync(show_conn, seasons=[_show_season("show", 1) | dict.fromkeys(other, 7) | known])
        _set_watched(show_conn, "show-s1", _YESTERDAY)

        freezer.tick(60)
        _scan(show_conn, seasons=[_show_season("show", 1, prefix="new-") | other])

        assert _scheduled(show_conn) == set()

    def test_a_season_renamed_while_plex_did_not_list_it_is_still_watched(self, show_conn, freezer):
        _sync(show_conn, seasons=_SHOW)
        _set_watched(show_conn, "show-s1", _YESTERDAY)
        for seasons in ([], []):
            freezer.tick(60)
            _sync(show_conn, seasons=seasons)

        _scan(
            show_conn, seasons=[_show_season("show", 1, prefix="new-") | {"show_title": "Another"}]
        )

        assert _scheduled(show_conn) == set()

    @pytest.mark.parametrize(("files", "scheduled"), [("", set()), ("o", {"new-show-s1"})])
    def test_an_episode_someone_played_tells_the_files_of_a_season_that_went(
        self, show_conn, freezer, files, scheduled
    ):
        _sync(show_conn, seasons=[_show_season("show", 1) | {"tmdb_id": 7}])
        _play(show_conn, "show-s1e2", media="show-s1", show="show", at=_YESTERDAY)
        for _ in range(2):
            freezer.tick(60)
            _sync(show_conn)

        _scan(
            show_conn,
            seasons=[_show_season("show", 1, prefix="new-", files=files) | {"tmdb_id": 8}],
        )

        assert _scheduled(show_conn) == scheduled

    def test_a_show_renamed_with_its_ids_the_same_is_still_watched(self, show_conn, freezer):
        ids = {"tmdb_id": 7, "tvdb_id": 8}
        _sync(show_conn, seasons=[_show_season("show", 1) | ids])
        _set_watched(show_conn, "show-s1", _YESTERDAY)

        freezer.tick(60)
        renamed = _show_season("show", 1, prefix="new-") | ids | {"show_title": "Show (2020)"}
        _scan(show_conn, seasons=[renamed])

        assert _scheduled(show_conn) == set()

    def test_a_watch_no_setting_can_count_is_forgotten(self, show_conn, freezer):
        _sync(show_conn, films=_FILM_ROWS)
        _set_watched(show_conn, "f1", _YESTERDAY)
        for days in (1, 1, 400):
            freezer.tick(timedelta(days=days))
            _sync(show_conn, films=[_show_film(f"x{n}") for n in range(6)])
            _sync(show_conn, films=[_show_film(f"x{n}") for n in range(5)])

        assert show_conn.execute("SELECT count(*) FROM pruned_watches").fetchone()[0] == 0


def test_looking_for_an_earlier_watch_does_not_read_the_library(show_conn):
    _sync(show_conn, films=[*_FILM_ROWS, *_NEW_FILM_ROWS])
    queries = []
    show_conn.set_trace_callback(queries.append)
    carry_last_watched(show_conn, "f1")
    show_conn.set_trace_callback(None)

    plan = [
        row["detail"]
        for query in queries
        if query.startswith("SELECT")
        for row in show_conn.execute(f"EXPLAIN QUERY PLAN {query}")
    ]
    assert plan
    assert not [s for s in plan if s.startswith("SCAN") and "subquery" not in s.lower()]


def test_the_library_keeps_how_many_episodes_a_season_has(show_conn):
    _sync(
        show_conn,
        films=_FILM_ROWS,
        seasons=[
            *_SHOW,
            _show_season("empty", 1, episodes=()),
            _show_season("show", 2, episodes=(1, 2, 3)),
        ],
    )

    counts = show_conn.execute("SELECT id, episode_count FROM media_items").fetchall()
    assert {r["id"]: r["episode_count"] for r in counts} == {
        "f1": None,
        "show-s1": 2,
        "empty-s1": None,
        "show-s2": 3,
    }
