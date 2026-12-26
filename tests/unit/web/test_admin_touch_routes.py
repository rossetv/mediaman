"""Every change an admin with a passkey asks for needs a touch, but for a short list.

The walk covers the routes as ``create_app`` builds them, so a route added later is guarded, or
has to be put on a list here or in the middleware before these tests pass.
"""

from __future__ import annotations

import re

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.admin_touch import _NO_TOUCH
from mediaman.web.middleware.viewer_guard import _VIEWER_ROUTES

_ORIGIN = {"origin": "http://testserver"}
_READS = {"GET", "HEAD", "OPTIONS"}
#: A TV's own routes are opened by its token and never by a session.
_NO_SESSION = "/api/tv/device/"
#: Put in place of the router, so that no handler runs.
_REACHED = 299

#: The changes a viewer may make too, which an admin therefore makes with no touch from the
#: middleware: each is to the person's own things. Where an admin can reach another person
#: through one, it asks inside the route and is marked so.
_A_PERSONS_OWN: frozenset[tuple[str, str]] = frozenset(
    {
        # Signing in and out, and proving who they are.
        ("POST", "/login"),
        ("POST", "/login/code"),
        ("POST", "/login/recovery"),
        ("POST", "/login/step/passkey"),
        ("POST", "/api/auth/passkey/options"),
        ("POST", "/api/auth/passkey"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/auth/reauth"),
        ("POST", "/api/auth/touch/options"),
        ("POST", "/api/auth/touch"),
        ("POST", "/force-password-change"),
        # Links sent by mail, opened by their own token.
        ("POST", "/download/{token}"),
        ("POST", "/email/confirm"),
        ("POST", "/unsubscribe"),
        # Their own passkeys, codes, password, email, sessions and pictures.
        ("POST", "/api/account/passkeys/options"),
        ("POST", "/api/account/passkeys"),
        ("DELETE", "/api/account/passkeys/{public_id}"),
        ("PUT", "/api/account/passkeys/{public_id}/name"),
        ("POST", "/api/account/recovery-codes"),
        ("POST", "/api/account/recovery-codes/saved"),
        ("POST", "/api/account/two-step"),
        ("POST", "/api/account/two-step/confirm"),
        ("DELETE", "/api/account/two-step"),
        ("POST", "/api/users/change-password"),
        ("PATCH", "/api/users/me/email"),
        ("POST", "/api/users/me/email/resend"),
        ("DELETE", "/api/users/me/email/pending"),
        ("PATCH", "/api/users/me/notifications"),
        ("POST", "/api/users/me/email-prompt"),
        ("POST", "/api/users/sessions/revoke-others"),
        ("DELETE", "/api/users/sessions/{public_id}"),
        ("PUT", "/api/account/avatar"),
        ("DELETE", "/api/account/avatar"),
        ("PUT", "/api/account/avatar/photo"),
        # Their Claude and their Plex. Opening the ten minutes asks inside the route.
        ("POST", "/api/account/claude"),
        ("DELETE", "/api/account/claude"),
        ("DELETE", "/api/account/connections/{public_id}"),
        ("POST", "/oauth/consent"),
        ("POST", "/oauth/consent/options"),
        ("POST", "/api/account/plex"),
        ("POST", "/api/account/plex/check"),
        ("POST", "/api/account/plex/cancel"),
        ("DELETE", "/api/account/plex"),
        ("DELETE", "/api/account/plex/notice"),
        # What they watch, like and ask for.
        ("PUT", "/api/account/playback"),
        ("PUT", "/api/account/taste/note"),
        ("PUT", "/api/account/taste/styles/{key}"),
        ("PUT", "/api/account/taste/seen"),
        ("PUT", "/api/account/taste/invite"),
        ("POST", "/api/account/taste/chat"),
        ("POST", "/api/account/taste/answers"),
        ("POST", "/api/account/taste/picks"),
        ("POST", "/api/account/taste/rewrite"),
        ("POST", "/api/media/redownload"),
        ("POST", "/api/downloads/{key}/forget"),
        ("POST", "/api/recommended/{recommendation_id}/download"),
        ("POST", "/api/search/download"),
        ("POST", "/api/search/assist/searches"),
        ("DELETE", "/api/search/assist/searches"),
        ("PUT", "/api/search/assist/history"),
        ("POST", "/api/search/assist/ask"),
        ("POST", "/api/search/assist/like"),
        ("DELETE", "/api/search/assist/runs/{run_id}"),
        ("POST", "/api/watch/title/{ref}/again"),
        ("POST", "/api/watch/stream"),
        ("POST", "/api/watch/stream/{stream_id}/stop"),
        ("POST", "/api/watch/progress"),
        ("POST", "/api/watch/hover"),
        ("POST", "/api/watch/hover/{hover_id}/stop"),
        ("POST", "/api/cast/stream"),
        ("PUT", "/api/watch/tracks/{rating_key}"),
        ("DELETE", "/api/watch/tracks/{rating_key}"),
        ("POST", "/api/watch/languages/{rating_key}/subtitles"),
        ("POST", "/api/watch/languages/{rating_key}/audio"),
        ("POST", "/api/watch/another-copy/{rating_key}"),
        ("POST", "/api/watch/dismissed/{ref}"),
        ("DELETE", "/api/watch/dismissed/{ref}"),
        ("POST", "/api/watch/watched/{kind}/{key}"),
        ("DELETE", "/api/watch/watched/{kind}/{key}"),
        ("POST", "/api/watch/picks/refresh"),
        ("POST", "/api/watch/picks/{pick_id}/download"),
        ("POST", "/api/watch/picks/{pick_id}/opened"),
        ("PUT", "/api/watch/ratings/{ref}"),
        ("DELETE", "/api/watch/ratings/{ref}"),
        ("POST", "/api/watch/ratings/ask/{rating_key}"),
        ("PUT", "/api/watch/seen/{ref}"),
        ("DELETE", "/api/watch/seen/{ref}"),
        # Their own TVs. Renaming or removing another's, and taking everyone off one, ask inside.
        ("POST", "/api/tvs/pair"),
        ("POST", "/api/tvs/pair/open"),
        ("POST", "/api/tvs/pair/stop"),
        ("PATCH", "/api/tvs/{tv_id}"),
        ("DELETE", "/api/tvs/{tv_id}"),
        ("POST", "/api/tvs/{tv_id}/play"),
        ("POST", "/api/tvs/{tv_id}/commands"),
        ("POST", "/api/tvs/{tv_id}/search"),
        ("POST", "/api/tvs/{tv_id}/together"),
    }
)


def _writing_routes(app) -> set[tuple[str, str]]:
    return {
        (method, route.path_format)
        for route in iter_route_contexts(app.routes)
        for method in (route.methods or set()) - _READS
    }


@pytest.fixture
def app(conn):
    set_connection(conn)
    app = create_app()

    async def reached(scope, receive, send):
        await send({"type": "http.response.start", "status": _REACHED, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app.router.middleware_stack = reached
    return app


@pytest.fixture
def admin(app, conn):
    """An admin with a passkey for the site, signed in, with no touch."""
    create_user(conn, "amy", "password1234", enforce_policy=False)
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', 'https://media.example.com', 0, '2026')"
    )
    conn.execute(
        "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
        " created_at) SELECT 'p', id, x'01', x'00', 'media.example.com', 'iPhone', '2026'"
        " FROM admin_users"
    )
    conn.commit()
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))
    return client


