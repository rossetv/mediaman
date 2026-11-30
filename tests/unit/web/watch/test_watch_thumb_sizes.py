"""Plex thumbnails are served at the width they are drawn, and revalidated with 304."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from mediaman.services.infra import disk_cache
from mediaman.web.auth.session_store import create_session
from mediaman.web.routes.watch import browse_api, pages
from tests.helpers.factories import insert_admin_user, insert_settings

THUMB = "/library/metadata/511/thumb/1"


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    monkeypatch.setattr(disk_cache, "sync", True)
    disk_cache.init(tmp_path)


@pytest.fixture
def asked(monkeypatch) -> list[str]:
    """The Plex picture paths asked for; each answer differs from the last."""
    paths: list[str] = []

    def fetch_image(path):
        paths.append(path)
        return f"jpeg-{len(paths)}".encode(), "image/jpeg"

    def get_item(key):
        return SimpleNamespace(rating_key=key, library_section_id="1", thumb=THUMB)

    fake = SimpleNamespace(get_item=get_item, fetch_image=fetch_image)
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: fake)
    return paths


@pytest.fixture
def client(app_factory, conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="aoife", role="viewer")
    now_playing = APIRouter()

    @now_playing.get("/api/tv/device/art/{rating_key}")
    def art(request: Request, rating_key: str):
        return browse_api.api_watch_thumb(request, rating_key, "aoife")

    app = app_factory(browse_api.router, now_playing, conn=conn)
    test_client = TestClient(app)
    test_client.cookies.set("session_token", create_session(conn, "aoife"))
    return test_client


def _width(path: str) -> str:
    parts = urlsplit(path)
    assert parts.path == "/photo/:/transcode"
    query = parse_qs(parts.query)
    assert query["url"] == [THUMB]
    return query["width"][0]


def test_a_thumbnail_asked_with_no_width_is_the_tv_card_size(client, asked):
    assert client.get("/api/watch/thumb/511").status_code == 200
    assert [_width(p) for p in asked] == ["360"]


@pytest.mark.parametrize(("w", "width"), [("80", "100"), ("300", "300"), ("9999", "600")])
def test_a_thumbnail_comes_at_the_listed_width_that_covers_the_ask(client, asked, w, width):
    assert client.get(f"/api/watch/thumb/511?w={w}").status_code == 200
    assert [_width(p) for p in asked] == [width]


def test_a_width_that_is_no_number_is_taken_as_none(client, asked):
    assert client.get("/api/watch/thumb/511?w=big").status_code == 200
    assert [_width(p) for p in asked] == ["360"]


def test_each_width_of_a_thumbnail_is_cached_on_its_own(client, asked):
    small = client.get("/api/watch/thumb/511?w=100").content
    card = client.get("/api/watch/thumb/511").content

    assert small != card
    assert client.get("/api/watch/thumb/511?w=100").content == small
    assert len(asked) == 2


def test_the_picture_of_what_plays_on_a_tv_is_full_screen(client, asked):
    assert client.get("/api/tv/device/art/511").status_code == 200
    assert [_width(p) for p in asked] == ["1920"]


def test_a_thumbnail_the_browser_holds_is_answered_304(client, asked):
    first = client.get("/api/watch/thumb/511")
    etag = first.headers["etag"]

    again = client.get("/api/watch/thumb/511", headers={"If-None-Match": etag})

    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["etag"] == etag
    assert again.headers["cache-control"] == first.headers["cache-control"]


def test_a_thumbnail_with_another_etag_is_sent_whole(client, asked):
    client.get("/api/watch/thumb/511")

    again = client.get("/api/watch/thumb/511", headers={"If-None-Match": '"other"'})

    assert (again.status_code, again.content) == (200, b"jpeg-1")
