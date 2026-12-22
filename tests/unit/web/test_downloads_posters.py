"""The posters of downloads: TMDB's come through mediaman, and no other service's."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime
from unittest.mock import patch

from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings

_TMDB = "https://image.tmdb.org/t/p/original"
_THETVDB = "https://artworks.thetvdb.com/banners/posters/1.jpg"


def _item(poster_url: str) -> dict[str, object]:
    return {
        "id": f"radarr:{poster_url[-8:]}",
        "title": "Ember Coast",
        "media_type": "movie",
        "poster_url": poster_url,
        "state": "downloading",
        "state_label": "Downloading",
        "progress": 10,
        "abandon_visible": False,
        "stuck_seasons": [],
        "release_label": "",
    }


_PAYLOAD = {
    "hero": _item(f"{_TMDB}/hero.jpg"),
    "queue": [_item(f"{_TMDB}/row.jpg"), _item(_THETVDB), _item("")],
    "upcoming": [_item(f"{_TMDB}/soon.jpg")],
    "recent": [_item(f"{_TMDB}/done.jpg")],
    "subtitle": "",
    "unreachable": [],
    "refused": [],
    "outage": "",
    "downloads_set_up": {"movies": True, "shows": True},
}


def test_tmdb_posters_are_loaded_through_mediaman_and_no_other_address_is_passed_on(
    app_factory, conn
):
    insert_admin_user(conn, username="person")
    app = app_factory(downloads_router, conn=conn)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "person"))
    built = deepcopy(_PAYLOAD)
    with patch("mediaman.web.routes.downloads.build_downloads_response", return_value=built):
        answer = client.get("/api/downloads")
    api, said = answer.json(), answer.text

    proxy = "/api/watch/img/tmdb/w342"
    assert api["hero"]["poster_url"] == f"{proxy}/hero.jpg"
    assert [i["poster_url"] for i in api["queue"]] == [f"{proxy}/row.jpg", "", ""]
    assert "thetvdb" not in said
    assert api["upcoming"][0]["poster_url"] == f"{proxy}/soon.jpg"
    assert api["recent"][0]["poster_url"] == f"{proxy}/done.jpg"
    assert "image.tmdb.org" not in said
    assert said.count(f'"{proxy}/') == 4
    # what completion detection goes on to store is untouched
    assert built == _PAYLOAD


def test_the_downloads_api_tells_what_is_ready_of_a_recent_show(app_factory, conn):
    insert_admin_user(conn, username="person")
    app = app_factory(downloads_router, conn=conn)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "person"))
    recent = [{**_item(""), "readiness": ready} for ready in ("part", "unknown", "ready")]
    built = {**deepcopy(_PAYLOAD), "recent": recent}
    with (
        patch("mediaman.web.routes.downloads.build_downloads_response", return_value=built),
        patch("mediaman.web.routes.downloads._in_library", return_value=True),
    ):
        recent = client.get("/api/downloads").json()["recent"]

    assert [item["readiness"] for item in recent] == ["part", "unknown", "ready"]


def test_a_show_the_library_holds_under_another_name_has_the_library_s_poster(
    app_factory, conn, monkeypatch
):
    engine = FakeEngine(now=datetime(2026, 12, 1, tzinfo=UTC))
    engine.know_show(502, "Salt Road", tvdb_id=9502, seasons={0: [date(2026, 1, 1)]})
    engine.add_title(TitleKey("tv", 502), frozenset({0}))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    insert_settings(conn, plex_libraries='["1"]')
    insert_media_item(
        conn,
        id="s1",
        title="Season 1",
        show_title="The Salt Road Chronicles",
        media_type="tv_season",
        season_number=1,
        show_rating_key="77",
        plex_library_id=1,
    )
    conn.execute("UPDATE media_items SET tvdb_id = 9502 WHERE id = 's1'")
    conn.commit()
    insert_admin_user(conn, username="person")
    client = TestClient(app_factory(downloads_router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "person"))
    searched = {**_item(""), "title": "Salt Road", "media_type": "series", "tmdb_id": 502}
    built = {**deepcopy(_PAYLOAD), "hero": None, "queue": [searched], "upcoming": [], "recent": []}

    with patch("mediaman.web.routes.downloads.build_downloads_response", return_value=built):
        (row,) = client.get("/api/downloads").json()["queue"]

    assert row["poster_url"].startswith("/api/poster/77?")
