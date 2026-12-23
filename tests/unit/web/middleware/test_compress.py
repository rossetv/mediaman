"""Text answers leave the app compressed as the browser asks; video, streams and pictures never."""

from __future__ import annotations

import asyncio
import gzip
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.platform.db import set_connection
from mediaman.web import register_security_middleware

_PAGE = "<p>" + "words " * 600 + "</p>"


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = FastAPI()
    register_security_middleware(app)

    @app.get("/page")
    def _page() -> HTMLResponse:
        return HTMLResponse(_PAGE, headers={"ETag": '"p1"', "Vary": "Cookie"})

    @app.get("/api/list")
    def _list() -> JSONResponse:
        return JSONResponse({"items": ["x" * 40] * 100})

    @app.get("/small")
    def _small() -> HTMLResponse:
        return HTMLResponse("<p>hi</p>")

    @app.get("/typed/{kind}")
    def _typed(kind: str, request: Request) -> Response:
        media = {
            "video": "video/mp4",
            "playlist": "application/vnd.apple.mpegurl",
            "picture": "image/png",
            "subtitles": "text/vtt",
        }[kind]
        return Response(b"a" * 4000, media_type=media)

    @app.get("/zipped")
    def _zipped() -> Response:
        return Response(
            gzip.compress(b"a" * 4000),
            media_type="text/plain",
            headers={"Content-Encoding": "gzip"},
        )

    @app.get("/events")
    def _events() -> StreamingResponse:
        return StreamingResponse(
            iter([b"data: " + b"x" * 2000 + b"\n\n"] * 2), media_type="text/event-stream"
        )

    @app.get("/parts")
    def _parts() -> StreamingResponse:
        return StreamingResponse(iter([_PAGE.encode()] * 2), media_type="text/html")

    return TestClient(app)


def _get(client: TestClient, path: str, accept: str = "gzip, deflate, br", **headers: str):
    return client.get(path, headers={"Accept-Encoding": accept, **headers})


@pytest.mark.parametrize(("accept", "coding"), [("gzip, br", "br"), ("gzip", "gzip")])
def test_a_page_is_sent_compressed_as_the_browser_takes_it(client, accept, coding):
    resp = _get(client, "/page", accept)

    assert resp.headers["content-encoding"] == coding
    assert resp.text == _PAGE
    assert int(resp.headers["content-length"]) < len(_PAGE) / 10
    assert resp.headers["vary"] == "Cookie, Accept-Encoding"


def test_a_compressed_page_s_etag_is_weak_and_a_plain_one_s_is_kept(client):
    assert _get(client, "/page").headers["etag"] == 'W/"p1"'
    assert _get(client, "/page", "identity").headers["etag"] == '"p1"'


def test_a_json_answer_is_compressed(client):
    resp = _get(client, "/api/list", "br")
    assert resp.headers["content-encoding"] == "br"
    assert resp.json()["items"][0] == "x" * 40


def test_a_browser_that_takes_no_coding_gets_it_plain_but_told_it_varies(client):
    resp = _get(client, "/page", "identity")
    assert "content-encoding" not in resp.headers
    assert resp.text == _PAGE
    assert resp.headers["vary"] == "Cookie, Accept-Encoding"


@pytest.mark.parametrize(
    "path", ["/small", "/typed/video", "/typed/playlist", "/typed/picture", "/typed/subtitles"]
)
def test_a_small_answer_video_playlist_picture_or_subtitle_goes_as_it_is(client, path):
    assert "content-encoding" not in _get(client, path).headers


def test_an_answer_with_its_own_coding_is_not_compressed_again(client):
    resp = client.get("/zipped", headers={"Accept-Encoding": "br, gzip"})
    assert resp.headers["content-encoding"] == "gzip"
    assert resp.content == b"a" * 4000


@pytest.mark.parametrize("path", ["/events", "/parts"])
def test_a_stream_goes_as_it_is(client, path):
    assert "content-encoding" not in _get(client, path).headers


def test_a_range_request_goes_as_it_is(client):
    assert "content-encoding" not in _get(client, "/page", Range="bytes=0-99").headers


def test_a_head_request_goes_as_it_is(client):
    resp = client.head("/page", headers={"Accept-Encoding": "br"})
    assert "content-encoding" not in resp.headers


def test_a_real_page_leaves_the_app_compressed(conn, secret_key):
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    app.state.db = conn
    # With no account yet, /login leads to setup, which opens only by an address.
    resp = TestClient(app, base_url="http://127.0.0.1").get(
        "/login", headers={"Accept-Encoding": "br"}
    )

    assert resp.status_code == 200
    assert resp.headers["content-encoding"] == "br"
    assert "<form" in resp.text


def test_a_bundle_is_not_compressed_twice():
    app = create_app()
    version = app.state.templates.env.globals["asset_v"]("bundle/tv.js")
    resp = TestClient(app).get(
        f"/static/bundle/tv.js?v={version}", headers={"Accept-Encoding": "br"}
    )
    assert resp.headers["content-encoding"] == "br"
    assert b"function" in resp.content


def test_a_304_for_a_compressed_file_names_the_weak_tag_the_browser_holds():
    from mediaman.app import _STATIC_DIR, _RevalidatedStaticFiles

    app = FastAPI()
    register_security_middleware(app)
    app.mount("/static", _RevalidatedStaticFiles(directory=str(_STATIC_DIR)), name="static")
    browser = TestClient(app)
    first = _get(browser, "/static/css/_base.css", "br")
    again = _get(browser, "/static/css/_base.css", "br", **{"If-None-Match": first.headers["etag"]})

    assert first.headers["content-encoding"] == "br"
    assert first.headers["etag"].startswith("W/")
    assert (again.status_code, again.headers["etag"]) == (304, first.headers["etag"])


def test_an_event_stream_s_headers_go_before_its_first_event():
    from mediaman.web.middleware.compress import CompressMiddleware

    sent: list[str] = []

    async def stream(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        sent.append("headers out" if sent == ["start"] else "headers held")

    async def record(message):
        sent.append("start" if message["type"] == "http.response.start" else "body")

    scope = {"type": "http", "method": "GET", "headers": [(b"accept-encoding", b"br")]}
    asyncio.run(CompressMiddleware(stream)(scope, None, record))

    assert sent == ["start", "headers out"]
