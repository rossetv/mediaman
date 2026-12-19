"""FastAPI authentication dependency functions.

Exports FastAPI/callable dependency functions that all callers should
prefer over raw ``validate_session`` calls — they guarantee fingerprint
binding (User-Agent + client IP) is consistently applied:

`get_current_admin`
    Strict dependency: returns the username of an admin, raises ``401``
    without a session and ``403`` for any other role.

`get_current_user`
    Like the above for any valid session, viewers included. Use in the
    endpoints a viewer may reach.

`get_optional_user`
    Soft dependency: returns username or ``None``, never raises.
    Use in endpoints that adjust their response for authenticated
    vs. anonymous visitors (e.g. HTMX partials with extra controls).

`get_optional_user_from_token`
    Non-FastAPI variant of the above; accepts a raw token string and
    an optional `starlette.requests.Request`.  Used in routes
    that extract the cookie manually before the dependency injection
    layer runs.

`resolve_page_session`
    Page-route helper that returns ``(username, conn)`` on success or a
    redirect to sign-in (302) for unauthenticated callers, which leads
    back to the page they asked for.
    Centralises the cookie → ``validate_session`` → redirect dance every
    page handler needs.

`resolve_admin_page_session`
    `resolve_page_session` for admin-only pages: a signed-in non-admin is
    redirected to Watch instead of being served the page.

`is_admin`
    Convenience predicate over `get_optional_user_from_token` that
    pulls the session cookie off the request itself.  Used by
    page-rendering routes that toggle admin-only UI affordances on or off
    without rejecting anonymous callers (keep and kept).

`LANDING_PATH`
    Where a user lands after signing in.
"""

from __future__ import annotations

import sqlite3
from urllib.parse import quote, urlencode

from fastapi import Depends, HTTPException, Request
from starlette.responses import RedirectResponse

from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.return_path import safe_return_path
from mediaman.domain.auth.session_store import validate_session
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.web.cookies import read_session_token

# Alias for the resolve_page_session return union, used for type annotations at call sites.
PageSession = tuple[str, sqlite3.Connection] | RedirectResponse

#: Where a user lands after signing in with no page to go back to.
LANDING_PATH = "/"

#: What an open page asks for by itself on every page, which is no sign of anyone there.
_PASSIVE_PATHS = frozenset({"/api/downloads/strip"})
#: What an open page reads again and again by itself while a panel is open: the TVs and what
#: they play, the downloads, a copy being looked for, the server's activity. They keep the
#: session alive, as a phone left on the remote through a film must stay signed in, but are no
#: use of mediaman. Writes to them are someone pressing something.
_POLLED_READS = frozenset({"/api/tvs", "/api/downloads", "/api/activity", "/api/activity/history"})
_POLLED_READ_PREFIXES = ("/api/tvs/", "/api/watch/another-copy/")


def _is_poll(request: Request) -> bool:
    path = request.scope["path"]
    return request.scope.get("method") == "GET" and (
        path in _POLLED_READS or path.startswith(_POLLED_READ_PREFIXES)
    )


#: Attribute name under which the resolved-session cache is stashed on
#: ``request.state``. Stored as a ``(token, username | None)`` tuple so a
#: stale entry for a different token is never reused.
_SESSION_CACHE_ATTR = "_mm_resolved_session"

#: Set on ``request.state`` when this request's session was deleted for a broken client binding.
_FINGERPRINT_DROP_ATTR = "_mm_fingerprint_dropped"


def resolve_cached_session(
    request: Request | None,
    conn: sqlite3.Connection,
    token: str,
) -> str | None:
    """Validate *token* once per request, caching the result on ``request.state``.

    A cookie-bearing request is validated by the
    ``ForcePasswordChangeMiddleware`` AND again by the route dependency.
    Without this cache that is two full ``validate_session`` passes — two
    SELECTs, two potential ``last_used_at`` writes, two fingerprint
    computations — and, worse, a fingerprint-eviction race if the two
    call sites feed different inputs.

    The cache key is the raw token: if the same request somehow carries a
    different token at the second call site the cache is bypassed and a
    fresh validation runs. The UA/IP fingerprint inputs are derived here,
    once, with the unified ``or None`` empty-handling so every caller sees
    identical inputs.
    """
    if request is not None:
        cached = getattr(request.state, _SESSION_CACHE_ATTR, None)
        if cached is not None and cached[0] == token:
            username: str | None = cached[1]
            return username

    if request is not None:
        user_agent = request.headers.get("user-agent") or None
        client_ip = get_client_ip(request) or None
    else:
        user_agent = None
        client_ip = None

    username = validate_session(
        conn,
        token,
        user_agent=user_agent,
        client_ip=client_ip,
        request_supplied=request is not None,
        extend=request is None or request.scope["path"] not in _PASSIVE_PATHS,
        used=request is None or not _is_poll(request),
        on_fingerprint_drop=(
            None
            if request is None
            else lambda: setattr(request.state, _FINGERPRINT_DROP_ATTR, True)
        ),
    )
    if request is not None:
        setattr(request.state, _SESSION_CACHE_ATTR, (token, username))
    return username


