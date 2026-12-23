"""The engine's sections of Settings show only while the engine is in shadow or on."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.downloads import strip
from mediaman.domain.engine.library import store
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.web.routes import settings as settings_routes
from mediaman.web.routes.dashboard import _data as dashboard_data
from mediaman.web.routes.settings import router as settings_router
from mediaman.web.routes.watch import pages as watch_pages
from tests.helpers.factories import insert_settings
from tests.helpers.templates import with_app_globals

_TEMPLATES = with_app_globals(Jinja2Templates(directory=str(_TEMPLATE_DIR)))
_TEMPLATES.env.globals["static_v"] = "v1"
_ENGINE = ("downloading", "files")
# The addresses of the sections the two replaced.
_OLD = ("indexers", "clients", "engine", "profiles", "media")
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
    assert "downloading" not in html and "settings/files" not in html


def _known(html: str) -> dict | None:
    sent = re.search(r"data-known='([^']*)'", html)
    return json.loads(sent.group(1)) if sent else None


def test_the_pane_carries_what_is_known_of_downloading(admin, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    sent = _known(admin.get("/settings?pane=1").text)
    asked = admin.get("/api/engine/downloading?known=true").json()

    assert sent is not None and sent["checking"] is True
    assert sent.keys() == asked.keys() - {"ok"}


def test_the_pane_still_opens_when_downloading_cannot_be_read(admin, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    def broken(*_args, **_kwargs):
        raise RuntimeError("no such table")

    monkeypatch.setattr("mediaman.domain.engine.health_check.find", broken)

    response = admin.get("/settings?pane=1")

    assert response.status_code == 200
    assert _known(response.text) is None


def _state(html: str) -> dict | None:
    sent = re.search(r"data-state='([^']*)'", html)
    return json.loads(sent.group(1)) if sent else None


def test_the_pane_carries_the_state_of_setup_for_overviews_first_draw(admin):
    sent = _state(admin.get("/settings?pane=1").text)

    assert sent is not None and sent["admin"] is True
    assert sent["plex"]["state"] == "none" and sent["tmdb"] is False


def test_the_pane_still_opens_when_the_state_of_setup_cannot_be_read(admin, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no such table")

    monkeypatch.setattr("mediaman.domain.setup.state.read_state", broken)

    response = admin.get("/settings?pane=1")

    assert response.status_code == 200
    assert _state(response.text) is None


@pytest.mark.parametrize(
    ("outage", "age_s", "state", "answered_at", "well"),
    [
        ("", 600, "ok", "2026-01-01T00:00:00+00:00", True),
        ("A library folder is away.", 600, "ok", "2026-01-01T00:00:00+00:00", False),
        ("", 7200, "ok", "2026-01-01T00:00:00+00:00", False),
        ("", 600, "nzbget_down", "2026-01-01T00:00:00+00:00", False),
        ("", 600, "ok", None, False),
        (None, 0, "ok", "2026-01-01T00:00:00+00:00", False),
    ],
)
def test_downloads_are_told_as_well_only_where_they_lately_were(
    monkeypatch, outage, age_s, state, answered_at, well
):
    last = None if outage is None else strip.Answer(strip.Strip(outage=outage), age_s)
    monkeypatch.setattr(strip.shared, "newest", lambda: last)
    known = {"nzbget": {"enabled": True, "state": state, "answered_at": answered_at}}

    assert settings_routes._downloads_well(known) is well


def test_the_pane_waits_on_no_disk(admin, monkeypatch, conn, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    store.add_root_folder(conn, "movie", str(tmp_path), _NOW)
    conn.commit()
    looked: list[object] = []
    for name in ("read", "read_all"):
        real = getattr(DiskReads, name)
        monkeypatch.setattr(DiskReads, name, lambda *a, real=real: looked.append(a[1]) or real(*a))

    html = admin.get("/settings?pane=1").text

    assert _state(html) is not None and _known(html) is not None
    assert looked == []


def _storage_card(html: str) -> str:
    return html[html.index('class="ov-card ov-storage"') : html.index('class="ov-card ov-scan"')]


def test_with_no_storage_set_up_the_pane_comes_with_the_small_card(admin, monkeypatch):

    card = _storage_card(admin.get("/settings?pane=1").text)

    assert re.search(r'id="ov-storage-bar"[^>]* hidden', card)
    assert re.search(r'id="ov-storage-key"[^>]* hidden', card)
    assert "chip-dot--loading" not in card


def test_a_media_folder_read_before_a_restart_still_gets_the_whole_card(
    admin, monkeypatch, conn, secret_key
):
    disk = {"total_bytes": 100, "used_bytes": 40, "free_bytes": 60}
    monkeypatch.setattr(dashboard_data, "get_aggregate_disk_usage", lambda _path: disk)
    dashboard_data.space_stats(conn, secret_key)

    card = _storage_card(admin.get("/settings?pane=1").text)

    assert "chip-dot--loading" in card and "Whole media folder" in card


@pytest.mark.parametrize(("eviction", "would_be"), [("on", False), ("off", True), ("trial", True)])
def test_the_storage_key_holds_the_room_of_the_word_it_will_show(admin, conn, eviction, would_be):
    folders = json.dumps({"1": {"path": "/media/films"}})
    insert_settings(
        conn,
        plex_libraries=json.dumps(["1"]),
        disk_thresholds=folders,
        eviction_mode=eviction,
    )

    card = _storage_card(admin.get("/settings?pane=1").text)

    assert ("Would be reclaimable" in card) is would_be


def test_the_storage_figures_are_answered_where_the_note_of_them_cannot_be_written(
    monkeypatch, conn, secret_key
):
    disk = {"total_bytes": 100, "used_bytes": 40, "free_bytes": 60}
    monkeypatch.setattr(dashboard_data, "get_aggregate_disk_usage", lambda _path: disk)
    conn.execute("PRAGMA query_only = ON")
    try:
        stats = dashboard_data.space_stats(conn, secret_key)
    finally:
        conn.execute("PRAGMA query_only = OFF")

    assert stats["storage"]["readable"] is True


def test_library_folders_or_a_media_folder_once_read_get_the_whole_card(admin, monkeypatch, conn):
    dashboard_data._keep_media_read(conn, dashboard_data._get_media_path())
    media = _storage_card(admin.get("/settings?pane=1").text)
    folders = json.dumps({"1": {"path": "/media/films"}})
    insert_settings(conn, plex_libraries=json.dumps(["1"]), disk_thresholds=folders)
    libraries = _storage_card(admin.get("/settings?pane=1").text)

    for card in (media, libraries):
        assert "chip-dot--loading" in card
        assert not re.search(r'id="ov-storage-bar"[^>]* hidden', card)
    assert "Whole media folder" in media
    assert "Whole media folder" not in libraries


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_with_the_engine_awake_an_admin_gets_each_engine_section_with_its_link_and_script(
    admin, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    html = admin.get("/settings?pane=1").text

    sections = _sections(html)
    assert set(_ENGINE) <= set(sections)
    # Every other section stays, in its place around them.
    assert sections[:6] == ["overview", "general", "libraries", "cleanup", "downloading", "files"]
    assert sections[6] == "integrations"
    assert not set(_OLD) & set(sections)
    for sec in _ENGINE:
        assert f'href="/?you=settings/{sec}"' in html
    for name in _ENGINE:
        assert f"/static/js/settings/{name}/core.js?v=v1" in html
        assert f'id="setg-{name}-bar"' in html
    assert "/static/css/_settings_downloading.css?v=v1" in html
    assert "/static/js/settings/downloading/summary.js?v=v1" in html
    assert "data-ov-setup" in html and "data-ov-downloading" in html
    assert "/static/js/setup/overview.js?v=v1" in html
    # The bootstrap that starts the modules still runs after every one of them.
    scripts = re.search(r'data-scripts="([^"]+)"', html).group(1).split()
    assert scripts[-1].startswith("/static/js/settings.js")


@pytest.mark.parametrize("sec", [*_ENGINE, *_OLD])
def test_an_engine_section_s_address_is_there_only_while_the_engine_is_awake(
    admin, monkeypatch, sec
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert admin.get(f"/settings/{sec}").status_code == 404

    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    assert admin.get(f"/settings/{sec}").status_code == 200


def test_each_view_without_a_number_has_a_path_and_no_other_address_does(admin, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    for path in (
        "files/new",
        "files/doubts",
        "files/turned",
        "files/paths",
        "downloading/nzbget",
        "downloading/indexer-new",
        "downloading/library-movie",
        "downloading/library-tv",
        "downloading/library-anime",
    ):
        assert admin.get(f"/settings/{path}").status_code == 200, path
    for path in (
        "files/nothing",
        "files/library-2",
        "downloading/indexer-2",
        "downloading/new",
        "indexers/new",
    ):
        assert admin.get(f"/settings/{path}").status_code == 404, path
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert admin.get("/settings/files/doubts").status_code == 404
    assert admin.get("/settings/downloading/nzbget").status_code == 404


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

    for path in ("/settings/downloading", "/settings/indexers", "/settings?pane=1"):
        assert client.get(path).status_code == 303
