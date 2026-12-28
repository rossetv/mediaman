"""A sign-in still to make a passkey reaches the pages that finish it, and nothing else."""

from __future__ import annotations

import re

from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE

#: Written out independently of the middleware.
_OPEN_PAGES = (
    "/make-passkey",
    "/login",
    "/force-password-change",
    "/healthz",
    "/readyz",
    "/unsubscribe",
    "/email/confirm",
)
_OPEN_CALLS = {
    ("POST", "/api/account/passkeys/options"),
    ("POST", "/api/account/passkeys"),
    ("POST", "/api/account/recovery-codes"),
    ("POST", "/api/account/recovery-codes/saved"),
    ("POST", "/api/auth/passkey/options"),
    ("POST", "/api/auth/passkey"),
    ("POST", "/api/auth/logout"),
}


def _open(method: str, template: str) -> bool:
    return (
        template in _OPEN_PAGES
        or template.startswith("/login/")
        or (method, template) in _OPEN_CALLS
        # A TV's own page and calls: authorised by no session.
        or template == "/tv"
        or template.startswith(("/api/cast/{ticket}/", "/api/tv/device/"))
    )


def _client(app, conn, *, stage: str) -> TestClient:
    create_user(conn, "amy", "password1234", enforce_policy=False)
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy", stage=stage))
    return client


def test_every_address_outside_the_list_is_refused_to_a_sign_in_still_to_finish(guarded_app, conn):
    app, reached = guarded_app
    client = _client(app, conn, stage="enrol")
    wrong = []
    for route in iter_route_contexts(app.routes):
        template = route.path_format
        path = re.sub(r"\{[^}]+\}", "1", template)
        for method in route.methods or ():
            before = len(reached)
            response = client.request(method, path, headers={"Origin": "http://testserver"})
            refused = len(reached) == before and (
                response.headers.get("location", "").startswith("/make-passkey")
                if method in ("GET", "HEAD")
                else response.status_code == 403 and '"redirect":"/make-passkey"' in response.text
            )
            if _open(method, template) == refused:
                wrong.append((method, template, response.status_code))

    assert wrong == []


def test_a_page_asked_for_is_kept_to_go_on_to(guarded_app, conn):
    app, _ = guarded_app
    client = _client(app, conn, stage="enrol")

    response = client.get("/history?page=2")

    assert response.headers["location"] == "/make-passkey?next=%2Fhistory%3Fpage%3D2"


def test_a_finished_sign_in_is_not_held(guarded_app, conn):
    app, reached = guarded_app
    client = _client(app, conn, stage="full")

    client.get("/history")

    assert [(method, path) for method, path, _ in reached] == [("GET", "/history")]


def test_one_made_a_viewer_since_goes_on_as_a_viewer_and_no_further(guarded_app, conn):
    app, reached = guarded_app
    client = _client(app, conn, stage="enrol")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'amy'")
    conn.commit()

    client.get("/history")
    client.get("/settings/users")

    assert [(method, path) for method, path, _ in reached] == [("GET", "/history")]
