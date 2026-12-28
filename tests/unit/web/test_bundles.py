"""Pages load their styles and scripts as bundles joined at startup, and only those they use."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import _STATIC_DIR, create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.platform.db import set_connection
from mediaman.web.bundles import BUNDLES, build_bundles
from tests.helpers.assets import loaded_files

_KEPT = "public, max-age=31536000, immutable"
#: What only a signed-in page has: the remote, Play on, and the player's controls they borrow;
#: the panes over Watch, and the downloads the nav's pill shows.
_SIGNED_IN = {
    "css/_search_field.css",
    "css/_history.css",
    "css/_modal.css",
    "css/_tiles.css",
    "css/_settings.css",
    "css/_profile_plex.css",
    "css/_settings_pg.css",
    "css/_settings_pg_panels.css",
    "css/_setup_checklist.css",
    "css/_profile.css",
    "css/_profile_picture.css",
    "js/downloading.js",
    "css/_dl_panel.css",
    "css/_dl_copies.css",
    "css/_you.css",
    "css/_panel_parts.css",
    "js/core/reauth.js",
    "js/downloads/say.js",
    "js/downloads/move.js",
    "js/downloads/list.js",
    "js/downloads/act.js",
    "js/downloads/panel.js",
    "js/downloads/copies.js",
    "js/downloads/chip.js",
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
def asset_v(client: TestClient) -> Callable[[str], str]:
    return client.app.state.templates.env.globals["asset_v"]


@pytest.fixture
def page(conn, secret_key, authed_client):
    """``page(path, signed_in)``: the real app's answer."""

    def _get(path: str, signed_in: bool):
        set_connection(conn)
        app = create_app()
        app.state.config = SimpleNamespace(secret_key=secret_key)
        app.state.db = conn
        if signed_in:
            browser = authed_client(app, conn)
        else:
            # With no user at all, the sign-in page hands over to first-time setup.
            create_user(conn, "admin", "password1234", enforce_policy=False)
            browser = TestClient(app)
        return browser.get(path, follow_redirects=False)

    return _get


@pytest.fixture(scope="module")
def joined() -> dict[str, bytes]:
    return build_bundles(_STATIC_DIR)


@pytest.mark.parametrize("name", BUNDLES)
def test_a_bundle_holds_its_files_whole_and_in_order(joined, name):
    body = joined[f"bundle/{name}"]
    at = 0
    for file in BUNDLES[name]:
        at = body.index((_STATIC_DIR / file).read_bytes(), at)


@pytest.mark.parametrize(("name", "kind"), [("tv.css", "text/css"), ("tv.js", "text/javascript")])
def test_a_bundle_is_kept_at_its_own_digest_and_checked_otherwise(client, asset_v, name, kind):
    version = asset_v(f"bundle/{name}")
    fresh = client.get(f"/static/bundle/{name}?v={version}")
    again = client.get(
        f"/static/bundle/{name}?v={version}", headers={"If-None-Match": fresh.headers["ETag"]}
    )
    old = client.get(f"/static/bundle/{name}?v=000000000000")

    assert fresh.headers["content-type"].startswith(kind)
    assert (fresh.status_code, again.status_code, old.status_code) == (200, 304, 200)
    assert [r.headers["Cache-Control"] for r in (fresh, again, old)] == [_KEPT, _KEPT, "no-cache"]


def test_no_other_bundle_is_served(client, asset_v):
    version = asset_v("bundle/tv.js")
    assert client.get(f"/static/bundle/none.js?v={version}").status_code == 404
    assert client.post(f"/static/bundle/tv.js?v={version}").status_code == 405


