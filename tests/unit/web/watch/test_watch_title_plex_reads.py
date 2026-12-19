"""A show's title: Plex is read once for each thing it is asked, and while TMDB is asked."""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import catalog_api, pages
from tests.unit.web.watch.test_watch_pages import (  # noqa: F401
    NOW,
    _play,
    library,
    plex,
    title,
)

BASE = "http://plex.invalid:32400"


class _Resp:
    def __init__(self, body: str) -> None:
        self.content = body.encode()
        self.headers = {"Content-Type": "text/xml"}

    def close(self) -> None:
        pass


def _episode(key: str, index: int, season: int) -> str:
    return (
        f'<Video ratingKey="{key}" type="episode" title="Episode {key}" index="{index}" '
        f'parentIndex="{season}" parentRatingKey="50{season}" grandparentRatingKey="500" '
        f'duration="3000000" originallyAvailableAt="202{season}-01-0{index}"/>'
    )


class _CountingPlex:
    """Plex's HTTP answers for show 500 (seasons 501 and 502), counting every read."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.routes = {
            "/library/metadata/500": '<Directory ratingKey="500" type="show" title="The Long Coast" '
            'year="2021" librarySectionID="1"/>',
            "/library/metadata/500/children": '<Directory ratingKey="501" type="season" index="1"/>'
            '<Directory ratingKey="502" type="season" index="2"/>',
            "/library/metadata/501/children": _episode("511", 1, 1) + _episode("512", 2, 1),
            "/library/metadata/502/children": _episode("521", 1, 2) + _episode("522", 2, 2),
            "/library/metadata/521": _episode("521", 1, 2).replace(
                'type="episode"', 'type="episode" librarySectionID="1"'
            ),
        }

    def get(self, url: str, **_options: object) -> _Resp:
        path = url.removeprefix(BASE)
        self.paths.append(path)
        return _Resp(f"<MediaContainer>{self.routes[path]}</MediaContainer>")


@pytest.fixture
def plex_http(monkeypatch):
    http = _CountingPlex()
    monkeypatch.setattr(
        pages, "PlexWatch", lambda url, token, **_k: PlexWatch(url, token, http=http)
    )
    return http


def test_a_show_reads_the_season_it_opens_on_once(app_factory, conn, library, plex_http):  # noqa: F811
    _play(conn, "aoife", "521", position=3000, duration=3000, item="502", show="500")
    app = app_factory(catalog_api.router, conn=conn)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))

    body = client.get("/api/watch/title/show-500").json()

    assert body["play"]["href"].startswith("/watch/play/522")
    assert plex_http.paths.count("/library/metadata/502/children") == 1
    assert len(plex_http.paths) == 4


def test_the_last_seasons_tab_reads_its_episodes_once(app_factory, conn, library, plex_http):  # noqa: F811
    app = app_factory(catalog_api.router, conn=conn)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))

    body = client.get("/api/watch/title/show-500/season/2").json()

    assert [e["key"] for e in body["episodes"]] == ["521", "522"]
    assert plex_http.paths.count("/library/metadata/502/children") == 1


def test_plex_and_tmdb_are_asked_at_the_same_time(title, plex, monkeypatch):  # noqa: F811
    # Each waits for the other: asked one after the other, the wait runs out.
    meet = threading.Barrier(2, timeout=3)
    read = plex.get_show

    def get_show(key):
        meet.wait()
        return read(key)

    def details(_client, _kind, _tmdb_id):
        meet.wait()
        raise catalog.TmdbUnavailable

    monkeypatch.setattr(plex, "get_show", get_show)
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: object())
    monkeypatch.setattr(catalog_api, "_show_tmdb_id", lambda *_a: 7)
    monkeypatch.setattr(catalog, "details", details)

    body = title("/api/watch/title/show-500").json()

    assert [s["number"] for s in body["seasons"]] == [1, 2]
