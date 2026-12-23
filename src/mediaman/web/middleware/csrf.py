"""Origin/Referer-based CSRF defence for state-changing requests.

Belt-and-braces on top of ``SameSite=Lax`` session cookies — covers
legacy browsers, in-app webviews, and anything that might ship cookies
without honouring the SameSite attribute. See
`CSRFOriginMiddleware` for the full rationale.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import Response

from mediaman.web.cookies import read_session_token
from mediaman.web.error_pages import refusal
from mediaman.web.middleware._asgi import AnswerFirstMiddleware

# State-changing methods that must carry an Origin/Referer from the
# same host. GET/HEAD/OPTIONS are never state-changing in a correct
# REST app.
# TRACE and CONNECT are included as defence-in-depth: both can
# theoretically carry a session cookie and should never arrive from a
# cross-origin browser context.
_CSRF_PROTECTED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE", "TRACE", "CONNECT"})

# Explicit allowlist of (method, path-pattern) pairs that bypass the
# Origin/Referer check.  Each entry MUST correspond to a route whose
# authorisation does not ride on the session cookie — typically routes
# that are HMAC-token-authenticated and arrive from a mail client where
# the browser-supplied Origin is whichever webmail host the recipient
# happens to use.
#
# An explicit (method, regex) allowlist rather than a prefix exemption: a
# *new* POST under ``/download/...``, ``/keep/...`` or ``/unsubscribe/...``
# must not silently inherit the exemption.  Adding an exempt route means
# editing this list, which is reviewable and grep-able.
#
# Patterns are anchored with ``^`` and ``$`` and use ``[^/]+`` to match
# a single token segment — they will NOT match nested paths like
# ``/download/abc/extra`` even if those happen to share the prefix.
_CSRF_EXEMPT_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # POST /download/{token} — public download submit.  Authorised by
    # an HMAC-signed download token in the URL; a browser sends no session
    # cookie with a form posted from webmail.
    ("POST", re.compile(r"^/download/[^/]+$")),
    # POST /keep/{token} — public snooze for scheduled deletions.
    # Authorised by an HMAC-signed keep token in the URL.
    # NB: ``POST /api/keep/{token}/forever`` is NOT exempt; it sits
    # under ``/api/...`` and requires an admin session.
    ("POST", re.compile(r"^/keep/[^/]+$")),
    # POST /email/confirm — the form of the page a mailed email-change link opens.
    # Authorised by an HMAC-signed token submitted as a form field.
    ("POST", re.compile(r"^/email/confirm$")),
    # POST /unsubscribe — public unsubscribe confirmation.  Authorised
    # by an HMAC-signed token submitted as a form field.
    ("POST", re.compile(r"^/unsubscribe$")),
    # POST /api/tv/device/... — a TV's own page.  Authorised by a token in
    # the X-TV-Token header, which a page of another origin cannot send
    # without a preflight that nothing answers; no cookie is read.  Old TV
    # browsers send no Origin, or "null".  Every write a TV makes is a POST
    # named here.
    (
        "POST",
        re.compile(
            r"^/api/tv/device/"
            r"(?:code|code/drop|poll|ask|unpair|check|viewer|play|tracks|step|settings|search-ask"
            r"|app/ask|app/keep|app/unkeep|app/request|app/redownload|app/stop|app/another-copy/[^/]+)\Z"
        ),
    ),
    # The Claude connector: its server-to-server calls carry no cookie and no Origin, and
    # every one is authorised by a bearer token, a code with its PKCE verifier, or
    # a refresh token.  The consent and re-sign-in forms are NOT here: they ride the session.
    ("POST", re.compile(r"^/mcp/?$")),
    ("DELETE", re.compile(r"^/mcp/?$")),
    ("POST", re.compile(r"^/oauth/(?:token|register|revoke)$")),
)


def _csrf_route_is_exempt(method: str, path: str) -> bool:
    for exempt_method, pattern in _CSRF_EXEMPT_ROUTES:
        if exempt_method == method and pattern.match(path):
            return True
    return False


_DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443}


def _normalise_origin(value: str, default_scheme: str | None = None) -> tuple[str, str]:
    """Return ``(scheme, host_without_default_port)`` for *value*.

    *value* may be a full URL (``Origin``/``Referer`` header values, or
    ``str(request.url)``) or a bare ``host[:port]`` netloc. The result
    is suitable for direct equality comparison so the CSRF middleware
    can require both the scheme AND host of the origin/referer to match
    the request URL.

    Parsing with ``urlsplit`` rather than stripping a prefix gets two cases right:

    1. **IPv6** — ``urlsplit("https://[2001:db8::1]:443").hostname``
       returns ``"2001:db8::1"`` cleanly; ``rsplit(":", 1)[0]`` would chop
       the trailing ``::1`` off and produce ``"[2001:db8"``, a corrupted
       host that can't match anything.
    2. **Non-default ports** — ``https://example.com:8443`` would fail an
       ``endswith(":443")`` check and stay ``"example.com:8443"``, never
       matching ``"example.com"``.  The port is stripped only when it equals
       the *default* for the scheme; non-default ports are preserved so a
       request on ``:8443`` requires an Origin on ``:8443``.

    *default_scheme* lets a caller normalise a bare netloc (no
    ``scheme://`` prefix) by supplying the scheme to assume.  When the
    value already includes a scheme, *default_scheme* is ignored.
    """
    raw = value.strip()
    if not raw:
        return ("", "")

    # If the value has no scheme, urlsplit will treat the whole thing
    # as the path; we want netloc semantics, so prefix a placeholder
    # scheme to make urlsplit cooperate, then carry the caller-supplied
    # default_scheme back into the result.
    if "://" in raw:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
    else:
        parts = urlsplit("http://" + raw)
        scheme = (default_scheme or "").lower()

    host = (parts.hostname or "").lower()
    port = parts.port
    if port is not None and _DEFAULT_PORTS.get(scheme) == port:
        host_with_port = host
    elif port is not None:
        # IPv6 hosts must keep their bracketing when re-stitched with a
        # port, so something like "::1" gets serialised as "[::1]:8080"
        # rather than the ambiguous "::1:8080".
        host_with_port = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    else:
        host_with_port = host
    return (scheme, host_with_port)


class CSRFOriginMiddleware(AnswerFirstMiddleware):
    """Reject state-changing requests whose Origin/Referer mismatches the host.

    Belt-and-braces defence on top of ``SameSite=Lax`` session
    cookies. SameSite covers modern browsers; Origin checks cover
    legacy browsers, in-app webviews, and anything that might ship
    cookies without honouring the SameSite attribute.

    The comparison is **host-only by default**, not (scheme, host). Comparing
    scheme and host would break reverse-proxy deployments where uvicorn sees
    ``request.url.scheme == "http"`` but the browser is on ``https://``
    and sets ``Origin: https://...``. Trusting ``X-Forwarded-Proto`` to
    rewrite the scheme is itself a footgun (it requires
    ``MEDIAMAN_TRUSTED_PROXIES`` to be configured first).

    Scheme tightening: when a session cookie is present AND the
    request *itself* already resolves as ``https`` (direct TLS, or a
    correctly-configured proxy that rewrote the scheme), the Origin/Referer
    scheme must ALSO be ``https``. This closes the same-host
    scheme-downgrade hole (an attacker on ``http://victim-host`` against a
    SameSite-ignoring client) without touching the genuinely-ambiguous
    proxy case: when the request resolves as ``http`` the check stays
    host-only, so a misconfigured-proxy deployment is never broken.

    Host resolution failure: if the request's own host cannot be
    resolved (empty ``netloc``) the request is treated as un-comparable
    and any cookie-authenticated state-changing request is rejected —
    two empty strings must never compare equal as a "match".

    The check is intentionally narrow: only POST/PUT/PATCH/DELETE
    from non-same-origin origins are refused, and only for routes
    that aren't in `_CSRF_EXEMPT_ROUTES` (where the token, not
    the cookie, is the authorisation).
    """

    async def answer(self, request: Request) -> Response | None:
        if request.method not in _CSRF_PROTECTED_METHODS:
            return None

        path = request.url.path
        if _csrf_route_is_exempt(request.method, path):
            return None

        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        has_session = bool(read_session_token(request))
        # Compare hosts only by default (see class docstring for why scheme
        # equality was reverted for the reverse-proxy case). Use
        # ``_normalise_origin`` for the IPv6 + default-port handling.
        request_scheme = (request.url.scheme or "").lower()
        expected_scheme, expected_host = _normalise_origin(
            request.url.netloc or "", default_scheme=request_scheme
        )

        # Fail closed when the request host cannot be resolved. Some
        # ASGI scopes / test clients / proxied requests leave
        # ``request.url.netloc`` empty, so ``expected_host == ""``. A
        # malformed Origin/Referer also normalises to ``""``. Letting two
        # empty strings compare equal would turn the mismatch check into a
        # silent pass. A cookie-authenticated state-changing request whose
        # own host is unknowable must be rejected, never waved through.
        if not expected_host:
            if has_session:
                return refusal(
                    request, b"CSRF: cannot resolve request host for cookie-authenticated request"
                )
            return None

        # If neither header is present AND no session cookie is present,
        # assume a non-browser API client (curl, scripts). Those callers
        # don't have CSRF exposure — they don't ride a victim's cookie.
        # However, if a session cookie IS present and neither Origin
        # nor Referer was sent, the request is ambiguous: a browser that
        # drops both headers can still carry the session cookie and be
        # exploited via a CSRF form. Reject those to close the gap.
        if not origin and not referer:
            if has_session:
                return refusal(request, b"CSRF: origin required for cookie-authenticated requests")
            return None

        def _scheme_host_of(url: str) -> tuple[str, str]:
            try:
                return _normalise_origin(url, default_scheme=request_scheme)
            except ValueError:
                # Malformed Origin/Referer header — urlsplit / .port raised
                # for an invalid IPv6 host or a non-numeric port. Treat as
                # an empty (scheme, host) so the CSRF comparison fails
                # closed (the request will be rejected as a mismatch).
                return ("", "")

        # When a session cookie is present AND the request itself
        # resolves as HTTPS, additionally require the Origin/Referer scheme
        # to be HTTPS. This closes the same-host scheme-downgrade hole (an
        # attacker on ``http://victim-host`` against a SameSite-ignoring
        # client) WITHOUT breaking the documented reverse-proxy case: when
        # the request resolves as ``http`` (the genuinely ambiguous proxy
        # situation) the check stays host-only, exactly as before.
        require_https_scheme = has_session and expected_scheme == "https"

        def _origin_rejected(url: str) -> bool:
            scheme, host = _scheme_host_of(url)
            if host != expected_host:
                return True
            return require_https_scheme and scheme != "https"

        if origin and _origin_rejected(origin):
            return refusal(request, b"CSRF: origin mismatch")
        if not origin and referer and _origin_rejected(referer):
            return refusal(request, b"CSRF: referer mismatch")
        return None
