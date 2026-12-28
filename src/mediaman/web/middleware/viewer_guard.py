"""Default-deny gate for accounts whose role is not ``admin``.

Every request with a valid session gets ``request.state.username`` and
``request.state.user_role`` here, read fresh from the database so a
demotion applies on the very next request. A non-admin reaches only the
routes on the viewer allowlist; any other page redirects to Watch
and any other call or pane answers 403 before the route runs.

The allowlist is matched on HTTP method plus the matched route's path
template, never on the raw path, so a lookalike such as ``/watchx`` or a
dot-segment such as ``/api/watch/../settings`` cannot borrow an
allowlisted prefix: it matches no allowlisted route and is refused.
"""

from __future__ import annotations

from collections.abc import Callable

import anyio
import anyio.to_thread
from fastapi.routing import iter_route_contexts
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Match

from mediaman.domain.auth.middleware import LANDING_PATH, resolve_cached_session
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.platform.db import get_db
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware._asgi import AnswerFirstMiddleware

#: ``(method, path template)`` pairs a viewer may reach. The public token
#: pages, login, logout, health and force-password-change need no session
#: at all; they are listed so a viewer whose browser sends its cookie
#: along is not turned away from them.
_VIEWER_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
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
        ("GET", "/watch/show/{show_key}"),
        ("GET", "/watch/movie/{key}"),
        ("GET", "/watch/play/{rating_key}"),
        ("GET", "/api/watch/search"),
        # Download again of a film evicted for room; the route refuses a viewer anything else.
        ("POST", "/api/media/redownload"),
        ("GET", "/api/watch/thumb/{rating_key}"),
        ("GET", "/api/watch/img/tmdb/{size}/{name}"),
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
        ("GET", "/api/watch/asked"),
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
        ("GET", "/api/watch/stream/{stream_id}/preview/{n}"),
        ("GET", "/api/watch/stream/{stream_id}/chapter/{n}.jpg"),
        ("POST", "/api/watch/dismissed/{ref}"),
        ("DELETE", "/api/watch/dismissed/{ref}"),
        ("POST", "/api/watch/watched/{kind}/{key}"),
        ("DELETE", "/api/watch/watched/{kind}/{key}"),
        ("GET", "/api/watch/library/{kind}/row"),
        ("GET", "/api/watch/again"),
        ("POST", "/api/watch/picks/refresh"),
        ("GET", "/api/watch/picks/refresh"),
        ("POST", "/api/watch/picks/{pick_id}/download"),
        ("POST", "/api/watch/picks/{pick_id}/opened"),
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
        ("GET", "/api/img/tmdb/{size}/{name}"),
        ("GET", "/settings"),
        ("GET", "/pane/tiles"),
        ("GET", "/pane/downloads"),
        ("GET", "/pane/tvs"),
        ("GET", "/pane/activity"),
        ("GET", "/pane/profile"),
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
        ("GET", "/api/account/connections"),
        ("DELETE", "/api/account/connections/{public_id}"),
        ("GET", "/oauth/authorize"),
        ("GET", "/oauth/consent"),
        ("POST", "/oauth/consent"),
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
        ("POST", "/api/auth/logout"),
        ("GET", "/force-password-change"),
        ("POST", "/force-password-change"),
        ("GET", "/healthz"),
        ("GET", "/readyz"),
        ("GET", "/keep/{token}"),
        ("GET", "/email/confirm"),
        ("POST", "/email/confirm"),
        ("GET", "/download/{token}"),
        ("POST", "/download/{token}"),
        ("GET", "/unsubscribe"),
        ("POST", "/unsubscribe"),
    }
)

#: Template prefixes a viewer may reach with any method. Each ends in
#: ``/`` so it covers whole path segments only.
_VIEWER_PREFIXES: tuple[str, ...] = ("/static/",)


def _matched_template(request: Request, *, path: str | None = None) -> str | None:
    """Return the path template of the route that will serve *request*, if any.

    Only a full match (path and method) counts, as the router would pick
    it; a path served under another method has no template here. *path*
    matches that path in place of the request's own.
    """
    scope = request.scope if path is None else {**request.scope, "path": path}
    for route in iter_route_contexts(request.app.routes):
        match, _ = route.matches(scope)
        if match == Match.FULL:
            template: str | None = route.path_format
            return template
    return None


def is_ticket_route(request: Request) -> bool:
    """True when *request* is for a TV's own page, or a ticket in the address or a TV's own token,
    and no session, will authorise it.

    A TV may send the cookie of the person who cast to it, which checking would end, since the
    TV's browser and address are not the ones the session is bound to.
    """
    # Walking the routes is slow; the match alone decides.
    path = request.scope["path"]
    if path == "/tv":
        return request.method in ("GET", "HEAD")
    if "/api/cast/" not in path and "/api/tv/device/" not in path:
        return False
    template = _matched_template(request)
    return template is not None and template.startswith(("/api/cast/{ticket}/", "/api/tv/device/"))


def _viewer_may_reach(method: str, template: str | None) -> bool:
    """True when a non-admin may reach the route *template* with *method*."""
    if template is None:
        return False
    if (method, template) in _VIEWER_ROUTES:
        return True
    return template.startswith(_VIEWER_PREFIXES)


def _session_role(request: Request, token: str) -> tuple[str, str] | None:
    """The username and role (``admin`` or ``viewer``) of a valid session, or None."""
    try:
        conn = get_db()
    except RuntimeError:
        return None
    username = resolve_cached_session(request, conn, token)
    if username is None:
        return None
    return username, "admin" if get_user_role(conn, username) == "admin" else "viewer"


# Session checks run before routing, so they get threads of their own: behind route handlers
# holding the shared pool, every request would otherwise queue here first.
_SESSION_CHECKS = anyio.CapacityLimiter(8)


async def run_session_check[T](func: Callable[..., T], *args: object) -> T:
    """Run a blocking session check on the middleware's own threads."""
    return await anyio.to_thread.run_sync(func, *args, limiter=_SESSION_CHECKS)


class ViewerGuardMiddleware(AnswerFirstMiddleware):
    """Put the session's user and role on the request; refuse non-admins off the allowlist."""

    async def answer(self, request: Request) -> Response | None:
        token = read_session_token(request)
        if not token:
            return None

        if is_ticket_route(request):
            return None

        template = _matched_template(request)
        # Static files render nothing role-dependent; skip the session lookup.
        if template is not None and template.startswith("/static/"):
            return None

        # Validation may write, and a write waits on SQLite's lock: off the event loop.
        signed_in = await run_session_check(_session_role, request, token)
        if signed_in is None:
            return None

        username, role = signed_in
        request.state.username = username
        request.state.user_role = role

        path = request.url.path
        if template is None and request.method in ("GET", "HEAD") and path.endswith("/"):
            # The router sends a slashed address to its slashless route; the allowlist
            # judges that route, so the slash buys a viewer nothing more.
            template = _matched_template(request, path=request.scope["path"][:-1])

        if role == "admin" or _viewer_may_reach(request.method, template):
            return None

        # A pane and a call are answered as refused; only a page leads elsewhere.
        fetched = path == "/api" or path.startswith(("/api/", "/pane/"))
        if request.method in ("GET", "HEAD") and not fetched:
            return RedirectResponse(LANDING_PATH, status_code=303)
        return JSONResponse({"error": "forbidden"}, status_code=403)
