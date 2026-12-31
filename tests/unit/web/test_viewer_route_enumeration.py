"""Every route of the real app either refuses a viewer or is meant for one.

The walk covers ``app.routes`` as ``create_app`` builds it, so a route
added later is refused to viewers unless it is put on the list below.
"""

from __future__ import annotations

import re

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.middleware.viewer_guard import _VIEWER_ROUTES

#: What a viewer may reach, written out independently of the guard.
_VIEWER_MAY_REACH = {
    ("GET", "/"),
    ("HEAD", "/"),
    ("GET", "/watch"),
    ("HEAD", "/watch"),
    *(
        (method, path)
        for method in ("GET", "HEAD")
        for path in (
            "/show/{name}",
            "/show/{name}/{season}",
            "/movie/{name}",
            "/profile",
            "/profile/{section}",
            "/profile/{section}/{sub}",
            "/genre/{slug}",
            "/person/{ref}",
            "/all/{row}",
            "/tvs",
            "/tvs/pair",
        )
    ),
    ("GET", "/settings"),
    ("GET", "/pane/tiles"),
    ("GET", "/pane/downloads"),
    ("GET", "/pane/tvs"),
    ("GET", "/pane/activity"),
    ("GET", "/pane/profile"),
    ("GET", "/watch/show/{show_key}"),
    ("GET", "/watch/movie/{key}"),
    ("GET", "/watch/play/{rating_key}"),
    ("GET", "/api/watch/search"),
    ("GET", "/api/account/connections"),
    ("DELETE", "/api/account/connections/{public_id}"),
    ("GET", "/oauth/authorize"),
    ("GET", "/oauth/consent"),
    ("POST", "/oauth/consent"),
    ("POST", "/api/media/redownload"),
    ("GET", "/api/watch/thumb/{rating_key}"),
    ("GET", "/api/watch/img/tmdb/{size}/{name}"),
    ("GET", "/api/img/tmdb/{size}/{name}"),
    ("GET", "/api/watch/search/tmdb"),
    ("GET", "/api/watch/similar"),
    ("GET", "/api/watch/discover"),
    ("GET", "/api/watch/title/{ref}"),
    ("GET", "/api/watch/title/{ref}/ratings"),
    ("GET", "/api/watch/title/{ref}/collection"),
    ("GET", "/api/watch/title/{ref}/season/{number}"),
    ("GET", "/api/watch/title/{ref}/now"),
    ("GET", "/api/watch/title/{ref}/find"),
    ("POST", "/api/watch/title/{ref}/again"),
    ("GET", "/api/watch/recommended"),
    ("POST", "/api/watch/stream"),
    ("GET", "/api/watch/stream/{stream_id}/index.m3u8"),
    ("GET", "/api/watch/stream/{stream_id}/seg/{name}"),
    ("GET", "/api/watch/stream/{stream_id}/subtitles/{track_id}.vtt"),
    ("POST", "/api/watch/stream/{stream_id}/stop"),
    ("POST", "/api/watch/progress"),
    ("POST", "/api/watch/hover"),
    ("GET", "/api/watch/hover/{hover_id}/index.m3u8"),
    ("GET", "/api/watch/hover/{hover_id}/seg/{name}"),
    ("POST", "/api/watch/hover/{hover_id}/stop"),
    ("POST", "/api/cast/stream"),
    ("GET", "/api/watch/tracks/{rating_key}"),
    ("PUT", "/api/watch/tracks/{rating_key}"),
    ("DELETE", "/api/watch/tracks/{rating_key}"),
    ("GET", "/api/watch/languages/{rating_key}"),
    ("GET", "/api/watch/languages/{rating_key}/subtitles"),
    ("POST", "/api/watch/languages/{rating_key}/subtitles"),
    ("GET", "/api/watch/languages/{rating_key}/audio"),
    ("POST", "/api/watch/languages/{rating_key}/audio"),
    ("GET", "/api/watch/another-copy/{rating_key}"),
    ("POST", "/api/watch/another-copy/{rating_key}"),
    ("GET", "/api/account/playback"),
    ("PUT", "/api/account/playback"),
    ("PUT", "/api/account/taste/note"),
    ("PUT", "/api/account/taste/styles/{key}"),
    ("POST", "/api/account/taste/chat"),
    ("GET", "/api/account/taste/portrait"),
    ("PUT", "/api/account/taste/seen"),
    ("PUT", "/api/account/taste/invite"),
    ("GET", "/api/account/taste/know"),
    ("POST", "/api/account/taste/answers"),
    ("POST", "/api/account/taste/picks"),
    ("POST", "/api/account/taste/rewrite"),
    ("POST", "/api/watch/picks/{pick_id}/opened"),
    ("GET", "/tv"),
    ("GET", "/pair"),
    ("POST", "/api/tvs/pair"),
    ("POST", "/api/tvs/pair/open"),
    ("POST", "/api/tvs/pair/stop"),
    ("GET", "/api/tvs"),
    ("GET", "/api/tvs/{tv_id}"),
    ("PATCH", "/api/tvs/{tv_id}"),
    ("DELETE", "/api/tvs/{tv_id}"),
    ("POST", "/api/tvs/{tv_id}/play"),
    ("POST", "/api/tvs/{tv_id}/commands"),
    ("POST", "/api/tvs/{tv_id}/search"),
    ("POST", "/api/tvs/{tv_id}/together"),
    ("GET", "/api/tvs/{tv_id}/chapter/{rating_key}/{n}.jpg"),
    ("POST", "/api/tv/device/code"),
    ("POST", "/api/tv/device/code/drop"),
    ("POST", "/api/tv/device/poll"),
    ("POST", "/api/tv/device/ask"),
    ("POST", "/api/tv/device/unpair"),
    ("POST", "/api/tv/device/check"),
    ("GET", "/api/tv/device/art/{play_id}"),
    ("GET", "/api/tv/device/avatar/{tv_id}/{user_id}"),
    # Token-only like those above: no session opens them, so the guard lets them by and each
    # refuses with a 404 without the TV's token (or, for a picture, its signed key).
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
    ("GET", "/api/watch/stream/{stream_id}/preview/{n}"),
    ("GET", "/api/watch/stream/{stream_id}/chapter/{n}.jpg"),
    ("POST", "/api/watch/dismissed/{ref}"),
    ("DELETE", "/api/watch/dismissed/{ref}"),
    ("POST", "/api/watch/watched/{kind}/{key}"),
    ("DELETE", "/api/watch/watched/{kind}/{key}"),
    ("GET", "/api/watch/library/{kind}/row"),
    ("GET", "/api/watch/again"),
    ("GET", "/api/watch/asked"),
    ("POST", "/api/watch/picks/refresh"),
    ("GET", "/api/watch/picks/refresh"),
    ("POST", "/api/watch/picks/{pick_id}/download"),
    ("GET", "/api/watch/explore"),
    ("GET", "/api/watch/next"),
    ("GET", "/api/watch/person/{person_id}"),
    ("GET", "/api/watch/preview/{ref}"),
    ("GET", "/api/watch/ratings"),
    ("PUT", "/api/watch/ratings/{ref}"),
    ("DELETE", "/api/watch/ratings/{ref}"),
    ("POST", "/api/watch/ratings/ask/{rating_key}"),
    ("PUT", "/api/watch/seen/{ref}"),
    ("DELETE", "/api/watch/seen/{ref}"),
    ("GET", "/search"),
    ("POST", "/api/search/download"),
    ("GET", "/api/search/assist"),
    ("POST", "/api/search/assist/searches"),
    ("DELETE", "/api/search/assist/searches"),
    ("GET", "/api/search/assist/history"),
    ("PUT", "/api/search/assist/history"),
    ("POST", "/api/search/assist/ask"),
    ("POST", "/api/search/assist/like"),
    ("GET", "/api/search/assist/runs/{run_id}"),
    ("DELETE", "/api/search/assist/runs/{run_id}"),
    ("GET", "/api/search/assist/tonight"),
    ("GET", "/api/search/assist/tonight/elsewhere"),
    ("GET", "/downloads"),
    ("GET", "/api/downloads"),
    ("GET", "/api/downloads/strip"),
    ("POST", "/api/downloads/{key}/forget"),
    ("GET", "/api/download/status"),
    ("GET", "/recommended"),
    ("POST", "/api/recommended/{recommendation_id}/download"),
    ("GET", "/api/poster/{rating_key}"),
    ("GET", "/history"),
    ("GET", "/api/history"),
    ("GET", "/api/history/menu"),
    ("GET", "/account"),
    ("GET", "/api/account/plex"),
    ("POST", "/api/account/plex"),
    ("DELETE", "/api/account/plex"),
    ("POST", "/api/account/plex/check"),
    ("POST", "/api/account/plex/cancel"),
    ("DELETE", "/api/account/plex/notice"),
    ("PUT", "/api/account/avatar"),
    ("DELETE", "/api/account/avatar"),
    ("PUT", "/api/account/avatar/photo"),
    ("GET", "/api/avatars/{user_id}"),
    ("POST", "/api/users/change-password"),
    ("PATCH", "/api/users/me/email"),
    ("POST", "/api/users/me/email/resend"),
    ("DELETE", "/api/users/me/email/pending"),
    ("GET", "/api/users/me/notifications"),
    ("PATCH", "/api/users/me/notifications"),
    ("POST", "/api/users/me/email-prompt"),
    ("GET", "/api/users/sessions"),
    ("POST", "/api/users/sessions/revoke-others"),
    ("DELETE", "/api/users/sessions/{public_id}"),
    ("POST", "/api/auth/reauth"),
    ("GET", "/login"),
    ("POST", "/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/force-password-change"),
    ("POST", "/force-password-change"),
    ("GET", "/healthz"),
    ("GET", "/readyz"),
    ("GET", "/keep/{token}"),
    ("GET", "/download/{token}"),
    ("POST", "/download/{token}"),
    ("GET", "/email/confirm"),
    ("POST", "/email/confirm"),
    ("GET", "/unsubscribe"),
    ("POST", "/unsubscribe"),
}
#: What signing in, proving who you are and connecting a Claude are served at.
_SIGN_IN_ADDRESSES = {
    ("GET", "/login/step"),
    ("POST", "/login/code"),
    ("POST", "/login/recovery"),
    ("POST", "/login/step/passkey"),
    ("POST", "/api/auth/passkey/options"),
    ("POST", "/api/auth/passkey"),
    ("GET", "/make-passkey"),
    ("GET", "/api/account/security"),
    ("POST", "/api/account/passkeys/options"),
    ("POST", "/api/account/passkeys"),
    ("DELETE", "/api/account/passkeys/{public_id}"),
    ("PUT", "/api/account/passkeys/{public_id}/name"),
    ("POST", "/api/account/recovery-codes"),
    ("POST", "/api/account/recovery-codes/saved"),
    ("POST", "/api/account/two-step"),
    ("POST", "/api/account/two-step/confirm"),
    ("DELETE", "/api/account/two-step"),
    ("POST", "/api/auth/touch/options"),
    ("POST", "/api/auth/touch"),
    ("GET", "/api/account/claude"),
    ("POST", "/api/account/claude"),
    ("DELETE", "/api/account/claude"),
    ("POST", "/oauth/consent/options"),
}
_VIEWER_PREFIXES = ("/static/",)

