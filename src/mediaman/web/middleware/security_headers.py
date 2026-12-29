"""Security response headers + per-request CSP nonce middleware.

Owns the always-on response headers (CSP, X-Frame-Options, Referrer-
Policy, Permissions-Policy, COOP, HSTS) and the per-request CSP nonce
that route handlers / Jinja templates pull off ``request.state``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
from functools import partial

from starlette.datastructures import MutableHeaders
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

# Content Security Policy — per-request nonce strategy.
#
# Every page-level inline ``<script>`` block lives in an
# external file under ``static/js/``. The only remaining inline scripts
# in templates are ``<script type="application/json">`` JSON islands,
# which are non-executable and not subject to ``script-src``. As a
# result ``script-src`` carries no ``'unsafe-inline'`` fallback, so a stored
# XSS in a Jinja ``|safe`` interpolation cannot execute script content.
#
# ``style-src`` has no ``'unsafe-inline'``: a ``<style>`` block needs the
# nonce. Inline ``style=""`` attributes, which templates and scripts still
# set, are allowed by ``style-src-attr`` alone (see ``_build_csp``).
#
# Templates expose the nonce via ``request.state.csp_nonce`` (set by
# `SecurityHeadersMiddleware`).  Any future inline ``<script>``
# that genuinely has to stay inline must add
# ``nonce="{{ request.state.csp_nonce }}"`` to the tag.
#
# - ``img-src`` is an allowlist of known image CDNs:
#   * 'self'           — /api/poster proxy + static assets
#   * data: blob:      — inline data URIs and object URLs used by JS
#   * i.ytimg.com      — YouTube thumbnail images
#   * www.gravatar.com — Gravatar profile images (admin avatars, if any)
#   The allowlist (rather than ``https:`` for any host) limits the
#   pixel-tracking surface to known services.
# - ``media-src 'self' blob:`` lets the in-page player load same-origin
#   video and the MediaSource blob URLs hls.js attaches to ``<video>``.
# - ``object-src 'none'`` defangs plugin-based XSS.
# - ``frame-ancestors 'none'`` + ``X-Frame-Options: DENY`` belt-and-braces
#   clickjacking defence.
_CSP_STATIC_DIRECTIVES = (
    "default-src 'self'; "
    "img-src 'self' data: blob: "
    "https://i.ytimg.com "
    "https://www.gravatar.com; "
    "connect-src 'self'; "
    "media-src 'self' blob:; "
    "frame-src https://www.youtube-nocookie.com; "
    "frame-ancestors 'none'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

# What Google's Cast sender script is made of: the loader a page asks for, the framework and the
# part for the browser's version that the loader adds itself. Paths and not the whole host, which
# serves much else. It needs nothing more: it talks to the TV through the browser's own
# presentation API, so it fetches, frames and styles nothing.
_CAST_SCRIPTS = (
    "https://www.gstatic.com/cv/js/sender/v1/cast_sender.js "
    "https://www.gstatic.com/cast/sdk/libs/sender/1.0/cast_framework.js "
    "https://www.gstatic.com/eureka/clank/"
)

GOOGLE_CAST_SETTING = "google_cast_enabled"

# The pages a Cast can be started from or goes on beside. The home page's panel, where passwords
# and keys are typed, is the same document: the page keeps the script and the panel apart
# (watch/you.js, watch/cast-sender.js), not this policy.
_CAST_PAGES = frozenset({"/", "/downloads"})


def _google_cast_allowed(request: Request) -> bool:
    """Whether this page may load Google's Cast script; any doubt is a no."""
    path = request.url.path
    if path not in _CAST_PAGES and not path.startswith("/watch/"):
        return False
    from mediaman.platform.db import get_db
    from mediaman.shared.settings_reader import get_setting

    try:
        return get_setting(get_db(), GOOGLE_CAST_SETTING, default=False) is True
    # rationale: the headers go on every answer, so a setting that cannot be read is off.
    except Exception:
        logger.warning("The Google Cast setting could not be read; it counts as off")
        return False


def _cast_account(request: Request) -> str:
    """Whose page this is, for what it remembers of a Cast: it says nothing of the account.

    Read as the page is drawn, once the person is known; empty where nobody is signed in.
    """
    username = getattr(request.state, "username", None)
    secret = request.app.state.config.secret_key
    if not username or not secret:
        return ""
    text = f"google-cast account\n{username}"
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()[:32]


