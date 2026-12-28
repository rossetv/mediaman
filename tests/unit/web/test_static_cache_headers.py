"""Every /static answer is revalidated, so a browser cannot run old assets after an update."""

from __future__ import annotations

import asyncio
import gzip
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import brotli
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.app import _STATIC_DIR, _RevalidatedStaticFiles, _static_version, create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.platform.db import set_connection
from mediaman.web import register_security_middleware
from mediaman.web.bundles import BUNDLES

_KINDS = {
    "css": "css/_base.css",
    "js": "js/nav.js",
    "image": "icons/favicon.png",
    "vendor": "vendor/hls/LICENSE",
}


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    register_security_middleware(app)
    app.mount("/static", _RevalidatedStaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/page")
    def _page() -> dict:
        return {}

    return TestClient(app)


@pytest.mark.parametrize("path", _KINDS.values(), ids=_KINDS.keys())
def test_static_file_answers_no_cache_on_200_and_304(client, path):
    first = client.get(f"/static/{path}")
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "no-cache"

    again = client.get(f"/static/{path}", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304
    assert again.headers["Cache-Control"] == "no-cache"
    assert again.headers["ETag"] == first.headers["ETag"]


def test_other_responses_keep_their_cache_control(client):
    assert client.get("/page").headers["Cache-Control"] == "no-store, private"


_TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"
_ASSET_LINK = re.compile(
    r"""(?:href|src)=["'](/static/[^"']*\.(?:css|js)|\{\{\s*url_for\(\s*["']static[^}]*\}\})["']"""
)


def test_no_template_links_css_or_js_without_a_version():
    bare = [
        f"{page.name}: {m.group(1)}"
        for page in _TEMPLATES.rglob("*.html")
        for m in _ASSET_LINK.finditer(page.read_text())
    ]
    assert bare == []


_LOADED = re.compile(
    r"""<(?:link|script)\b[^>]*\b(?:href|src)=["']([^"']*\.(?:css|js)\b[^"']*)["']"""
)

#: A pane's fragment names the files the page over it loads.
_PANE_ASSETS = re.compile(r'data-(?:styles|scripts)="([^"]*)"')


@pytest.fixture
def get_page(conn, secret_key, authed_client):
    """``get_page(path, signed_in)``: the CSS and JS a page of the app loads, and ``asset_v``."""

    def _get(path: str, signed_in: bool) -> tuple[list[str], Callable[[str], str]]:
        set_connection(conn)
        app = create_app()
        app.state.config = SimpleNamespace(secret_key=secret_key)
        app.state.db = conn
        if signed_in:
            client = authed_client(app, conn)
        else:
            # With no user at all, the sign-in page hands over to first-time setup.
            create_user(conn, "admin", "password1234", enforce_policy=False)
            client = TestClient(app)
        page = client.get(path, follow_redirects=False)
        assert "text/html" in page.headers["content-type"]
        panes = [u for a in _PANE_ASSETS.findall(page.text) for u in a.split()]
        return _LOADED.findall(page.text) + panes, app.state.templates.env.globals["asset_v"]

    return _get


@pytest.mark.parametrize(
    ("path", "signed_in"),
    [
        ("/", True),
        ("/?dl=1", True),
        ("/history?pane=1", True),
        ("/settings?pane=1", True),
        ("/pane/disk", True),
        ("/pane/downloads", True),
        ("/account?pane=1", True),
        ("/login", False),
        ("/keep/x", False),
        ("/download/x", False),
        ("/unsubscribe", False),
    ],
)
def test_a_rendered_page_names_each_css_and_js_by_its_own_digest(get_page, path, signed_in):
    loaded, asset_v = get_page(path, signed_in)
    assert loaded
    named = {u: urlsplit(u).path.removeprefix("/static/") for u in loaded}
    assert [
        u for u, p in named.items() if not asset_v(p) or not u.endswith(f"?v={asset_v(p)}")
    ] == []


def test_watch_with_downloading_open_loads_no_script_twice_for_an_admin(get_page):
    loaded, _ = get_page("/?dl=1", True)
    paths = [urlsplit(u).path.removeprefix("/static/") for u in loaded]
    files = [f for p in paths for f in BUNDLES.get(p.removeprefix("bundle/"), (p,))]
    assert sorted(files) == sorted(set(files))


def test_a_changed_file_gets_a_new_digest_and_the_others_keep_theirs(tmp_path):
    (tmp_path / "a.css").write_text("a{}")
    (tmp_path / "b.css").write_text("b{}")
    first = _static_version(tmp_path)
    assert _static_version(tmp_path).assets == first.assets
    (tmp_path / "a.css").write_text("a{color:red}")
    later = _static_version(tmp_path)
    assert later.assets["a.css"] != first.assets["a.css"]
    assert later.assets["b.css"] == first.assets["b.css"]
    # The TV's page loads itself anew on a change to any file.
    assert later.digest != first.digest


def test_pages_get_the_digests_from_the_app(guarded_app):
    app, _ = guarded_app
    env = app.state.templates.env
    html = env.from_string("{{ asset_v('css/_base.css') }}").render()
    assert re.fullmatch(r"[0-9a-f]{12}", html)


def _bundle_answer(accept: str | None, if_none_match: str | None = None):
    files = _RevalidatedStaticFiles(
        directory=str(_STATIC_DIR), bundles={"bundle/x.css": b"a{}" * 50}
    )
    raw = []
    if accept is not None:
        raw.append((b"accept-encoding", accept.encode()))
    if if_none_match is not None:
        raw.append((b"if-none-match", if_none_match.encode()))
    scope = {"method": "GET", "headers": raw, "query_string": b""}
    return asyncio.run(files.get_response("bundle/x.css", scope))


def test_a_bundle_without_accept_encoding_is_plain():
    r = _bundle_answer(None)
    assert "content-encoding" not in r.headers
    assert r.body == b"a{}" * 50
    assert not r.headers["etag"].endswith('-gzip"')


@pytest.mark.parametrize(
    "accept", ["gzip", "gzip;q=1", "gzip;q=0.5", "deflate, gzip; q=0.8", "br;q=0.4, gzip"]
)
def test_a_bundle_is_gzipped_for_a_client_that_takes_gzip(accept):
    r = _bundle_answer(accept)
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["etag"].endswith('-gzip"')
    assert r.headers["vary"] == "Accept-Encoding"
    assert gzip.decompress(r.body) == b"a{}" * 50


def test_a_bundle_stays_plain_for_gzip_refused_with_q_zero():
    r = _bundle_answer("gzip;q=0, deflate")
    assert "content-encoding" not in r.headers
    assert not r.headers["etag"].endswith('-gzip"')


@pytest.mark.parametrize("accept", ["br", "gzip, deflate, br", "gzip;q=0.5, br", "gzip;q=0, br"])
def test_a_bundle_is_brotli_for_a_client_that_takes_brotli(accept):
    r = _bundle_answer(accept)
    assert r.headers["content-encoding"] == "br"
    assert r.headers["etag"].endswith('-br"')
    assert r.headers["vary"] == "Accept-Encoding"
    assert brotli.decompress(r.body) == b"a{}" * 50


def test_the_other_encodings_etag_does_not_give_a_304():
    plain = _bundle_answer(None).headers["etag"]
    zipped = _bundle_answer("gzip").headers["etag"]
    squeezed = _bundle_answer("br").headers["etag"]
    assert _bundle_answer("gzip", plain).status_code == 200
    assert _bundle_answer(None, zipped).status_code == 200
    assert _bundle_answer("br", zipped).status_code == 200
    assert _bundle_answer("gzip", squeezed).status_code == 200
    assert _bundle_answer("gzip", zipped).status_code == 304
    assert _bundle_answer("br", squeezed).status_code == 304


_PLAYER = "vendor/hls/hls.min.js"


@pytest.mark.parametrize(
    ("accept", "coding"), [("gzip, deflate, br", "br"), ("gzip", "gzip"), ("identity", None)]
)
def test_a_large_static_script_is_sent_in_the_coding_the_browser_takes(client, accept, coding):
    r = client.get(f"/static/{_PLAYER}", headers={"Accept-Encoding": accept})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == coding
    assert "Accept-Encoding" in r.headers["vary"]
    assert r.headers["Cache-Control"] == "no-cache"
    assert r.content == (_STATIC_DIR / _PLAYER).read_bytes()


def test_each_coding_of_a_large_static_script_has_its_own_etag_and_revalidates(client):
    tags = {
        accept: client.get(f"/static/{_PLAYER}", headers={"Accept-Encoding": accept}).headers[
            "etag"
        ]
        for accept in ("br", "gzip", "identity")
    }
    assert len(set(tags.values())) == 3
    for accept, tag in tags.items():
        again = client.get(
            f"/static/{_PLAYER}", headers={"Accept-Encoding": accept, "If-None-Match": tag}
        )
        assert again.status_code == 304
        assert again.headers["etag"] == tag
    other = client.get(
        f"/static/{_PLAYER}", headers={"Accept-Encoding": "gzip", "If-None-Match": tags["br"]}
    )
    assert other.status_code == 200


def test_a_large_static_script_sends_its_compressed_length_on_head(client):
    r = client.head(f"/static/{_PLAYER}", headers={"Accept-Encoding": "br"})
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "br"
    assert int(r.headers["content-length"]) < (_STATIC_DIR / _PLAYER).stat().st_size


def test_a_range_of_a_large_static_script_is_sent_as_it_is(client):
    r = client.get(f"/static/{_PLAYER}", headers={"Accept-Encoding": "br", "Range": "bytes=0-99"})
    assert r.status_code == 206
    assert "content-encoding" not in r.headers
    assert r.content == (_STATIC_DIR / _PLAYER).read_bytes()[:100]
