"""Web package — ASGI middleware orchestration for the FastAPI app.

The middleware classes themselves live in
`mediaman.web.middleware.*`; this module is the thin orchestrator
that registers them on the app in the right order.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from starlette.middleware.trustedhost import TrustedHostMiddleware

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


_LOOPBACK_HOSTS = ("localhost", "127.0.0.1")


def _parse_allowed_hosts(raw: str | None) -> list[str]:
    """Parse ``MEDIAMAN_ALLOWED_HOSTS`` into a Starlette ``allowed_hosts`` list.

    The env var accepts a comma-separated list of hostnames (with or
    without surrounding whitespace).  An empty / unset value is
    interpreted as ``["*"]`` — i.e. accept any Host header — to keep
    backward compatibility with deployments that have not yet pinned a
    hostname.  A ``*`` entry inside the list is also passed through so
    operators can keep wildcard mode but still re-export the var with a
    comment.

    When a real allowlist is supplied we always append loopback
    (``localhost`` / ``127.0.0.1``) so the in-container Docker healthcheck
    — which probes ``http://localhost:PORT/healthz`` and therefore sends
    ``Host: localhost`` — is not rejected the moment an operator pins a
    public hostname.  A loopback Host header from an *external* client is
    a non-vector: it can only poison absolute URLs the attacker builds
    for themselves, and the probe itself is loopback-only.

    Hostnames are case-folded because the HTTP host comparison Starlette
    performs is case-insensitive in spec but case-sensitive in code.
    """
    if not raw:
        return ["*"]
    hosts = [h.strip().lower() for h in raw.split(",") if h.strip()]
    if not hosts:
        return ["*"]
    for loopback in _LOOPBACK_HOSTS:
        if loopback not in hosts:
            hosts.append(loopback)
    return hosts


def register_security_middleware(app: FastAPI) -> None:
    from mediaman.web.middleware.admin_touch import AdminTouchMiddleware
    from mediaman.web.middleware.body_size import BodySizeLimitMiddleware
    from mediaman.web.middleware.compress import CompressMiddleware
    from mediaman.web.middleware.csrf import CSRFOriginMiddleware
    from mediaman.web.middleware.finish_sign_in import FinishSignInMiddleware
    from mediaman.web.middleware.force_password_change import ForcePasswordChangeMiddleware
    from mediaman.web.middleware.known_device import KnownDeviceMiddleware
    from mediaman.web.middleware.obscure_405 import Obscure405Middleware
    from mediaman.web.middleware.own_failure import OwnFailureMiddleware
    from mediaman.web.middleware.request_timing import RequestTimingMiddleware
    from mediaman.web.middleware.security_headers import SecurityHeadersMiddleware
    from mediaman.web.middleware.strict_session_cookie import StrictSessionCookieMiddleware
    from mediaman.web.middleware.tv_browser import TvBrowserMiddleware
    from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware

    # Order matters: add_middleware is LIFO — the last call added is the
    # outermost middleware.  Execution order (outermost → innermost):
    #   RequestTiming: times the whole answer, refusals by the others included.
    #   Compress: compresses the answer as every other middleware left it.
    #   KnownDevice: adds its cookie only to an answer SecurityHeaders has marked
    #     no-store, so it must see that header: outside it.
    #   SecurityHeaders: wraps everything below so even 400 / 413 / 403 error
    #     responses from inner middlewares carry the security headers.
    #   TrustedHost: hostile Host: header rejected before anything else reads it.
    #   BodySizeLimit: caps the body before inner middlewares spend cycles
    #     on a multi-gigabyte upload.
    #   Obscure405: rewrites /api/* 405 → 401 before CSRF sees the response.
    #   CSRFOrigin: rejects cross-origin mutations before handlers run.
    #   TvBrowser: sends a TV's browser from the front door to /tv, before
    #     ForcePasswordChange could send it to a form made for a keyboard.
    #   ForcePasswordChange: funnels flagged admins to the change page.
    #   FinishSignIn: holds an unfinished sign-in to the pages that finish it;
    #     inside ForcePasswordChange so a flagged password is changed first.
    #   StrictSessionCookie: sets a Strict session cookie again as Lax on the
    #     pages ViewerGuard found a session for.
    #   ViewerGuard: keeps non-admins to the viewer allowlist; inside
    #     ForcePasswordChange so a flagged viewer is funnelled first.
    #   AdminTouch: asks for an admin's passkey; inside ViewerGuard, which puts
    #     the role on the request that it goes by.
    #   OwnFailure: a press a route answers 502 or 504 is answered 500, so
    #     that a proxy leaves the reason in it.
    app.add_middleware(OwnFailureMiddleware)
    app.add_middleware(AdminTouchMiddleware)
    app.add_middleware(ViewerGuardMiddleware)
    app.add_middleware(StrictSessionCookieMiddleware)
    app.add_middleware(FinishSignInMiddleware)
    app.add_middleware(ForcePasswordChangeMiddleware)
    app.add_middleware(TvBrowserMiddleware)
    app.add_middleware(CSRFOriginMiddleware)
    app.add_middleware(Obscure405Middleware)
    # BodySizeLimit must be added BEFORE SecurityHeaders so that
    # SecurityHeaders is outermost of the two.
    # Starlette's add_middleware is LIFO — last added is outermost.
    # With this ordering the execution chain is:
    #   RequestTiming → Compress → KnownDevice → SecurityHeaders → TrustedHost → BodySizeLimit
    #     → Obscure405 → CSRF → TvBrowser
    #     → ForcePasswordChange → FinishSignIn
    #     → StrictSessionCookie
    #     → ViewerGuard → AdminTouch → OwnFailure
    # SecurityHeaders wraps the send of everything inside it, so 413 responses
    # (emitted directly by BodySizeLimit's raw ASGI send) have the security
    # headers added before egress.
    app.add_middleware(BodySizeLimitMiddleware)

    raw_allowed_hosts = os.environ.get("MEDIAMAN_ALLOWED_HOSTS", "")
    allowed_hosts = _parse_allowed_hosts(raw_allowed_hosts)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(KnownDeviceMiddleware)
    app.add_middleware(CompressMiddleware)
    app.add_middleware(RequestTimingMiddleware)
    if allowed_hosts == ["*"]:
        # The default of ``*`` keeps the door open for operators who
        # haven't yet pinned a hostname, but a Host-header attacker
        # can poison anything we build from ``request.url`` (CSRF
        # comparisons, cookie domains, generated absolute links).
        # Log once at startup so the gap is at least *visible*.
        logger.warning(
            "MEDIAMAN_ALLOWED_HOSTS is unset; the app will accept any Host: header. "
            "Set MEDIAMAN_ALLOWED_HOSTS=mediaman.example.com,... to lock this down."
        )


__all__ = [
    "register_security_middleware",
]