# An origin and nothing else: it goes into a header, so no space, semicolon or path may pass.
_ORIGIN_RE = re.compile(
    r"https?://[A-Za-z0-9.\-]+(?::[0-9]{1,5})?|https?://\[[0-9A-Fa-f:]+\](?::[0-9]{1,5})?"
)


def _build_csp(
    nonce: str, *, google_cast: bool = False, extra_form_action: str | None = None
) -> str:
    """Return the per-request CSP header text with *nonce* threaded in.

    *google_cast* lets the page load Google's Cast sender script as well.
    *extra_form_action* adds one origin a form may post to, which is the page of a client the
    person is sent back to; anything that is not a plain origin is left out.

    ``script-src`` carries no ``'unsafe-inline'``: every
    page-level inline ``<script>`` lives in an external file, and the
    only remaining inline scripts are
    ``type="application/json"`` data islands which CSP does not gate.

    ``style-src`` carries a nonce for ``<style>`` blocks. **Critical
    quirk:** in Chromium, when a nonce is present in ``style-src``,
    inline ``style="..."`` *attributes* are blocked — even if
    ``'unsafe-inline'`` is also listed. This is the documented CSP3
    behaviour for ``<style>`` BLOCKS but Chromium applies it to
    inline-style ATTRIBUTES too. Mediaman's templates use inline
    ``style="display:none"`` for modal hiding plus dynamic
    ``style="--fill-pct:..."`` for progress bars, so we publish a
    SEPARATE ``style-src-attr`` directive that allows ``'unsafe-inline'``
    without a nonce. The two directives interact correctly: blocks
    use the nonce, attributes use ``'unsafe-inline'``.

    Without ``style-src-attr`` the modals on /search and /downloads
    render with ``display:flex`` instead of ``display:none``, leaving
    the dialog stuck open on every page load (reported by an operator
    on 2026-05-03 against commit be509c1).
    """
    cast_scripts = f" {_CAST_SCRIPTS}" if google_cast else ""
    # form-action is the last of the static directives, so an origin goes straight after it.
    form_origin = (
        f" {extra_form_action}"
        if extra_form_action and _ORIGIN_RE.fullmatch(extra_form_action)
        else ""
    )
    return (
        f"script-src 'self' 'nonce-{nonce}'{cast_scripts}; "
        f"style-src 'self' 'nonce-{nonce}'; "
        f"style-src-attr 'unsafe-inline'; "
        f"{_CSP_STATIC_DIRECTIVES}{form_origin}"
    )


# Always-on headers applied to every response.  CSP is added per-request
# in `SecurityHeadersMiddleware` because the nonce changes on
# every dispatch.
_STATIC_HEADERS: dict[str, str] = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

# The pages a mailed or shared link opens: their address is the link.
_LINK_PAGES = ("/keep/", "/download/", "/unsubscribe", "/email/confirm")

# HSTS — 2 years, includeSubDomains. ``preload`` is set conservatively only
# when the operator opts in via env var; submitting to the HSTS preload
# list is a one-way door and should be an explicit decision.
_HSTS_HEADER = "max-age=63072000; includeSubDomains"
_HSTS_HEADER_PRELOAD = "max-age=63072000; includeSubDomains; preload"


def _should_emit_hsts(request: Request) -> bool:
    """Return True only when the operator has explicitly enabled HSTS
    AND the current request is genuinely HTTPS.

    HSTS is a *one-way door*: once a browser caches the
    ``Strict-Transport-Security`` header for ``max-age=63072000`` (2
    years), it will refuse plaintext access to that origin for the full
    window even after operators take the header back down.  A
    misconfigured initial deploy that briefly serves HTTP can therefore
    lock real users out of the host for two years.

    Because of that one-way blast radius this function is now
    deliberately *fail-closed*:

    - Emission requires ``MEDIAMAN_HSTS_ENABLED=true`` to be set
      explicitly.  There is no implicit "default on" — operators must
      opt in once they have confirmed the deployment is end-to-end
      HTTPS.
    - Even with the env flag on, the header is only attached when the
      request itself is HTTPS.  Uvicorn rewrites ``request.url.scheme``
      from ``X-Forwarded-Proto`` when ``proxy_headers=True`` (only set
      when the operator has supplied ``MEDIAMAN_TRUSTED_PROXIES``), so
      this single check covers both direct-TLS and reverse-proxy
      deployments.

    ``MEDIAMAN_FORCE_SECURE_COOKIES=false`` acts as a hard override —
    it can disable HSTS even when ``MEDIAMAN_HSTS_ENABLED=true`` — so
    a local-dev operator can turn the lock off entirely with one flag.
    """
    if os.environ.get("MEDIAMAN_FORCE_SECURE_COOKIES", "").strip().lower() == "false":
        return False
    if os.environ.get("MEDIAMAN_HSTS_ENABLED", "").strip().lower() != "true":
        return False
    return request.url.scheme == "https"