def checked_session_user(request: Request, token: str) -> str | None:
    """Return the user *token* was validated as while *request* was answered.

    None when it was refused, and when nothing checked it: this validates nothing itself.
    """
    cached = getattr(request.state, _SESSION_CACHE_ATTR, None)
    username: str | None = cached[1] if cached is not None and cached[0] == token else None
    return username


def get_current_user(
    request: Request,
    session_token: str | None = Depends(read_session_token),
) -> str:
    """FastAPI dependency — returns the username of any valid session (admin or viewer) or raises 401.

    Reuses the request-scoped session cache (populated by the
    force-password-change middleware) so a cookie-bearing request is
    validated only ONCE; on a cache miss it validates with the same
    unified ``or None`` UA/IP fingerprint inputs. Uniform
    ``Not authenticated`` error (no separate "Session expired" leak).
    """
    if not session_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    conn = get_db()
    username = resolve_cached_session(request, conn, session_token)
    if username is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return username


def get_current_admin(
    request: Request,
    session_token: str | None = Depends(read_session_token),
) -> str:
    """FastAPI dependency — returns the username of an admin session, 401 without a session
    and 403 for any other role (a viewer, or an account whose role is unknown).

    Backs up ``ViewerGuardMiddleware`` so an admin API stays closed to viewers even if the
    guard's allowlist is widened or the middleware is not installed.
    """
    username = get_current_user(request, session_token)
    if get_user_role(get_db(), username) != "admin":
        raise HTTPException(status_code=403, detail="Forbidden")
    return username


def get_optional_user(
    request: Request,
    session_token: str | None = Depends(read_session_token),
) -> str | None:
    """FastAPI dependency — returns username or None (no error).

    ``request`` is required so fingerprint + client-IP binding can be
    checked. Callers that want to skip the Request dependency can use
    `get_optional_user_from_token` directly with a raw token.
    """
    return get_optional_user_from_token(session_token, request=request)


def get_optional_user_from_token(
    session_token: str | None,
    *,
    request: Request | None = None,
) -> str | None:
    """Non-FastAPI entrypoint for "validate a session, nullable".

    Used where the token is already pulled out of cookies manually
    (e.g. the keep page). Fingerprint binding fails closed: if a
    fingerprint-bound session is validated without a request (no UA/IP),
    the binding cannot be verified and the session is rejected rather than
    silently passed. Supply ``request`` for any caller that must validate
    a fingerprinted session.
    """
    if not session_token:
        return None
    conn = get_db()
    return resolve_cached_session(request, conn, session_token)


def _login_path(request: Request, *, refused: bool = False) -> str:
    """The sign-in address that leads back to the page *request* asked for.

    It says why when the session was just dropped for safety (``out=safety``), or when
    the session cookie sent was *refused* otherwise (``out=expired``).
    The address's hash never reaches the server: the browser carries it over each redirect.
    """
    params: dict[str, str] = {}
    if getattr(request.state, _FINGERPRINT_DROP_ATTR, False) is True:
        params["out"] = "safety"
    elif refused:
        params["out"] = "expired"
    if request.method == "GET":
        target = quote(request.scope["path"], safe="/:@!$&'()*+,;=~")
        query = request.scope.get("query_string", b"").decode("latin-1")
        if query:
            target += "?" + query
        if target != LANDING_PATH and safe_return_path(target) is not None:
            params["next"] = target
    return "/login?" + urlencode(params) if params else "/login"


def resolve_page_session(
    request: Request,
) -> PageSession:
    """Resolve a session cookie for page routes with fingerprint binding.

    Returns ``(username, conn)`` on a valid session, or a redirect (302) to
    sign-in and back otherwise. Every page route uses this helper so the
    UA/IP fingerprint check is always applied.
    """
    token = read_session_token(request)
    if not token:
        return RedirectResponse(_login_path(request), status_code=302)
    conn = get_db()
    username = resolve_cached_session(request, conn, token)
    if username is None:
        return RedirectResponse(_login_path(request, refused=True), status_code=302)
    return username, conn


def resolve_admin_page_session(request: Request) -> PageSession:
    """Like `resolve_page_session`, but a non-admin is redirected to Watch (303).

    Admin pages use this so they refuse a viewer on their own, as the admin
    APIs do, rather than relying on the viewer guard alone.
    """
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    if get_user_role(conn, username) != "admin":
        return RedirectResponse(LANDING_PATH, status_code=303)
    return resolved


def is_admin(request: Request) -> bool:
    """Return True when *request* carries a valid session cookie of an admin user.

    Used by page routes that gate admin-only UI affordances without
    rejecting anonymous visitors (keep, kept).
    """
    username = get_optional_user_from_token(read_session_token(request), request=request)
    if username is None:
        return False
    return get_user_role(get_db(), username) == "admin"