_ORIGIN = {"origin": "http://testserver"}


def _viewer_may_reach(method: str, template: str) -> bool:
    if template.startswith(_VIEWER_PREFIXES):
        return True
    return (method, template) in _VIEWER_MAY_REACH | _SIGN_IN_ADDRESSES


def _routes(app) -> list[tuple[str, str]]:
    """Every ``(method, path template)`` the app serves; a mount counts as GET."""
    pairs = []
    for route in iter_route_contexts(app.routes):
        for method in sorted(route.methods or {"GET"}):
            pairs.append((method, route.path_format))
    return pairs


def _concrete(template: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", template)


def test_every_route_refuses_a_viewer_unless_it_is_meant_for_one(guarded_app, conn, viewer_client):
    app, reached = guarded_app
    client = viewer_client(app, conn)
    routes = _routes(app)
    assert ("GET", "/settings") in routes
    assert ("POST", "/api/downloads/{key}/stop") in routes

    wrong = []
    for method, template in routes:
        path = _concrete(template)
        reached.clear()
        resp = client.request(method, path, headers=_ORIGIN, follow_redirects=False)
        if _viewer_may_reach(method, template):
            if resp.status_code != 204 or not reached:
                wrong.append((method, template, "blocked", resp.status_code))
            continue
        if reached:
            wrong.append((method, template, "handler reached", resp.status_code))
        elif method in ("GET", "HEAD") and not template.startswith(("/api/", "/pane/")):
            if (resp.status_code, resp.headers.get("location")) != (303, "/"):
                wrong.append((method, template, "not redirected", resp.status_code))
        elif (resp.status_code, resp.json()) != (403, {"error": "forbidden"}):
            wrong.append((method, template, "not 403", resp.status_code))

    assert wrong == []


def test_a_viewer_is_let_to_every_address_of_signing_in_and_of_their_own_security():
    missing = _SIGN_IN_ADDRESSES - _VIEWER_ROUTES

    assert missing == set()


def test_a_password_to_change_comes_before_the_passkey_and_the_role_before_the_touch(conn):
    set_connection(conn)
    order = [
        "ForcePasswordChangeMiddleware",
        "FinishSignInMiddleware",
        "ViewerGuardMiddleware",
        "AdminTouchMiddleware",
    ]

    # outermost first, as a request meets them
    met = [layer.cls.__name__ for layer in create_app().user_middleware]

    assert [name for name in met if name in order] == order


def test_an_admin_reaches_every_route(guarded_app, conn, authed_client):
    app, reached = guarded_app
    client = authed_client(app, conn)
    routes = _routes(app)

    blocked = []
    for method, template in routes:
        reached.clear()
        resp = client.request(method, _concrete(template), headers=_ORIGIN, follow_redirects=False)
        if resp.status_code != 204 or not reached:
            blocked.append((method, template, resp.status_code))

    assert blocked == []


@pytest.mark.parametrize(
    "prefix",
    [
        "/api/account/avatar",
        "/api/avatars/",
        "/api/watch/ratings",
        "/api/watch/seen/",
        "/api/search/assist",
        "/api/history",
        "/api/history/menu",
    ],
)
def test_a_persons_own_data_is_not_answered_signed_out(conn, prefix):
    set_connection(conn)
    app = create_app()
    client = TestClient(app)
    routes = [r for r in _routes(app) if r[1].startswith(prefix)]
    assert routes

    answered = [
        (method, template)
        for method, template in routes
        if client.request(method, _concrete(template), headers=_ORIGIN).status_code != 401
    ]

    assert answered == []
