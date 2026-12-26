"""GET /api/downloads at the door: who may read it, what only an admin's answer carries, and
whether a title's page is told it is coming soon."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads.strip import Answer, Strip
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import NO_ROOM, Release, TitleKey
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.downloads_strip import SMALL_DRAWN_WIDTH, sized_poster
from tests.helpers.factories import insert_admin_user
from tests.helpers.fake_engine import FakeEngine


@pytest.fixture
def client(app_factory, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [FakeEngine(now=now_utc())])
    for name, role in (("alex", "admin"), ("sam", "viewer")):
        insert_admin_user(conn, username=name, role=role)
    app = app_factory(downloads_router, conn=conn)

    def signed_in(me: str | None) -> TestClient:
        made = TestClient(app)
        if me:
            made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, me))
        return made

    return signed_in


def test_the_list_needs_a_session(client):
    assert client(None).get("/api/downloads").status_code == 401


@pytest.mark.parametrize(("me", "admin"), [("alex", True), ("sam", False)])
def test_only_an_admin_is_told_the_speed(client, me, admin):
    body = client(me).get("/api/downloads").json()

    assert (body["ok"], body["admin"], body["outage"], body["items"]) == (True, admin, None, [])
    assert ("rate" in body) is admin


def test_a_title_waiting_for_room_can_only_be_stopped(client, monkeypatch):
    engine = FakeEngine(now=now_utc())
    film = TitleKey("movie", 501)
    engine.know_movie(film.tmdb_id, "Ember Coast", year=2025)
    engine.add_title(film)
    release = Release(film, "held", 1, "Indexer A", "held", "WEBDL-1080p", 4096, 1)
    engine.offer(release)
    engine.hold(engine.grab(release), NO_ROOM)
    monkeypatch.setattr(current, "_published", [engine])
    forget_built()

    (item,) = client("alex").get("/api/downloads").json()["items"]
    forget_built()

    assert item["stuck"] == "room"
    assert item["can"] == ["stop"]


def test_a_title_s_page_is_told_whether_it_is_coming_soon_whoever_asked_for_it(client):
    sam = client("sam")
    answer = Answer(Strip(coming=(("movie", 9),)), 0.0)
    with (
        patch("mediaman.web.routes.downloads.current", return_value=answer),
        patch("mediaman.web.routes.downloads.titles.answer") as listed,
    ):
        told = sam.get("/api/downloads?soon=tmdb-movie-9&soon=movie-4").json()
        other = sam.get("/api/downloads?soon=tmdb-movie-8").json()
        other_kind = sam.get("/api/downloads?soon=tmdb-tv-9").json()

    # of the title alone, and the list is not read for it
    assert (told, other, other_kind) == ({"soon": True}, {"soon": False}, {"soon": False})
    listed.assert_not_called()


def test_the_shelf_s_posters_are_asked_wide_enough_to_be_sharp():
    # Three across on a 430 px phone, at twice the pixels.
    widest = 126 * 2
    library = sized_poster("/api/poster/900", SMALL_DRAWN_WIDTH)
    assert int(library.rsplit("=", 1)[1]) >= widest
    assert "/w342/" in sized_poster("/api/watch/img/tmdb/w342/a.jpg", SMALL_DRAWN_WIDTH)
