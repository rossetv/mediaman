"""A show's title: Plex is read once for each thing it is asked, and while TMDB is asked."""

from __future__ import annotations

import threading
from concurrent.futures import wait

import pytest
import requests
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import titles
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import catalog_api, pages, title_now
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
        #: Paths that are answered only once all of one set have been asked.
        self.together: list[dict[str, threading.Barrier]] = []
        self.silent = False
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
        if self.silent:
            raise requests.ReadTimeout("no answer")
        for paths in self.together:
            if path in paths:
                paths[path].wait()
        return _Resp(f"<MediaContainer>{self.routes[path]}</MediaContainer>")

    def meet(self, *paths: str) -> None:
        """Have none of *paths* answered before each was asked: one after the other, they fail."""
        self.together.append(dict.fromkeys(paths, threading.Barrier(len(paths), timeout=3)))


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

    def get_show(key, **how):
        meet.wait()
        return read(key, **how)

    def details(_client, _kind, _tmdb_id):
        meet.wait()
        raise catalog.TmdbUnavailable

    monkeypatch.setattr(plex, "get_show", get_show)
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: object())
    monkeypatch.setattr(catalog_api, "_show_tmdb_id", lambda *_a: 7)
    monkeypatch.setattr(catalog, "details", details)

    body = title("/api/watch/title/show-500").json()

    assert [s["number"] for s in body["seasons"]] == [1, 2]


# --- the reads of one load ---------------------------------------------------------------------

SHOW, SEASONS = "/library/metadata/500", "/library/metadata/500/children"
FIRST, LAST = "/library/metadata/501/children", "/library/metadata/502/children"
PLAYED = "/library/metadata/511"


@pytest.fixture
def halfway(app_factory, conn, library, plex_http):  # noqa: F811
    """A person partway through the first of two seasons, and the show's title as they open it."""
    plex_http.routes[PLAYED] = _episode("511", 1, 1)
    _play(conn, "aoife", "511", position=900, duration=3000, item="501", show="500")
    client = TestClient(app_factory(catalog_api.router, title_now.router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))
    return client


def test_what_does_not_wait_for_another_read_is_read_beside_it(halfway, plex_http):
    plex_http.meet(SEASONS, PLAYED)
    plex_http.meet(FIRST, LAST)

    body = halfway.get("/api/watch/title/show-500").json()

    assert body["play"]["label"].startswith("Resume S1")
    assert [e["key"] for e in body["episodes"]] == ["511", "512"]
    assert (body["year"], body["year_end"]) == (2021, 2022)
    # Nothing is read twice, nor that was not read before.
    assert sorted(plex_http.paths) == sorted([SHOW, SEASONS, PLAYED, FIRST, LAST])


def test_a_plex_that_gives_no_answer_is_asked_once(halfway, plex_http):
    plex_http.silent = True

    body = halfway.get("/api/watch/title/show-500").json()

    assert body["plex_error"] == "unreachable" and plex_http.paths == [SHOW]


def test_a_title_opens_though_other_reads_hold_every_thread(halfway, plex_http):
    go = threading.Event()
    held = [pages._EPISODE_READS.submit(go.wait, 20) for _ in range(20)]
    try:
        body = halfway.get("/api/watch/title/show-500").json()
        assert not any(read.done() for read in held)
    finally:
        go.set()
        wait(held)

    assert body["play"]["label"].startswith("Resume S1") and len(plex_http.paths) == 5


def test_how_the_title_stands_is_told_while_plex_is_read(halfway, plex_http, monkeypatch):
    met = threading.Barrier(2, timeout=3)
    plex_http.together.append({SHOW: met})
    build = title_now.build

    def beside(*args):
        met.wait()
        return build(*args)

    monkeypatch.setattr(title_now, "build", beside)

    body = halfway.get("/api/watch/title/show-500").json()

    assert "plex_error" not in body or body["plex_error"] is None
    assert body["now"]["library_ref"] == "show-500"


def test_what_a_page_asks_as_it_opens_is_not_read_of_plex_again(halfway, plex_http):
    halfway.get("/api/watch/title/show-500")
    plex_http.paths.clear()

    first = halfway.get("/api/watch/title/show-500/season/1").json()
    words = halfway.get("/api/watch/title/show-500/season/1?words=1").json()

    assert [e["key"] for e in first["episodes"]] == [e["key"] for e in words["episodes"]]
    assert first["key"] == "501" and plex_http.paths == []


@pytest.mark.parametrize("change", ["a press", "time"])
def test_a_season_is_read_anew_once_something_may_have_changed(
    halfway, plex_http, monkeypatch, change
):
    halfway.get("/api/watch/title/show-500")
    plex_http.paths.clear()
    if change == "a press":
        titles.forget_built()
    else:
        monkeypatch.setattr(catalog_api, "_JUST_READ_S", 0.0)

    halfway.get("/api/watch/title/show-500/season/1")

    assert FIRST in plex_http.paths


def test_another_season_is_read_without_the_last_one(halfway, plex_http):
    halfway.get("/api/watch/title/show-500/season/1")

    assert plex_http.paths == [SHOW, SEASONS, FIRST]
