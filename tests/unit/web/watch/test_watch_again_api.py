"""/api/watch/again: where each evicted film or season asked after is on its way back, in one
request for them all, whatever else was evicted since."""

# ruff: noqa: F811 - the arr fixture shared from test_watch_catalog_api is taken as an argument

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads.space import Space
from mediaman.domain.engine.api import NO_ROOM, TitleKey
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import library_row_api
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings
from tests.unit.web.watch.test_watch_catalog_api import arr  # noqa: F401 - arr is a fixture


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
def client(app_factory, conn, arr):
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="viewer", role="viewer")
    # The engine tracks the show of TMDB id 55 under TVDB id 7.
    arr.show(55, tvdb_id=7)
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
    ("state", "step", "pct"), [("queued", "queued", None), ("downloading", "downloading", 40)]
)
def test_a_film_reads_queued_until_its_download_begins_as_downloads_says(
    client, conn, arr, state, step, pct
):
    arr.movie(42, state, pct=40)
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


def test_a_film_the_engine_has_a_file_of_is_arriving_not_ready_while_the_library_lacks_it(
    client, conn, arr, monkeypatch
):
    arr.movie(42, "in_library")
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


def test_a_show_the_engine_cannot_tie_to_a_tvdb_id_is_named_unresolved(client, conn):
    # Show 55 is tracked under TVDB id 7; show 56 is not tracked, so nothing says it is back.
    _evict(conn, "20", "Long Coast", tvdb_id=9, season=2)

    got = client.get("/api/watch/again?show=55,56&tvdb=9").json()

    assert got["unresolved"] == [56]
    assert [(t["tvdb_id"], t["season"]) for t in got["titles"]] == [(9, 2)]


@pytest.mark.parametrize("state", ["queued", "downloading"])
def test_a_season_waiting_in_the_queue_reads_queued_as_downloads_says(client, conn, arr, state):
    arr.show(55, tvdb_id=7, seasons={2: state})
    _evict(conn, "20", "Long Coast", tvdb_id=7, season=2)

    (title,) = client.get("/api/watch/again?show=55&tvdb=7").json()["titles"]

    assert title["step"] == state


@pytest.mark.parametrize(
    ("state", "step", "badge"),
    [
        ("asked", "searching", "searching"),
        ("needs_attention", "needs_attention", "needs_attention"),
        ("no_room", "waiting_for_space", "waiting_for_space"),
    ],
)
def test_an_evicted_film_says_what_holds_its_way_back_not_queued(
    client, conn, arr, monkeypatch, state, step, badge
):
    arr.movie(42, "asked" if state == "asked" else "needs_attention")
    if state == "asked":
        arr.searched(TitleKey("movie", 42), looking=True)
    if state == "no_room":
        arr.hold(arr.queue()[0].ref, NO_ROOM)
        monkeypatch.setattr(Space, "waits", lambda *_a: True)
    _evict(conn, "10", "Lantern", tmdb_id=42)
    log_audit(conn, "tmdb:42", "re_downloaded", "Re-downloaded 'Lantern'")
    conn.commit()

    (title,) = client.get("/api/watch/again?movie=42").json()["titles"]
    (card,) = client.get("/api/watch/library/library/row?type=evicted").json()["items"]

    assert (title["step"], card["download_state"]) == (step, badge)


@pytest.mark.parametrize(("running", "step"), [(True, "searching"), (False, "queued")])
def test_an_evicted_season_reads_searching_only_while_a_search_runs(
    client, conn, arr, running, step
):
    arr.show(55, tvdb_id=7, seasons={2: "asked"})
    arr.searched(TitleKey("tv", 55), 2, looking=running)
    _evict(conn, "20", "Long Coast", tvdb_id=7, season=2)

    (title,) = client.get("/api/watch/again?show=55&tvdb=7").json()["titles"]

    assert title["step"] == step
