"""Every route of the real app refuses a request with no session, unless it is meant to answer one."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.main import create_app
from mediaman.platform.db import set_connection
from tests.unit.web.test_viewer_route_enumeration import _ORIGIN, _concrete, _routes

#: Routes that answer without a session: probes, the sign-in page, a signed link or a
#: ticket, the TV's own device calls, and the redirect of the old /watch address.
_OPEN = {
    ("GET", "/healthz"),
    # First-time setup: each answers only while the setup guards allow it.
    ("GET", "/api/setup/state"),
    ("POST", "/api/setup/code"),
    ("POST", "/api/setup/account"),
    ("GET", "/setup"),
    ("GET", "/setup/plex"),
    ("GET", "/readyz"),
    ("GET", "/login"),
    ("POST", "/login"),
    # The second step of a sign-in and the passkey sign-in: there is no session yet.
    ("GET", "/login/step"),
    ("POST", "/login/code"),
    ("POST", "/login/recovery"),
    ("POST", "/login/step/passkey"),
    ("POST", "/api/auth/passkey/options"),
    ("POST", "/api/auth/passkey"),
    ("GET", "/tv"),
    ("GET", "/watch"),
    ("HEAD", "/watch"),
    ("GET", "/static/{path}"),
    ("GET", "/api/poster/{rating_key}"),
    ("GET", "/api/download/status"),
    ("GET", "/keep/{token}"),
    ("GET", "/download/{token}"),
    ("POST", "/download/{token}"),
    ("GET", "/email/confirm"),
    ("POST", "/email/confirm"),
    ("GET", "/unsubscribe"),
    ("POST", "/unsubscribe"),
    ("POST", "/api/tv/device/code"),
    ("POST", "/api/tv/device/code/drop"),
    ("POST", "/api/tv/device/poll"),
    ("POST", "/api/tv/device/ask"),
    ("POST", "/api/tv/device/unpair"),
    ("POST", "/api/tv/device/check"),
    ("GET", "/api/tv/device/art/{play_id}"),
    ("GET", "/api/tv/device/avatar/{tv_id}/{user_id}"),
    # Token-only like those above: the TV's token (or, for a picture, its signed key) opens them.
    ("GET", "/api/tv/device/me"),
    ("POST", "/api/tv/device/viewer"),
    ("POST", "/api/tv/device/play"),
    ("POST", "/api/tv/device/tracks"),
    ("POST", "/api/tv/device/step"),
    ("POST", "/api/tv/device/settings"),
    ("POST", "/api/tv/device/search-ask"),
    ("GET", "/api/tv/device/img/{tv_id}/{kind}/{ref}"),
    ("GET", "/api/tv/device/app/home"),
    ("GET", "/api/tv/device/app/asked"),
    ("GET", "/api/tv/device/app/arrived"),
    ("GET", "/api/tv/device/app/row/{kind}"),
    ("GET", "/api/tv/device/app/search"),
    ("POST", "/api/tv/device/app/ask"),
    ("GET", "/api/tv/device/app/ask/{run_id}"),
    ("GET", "/api/tv/device/app/title/{ref}"),
    ("GET", "/api/tv/device/app/title/{ref}/now"),
    ("GET", "/api/tv/device/app/title/{ref}/season/{number}"),
    ("GET", "/api/tv/device/app/person/{person_id}"),
    ("POST", "/api/tv/device/app/request"),
    ("POST", "/api/tv/device/app/redownload"),
    ("POST", "/api/tv/device/app/stop"),
    ("POST", "/api/tv/device/app/title/{ref}/again"),
    ("POST", "/api/tv/device/app/another-copy/{rating_key}"),
    ("GET", "/api/tv/device/app/another-copy/{rating_key}"),
    ("GET", "/api/cast/{ticket}/index.m3u8"),
    ("HEAD", "/api/cast/{ticket}/index.m3u8"),
    ("OPTIONS", "/api/cast/{ticket}/index.m3u8"),
    ("GET", "/api/cast/{ticket}/master.m3u8"),
    ("HEAD", "/api/cast/{ticket}/master.m3u8"),
    ("OPTIONS", "/api/cast/{ticket}/master.m3u8"),
    ("GET", "/api/cast/{ticket}/subtitles/{track_id}.m3u8"),
    ("HEAD", "/api/cast/{ticket}/subtitles/{track_id}.m3u8"),
    ("OPTIONS", "/api/cast/{ticket}/subtitles/{track_id}.m3u8"),
    ("GET", "/api/cast/{ticket}/seg/{name}"),
    ("HEAD", "/api/cast/{ticket}/seg/{name}"),
    ("OPTIONS", "/api/cast/{ticket}/seg/{name}"),
    ("GET", "/api/cast/{ticket}/poster"),
    ("OPTIONS", "/api/cast/{ticket}/poster"),
    ("GET", "/api/cast/{ticket}/subtitles/{track_id}.vtt"),
    ("OPTIONS", "/api/cast/{ticket}/subtitles/{track_id}.vtt"),
    # The Claude connection's own protocol: discovery, client registration, the authorise
    # redirect and the token calls answer to the client, with no session; consent and
    # reauth are not here, as they need one.
    ("GET", "/.well-known/oauth-authorization-server"),
    ("GET", "/.well-known/oauth-protected-resource"),
    ("GET", "/.well-known/oauth-protected-resource/mcp"),
    ("POST", "/oauth/register"),
    ("GET", "/oauth/authorize"),
    ("POST", "/oauth/token"),
    ("POST", "/oauth/revoke"),
}

#: Answered to a bearer token, never a session; its 401 without one is checked in mcp/test_server.py.
_BEARER = {("GET", "/mcp")}

#: These bodies are checked before the session, so each needs one that passes.
_BODIES = {
    ("POST", "/api/tvs/pair"): {"code": "x"},
    ("POST", "/api/tvs/pair/open"): {"code": "x"},
    ("POST", "/api/tvs/pair/stop"): {"code": "x"},
    ("PATCH", "/api/tvs/{tv_id}"): {"name": "x"},
    ("POST", "/api/tvs/{tv_id}/play"): {"rating_key": "1"},
    ("POST", "/api/tvs/{tv_id}/commands"): {"kind": "pause"},
    ("POST", "/api/tvs/{tv_id}/search"): {"text": "x"},
    ("POST", "/api/tvs/{tv_id}/together"): {"play_id": "p" * 22, "person": "x", "on": True},
}


@pytest.fixture
def signed_out(conn, monkeypatch):
    # The engine's routes answer 404 while the engine is off, so switch it on to test their guard.
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    # The Claude connection answers only with an https base URL, so give it one.
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', 'https://media.example.com', 0, '2030-01-01')"
    )
    conn.commit()
    set_connection(conn)
    app = create_app()
    return app, TestClient(app, raise_server_exceptions=False)


def _protected(app) -> list[tuple[str, str]]:
    return [route for route in _routes(app) if route not in _OPEN | _BEARER]


def _routes_for_params() -> list[tuple[str, str]]:
    # Collected without a database: the route table does not depend on one.
    return _protected(create_app())


@pytest.mark.parametrize(("method", "template"), _routes_for_params())
def test_a_route_refuses_a_request_with_no_session(signed_out, method, template):
    _app, client = signed_out
    resp = client.request(
        method,
        _concrete(template),
        headers=_ORIGIN,
        json=_BODIES.get((method, template)),
        follow_redirects=False,
    )

    if template.startswith("/api/"):
        # A redirect would hand the page's fetch the login HTML as a 200.
        assert resp.status_code == 401, (resp.status_code, resp.text[:100])
        return
    if resp.status_code == 401:
        return
    assert resp.status_code in (302, 303), (resp.status_code, resp.text[:100])
    assert resp.headers["location"].split("?")[0] == "/login"


def test_the_open_list_names_routes_that_exist_and_leaves_the_api_guarded(signed_out):
    app, _client = signed_out
    assert set(_routes(app)) >= _OPEN | _BEARER
    guarded = set(_protected(app))
    assert {
        ("POST", "/api/media/{media_item_id}/unprotect"),
        ("GET", "/api/show/{show_rating_key}/seasons"),
        ("GET", "/api/plex/libraries"),
        ("GET", "/api/settings/disk-usage"),
        ("DELETE", "/api/users/sessions/{public_id}"),
        ("GET", "/api/watch/thumb/{rating_key}"),
        ("GET", "/api/watch/img/tmdb/{size}/{name}"),
        ("GET", "/api/watch/stream/{stream_id}/preview/{n}"),
        ("GET", "/api/watch/stream/{stream_id}/chapter/{n}.jpg"),
    } <= guarded
