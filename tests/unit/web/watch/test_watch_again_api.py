"""/api/watch/again: where each evicted film or season asked after is on its way back, in one
request for them all, whatever else was evicted since."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.acquisition.state import build_radarr_cache, build_sonarr_cache
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library.catalog import _arr
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import library_row_api
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings


def _evict(conn, key, title, *, tmdb_id=None, tvdb_id=None, season=None, action="evicted") -> None:
    audit_id = log_audit(conn, key, action, "for:Quiet Engines", space_bytes=14 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie" if season is None else "tv_season",
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season,
        title=title,
    )
    conn.commit()


@pytest.fixture
def client(app_factory, conn, monkeypatch):
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="viewer", role="viewer")
    caches = {**build_radarr_cache(None), **build_sonarr_cache(None)}
    # Sonarr holds the show of TMDB id 55 under TVDB id 7.
    caches["sonarr_series"] = {55: {"tvdbId": 7, "seasons": []}}
    view = _arr.ArrView(caches)
    monkeypatch.setattr(library_row_api.catalog, "arr_view", lambda *_a, **_k: view)
    app = app_factory(library_row_api.router, conn=conn)
    c = TestClient(app)
    c.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "viewer"))
    return c


def test_only_the_titles_asked_after_are_answered_and_one_the_library_holds_is_not(client, conn):
    _evict(conn, "10", "Lantern", tmdb_id=42)
    _evict(conn, "11", "Windward", tmdb_id=43)
    _evict(conn, "12", "Not Asked", tmdb_id=44)
    insert_media_item(conn, id="99", plex_rating_key="99", title="Windward")
    conn.execute("UPDATE media_items SET tmdb_id = 43 WHERE id = '99'")
    conn.commit()

    got = client.get("/api/watch/again?movie=42,43").json()

    assert got["titles"] == [
        {"tmdb_id": 42, "tvdb_id": None, "season": None, "step": "evicted", "pct": None}
    ]


def test_a_season_removed_under_its_show_s_tvdb_id_is_found_by_the_show_s_tmdb_id(client, conn):
    _evict(conn, "20", "Long Coast", tvdb_id=7, season=2)
    _evict(conn, "21", "Long Coast", tvdb_id=7, season=3)

    by_show = client.get("/api/watch/again?show=55").json()["titles"]
    by_tvdb = client.get("/api/watch/again?tvdb=7").json()["titles"]

    assert sorted((t["tmdb_id"], t["tvdb_id"], t["season"]) for t in by_show) == [
        (55, 7, 2),
        (55, 7, 3),
    ]
    assert sorted(t["season"] for t in by_tvdb) == [2, 3]


@pytest.mark.parametrize(
    "query",
    [
        "movie=abc",
        "show=-1",
        "tvdb=1,,2",
        "movie=" + ",".join(["1"] * 201),
        "movie=" + "9" * 5000,
        "movie=" + "9" * 19,
    ],
)
def test_ids_that_are_not_a_short_list_of_whole_numbers_are_refused(client, query):
    assert client.get("/api/watch/again?" + query).status_code == 400


def test_nothing_asked_after_answers_nothing(client):
    assert client.get("/api/watch/again").json()["titles"] == []


@pytest.mark.parametrize(
    ("status", "left", "step", "pct"),
    [("queued", 100, "queued", None), ("downloading", 60, "downloading", 40)],
)
def test_a_film_reads_queued_until_its_download_begins_as_downloads_says(
    client, conn, monkeypatch, status, left, step, pct
):
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": 42, "monitored": True, "hasFile": False}]
    radarr.get_queue.return_value = [
        {"movie": {"tmdbId": 42}, "size": 100, "sizeleft": left, "status": status}
    ]
    view = _arr.ArrView({**build_radarr_cache(radarr), **build_sonarr_cache(None)})
    monkeypatch.setattr(library_row_api.catalog, "arr_view", lambda *_a, **_k: view)
    _evict(conn, "10", "Lantern", tmdb_id=42)

    (title,) = client.get("/api/watch/again?movie=42").json()["titles"]

    assert (title["step"], title["pct"]) == (step, pct)


def test_a_title_an_admin_deleted_since_its_eviction_reads_gone_not_back(client, conn):
    _evict(conn, "10", "Lantern", tmdb_id=42)
    _evict(conn, "10", "Lantern", tmdb_id=42, action="deleted")
    _evict(conn, "20", "Long Coast", tvdb_id=7, season=2)
    _evict(conn, "20", "Long Coast", tvdb_id=7, season=2, action="deleted")

    got = client.get("/api/watch/again?movie=42&show=55").json()["titles"]

    assert sorted((t["tmdb_id"], t["season"], t["step"]) for t in got) == [
        (42, None, "gone"),
        (55, 2, "gone"),
    ]


def test_a_title_an_admin_deleted_and_never_evicted_is_not_named(client, conn):
    _evict(conn, "10", "Lantern", tmdb_id=42, action="deleted")

    assert client.get("/api/watch/again?movie=42").json()["titles"] == []


def test_a_film_radarr_has_a_file_of_is_arriving_not_ready_while_the_library_lacks_it(
    client, conn, monkeypatch
):
    radarr = MagicMock()
    radarr.get_movies.return_value = [{"tmdbId": 42, "monitored": True, "hasFile": True}]
    radarr.get_queue.return_value = []
    view = _arr.ArrView({**build_radarr_cache(radarr), **build_sonarr_cache(None)})
    monkeypatch.setattr(library_row_api.catalog, "arr_view", lambda *_a, **_k: view)
    ahead = MagicMock()
    monkeypatch.setattr(library_row_api, "bring_library_sync_forward", ahead)
    _evict(conn, "10", "Lantern", tmdb_id=42)

    (title,) = client.get("/api/watch/again?movie=42").json()["titles"]

    assert title["step"] == "arriving"
    ahead.assert_called_once()


def test_a_title_not_arriving_does_not_bring_the_library_sync_forward(client, conn, monkeypatch):
    ahead = MagicMock()
    monkeypatch.setattr(library_row_api, "bring_library_sync_forward", ahead)
    _evict(conn, "10", "Lantern", tmdb_id=42)

    client.get("/api/watch/again?movie=42")

    ahead.assert_not_called()


def test_a_show_sonarr_s_cache_cannot_tie_to_a_tvdb_id_is_named_unresolved(client, conn):
    # Show 55 maps to TVDB id 7 in the cache; show 56 is not in it, so nothing says it is back.
    _evict(conn, "20", "Long Coast", tvdb_id=9, season=2)

    got = client.get("/api/watch/again?show=55,56&tvdb=9").json()

    assert got["unresolved"] == [56]
    assert [(t["tvdb_id"], t["season"]) for t in got["titles"]] == [(9, 2)]


@pytest.mark.parametrize(("held", "step"), [("queued", "queued"), ("downloading", "downloading")])
def test_a_season_waiting_in_sonarr_s_queue_reads_queued_as_downloads_says(
    client, conn, monkeypatch, held, step
):
    series = {
        55: {
            "id": 3,
            "tvdbId": 7,
            "monitored": True,
            "seasons": [{"seasonNumber": 2, "monitored": True, "statistics": {"episodeCount": 8}}],
        }
    }
    caches = {**build_radarr_cache(None), **build_sonarr_cache(None), "sonarr_series": series}
    view = _arr.ArrView(caches, season_queue={(3, 2): held})
    monkeypatch.setattr(library_row_api.catalog, "arr_view", lambda *_a, **_k: view)
    _evict(conn, "20", "Long Coast", tvdb_id=7, season=2)

    (title,) = client.get("/api/watch/again?show=55&tvdb=7").json()["titles"]

    assert title["step"] == step
