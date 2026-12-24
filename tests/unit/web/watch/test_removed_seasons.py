"""A season mediaman removed is not offered to play while Plex still lists it, and Plex is
asked to scan the folder it was in."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.library import plex_paths
from mediaman.domain.library.scanner.repository import scheduled_actions
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import asked, delete_intents, library_api
from mediaman.web.routes.watch import catalog_api, pages, title_preview_api
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.watch.test_watch_pages import FakePlex

#: Before the removals below, which are logged now.
LONG_AGO = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def plex(monkeypatch):
    """Plex before it has scanned: it lists both seasons whatever was removed."""
    fake = FakePlex()
    fake.add_show("500", "Glass Coast", {1: ("501", ["511", "512"]), 2: ("502", ["521"])})
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: fake)
    monkeypatch.setattr(pages, "_next_episode_cache", {})
    return fake


def _season(conn, key: str, number: int, added_at: str = LONG_AGO) -> None:
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=f"Season {number}",
        show_title="Glass Coast",
        media_type="tv_season",
        season_number=number,
        show_rating_key="500",
        added_at=added_at,
        file_path=f"/media/tv/Glass Coast/Season {number}",
    )
    conn.execute("UPDATE media_items SET tvdb_id = 5500, tmdb_id = 55 WHERE id = ?", (key,))
    conn.commit()


@pytest.fixture
def library(conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    insert_settings(conn, plex_libraries='["1"]')
    _season(conn, "501", 1)
    _season(conn, "502", 2)
    return conn


@pytest.fixture
def viewer(app_factory, library, plex):
    insert_admin_user(library, username="aoife", role="viewer")
    app = app_factory(catalog_api.router, title_preview_api.router, conn=library)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(library, "aoife"))
    return client


def _delete_by_hand(conn: sqlite3.Connection, key: str) -> None:
    snapshot = library_api.snapshot_media_for_delete(conn, key)
    intent = delete_intents._record_delete_intent(conn, key, "engine", key)
    library_api.finalise_delete_in_tx(
        conn, snapshot, media_id=key, intent_id=intent, audit_detail="Deleted", actor="admin"
    )


def _evict(conn: sqlite3.Connection, key: str) -> None:
    """As an eviction is booked: the library row stays until the next scan."""
    audit_id = log_audit(conn, key, "evicted", "for:Quiet Engines")
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=55,
        tvdb_id=5500,
        season_number=1,
        title="Glass Coast",
    )
    conn.commit()


def _offered(viewer) -> tuple[str, list[int]]:
    title = viewer.get("/api/watch/title/show-500").json()
    return title["play"]["label"], [s["number"] for s in title["seasons"]]


@pytest.mark.parametrize("remove", [_delete_by_hand, _evict], ids=["by a person", "evicted"])
def test_a_removed_season_is_not_offered_though_plex_still_lists_it(viewer, library, remove):
    remove(library, "501")

    assert _offered(viewer) == ("Play S2 · E1", [2])
    assert viewer.get("/api/watch/title/show-500/season/1").status_code == 404
    preview = viewer.get("/api/watch/preview/show-500").json()
    assert preview["play"]["label"] == "Play S2 · E1"


def test_a_place_left_in_a_removed_season_goes_on_to_the_next_one_kept(viewer, library):
    _evict(library, "501")
    library.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, show_rating_key,"
        " position_s, duration_s, watched, updated_at)"
        " VALUES ('aoife', '512', '501', '500', 900, 3000, 0, ?)",
        (datetime.now(UTC).isoformat(),),
    )
    library.commit()

    assert _offered(viewer)[0] == "Play S2 · E1"


def test_the_preview_does_not_resume_a_place_in_a_removed_season(viewer, library):
    _evict(library, "501")
    library.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, show_rating_key,"
        " position_s, duration_s, watched, updated_at)"
        " VALUES ('aoife', '512', '501', '500', 900, 3000, 0, ?)",
        (datetime.now(UTC).isoformat(),),
    )
    library.commit()

    play = viewer.get("/api/watch/preview/show-500").json()["play"]

    assert play["label"] == "Play S2 · E1"


def _keep(conn: sqlite3.Connection) -> None:
    """Part of it went before it was kept: the rest is on the disk still."""
    insert_scheduled_action(conn, media_item_id="501", action="protected_forever")


def _scanned_again(conn: sqlite3.Connection) -> None:
    """Put back by hand, Plex keeping the same item and date: a scan finds its files."""
    conn.execute("UPDATE media_items SET last_scanned_at = '2999-01-01' WHERE id = '501'")


@pytest.mark.parametrize("still_there", [_keep, _scanned_again])
def test_an_evicted_season_mediaman_knows_has_files_is_offered(viewer, library, still_there):
    _evict(library, "501")

    still_there(library)
    library.commit()

    assert _offered(viewer) == ("Play S1 · E1", [1, 2])
    library.execute(
        "UPDATE media_items SET episode_keys = json_array(json_object('number', 1, 'key', id))"
    )
    assert [key for _, _, key in asked.listed_episodes(library, ["500"])["500"]] == ["501", "502"]


@pytest.mark.parametrize(
    ("remove", "added_at"),
    [
        # Plex may keep the date a file first came.
        (_delete_by_hand, LONG_AGO),
        (_evict, "2999-01-01T00:00:00+00:00"),
    ],
    ids=["by a person", "evicted"],
)
def test_a_season_a_scan_lists_again_plays(viewer, library, remove, added_at):
    remove(library, "501")
    library.execute("DELETE FROM media_items WHERE id = '501'")

    _season(library, "501", 1, added_at=added_at)

    assert _offered(viewer) == ("Play S1 · E1", [1, 2])


def test_a_season_the_engine_has_one_file_of_plays_before_any_scan(viewer, library, monkeypatch):
    engine = FakeEngine(now=datetime.now(UTC))
    engine.know_show(55, "Glass Coast", tvdb_id=5500, seasons={1: [datetime.now(UTC).date()]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    key = TitleKey("tv", 55)
    engine.add_title(key)
    _evict(library, "501")
    assert _offered(viewer)[0] == "Play S2 · E1"

    release = Release(
        key, "g1", 1, "Indexer A", "g1", "WEBDL-1080p", 100, 1, episodes=(EpisodeRef(1, 1),)
    )
    engine.offer(release)
    engine.finish(engine.grab(release))

    assert _offered(viewer) == ("Play S1 · E1", [1, 2])


def test_the_cards_list_no_episode_of_an_evicted_season(library):
    _season(library, "503", 3)
    library.execute(
        "UPDATE media_items SET episode_keys = json_array(json_object('number', 1, 'key', id))"
    )
    _evict(library, "501")

    assert [key for _, _, key in asked.listed_episodes(library, ["500"])["500"]] == ["502", "503"]


def _planned(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT folder FROM engine_plex_scans ORDER BY id")]


def test_a_delete_asks_plex_to_scan_the_folder_without_asking_plex(library, plex):
    plex.error = AssertionError("Plex was asked during the delete")

    _delete_by_hand(library, "501")

    assert _planned(library) == ["/media/tv/Glass Coast/Season 1"]


def test_an_eviction_asks_plex_to_scan_the_folders_its_files_were_in(library):
    film = scheduled_actions.DeletionRow(
        id=1,
        media_item_id="100",
        action="scheduled_deletion",
        file_path="/media/films/Brightwater (2019)/Brightwater.mkv",
        file_size_bytes=1,
        title="Brightwater",
        plex_rating_key="100",
        season_number=None,
        media_type="movie",
    )

    with library:
        scheduled_actions.book_deletion(library, film, "Deleted", 1)

    assert _planned(library) == ["/media/films/Brightwater (2019)"]


def test_a_delete_cut_short_and_confirmed_later_asks_for_the_scan_too(library, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    engine = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    monkeypatch.setattr(current, "_published", [engine])
    delete_intents._record_delete_intent(library, "501", "plex", "501")

    delete_intents.reconcile_pending_delete_intents(library, lambda _intent: True)

    assert _planned(library) == ["/media/tv/Glass Coast/Season 1"]


@pytest.mark.parametrize(
    ("there", "asked_for"),
    [("Glass Coast", "Glass Coast"), ("", "Glass Coast/Season 1")],
    ids=["the show's folder is left", "only the library's is left"],
)
def test_the_scan_of_a_folder_that_is_gone_is_asked_of_the_nearest_one_left(
    library, tmp_path, there, asked_for
):
    root = tmp_path / "tv"
    (root / there).mkdir(parents=True, exist_ok=True)
    insert_settings(library, disk_thresholds=json.dumps({"1": {"path": str(root)}}))
    files = json.dumps([{"path": f"{root}/Glass Coast/Season 1/E01.mkv", "size": 1}])
    library.execute("UPDATE media_items SET tracked_files = ? WHERE id = '501'", (files,))
    library.commit()

    _delete_by_hand(library, "501")

    assert _planned(library) == [f"{root}/{asked_for}"]


def test_a_delete_goes_through_when_the_scan_cannot_be_planned(library, monkeypatch):
    def broken(self, path):
        raise sqlite3.OperationalError("no such table")

    monkeypatch.setattr(plex_paths.ToPlex, "map", broken)

    _delete_by_hand(library, "501")

    assert library.execute("SELECT 1 FROM media_items WHERE id = '501'").fetchone() is None
