"""Watch, loaded at an address of the pane's, draws the pane's frame, its name and the wait in it
before any script has come."""

from __future__ import annotations

import re

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.web.routes.account import router as account_router
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.history import router as history_router
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages

_TEMPLATES = Jinja2Templates(directory=str(_TEMPLATE_DIR))
_TEMPLATES.env.globals["asset_v"] = lambda path: "v1"


@pytest.fixture
def app(app_factory, conn):
    return app_factory(
        account_router,
        downloads_router,
        history_router,
        settings_router,
        watch_pages.router,
        conn=conn,
        state_extras={"templates": _TEMPLATES},
    )


def _shell(client: TestClient, path: str) -> tuple[set[str], str, str]:
    page = client.get(path, headers={"sec-fetch-mode": "navigate"})
    assert page.status_code == 200, path
    found = re.search(r'<div class="([^"]*)" id="you"([^>]*)>', page.text)
    assert found, path
    title = re.search(r'id="you-title" tabindex="-1">([^<]*)</h2>', page.text)
    assert title, path
    return set(found[1].split()), found[2], title[1]


@pytest.mark.parametrize(
    ("path", "pane", "title"),
    [
        ("/settings", "tiles", "Settings"),
        ("/settings/overview", "tiles", "Settings"),
        ("/?you=settings/downloading", "downloads", "Downloads"),
        ("/?you=settings/integrations/openai", None, ""),
        ("/settings/users/3", "people", "People"),
        ("/storage/evicted", "disk", "Disk space"),
        ("/downloads", "downloads", "Downloads"),
        ("/?dl=1", "downloads", "Downloads"),
        ("/tvs/pair", "tvs", "TVs"),
        ("/history", "activity", "Activity"),
        ("/account", "profile", "Profile"),
        # Nothing to draw before the scripts: Watch itself, a view deep in Profile, and the
        # check-in over Watch.
        ("/", None, ""),
        ("/profile/devices", None, ""),
        ("/profile/taste", None, ""),
        ("/?you=profile/taste", None, ""),
    ],
)
def test_at_a_pane_s_address_its_frame_is_drawn_before_any_script_runs(
    app, authed_client, conn, path, pane, title
):
    classes, rest, shown = _shell(authed_client(app, conn), path)
    assert shown == title
    if pane is None:
        assert " hidden" in rest and "is-open" not in classes
        return
    assert " hidden" not in rest
    assert {"is-open", "is-loading"} <= classes
    assert f'data-wait="{pane}"' in rest


def test_a_viewer_gets_their_own_frames_and_none_of_an_admin_s(app, viewer_client, conn):
    @app.middleware("http")
    async def _as_viewer(request, call_next):
        request.state.user_role = "viewer"
        return await call_next(request)

    client = viewer_client(app, conn)
    assert _shell(client, "/settings")[2] == "You"
    assert " hidden" in _shell(client, "/?you=settings/users")[1]
    assert 'data-wait="activity"' in _shell(client, "/history")[1]
