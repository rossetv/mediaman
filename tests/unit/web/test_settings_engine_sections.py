"""The engine's sections of Settings show only while the engine is in shadow or on."""

from __future__ import annotations

import re

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["static_v"] = "v1"
_ENGINE = ("indexers", "clients", "profiles", "media")


@pytest.fixture
def app(app_factory, conn):
    return app_factory(
        settings_router, watch_pages.router, conn=conn, state_extras={"templates": _TEMPLATES}
    )


@pytest.fixture
def admin(app, authed_client, conn) -> TestClient:
    client = authed_client(app, conn)
    client.follow_redirects = False
    return client


def _sections(html: str) -> list[str]:
    return re.findall(r'<section class="stx-sec" data-sec="([a-z]+)"', html)


def test_with_the_engine_off_settings_has_no_engine_section_link_or_asset(admin, monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)

    html = admin.get("/settings?pane=1").text

    assert not set(_ENGINE) & set(_sections(html))
    assert "engine_" not in html
    assert "_settings_engine.css" not in html


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_with_the_engine_awake_an_admin_gets_each_engine_section_with_its_link_and_script(
    admin, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    html = admin.get("/settings?pane=1").text

    sections = _sections(html)
    assert set(_ENGINE) <= set(sections)
    # Every other section stays, in its place before and after them.
    assert sections[:5] == ["overview", "general", "libraries", "cleanup", "integrations"]
    for sec in _ENGINE:
        assert f'href="/?you=settings/{sec}"' in html
    for name in ("indexers", "clients", "profiles", "media"):
        assert f"/static/js/settings/engine_{name}.js?v=v1" in html
    assert "/static/css/_settings_engine.css?v=v1" in html
    # The bootstrap that starts the modules still runs after every one of them.
    scripts = re.search(r'data-scripts="([^"]+)"', html).group(1).split()
    assert scripts[-1].startswith("/static/js/settings.js")


@pytest.mark.parametrize("sec", _ENGINE)
def test_an_engine_section_s_address_is_there_only_while_the_engine_is_awake(
    admin, monkeypatch, sec
):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    assert admin.get(f"/settings/{sec}").status_code == 404

    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    assert admin.get(f"/settings/{sec}").status_code == 200


def test_a_viewer_is_kept_from_an_engine_section_with_the_engine_on(
    app, viewer_client, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

    @app.middleware("http")
    async def _as_viewer(request, call_next):
        request.state.user_role = "viewer"
        return await call_next(request)

    client = viewer_client(app, conn)
    client.follow_redirects = False

    for path in ("/settings/indexers", "/settings?pane=1"):
        assert client.get(path).status_code == 303