def test_every_change_needs_a_touch_unless_it_is_excepted(app, admin):
    routes = _writing_routes(app)
    assert ("PUT", "/api/settings") in routes
    assert ("POST", "/api/eviction/check-again") in routes

    wrong = []
    for method, template in sorted(routes):
        excepted = (method, template) in _NO_TOUCH | _VIEWER_ROUTES or template.startswith(
            _NO_SESSION
        )
        path = re.sub(r"\{[^}]+\}", "1", template)
        resp = admin.request(method, path, headers=_ORIGIN, follow_redirects=False)
        if excepted:
            if resp.status_code != _REACHED:
                wrong.append((method, template, "stopped", resp.status_code))
        elif resp.status_code != 403 or resp.json().get("error") != "reauth_required":
            wrong.append((method, template, "not asked", resp.status_code))

    assert wrong == []


@pytest.mark.parametrize(
    "path",
    ["/api/media/1/unprotect", "/api/show/1/remove", "/api/watch/manage/tmdb-movie-1/profile"],
)
def test_ending_a_keep_and_changing_a_title_s_quality_rules_are_asked(admin, path):
    resp = admin.post(path, headers=_ORIGIN)

    assert (resp.status_code, resp.json()["error"]) == (403, "reauth_required")


def test_every_exception_names_a_route_that_exists(app):
    assert _NO_TOUCH - _writing_routes(app) == set()


def test_every_change_a_viewer_may_make_has_been_judged_to_reach_nobody_else():
    writing = {(method, path) for method, path in _VIEWER_ROUTES if method not in _READS}

    assert writing - _A_PERSONS_OWN == set()


def test_a_change_to_an_address_no_route_serves_asks_nothing_and_is_not_found(app, admin):
    app.router.middleware_stack = app.router.app  # the real router again

    nowhere = admin.post("/api/nothing-here", headers=_ORIGIN)
    served = admin.post("/api/media/1/unprotect", headers=_ORIGIN)

    assert (nowhere.status_code, nowhere.json()) == (404, {"detail": "Not Found"})
    assert served.status_code == 403
