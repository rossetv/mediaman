"""The viewer guard: role on the request, default deny, and where sign-in lands."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.factories import insert_settings

_ORIGIN = {"origin": "http://testserver"}


def _set_role(conn, username: str, role: str) -> None:
    conn.execute("UPDATE admin_users SET role = ? WHERE username = ?", (role, username))
    conn.commit()


def test_a_viewer_gets_its_role_on_the_request(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    assert client.get("/search").status_code == 204
    assert reached == [("GET", "/search", "viewer")]


def test_an_admin_gets_its_role_on_the_request(guarded_app, conn, authed_client):
    app, reached = guarded_app
    client = authed_client(app, conn)

    assert client.get("/settings").status_code == 204
    assert reached == [("GET", "/settings", "admin")]


@pytest.mark.parametrize("path", ["/settings", "/library"])
def test_a_viewer_is_redirected_from_an_admin_page_to_watch(guarded_app, conn, viewer_client, path):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.get(path, follow_redirects=False)

    assert (resp.status_code, resp.headers["location"]) == (303, "/")
    assert reached == []


def test_a_viewer_cannot_stop_a_download(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.post("/api/downloads/movie-1/stop", json={}, headers=_ORIGIN)

    assert (resp.status_code, resp.json()) == (403, {"error": "forbidden"})
    assert reached == []


def test_a_new_route_under_api_watch_is_refused_to_a_viewer(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    app.add_api_route("/api/watch/brand-new", lambda: None, methods=["GET"])
    client = viewer_client(app, conn)

    resp = client.get("/api/watch/brand-new")

    assert (resp.status_code, resp.json()) == (403, {"error": "forbidden"})
    assert reached == []


@pytest.mark.parametrize(
    "path",
    [
        "/api/watch/img/tmdb/w342/a.jpg",
        "/api/watch/search/tmdb?q=x",
        "/api/watch/discover",
        "/api/watch/title/movie-1",
        "/api/watch/title/show-1/season/2",
        "/api/watch/recommended",
    ],
)
def test_a_viewer_reaches_the_watch_catalog(guarded_app, conn, viewer_client, path):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    assert client.get(path).status_code == 204
    assert len(reached) == 1


def test_a_viewer_cannot_read_a_titles_admin_facts(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.get("/api/watch/admin/title/movie-1")

    assert (resp.status_code, resp.json()) == (403, {"error": "forbidden"})
    assert reached == []


def test_a_viewer_asking_for_the_list_view_is_sent_back_to_watch(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.get("/watch/list?type=kept", follow_redirects=False)

    assert (resp.status_code, resp.headers["location"]) == (303, "/")
    assert reached == []


def test_a_viewer_cannot_use_another_method_on_a_watch_route(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.delete("/api/watch/search", headers=_ORIGIN)

    assert resp.status_code == 403
    assert reached == []


def test_a_role_other_than_admin_or_viewer_is_refused(guarded_app, conn, authed_client):
    app, reached = guarded_app
    client = authed_client(app, conn, username="odd")
    _set_role(conn, "odd", "superuser")

    resp = client.get("/settings", follow_redirects=False)

    assert resp.headers["location"] == "/"
    assert reached == []


def test_a_demotion_applies_on_the_next_request(guarded_app, conn, authed_client):
    app, reached = guarded_app
    client = authed_client(app, conn)
    assert client.get("/settings").status_code == 204

    _set_role(conn, "admin", "viewer")
    resp = client.get("/settings", follow_redirects=False)

    assert resp.headers["location"] == "/"
    assert reached == [("GET", "/settings", "admin")]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/watchx"),
        ("GET", "/api/watchx/search"),
        ("GET", "/api/watch/%2e%2e/settings"),
        ("PUT", "/api/watch/%2e%2e/settings"),
        ("POST", "/api/watch/%2e%2e/users"),
        ("GET", "/api/search/download"),
    ],
)
def test_a_path_that_only_looks_allowed_is_refused(guarded_app, conn, viewer_client, method, path):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.request(method, path, headers=_ORIGIN, follow_redirects=False)

    assert resp.status_code in (303, 403)
    assert reached == []


@pytest.mark.parametrize(
    "path", ["/profile/", "/profile/notifications/", "/profile/subtitles/language/"]
)
def test_a_viewer_reaches_a_profile_address_with_a_trailing_slash(
    guarded_app, conn, viewer_client, path
):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    assert client.get(path, follow_redirects=False).status_code == 204
    assert [r[1] for r in reached] == [path]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/settings/"),
        ("GET", "/settings/users/"),
        ("GET", "/library/"),
        ("GET", "/profile//"),
        ("POST", "/profile/"),
    ],
)
def test_a_trailing_slash_gives_a_viewer_nothing_more(
    guarded_app, conn, viewer_client, method, path
):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.request(method, path, headers=_ORIGIN, follow_redirects=False)

    assert resp.status_code in (303, 403)
    assert reached == []


def test_a_request_without_a_session_passes_untouched(guarded_app):
    app, reached = guarded_app

    resp = TestClient(app).get("/settings")

    assert resp.status_code == 204
    assert reached == [("GET", "/settings", None)]


def test_a_flagged_viewer_is_sent_to_change_its_password_first(guarded_app, conn):
    app, reached = guarded_app
    create_user(
        conn, "v", "password1234", enforce_policy=False, role="viewer", must_change_password=True
    )
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "v"))

    resp = client.get("/settings", follow_redirects=False)

    assert resp.headers["location"] == "/force-password-change"


@pytest.fixture
def real_app(conn):
    set_connection(conn)
    return create_app()


@pytest.mark.parametrize("role", ["viewer", "admin"])
def test_signing_in_lands_on_watch_whatever_the_role(real_app, conn, role):
    create_user(conn, "someone", "Correct-Horse-9-battery", enforce_policy=False, role=role)
    # An admin whose setup is not finished is taken to it instead.
    insert_settings(conn, setup_finished="true")

    resp = TestClient(real_app).post(
        "/login",
        data={"username": "someone", "password": "Correct-Horse-9-battery"},
        headers=_ORIGIN,
        follow_redirects=False,
    )

    assert (resp.status_code, resp.headers["location"]) == (302, "/")


def test_a_viewer_lands_on_watch_after_a_forced_password_change(real_app, conn):
    create_user(
        conn,
        "v",
        "Correct-Horse-9-battery",
        enforce_policy=False,
        role="viewer",
        must_change_password=True,
    )
    client = TestClient(real_app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "v"))

    resp = client.post(
        "/force-password-change",
        data={
            "old_password": "Correct-Horse-9-battery",
            "new_password": "Staple-Lantern-42-orbit",
            "confirm_password": "Staple-Lantern-42-orbit",
        },
        headers=_ORIGIN,
        follow_redirects=False,
    )

    assert (resp.status_code, resp.headers["location"]) == (302, "/")


def test_a_viewer_can_reconfirm_their_password(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)

    resp = client.post("/api/auth/reauth", json={"password": "x"}, headers=_ORIGIN)

    assert resp.status_code == 204
    assert [(m, p) for m, p, _ in reached] == [("POST", "/api/auth/reauth")]


def test_the_session_check_runs_on_the_guards_own_threads(
    guarded_app, conn, viewer_client, monkeypatch
):
    from mediaman.web.middleware import viewer_guard

    seen = []
    real = viewer_guard.anyio.to_thread.run_sync

    async def spy(func, *args, limiter=None, **kwargs):
        seen.append(limiter)
        return await real(func, *args, limiter=limiter, **kwargs)

    monkeypatch.setattr(viewer_guard.anyio.to_thread, "run_sync", spy)
    app, _reached = guarded_app

    viewer_client(app, conn).get("/search")

    assert seen and all(limiter is viewer_guard._SESSION_CHECKS for limiter in seen)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/oauth/authorize"),
        ("GET", "/oauth/consent"),
        ("POST", "/oauth/consent"),
        ("GET", "/oauth/reauth"),
        ("POST", "/oauth/reauth"),
        ("GET", "/api/account/connections"),
        ("DELETE", "/api/account/connections/abc123"),
    ],
)
def test_a_viewer_reaches_the_connection_paths(guarded_app, conn, viewer_client, method, path):
    app, reached = guarded_app
    template = path.replace("abc123", "{public_id}")
    app.add_api_route(template, lambda: None, methods=[method])
    client = viewer_client(app, conn)

    resp = client.request(method, path, headers=_ORIGIN, follow_redirects=False)

    assert resp.status_code == 204
    assert [(m, p) for m, p, _ in reached] == [(method, path)]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/.well-known/oauth-authorization-server"),
        ("GET", "/.well-known/oauth-protected-resource"),
        ("POST", "/oauth/token"),
        ("POST", "/oauth/register"),
        ("POST", "/oauth/revoke"),
        ("POST", "/mcp"),
    ],
)
def test_the_connection_protocol_paths_are_left_to_their_own_handlers_without_a_session(
    guarded_app, method, path
):
    app, reached = guarded_app
    client = TestClient(app)

    resp = client.request(method, path, headers=_ORIGIN, follow_redirects=False)

    # Not turned away as a viewer would be: no redirect to Watch, no guard refusal.
    assert resp.status_code != 303
    assert resp.content != b'{"error":"forbidden"}'
