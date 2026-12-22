"""The Engine section of Settings: there, with its script and address, only while the engine is awake."""

from __future__ import annotations

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["static_v"] = "v1"


@pytest.fixture
def admin(app_factory, authed_client, conn):
    app = app_factory(
        settings_router, watch_pages.router, conn=conn, state_extras={"templates": _TEMPLATES}
    )
    client = authed_client(app, conn)
    client.follow_redirects = False
    return client


def test_with_the_engine_awake_settings_has_the_engine_section_its_script_and_address(
    admin, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    html = admin.get("/settings?pane=1").text

    assert '<section class="stx-sec" data-sec="engine"' in html
    assert 'id="engine-test-form"' in html and 'id="engine-shadow"' in html
    assert "/static/js/settings/engine_test.js?v=v1" in html
    assert admin.get("/settings/engine").status_code == 200


def test_with_the_engine_off_there_is_no_engine_section_or_address(admin, monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)

    html = admin.get("/settings?pane=1").text

    assert 'data-sec="engine"' not in html and "engine_test.js" not in html
    assert admin.get("/settings/engine").status_code == 404


@pytest.mark.parametrize(("mode", "unused"), [("on", True), ("shadow", False), ("off", False)])
def test_only_with_the_engine_on_the_overview_marks_sonarr_and_radarr_unused(
    admin, monkeypatch, mode, unused
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    html = admin.get("/settings?pane=1").text

    for service in ("sonarr", "radarr"):
        assert (f'data-ov-service="{service}" data-unused hidden>' in html) is unused
    assert 'data-ov-service="nzbget">' in html
