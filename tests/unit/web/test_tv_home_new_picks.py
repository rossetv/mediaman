"""A TV's Home reading the picks marks none of them seen: it shows no New, so picks made
overnight are still New on the next visit on the web, however often an idle TV re-read them."""

# The fixtures of the TV and picks tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes import tv_app
from mediaman.web.routes.users.sessions import router as sessions_router
from mediaman.web.routes.watch import recommended_api, stream_api
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401
from tests.unit.web.watch.test_recommended_fresh import _Clock, _fresh_memo, arr  # noqa: F401
from tests.unit.web.watch.test_watch_recommended_api import insert_user_pick


@pytest.fixture
def app(device_app, app_factory, conn):
    """The device app with the TV app's routes and the web's picks."""
    del device_app  # its settings and fake Plex are what is wanted
    return app_factory(
        tv_routes.router,
        tv_routes.images,
        tv_app.router,
        recommended_api.router,
        stream_api.router,
        sessions_router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))},
    )


@pytest.fixture
def picks_clock(monkeypatch):
    return _Clock(monkeypatch)


def _new(client) -> set[str]:
    body = client.get("/api/watch/recommended", params={"visit": "true"}).json()
    return {i["title"] for i in body["items"] if i.get("new")}


def test_picks_an_idle_tv_re_read_are_still_new_on_the_next_web_visit(
    tv, home, amy, conn, arr, picks_clock
):
    for i in range(3):
        insert_user_pick(
            conn, "amy", title=f"Pick {i}", tmdb_id=100 + i, created_at="2026-12-14T09:00:00+00:00"
        )
    assert _new(amy) == set()
    picks_clock.step(hours=8)
    insert_user_pick(
        conn, "amy", title="Nightly", tmdb_id=900, created_at=picks_clock.now.isoformat()
    )
    picks_clock.step(minutes=1)
    for _ in range(4):
        assert "Nightly" in {i["title"] for i in tv.get("app/row/recommended").json()["items"]}
        picks_clock.step(minutes=3)
    picks_clock.step(hours=1)

    assert _new(amy) == {"Nightly"}
