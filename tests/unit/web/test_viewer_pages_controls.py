"""Downloads: a viewer is told nothing of the admin-only controls (Abandon) and Watch does not
load the script that calls an admin-only endpoint; an admin is told them all."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import mediaman
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import requested, strip
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.watch.pages import router as watch_router
from tests.helpers.factories import insert_admin_user

_WEB = Path(mediaman.__file__).parent / "web"

_SEARCHING = {
    "id": "radarr:1",
    "title": "Stuck Movie",
    "media_type": "movie",
    "state": "searching",
    "state_label": "Searching",
    "progress": 0,
    "abandon_visible": True,
    "stuck_seasons": [],
    "tmdb_id": 603,
    "queued_since": "2020-02-02T10:00:00+00:00",
}
_UPCOMING = {
    "id": "upcoming:9",
    "title": "Soon Show",
    "media_type": "tv",
    "release_label": "Soon",
    "state": "upcoming",
    "abandon_visible": False,
    "tmdb_id": 9,
}


def _payload(*_args):
    return {
        "hero": dict(_SEARCHING),
        "queue": [dict(_SEARCHING, id="radarr:2", title="Queued Movie")],
        "upcoming": [dict(_UPCOMING)],
        "recent": [],
        "subtitle": "",
        "unreachable": [],
        "outage": "",
    }


@pytest.fixture
def make_client(app_factory, conn):
    """A client logged in as a user of the given role, against the real templates."""

    def _make(router, role, *, again=False):
        if not again:
            insert_admin_user(conn, username="person", role=role)
            # A viewer is told of their own downloads alone: these are theirs.
            for kind, tmdb_id in (("movie", 603), ("tv", 9)):
                requested.record(conn, "person", kind, tmdb_id, datetime(2026, 11, 30, tzinfo=UTC))
        app = app_factory(router, conn=conn)
        app.mount("/static", StaticFiles(directory=str(_WEB / "static")), name="static")
        app.state.templates = Jinja2Templates(directory=str(_WEB / "templates"))

        @app.middleware("http")
        async def _role(request, call_next):
            request.state.user_role = role  # as the real app's middleware sets it for the nav
            return await call_next(request)

        client = TestClient(app, raise_server_exceptions=True)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "person"))
        return client

    return _make


def _get_downloads(client):
    with patch("mediaman.web.routes.downloads.build_downloads_response", side_effect=_payload):
        return client.get("/api/downloads")


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_downloads_abandon_is_offered_by_the_api_and_on_watch_to_an_admin_alone(make_client, role):
    api = _get_downloads(make_client(downloads_router, role))
    watch = make_client(watch_router, role, again=True).get("/")
    shown = role == "admin"

    body = api.json()
    assert body["hero"]["abandon_visible"] is shown
    assert body["queue"][0]["abandon_visible"] is shown
    assert watch.status_code == 200
    assert ('id="abandon-modal"' in watch.text) is shown
    assert ("/static/js/dl-abandon.js" in watch.text) is shown


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_the_ids_and_dates_kept_for_completion_are_told_to_admins_alone(make_client, role):
    api = _get_downloads(make_client(downloads_router, role))
    body = api.json()
    items = [body["hero"], *body["queue"]]
    told = [(i.get("tmdb_id"), i.get("queued_since")) for i in items]

    if role == "admin":
        assert told == [(603, "2020-02-02T10:00:00+00:00")] * 2
    else:
        assert told == [(None, None)] * 2
        assert "2020-02-02" not in api.text


def test_the_downloads_api_still_lists_the_items_for_a_viewer(make_client):
    body = _get_downloads(make_client(downloads_router, "viewer")).json()

    titles = [i["title"] for i in (body["hero"], *body["queue"], *body["upcoming"])]
    assert titles == ["Stuck Movie", "Queued Movie", "Soon Show"]


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_the_downloads_api_tells_every_role_of_an_outage_and_never_all_caught_up(make_client, role):
    line = "Downloads are switched off on this server."
    down = dict(_payload(), hero=None, queue=[], outage=line, subtitle=line)
    with patch("mediaman.web.routes.downloads.build_downloads_response", return_value=down):
        api = make_client(downloads_router, role).get("/api/downloads")

    body = api.json()
    assert "caught up" not in api.text.lower()
    if role == "admin":
        assert body["outage"] == line
    else:
        assert body["outage"] == "Downloads aren’t available"
        assert "switched off" not in api.text


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_the_downloads_api_tells_the_ring_what_it_read_without_its_items(make_client, role):
    strip.on_page.clear()
    client = make_client(downloads_router, role)
    first, again = _get_downloads(client).json(), _get_downloads(client).json()

    told = first["strip"]
    assert told["summary"]["total"] > 0
    assert told["items"] == []
    assert told["summary"] == again["strip"]["summary"]
