"""The engine's sections of Settings show only while the engine is in shadow or on."""

from __future__ import annotations

import re

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.engine.library import store
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["static_v"] = "v1"
_ENGINE = ("files", "indexers", "clients")
_NOW = "2026-01-01T00:00:00+00:00"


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
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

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
    # Every other section stays, in its place around them.
    assert sections[:6] == ["overview", "general", "libraries", "files", "cleanup", "integrations"]
    assert "profiles" not in sections and "media" not in sections
    for sec in _ENGINE:
        assert f'href="/?you=settings/{sec}"' in html
    for name in ("indexers", "clients"):
        assert f"/static/js/settings/engine_{name}.js?v=v1" in html
    assert "/static/js/settings/files/core.js?v=v1" in html
    assert 'id="setg-files-bar"' in html
    assert "/static/css/_settings_engine.css?v=v1" in html
    # The bootstrap that starts the modules still runs after every one of them.
    scripts = re.search(r'data-scripts="([^"]+)"', html).group(1).split()
    assert scripts[-1].startswith("/static/js/settings.js")


@pytest.mark.parametrize("sec", _ENGINE)
def test_an_engine_section_s_address_is_there_only_while_the_engine_is_awake(
    admin, monkeypatch, sec
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert admin.get(f"/settings/{sec}").status_code == 404

    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    assert admin.get(f"/settings/{sec}").status_code == 200


@pytest.mark.parametrize("old", ["profiles", "media"])
def test_the_address_of_a_page_quality_and_files_replaced_is_still_served(admin, monkeypatch, old):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    assert admin.get(f"/settings/{old}").status_code == 200


def test_quality_and_files_has_a_path_for_each_view_without_an_id_and_no_other_section_one(
    admin, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    for sub in ("new", "doubts", "turned", "paths"):
        assert admin.get(f"/settings/files/{sub}").status_code == 200
    for path in ("files/nothing", "files/library-2", "indexers/new"):
        assert admin.get(f"/settings/{path}").status_code == 404
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert admin.get("/settings/files/doubts").status_code == 404


def test_the_entry_says_how_many_episodes_wait_to_be_checked(admin, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    assert "to check" not in admin.get("/settings?pane=1").text
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=_NOW)
    for number in (1, 2):
        store.add_episode(conn, series, 1, number)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1, monitored = 1")
    conn.commit()

    html = admin.get("/settings?pane=1").text

    assert '<span class="stx-link__sub is-warn">2 episodes to check</span>' in html


def test_the_entry_counts_the_titles_that_wait_too_and_none_that_is_being_replaced(
    admin, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    films = [
        store.add_movie(conn, tmdb_id=n, title=f"Lantern {n}", now=_NOW, year=2019)
        for n in (1, 2, 3)
    ]
    for film, state in zip(films, ("taken", "taken", "again"), strict=True):
        store.add_movie_file(
            conn, film, f"{film}.mkv", _NOW, other_show="Lantern (2020)", other_show_state=state
        )
    conn.commit()
    entry = '<span class="stx-link__sub is-warn">{} to check</span>'
    assert entry.format("2 titles") in admin.get("/settings?pane=1").text

    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=_NOW)
    store.add_episode(conn, series, 1, 1)
    conn.execute("UPDATE engine_episodes SET numbering_review = 1, monitored = 1")
    conn.commit()
    assert entry.format("1 episode and 2 titles") in admin.get("/settings?pane=1").text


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
