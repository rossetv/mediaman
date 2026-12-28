"""The panel's panes: who reads each one, the places it holds and the files it names."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import _STATIC_DIR, create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.panes import router as panes_router

#: Each pane with the places of the panel it holds; "*" stands for an id.
_PANES = {
    "tiles": ["settings"],
    "disk": [
        "storage",
        "storage/reclaimable",
        "storage/evicted",
        "storage/films",
        "storage/tv",
        "storage/anime",
        "storage/other",
    ],
    "downloads": [
        "downloads",
        "downloads/copies/*",
        "downloads/indexer-*",
        "downloads/indexer-new",
        "downloads/order",
        "downloads/nzbget",
        "downloads/library-movie",
        "downloads/library-tv",
        "downloads/library-anime",
    ],
    "libraries": [
        "settings/libraries",
        "settings/libraries/*",
        "settings/libraries/choose",
        "settings/libraries/paths",
        "settings/libraries/not-taken",
        "settings/libraries/not-taken/*",
    ],
    "people": ["settings/users", "settings/users/*"],
    "activity": ["history"],
    "ai": ["settings/ai"],
    "email": ["settings/email", "settings/email/letter"],
    "tvs": ["tvs", "tvs/pair"],
    "connections": [
        "settings/connections",
        "settings/connections/plex",
        "settings/connections/tmdb",
        "settings/connections/omdb",
    ],
    "profile": [
        "profile",
        "profile/picture",
        "profile/password",
        "profile/plex",
        "profile/devices",
        "profile/notifications",
        "profile/audio",
        "profile/subtitles",
        "profile/subtitles/language",
        "profile/security",
        "profile/security/two-step",
        "profile/security/codes",
        "profile/claude",
    ],
    "setup": ["settings/setup", "settings/setup/*"],
}
_VIEWERS = {"tiles", "downloads", "tvs", "activity", "profile"}
_ASSET = re.compile(r"/static/(?P<path>[^?]+)\?v=(?P<digest>[0-9a-f]{12})")


@pytest.fixture
def app(conn, monkeypatch, secret_key):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    return app


@pytest.fixture
def signed_in(app, conn):
    def _make(role: str) -> TestClient:
        create_user(conn, role, "Correct-Horse-9-battery", enforce_policy=False, role=role)
        client = TestClient(app, follow_redirects=False)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
        return client

    return _make


def _places(html: str) -> list[str]:
    return re.findall(r'data-view="([^"]+)"', html)


def _named(html: str, kind: str) -> list[str]:
    """The files a fragment's ``data-<kind>`` names, in order, each with its digest checked."""
    words = re.search(rf'data-{kind}="([^"]*)"', html).group(1).split()
    found = [_ASSET.fullmatch(word) for word in words]
    assert all(found), words
    paths = [match["path"] for match in found]
    assert [p for p in paths if not (_STATIC_DIR / p).is_file()] == []
    return paths


@pytest.mark.parametrize("name", _PANES)
def test_an_admin_gets_each_pane_with_its_places_and_files(signed_in, name):
    resp = signed_in("admin").get(f"/pane/{name}")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store, private"
    assert f'data-you-group="{name}"' in resp.text
    assert set(_PANES[name]) <= set(_places(resp.text))
    _named(resp.text, "styles")
    _named(resp.text, "scripts")


def test_a_viewer_gets_their_five_panes_and_is_refused_the_rest(signed_in):
    viewer = signed_in("viewer")

    answered = {name: viewer.get(f"/pane/{name}").status_code for name in _PANES}

    assert answered == {name: 200 if name in _VIEWERS else 403 for name in _PANES}


def test_an_admin_pane_refuses_a_viewer_without_the_guard_in_front(
    app, app_factory, viewer_client, conn
):
    bare = app_factory(panes_router, conn=conn, state_extras={"templates": app.state.templates})
    client = viewer_client(bare, conn)

    assert [client.get(f"/pane/{n}").status_code for n in _PANES if n not in _VIEWERS] == (
        [403] * (len(_PANES) - len(_VIEWERS))
    )


def test_someone_signed_out_is_sent_to_sign_in(app):
    client = TestClient(app, follow_redirects=False)

    for name in _PANES:
        resp = client.get(f"/pane/{name}")
        assert (name, resp.status_code) == (name, 302)
        assert resp.headers["location"].startswith("/login"), name


@pytest.mark.parametrize(("role", "title"), [("admin", "Settings"), ("viewer", "You")])
def test_the_tiles_are_titled_by_role(signed_in, role, title):
    html = signed_in(role).get("/pane/tiles").text

    assert f'data-view="settings" data-title="{title}"' in html


def test_the_downloads_pane_of_an_admin_names_every_file_in_the_order_they_load(signed_in):
    html = signed_in("admin").get("/pane/downloads").text

    assert _named(html, "styles") == ["css/_panel_downloads.css", "css/_panel_downloading.css"]
    downloading = ["core", "summary", "fix", "order", "home", "indexer", "nzbget", "library"]
    assert _named(html, "scripts") == [
        "js/password-form.js",
        "js/settings/rows.js",
        "js/settings/downloading/words.js",
        "js/settings/downloading/connect.js",
        "js/panel/views.js",
        "js/panel/services.js",
        "js/panel/disks.js",
        *(f"js/panel/downloading/{name}.js" for name in downloading),
        "js/panel/downloads.js",
    ]


@pytest.mark.parametrize(("role", "engine"), [("viewer", "on"), ("admin", "off")])
def test_without_the_pages_of_downloading_their_files_are_not_named(
    signed_in, monkeypatch, role, engine
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", engine)

    html = signed_in(role).get("/pane/downloads").text

    assert _places(html) == ["downloads"]
    assert _named(html, "styles") == ["css/_panel_downloads.css"]
    assert _named(html, "scripts") == ["js/panel/downloads.js"]


def test_with_downloads_off_libraries_has_no_views_of_quality(signed_in, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    html = signed_in("admin").get("/pane/libraries").text

    assert _places(html) == ["settings/libraries"]


def test_the_disk_pane_names_its_files(signed_in):
    html = signed_in("admin").get("/pane/disk").text

    assert _named(html, "styles") == ["css/_panel_disk.css", "css/_panel_disk_lists.css"]
    assert _named(html, "scripts") == [
        "js/panel/disks.js",
        "js/panel/disk.js",
        "js/panel/disk_lists.js",
    ]
