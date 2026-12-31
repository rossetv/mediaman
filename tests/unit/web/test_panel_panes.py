"""The panel's panes: who reads each one, the places it holds and the files it names."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from time import monotonic
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import _STATIC_DIR, create_app
from mediaman.domain.ai import client as openai_client
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.bundles import BUNDLES
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.panes import router as panes_router
from tests.helpers.factories import insert_settings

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

    assert _named(html, "styles") == [
        "css/_panel_disk.css",
        "css/_panel_disk_lists.css",
        "css/_panel_disk_page.css",
    ]
    assert _named(html, "scripts") == [
        "js/panel/disks.js",
        "js/panel/disk.js",
        "js/panel/disk_page.js",
        "js/panel/disk_add.js",
        "js/panel/disk_lists.js",
    ]


# Buttons whose words a script writes as the page opens.
_NAMED_BY_SCRIPT = {"pai-prov"}


class _Controls(HTMLParser):
    """Each control and switch of a fragment, with whether something names it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.found: list[dict] = []
        self.labelled_for: set[str] = set()
        self._labels = 0
        self._open: list[dict] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "label":
            self._labels += 1
            self.labelled_for.add(a.get("for"))
        field = tag in ("input", "select", "textarea") and a.get("type") not in ("hidden", "submit")
        pressed = tag == "button" or a.get("role") in ("switch", "radio")
        # What is hidden is nobody's to reach until a script shows it.
        if not (field or pressed) or "hidden" in a or a.get("aria-hidden") == "true":
            return
        named = bool(a.get("aria-label") or a.get("aria-labelledby"))
        named = named or (field and self._labels > 0)
        self.found.append({"tag": tag, "attrs": a, "named": named})
        if tag == "button":
            self._open.append(self.found[-1])

    def handle_endtag(self, tag):
        if tag == "label":
            self._labels -= 1
        elif tag == "button" and self._open:
            self._open.pop()

    def handle_data(self, data):
        if self._open and data.strip():
            self._open[-1]["named"] = True

    def unnamed(self) -> list[dict]:
        return [
            c["attrs"]
            for c in self.found
            if not (c["named"] or c["attrs"].get("id") in self.labelled_for | _NAMED_BY_SCRIPT)
        ]


def test_every_control_and_switch_a_pane_draws_has_a_name(signed_in):
    admin = signed_in("admin")

    pages = {name: _Controls(admin.get(f"/pane/{name}").text) for name in _PANES}

    assert sum(len(page.found) for page in pages.values()) > 50
    assert {name: page.unnamed() for name, page in pages.items() if page.unnamed()} == {}


def test_no_script_a_pane_loads_is_also_in_a_bundle_of_the_watch_page(signed_in):
    admin = signed_in("admin")
    bundled = {*BUNDLES["app-cast.js"], *BUNDLES["watch-admin.js"]}

    twice = {
        name: sorted(bundled & set(_named(admin.get(f"/pane/{name}").text, "scripts")))
        for name in _PANES
    }

    assert {name: files for name, files in twice.items() if files} == {}


def test_every_password_field_of_the_profile_has_its_eye(signed_in):
    html = signed_in("viewer").get("/pane/profile").text

    fields = re.findall(r'<input[^>]*type="password"[^>]*>', html)
    eyes = re.findall(r'<button[^>]*class="pwd-eye"[^>]*aria-controls="([^"]+)"', html)

    assert fields
    assert [re.search(r'id="([^"]+)"', field)[1] for field in fields] == eyes


def test_the_email_pane_offers_the_real_time_zones(signed_in):
    html = signed_in("admin").get("/pane/email").text

    zones = re.findall(r'<option value="([^"]+/[^"]+)">', html)
    assert {"Europe/London", "America/New_York", "Asia/Kolkata"} <= set(zones)


def _tile_line(html: str, tile: str) -> str:
    return re.search(rf'data-tile="{tile}".*?<span class="bd-line">(.*?)</span>', html, re.S)[1]


def test_the_ai_tile_says_a_refused_key(signed_in, conn, monkeypatch):
    insert_settings(conn, openai_api_key="sk-test")
    monkeypatch.setattr(openai_client, "_refused_key", openai_client._digest("sk-test"))
    monkeypatch.setattr(openai_client, "_refused_at", monotonic())

    assert _tile_line(signed_in("admin").get("/pane/tiles").text, "ai") == "Key refused"


@pytest.mark.parametrize(
    ("service", "error", "line"),
    [
        ("tmdb", "auth_failed", "TMDB refused the key"),
        ("omdb", "connection_refused", "OMDb isn’t answering"),
    ],
)
def test_the_connections_tile_names_the_service_that_failed_and_how(
    signed_in, conn, monkeypatch, service, error, line
):
    insert_settings(conn, plex_url="http://plex.example.com:32400")
    answers = {service: {"ok": False, "error": error}}
    monkeypatch.setattr("mediaman.web.routes.panes.tiles.service_answers", lambda *_: answers)

    assert _tile_line(signed_in("admin").get("/pane/tiles").text, "connections") == line