@pytest.mark.parametrize("name", [n for n in BUNDLES if n.endswith(".js")])
def test_a_script_bundle_parses_as_one_script(client, asset_v, name, tmp_path):
    joined = tmp_path / name
    joined.write_bytes(client.get(f"/static/bundle/{name}?v={asset_v(f'bundle/{name}')}").content)
    result = subprocess.run(["node", "--check", str(joined)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


_SAME_AST = Path(__file__).parent / "js" / "same_ast.js"


def test_a_script_bundle_is_served_smaller_as_the_same_program(client, joined, tmp_path):
    pairs = []
    for name in (n for n in BUNDLES if n.endswith(".js")):
        served = client.get(f"/static/bundle/{name}").content
        assert len(served) < 0.8 * len(joined[f"bundle/{name}"]), name
        (tmp_path / name).write_bytes(served)
        (tmp_path / f"joined-{name}").write_bytes(joined[f"bundle/{name}"])
        pairs += [str(tmp_path / name), str(tmp_path / f"joined-{name}")]
    result = subprocess.run(
        ["node", "--expose-internals", str(_SAME_AST), *pairs], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout).values()) == {True}, result.stdout


def _css_tokens(sheet: str) -> str:
    """*sheet* with its comments and the whitespace between its tokens gone, strings kept whole."""
    out, i = [], 0
    while i < len(sheet):
        c = sheet[i]
        if sheet.startswith("/*", i):
            i = sheet.index("*/", i + 2) + 2
        elif c in "\"'":
            end = i + 1
            while sheet[end] != c:
                end += 2 if sheet[end] == "\\" else 1
            out.append(sheet[i : end + 1])
            i = end + 1
        else:
            if not c.isspace():
                out.append(c)
            i += 1
    return "".join(out).replace(";}", "}")


@pytest.mark.parametrize("name", [n for n in BUNDLES if n.endswith(".css")])
def test_a_style_bundle_is_served_smaller_with_only_comments_and_spaces_taken_out(
    client, joined, name
):
    served = client.get(f"/static/bundle/{name}").content
    assert len(served) < 0.8 * len(joined[f"bundle/{name}"])
    assert _css_tokens(served.decode()) == _css_tokens(joined[f"bundle/{name}"].decode())


@pytest.mark.parametrize("path", ["/login", "/keep/x", "/download/x", "/unsubscribe", "/nope"])
def test_a_signed_out_page_loads_nothing_only_a_signed_in_page_uses(page, path):
    resp = page(path, signed_in=False)
    assert not resp.is_redirect
    html = resp.text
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


@pytest.mark.parametrize(("path", "signed_in"), [("/login", False), ("/", True)])
def test_the_passkey_parts_are_on_both_sides_of_signing_in(page, path, signed_in):
    files = loaded_files(page(path, signed_in).text)
    # Its rules win over the sheets whose buttons and rows they change.
    for earlier in ("css/_login.css", "css/_buttons.css", "css/_oauth.css"):
        assert files.index(earlier) < files.index("css/_passkey.css")
    if signed_in:
        assert files.index("css/_profile.css") < files.index("css/_passkey.css")
        assert files.index("js/core/passkey.js") < files.index("js/core/reauth.js")
    assert "js/core/passkey.js" in files


@pytest.mark.parametrize(("path", "signed_in"), [("/login", False), ("/", True), ("/tv", False)])
def test_a_page_preloads_the_first_stylesheet_and_script_it_names(page, path, signed_in):
    resp = page(path, signed_in)
    css = re.search(r'<link rel="stylesheet" href="([^"]+)"', resp.text)[1]
    js = re.search(r'<script src="([^"]+)"', resp.text)[1]
    assert resp.headers["Link"] == f"<{css}>; rel=preload; as=style, <{js}>; rel=preload; as=script"


def test_a_bundle_given_other_files_is_the_only_one_at_a_new_digest(asset_v, monkeypatch):
    monkeypatch.setitem(BUNDLES, "tv.css", BUNDLES["tv.css"][:-1])
    now = create_app().state.templates.env.globals["asset_v"]
    assert now("bundle/tv.css") != asset_v("bundle/tv.css")
    assert now("bundle/tv.js") == asset_v("bundle/tv.js")


def test_setup_loads_the_words_of_downloads_before_the_parts_that_speak_them():
    files = BUNDLES["setup.js"]
    for needed, part in (
        ("js/downloads/say.js", "js/setup/title.js"),
        ("js/settings/downloading/words.js", "js/settings/downloading/connect.js"),
        ("js/settings/downloading/connect.js", "js/setup/nzbget.js"),
        ("js/settings/downloading/connect.js", "js/setup/indexer.js"),
    ):
        assert files.index(needed) < files.index(part), (needed, part)
