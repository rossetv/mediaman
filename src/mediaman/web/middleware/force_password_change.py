"""Funnel session-bearing requests from flagged admins to the password-
change page.

When an admin signs in with a plaintext password that fails the current
strength policy, the login route flips ``must_change_password`` on
their row. This middleware intercepts every subsequent cookie-bearing
request and routes it to ``/force-password-change`` until the flag is
cleared. See `ForcePasswordChangeMiddleware` for the full set of
allowed paths.
"""

from __future__ import annotations

import json
from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import Response

from mediaman.domain.auth.return_path import safe_return_path
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware._asgi import AnswerFirstMiddleware
from mediaman.web.middleware.viewer_guard import is_ticket_route, run_session_check


def _must_change_password(request: Request, token: str) -> bool:
    """Whether *token* is a valid session of a user flagged to change their password."""
    # Cheap check — avoid importing the DB layer at module load
    # to keep this middleware testable in isolation.
    try:
        from mediaman.domain.auth.middleware import resolve_cached_session
        from mediaman.domain.auth.password_hash import user_must_change_password
        from mediaman.platform.db import get_db
    except ImportError:
        # If the DB / auth submodules cannot even be imported the whole
        # app is in a broken state — the middleware cannot meaningfully
        # gate the request, so fall through. Anything more aggressive
        # would mask the real startup failure with a misleading 500.
        return False

    try:
        conn = get_db()
    except RuntimeError:
        return False

    # Resolve the session ONCE and cache it on ``request.state`` so the
    # downstream route dependency (``get_current_admin`` /
    # ``resolve_page_session``) reuses this result instead of running a
    # second full ``validate_session`` — two SELECTs, two potential
    # ``last_used_at`` writes, two fingerprint computations per
    # authenticated request. The UA-empty handling is unified with
    # the dependencies (``or None``) so BOTH passes feed identical
    # fingerprint inputs and cannot disagree (one evicting, one not).
    username = resolve_cached_session(request, conn, token)
    if username is None:
        return False
    return user_must_change_password(conn, username)


_CONSENT_PATH = "/oauth/consent"


def _funnel_target(request: Request) -> str:
    """The password-change page, which sends a person who was on their way to approve Claude
    back to that approval once the password is changed."""
    if request.url.path == _CONSENT_PATH:
        query = request.scope.get("query_string", b"").decode("latin-1")
        target = safe_return_path(f"{_CONSENT_PATH}?{query}" if query else _CONSENT_PATH)
        if target is not None:
            return "/force-password-change?" + urlencode({"next": target})
    return "/force-password-change"


class ForcePasswordChangeMiddleware(AnswerFirstMiddleware):
    """Funnel flagged admins to /force-password-change.

    When an admin signs in with a plaintext password that fails the
    current strength policy, ``auth_routes.login_submit`` flips the
    ``must_change_password`` flag on their row. Any subsequent
    request that carries their session cookie gets intercepted here:

    - ``GET`` requests for anything other than the force-change page,
      static assets, logout, or the login page itself are 302-
      redirected to ``/force-password-change``.
    - ``POST`` / state-changing methods get a 403 JSON response so
      JS callers see a clean failure rather than a redirect.

    The check is cheap: cookie lookup + single-row SELECT; no
    validation, no HMAC, no crypto.
    """

    # Paths that are always allowed even when a user is flagged —
    # the force-change page itself, its POST, static assets, logout,
    # the login page (so the user can switch accounts if they don't
    # remember their own password), and the kubelet/Docker probes
    # (which carry no session cookie of their own but might collide
    # with one from a stale browser tab on the same origin and would
    # otherwise be redirected away from a 200 healthcheck reply).
    _ALLOWED_PREFIXES = (
        "/force-password-change",
        "/static/",
        "/login",
        "/api/auth/logout",
        "/healthz",
        "/readyz",
    )

    # Exact paths, not prefixes: the unsubscribe and email-change links are authorised by their
    # signed tokens, so a flagged admin opening one from an email must not be bounced away.
    _ALLOWED_PATHS = ("/unsubscribe", "/email/confirm")

    async def answer(self, request: Request) -> Response | None:
        token = read_session_token(request)
        if not token:
            return None

        path = request.url.path
        if path in self._ALLOWED_PATHS or any(
            path == p or path.startswith(p) for p in self._ALLOWED_PREFIXES
        ):
            return None

        if is_ticket_route(request):
            return None

        # Validation may write, and a write waits on SQLite's lock: off the event loop.
        if not await run_session_check(_must_change_password, request, token):
            return None

        # Flagged: funnel.
        if request.method == "GET":
            return Response(
                status_code=302,
                headers={"Location": _funnel_target(request)},
            )
        body = json.dumps(
            {
                "detail": "password_change_required",
                "message": "You must change your password before continuing.",
                "redirect": "/force-password-change",
            }
        ).encode()
        return Response(
            content=body,
            status_code=403,
            media_type="application/json",
        )
