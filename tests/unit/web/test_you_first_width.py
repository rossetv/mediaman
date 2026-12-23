"""Watch, loaded at a pane's address, gives the pane the width of the view it opens at, so the
pane is that wide from its first frame and does not grow once the view's fragment is in."""

from __future__ import annotations

import re

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.web.routes.account import router as account_router
from mediaman.web.routes.activity import router as activity_router
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages

_TEMPLATES = Jinja2Templates(directory=str(_TEMPLATE_DIR))
_TEMPLATES.env.globals["asset_v"] = lambda path: "v1"


@pytest.fixture
def app(app_factory, conn):
    return app_factory(
        account_router,
        activity_router,
        settings_router,
        watch_pages.router,
        conn=conn,
        state_extras={"templates": _TEMPLATES},
    )


def _pane_classes(client: TestClient, path: str) -> set[str]:
    page = client.get(path, headers={"sec-fetch-mode": "navigate"})
    assert page.status_code == 200, path
    found = re.search(r'<div class="([^"]*)" id="you"', page.text)
    assert found, path
    return set(found[1].split()) - {"is-open", "is-loading"}


@pytest.mark.parametrize(
    ("path", "width"),
    [
        ("/settings", {"is-wider"}),
        ("/settings/integrations/plex", {"is-wider"}),
        ("/?you=settings/integrations/openai", {"is-wider"}),
        ("/history", {"is-wide"}),
        ("/?you=history&h=q%3Ddune", {"is-wide"}),
        # What you like is the check-in over Watch, not a view of the pane.
        ("/profile/taste", set()),
        ("/?you=profile/taste", set()),
        ("/profile/devices", set()),
        ("/account", set()),
        ("/", set()),
    ],
)
def test_an_admin_s_pane_starts_as_wide_as_the_view_it_opens_at(
    app, authed_client, conn, path, width
):
    client = authed_client(app, conn)
    assert _pane_classes(client, path) - {"you"} == width


def test_a_viewer_left_on_watch_at_a_settings_address_gets_no_wide_pane(app, viewer_client, conn):
    @app.middleware("http")
    async def _as_viewer(request, call_next):
        request.state.user_role = "viewer"
        return await call_next(request)

    client = viewer_client(app, conn)
    assert _pane_classes(client, "/?you=settings") == {"you"}
    assert _pane_classes(client, "/history") == {"you", "is-wide"}
    assert _pane_classes(client, "/profile/taste") == {"you"}


def _shell(client: TestClient, path: str) -> tuple[set[str], str]:
    page = client.get(path, headers={"sec-fetch-mode": "navigate"})
    assert page.status_code == 200, path
    found = re.search(r'<div class="([^"]*)" id="you"([^>]*)>', page.text)
    assert found, path
    return set(found[1].split()), found[2]


@pytest.mark.parametrize(
    ("path", "group"),
    [
        ("/settings/overview", "settings"),
        ("/?you=settings/downloading", "settings"),
        ("/history", "history"),
        ("/account", "profile"),
        # Nothing to draw before the scripts: Watch itself, and the check-in over it.
        ("/", None),
        ("/?you=profile/taste", None),
    ],
)
def test_at_a_pane_s_address_its_frame_is_drawn_before_any_script_runs(
    app, authed_client, conn, path, group
):
    classes, rest = _shell(authed_client(app, conn), path)
    if group is None:
        assert " hidden" in rest and "is-open" not in classes
        return
    assert " hidden" not in rest
    assert {"is-open", "is-loading"} <= classes
    assert f'data-wait="{group}"' in rest
