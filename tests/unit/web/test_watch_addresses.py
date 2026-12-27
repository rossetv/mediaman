"""Every screen of Watch has an address of its own, which serves the Watch page with the same
sign-in and role checks as the root; a path Watch has no screen at is not found."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE

_SHELL = 'id="watch-page"'

_EVERYONE = [
    "/show/severance-9530",
    "/show/9530",
    "/show/Wrong-Name-9530",
    "/show/severance-9530/season-2",
    "/show/severance-tmdb95396",
    "/show/dark-pick12",
    "/movie/her-2013-412",
    "/movie/dune-2021-tmdb438631",
    "/movie/arrival-2016-rec7",
    "/profile",
    "/profile/audio",
    "/profile/subtitles/language",
    "/genre/horror?sort=az",
    "/genre/Horror",
    "/person/12345-jane-doe",
    "/person/12345",
    "/person/12345-Jane-Doe",
    "/person/12345-%C3%A9",
    "/all/library?type=movies",
    "/all/popular_movies",
    "/search?q=dune",
    "/downloads",
    "/history?user=sam",
    "/account",
]

_NOWHERE = [
    "/show/severance",
    "/show/severance-9530/season-x",
    "/show/severance-9530/2",
    "/show/severance-9530/season-2/x",
    "/movie/her",
    "/movie/her-412/season-2",
    "/storage/bogus",
    "/profile/Audio",
    "/profile/bogus",
    "/profile/a/b",
    "/profile/subtitles/Language",
    "/profile/audio/language",
    "/person/jane",
    "/all/Row-1",
]


@pytest.fixture
def app(conn, monkeypatch, secret_key):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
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


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_each_screen_address_serves_watch_to_every_role(signed_in, role):
    client = signed_in(role)
    for path in _EVERYONE:
        resp = client.get(path)
        assert (path, resp.status_code) == (path, 200)
        assert _SHELL in resp.text, path


def test_a_screen_address_answers_head_like_the_root(signed_in):
    assert signed_in("viewer").head("/show/severance-9530/season-2").status_code == 200


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("scheduled", "/storage/reclaimable"),
        ("deleted", "/storage/evicted"),
        ("activity", "/history"),
    ],
)
def test_an_old_storage_tab_address_leads_to_what_it_became(signed_in, old, new):
    resp = signed_in("admin").get(f"/storage/{old}")

    assert resp.status_code == 301
    assert resp.headers["location"] == new


@pytest.mark.parametrize("path", _NOWHERE)
def test_a_path_with_no_screen_is_not_found(signed_in, path):
    assert signed_in("admin").get(path).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/settings/users",
        "/settings/integrations/plex",
        "/settings/newsletter",
        "/settings/general",
        "/settings/integrations",
        "/settings/email",
        "/settings/ai",
        "/settings/connections/plex",
        "/settings/libraries",
        "/settings/integrations/docker",
        "/settings/integrations/openai",
        "/library",
        "/settings",
        "/storage",
        "/storage/reclaimable",
        "/storage/evicted",
    ],
)
def test_settings_and_the_library_serve_watch_to_an_admin(signed_in, path):
    resp = signed_in("admin").get(path)

    assert resp.status_code == 200
    assert _SHELL in resp.text


@pytest.mark.parametrize(
    "path",
    [
        "/settings/Users",
        "/settings/a/b/c",
        "/settings/users/Plex",
        "/settings/bogus",
        "/settings/integrations/bogus",
        "/settings/connections/bogus",
        "/settings/connections/email",
        "/settings/email/plex",
        "/settings/users/plex",
    ],
)
def test_a_settings_path_of_no_shape_is_not_found(signed_in, path):
    assert signed_in("admin").get(path).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/settings/users",
        "/settings/integrations/plex",
        "/library",
        "/settings",
        "/storage",
        "/storage/deleted",
    ],
)
def test_a_viewer_is_kept_out_of_settings_storage_and_the_library(signed_in, path):
    resp = signed_in("viewer").get(path)

    assert resp.status_code in (302, 303)
    assert resp.headers["location"] == "/"


@pytest.mark.parametrize(
    "path", ["/show/severance-9530/season-2", "/settings/users", "/history?user=sam"]
)
def test_signed_out_a_screen_address_leads_to_sign_in_and_back(app, path):
    resp = TestClient(app, follow_redirects=False).get(path)

    assert resp.headers["location"] == "/login?next=" + quote(path, safe="")


def test_the_search_address_opens_its_results(signed_in):
    page = signed_in("viewer").get("/search?q=" + "dune%20" + "x" * 300).text

    assert 'value="dune ' in page
    assert "x" * 101 not in page
