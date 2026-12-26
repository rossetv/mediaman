"""Hold a sign-in that still has a passkey to make to the pages that finish it."""

from __future__ import annotations

from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mediaman.domain.auth.middleware import resolve_cached_session
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.return_path import safe_return_path
from mediaman.domain.auth.session_store import stage_of
from mediaman.platform.db import get_db
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware._asgi import AnswerFirstMiddleware
from mediaman.web.middleware.viewer_guard import is_ticket_route, run_session_check

#: The calls that make the passkey and save the codes, by method and path.
_CALLS = frozenset(
    {
        ("POST", "/api/account/passkeys/options"),
        ("POST", "/api/account/passkeys"),
        ("POST", "/api/account/recovery-codes"),
        ("POST", "/api/account/recovery-codes/saved"),
    }
)
_PATHS = frozenset(
    {
        "/make-passkey",
        "/login",
        "/force-password-change",
        "/api/auth/passkey",
        "/api/auth/logout",
        "/healthz",
        "/readyz",
        "/unsubscribe",
        "/email/confirm",
    }
)
_PREFIXES = ("/login/", "/api/auth/passkey/", "/static/")


def _enrolling(request: Request, token: str) -> bool:
    """Whether *token* is a valid session that still has a passkey to make.

    One made a viewer since has none to make; the viewer guard holds them to a viewer's pages.
    """
    try:
        conn = get_db()
    except RuntimeError:
        return False
    username = resolve_cached_session(request, conn, token)
    if username is None:
        return False
    return stage_of(conn, token) == "enrol" and get_user_role(conn, username) != "viewer"


def _target(request: Request) -> str:
    """The page that makes a passkey, which goes on to the page asked for once it is done."""
    if request.method in ("GET", "HEAD"):
        query = request.scope.get("query_string", b"").decode("latin-1")
        path = request.url.path
        asked = safe_return_path(f"{path}?{query}" if query else path)
        if asked is not None:
            return "/make-passkey?" + urlencode({"next": asked})
    return "/make-passkey"


class FinishSignInMiddleware(AnswerFirstMiddleware):
    """Send a session still to make a passkey to the page that makes one: a page is redirected
    there, a call is refused with its address."""

    async def answer(self, request: Request) -> Response | None:
        token = read_session_token(request)
        if not token:
            return None
        path = request.url.path
        if (
            path in _PATHS
            or path.startswith(_PREFIXES)
            or (request.method, path) in _CALLS
            or is_ticket_route(request)
        ):
            return None

        # Validation may write, and a write waits on SQLite's lock: off the event loop.
        if not await run_session_check(_enrolling, request, token):
            return None

        if request.method in ("GET", "HEAD"):
            return Response(status_code=302, headers={"Location": _target(request)})
        return JSONResponse(
            {
                "detail": "passkey_required",
                "message": "You must make a passkey before continuing.",
                "redirect": _target(request),
            },
            status_code=403,
        )