class SecurityHeadersMiddleware:
    """Attach security response headers to every HTTP response.

    Adds clickjacking, MIME-type-sniffing, referrer-leak, CSP, and
    Permissions-Policy defences. HSTS is emitted whenever the
    browser-visible scheme is HTTPS (or when the operator forces it).

    Mints a fresh CSP nonce for each request and stashes it on
    ``request.state.csp_nonce`` so route handlers and Jinja templates
    can pull it for inline ``<script nonce="...">`` /
    ``<style nonce="...">`` blocks.  The same nonce is woven into the
    ``Content-Security-Policy`` header on the outbound response so the
    browser accepts the marked inline blocks.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        nonce, google_cast = _begin(request)

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                _secure(request, MutableHeaders(scope=message), nonce, google_cast)
            await send(message)

        await self.app(scope, receive, sending)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Give *call_next*'s response the headers, as for a response made outside the
        middleware's reach."""
        nonce, google_cast = _begin(request)
        response = await call_next(request)
        _secure(request, response.headers, nonce, google_cast)
        return response


def _begin(request: Request) -> tuple[str, bool]:
    """Mint the request's CSP nonce and say on its state what templates need; the nonce, and
    whether Google's Cast may load."""
    # 16 random bytes → 22 base64url chars: enough entropy that an
    # attacker cannot brute-force the nonce within the lifetime of
    # a single response, but short enough not to bloat every inline
    # block by more than a couple of dozen characters.
    nonce = secrets.token_urlsafe(16)
    request.state.csp_nonce = nonce
    google_cast = _google_cast_allowed(request)
    # Templates put the script that asks for Google's on the page only where this is true.
    request.state.google_cast = google_cast
    request.state.google_cast_account = partial(_cast_account, request)
    return nonce, google_cast


def _secure(request: Request, headers: MutableHeaders, nonce: str, google_cast: bool) -> None:
    """Put the security headers on *headers*, leaving any the response set itself."""
    path = request.url.path
    if path.startswith(_LINK_PAGES):
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("X-Robots-Tag", "noindex")
    for name, value in _STATIC_HEADERS.items():
        headers.setdefault(name, value)
    extra_form_action = getattr(request.state, "extra_form_action", None)
    headers.setdefault(
        "Content-Security-Policy",
        _build_csp(
            nonce,
            google_cast=google_cast,
            extra_form_action=extra_form_action if isinstance(extra_form_action, str) else None,
        ),
    )
    # Hide server banner (FastAPI/uvicorn leaks nothing sensitive,
    # but there's no reason to advertise). ``setdefault`` for
    # consistency with every other header here — a handler that
    # deliberately set its own ``Server`` value is left untouched.
    headers.setdefault("Server", "mediaman")
    # Cache-Control: no-store, private on every authenticated response
    # (API, auth, and HTML pages) so a misconfigured reverse proxy /
    # CDN cannot serve one user's data to another.  ``/static/`` files
    # are public and set their own caching headers; a refusal there has
    # none, and is checked again so a file that comes later is seen.
    # ``setdefault`` means any handler that deliberately sets its own
    # Cache-Control is left untouched (e.g. poster proxy endpoints
    # that want a longer cache lifetime).
    headers.setdefault(
        "Cache-Control", "no-cache" if path.startswith("/static/") else "no-store, private"
    )
    if _should_emit_hsts(request):
        header = (
            _HSTS_HEADER_PRELOAD
            if os.environ.get("MEDIAMAN_HSTS_PRELOAD", "").lower() == "true"
            else _HSTS_HEADER
        )
        headers.setdefault("Strict-Transport-Security", header)
