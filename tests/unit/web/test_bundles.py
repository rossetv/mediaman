"""Pages load their styles and scripts as bundles joined at startup, and only those they use."""

from __future__ import annotations

import re
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app_factory import _STATIC_DIR, create_app
from mediaman.db import set_connection
from mediaman.web.bundles import BUNDLES
from tests.helpers.assets import loaded_files

_KEPT = "public, max-age=31536000, immutable"
#: What only a signed-in page has: the remote, Play on, and the player's controls they borrow;
#: the panes over Watch, and the downloads the nav's pill shows.
_SIGNED_IN = {
    "css/_history.css",
    "css/_modal.css",
    "css/_tiles.css",
    "css/_settings.css",
    "css/_profile_plex.css",
    "css/_settings_pg.css",
    "css/_settings_pg_panels.css",
    "css/_profile.css",
    "css/_profile_picture.css",
    "js/downloading.js",
    "js/dl-panel.js",
    "css/_player.css",
    "css/_tv_remote.css",
    "css/_play_on.css",
    "js/watch/another-copy.js",
    "js/watch/play-on.js",
    "js/watch/tracks.js",
    "js/tv-remote.js",
}


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app())


@pytest.fixture(scope="module")
def version(client: TestClient) -> str:
    return client.app.state.templates.env.globals["static_v"]


@pytest.fixture
def page(conn, secret_key, authed_client):
    """``page(path, signed_in)``: the real app's answer."""

    def _get(path: str, signed_in: bool):
        set_connection(conn)
        app = create_app()
        app.state.config = SimpleNamespace(secret_key=secret_key)
        app.state.db = conn
        browser = authed_client(app, conn) if signed_in else TestClient(app)
        return browser.get(path, follow_redirects=False)

    return _get


@pytest.mark.parametrize("name", BUNDLES)
def test_a_bundle_holds_its_files_whole_and_in_order(client, version, name):
    body = client.get(f"/static/bundle/{name}?v={version}").content
    at = 0
    for file in BUNDLES[name]:
        at = body.index((_STATIC_DIR / file).read_bytes(), at)


@pytest.mark.parametrize(("name", "kind"), [("tv.css", "text/css"), ("tv.js", "text/javascript")])
def test_a_bundle_is_kept_at_the_running_version_and_checked_otherwise(client, version, name, kind):
    fresh = client.get(f"/static/bundle/{name}?v={version}")
    again = client.get(
        f"/static/bundle/{name}?v={version}", headers={"If-None-Match": fresh.headers["ETag"]}
    )
    old = client.get(f"/static/bundle/{name}?v=000000000000")

    assert fresh.headers["content-type"].startswith(kind)
    assert (fresh.status_code, again.status_code, old.status_code) == (200, 304, 200)
    assert [r.headers["Cache-Control"] for r in (fresh, again, old)] == [_KEPT, _KEPT, "no-cache"]


def test_no_other_bundle_is_served(client, version):
    assert client.get(f"/static/bundle/none.js?v={version}").status_code == 404
    assert client.post(f"/static/bundle/tv.js?v={version}").status_code == 405


@pytest.mark.parametrize("name", [n for n in BUNDLES if n.endswith(".js")])
def test_a_script_bundle_parses_as_one_script(client, version, name, tmp_path):
    joined = tmp_path / name
    joined.write_bytes(client.get(f"/static/bundle/{name}?v={version}").content)
    result = subprocess.run(["node", "--check", str(joined)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("path", ["/login", "/keep/x", "/download/x", "/unsubscribe", "/nope"])
def test_a_signed_out_page_loads_nothing_only_a_signed_in_page_uses(page, path):
    html = page(path, signed_in=False).text
    assert 'id="tv-mini"' not in html
    assert _SIGNED_IN.isdisjoint(loaded_files(html))


def test_a_signed_in_page_loads_the_remote_with_its_markup_in_the_order_it_ran(page):
    html = page("/", signed_in=True).text
    files = loaded_files(html)
    assert 'id="tv-mini"' in html
    assert set(files) >= _SIGNED_IN
    order = ["css/_watch.css", "css/_player.css", "css/_tv_remote.css", "css/_play_on.css"]
    assert [f for f in files if f in order] == order
    assert files.index("css/_play_on.css") < files.index("css/_utilities.css")
    assert files.index("js/broken-poster.js") < files.index("js/watch/another-copy.js")


@pytest.mark.parametrize(("path", "signed_in"), [("/login", False), ("/", True), ("/tv", False)])
def test_a_page_preloads_the_first_stylesheet_and_script_it_names(page, path, signed_in):
    resp = page(path, signed_in)
    css = re.search(r'<link rel="stylesheet" href="([^"]+)"', resp.text)[1]
    js = re.search(r'<script src="([^"]+)"', resp.text)[1]
    assert resp.headers["Link"] == f"<{css}>; rel=preload; as=style, <{js}>; rel=preload; as=script"


def test_a_bundle_given_other_files_is_served_at_a_new_version(version, monkeypatch):
    monkeypatch.setitem(BUNDLES, "tv.css", BUNDLES["tv.css"][:-1])
    assert create_app().state.templates.env.globals["static_v"] != version
