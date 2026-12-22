"""GET /api/downloads at the door: who may read it, what only an admin's answer carries, and
whether a title's page is told it is coming soon."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads.strip import Answer, Strip
from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router
from tests.helpers.factories import insert_admin_user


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
