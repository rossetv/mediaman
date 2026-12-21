"""Tests for the SecurityHeadersMiddleware.

These tests exercise the middleware against a minimal FastAPI app rather
than the full mediaman app, because the mediaman app requires a DB and
config at startup. The middleware itself is framework-agnostic, so the
minimal app is a faithful substitute.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from mediaman.platform.db import set_connection
from mediaman.web import register_security_middleware
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.body_size import BodySizeLimitMiddleware
from mediaman.web.middleware.security_headers import SecurityHeadersMiddleware, _build_csp
from tests.helpers.factories import insert_settings

_CSP = _build_csp("nonce")


def _build_app() -> FastAPI:
    app = FastAPI()
    register_security_middleware(app)

    @app.get("/ping")
    def _ping() -> dict:
        return {"ok": True}

    return app


class TestSecurityHeadersMiddleware:
    def test_always_on_headers_present(self):
        client = TestClient(_build_app())
        resp = client.get("/ping")
        assert resp.status_code == 200
        # The mandatory always-on headers.
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        pp = resp.headers["Permissions-Policy"]
        # The browsers that read interest-cohort have dropped it, and the rest warn about it.
        assert "interest-cohort" not in pp
        assert "geolocation=()" in pp
        csp = resp.headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "object-src 'none'" in csp
        assert "base-uri 'self'" in csp
        assert "form-action 'self'" in csp
        assert "frame-src https://www.youtube-nocookie.com;" in csp
        assert "www.youtube.com" not in csp
        # img-src allows any HTTPS source (Radarr/Sonarr/Plex return
        # posters from shifting CDNs we can't enumerate).
        assert "img-src 'self' data: blob: https:" in csp

    @pytest.mark.parametrize("path", ["/downloads", "/watch"])
    def test_the_apps_own_pages_keep_the_usual_referrer_policy(self, path):
        resp = TestClient(_build_app()).get(path)
        assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"

    @pytest.mark.parametrize(
        ("path", "robots"),
        [
            ("/keep/token", "noindex"),
            ("/download/token", "noindex"),
            ("/unsubscribe?token=token", "noindex"),
            ("/downloads", None),
        ],
    )
    def test_only_the_pages_a_mailed_link_opens_stay_out_of_search_engines(self, path, robots):
        assert TestClient(_build_app()).get(path).headers.get("X-Robots-Tag") == robots

    def test_csp_allows_media_from_self_and_blob_only(self):
        csp = TestClient(_build_app()).get("/ping").headers["Content-Security-Policy"]
        directives = {d.split(" ", 1)[0]: d for d in csp.split("; ")}
        assert directives["media-src"] == "media-src 'self' blob:"
        # The players' hls.js workers are our own files, under script-src 'self'; nothing is loosened.
        assert "worker-src" not in directives
        assert directives["connect-src"] == "connect-src 'self'"
        assert directives["default-src"] == "default-src 'self'"
        assert directives["object-src"] == "object-src 'none'"
        assert directives["frame-src"] == "frame-src https://www.youtube-nocookie.com"

    def test_only_frame_src_changed_in_policy(self):
        """Every directive other than frame-src keeps its exact value."""
        import re

        csp = TestClient(_build_app()).get("/ping").headers["Content-Security-Policy"]
        nonce_token = re.compile(r" 'nonce-[^']+'")
        directives = {d.split(" ", 1)[0]: nonce_token.sub("", d) for d in csp.split("; ")}
        assert directives == {
            "default-src": "default-src 'self'",
            "script-src": "script-src 'self'",
            "style-src": "style-src 'self'",
            "style-src-attr": "style-src-attr 'unsafe-inline'",
            "img-src": "img-src 'self' data: blob: https://i.ytimg.com https://www.gravatar.com",
            "connect-src": "connect-src 'self'",
            "media-src": "media-src 'self' blob:",
            "frame-src": "frame-src https://www.youtube-nocookie.com",
            "frame-ancestors": "frame-ancestors 'none'",
            "object-src": "object-src 'none'",
            "base-uri": "base-uri 'self'",
            "form-action": "form-action 'self'",
        }

    def test_hsts_off_by_default(self, monkeypatch):
        """HSTS is opt-in.  Without ``MEDIAMAN_HSTS_ENABLED=true`` the
        header MUST NOT be emitted, even on a plain HTTP request — a
        misconfigured plaintext deploy that ships HSTS would lock real
        users out of the origin for two years."""
        monkeypatch.delenv("MEDIAMAN_FORCE_SECURE_COOKIES", raising=False)
        monkeypatch.delenv("MEDIAMAN_HSTS_ENABLED", raising=False)
        client = TestClient(_build_app())
        resp = client.get("/ping")
        assert "Strict-Transport-Security" not in resp.headers

    def test_hsts_off_on_https_when_not_enabled(self, monkeypatch):
        """Even on HTTPS, HSTS stays off until the operator opts in."""
        monkeypatch.delenv("MEDIAMAN_FORCE_SECURE_COOKIES", raising=False)
        monkeypatch.delenv("MEDIAMAN_HSTS_ENABLED", raising=False)
        client = TestClient(_build_app(), base_url="https://testserver")
        resp = client.get("/ping")
        assert "Strict-Transport-Security" not in resp.headers

    def test_hsts_off_on_http_even_when_enabled(self, monkeypatch):
        """``MEDIAMAN_HSTS_ENABLED=true`` is necessary but not sufficient.
        The request must also be HTTPS — emitting HSTS over plaintext is
        the misconfiguration that the gate exists to prevent."""
        monkeypatch.setenv("MEDIAMAN_HSTS_ENABLED", "true")
        client = TestClient(_build_app())
        resp = client.get("/ping")
        assert "Strict-Transport-Security" not in resp.headers

    def test_hsts_emitted_when_enabled_and_https(self, monkeypatch):
        """Both conditions met: env var on AND request is HTTPS."""
        monkeypatch.setenv("MEDIAMAN_HSTS_ENABLED", "true")
        client = TestClient(_build_app(), base_url="https://testserver")
        resp = client.get("/ping")
        assert "max-age=63072000" in resp.headers["Strict-Transport-Security"]

    def test_hsts_force_secure_cookies_false_still_disables(self, monkeypatch):
        """Legacy ``MEDIAMAN_FORCE_SECURE_COOKIES=false`` continues to
        suppress HSTS so an operator with the old toggle doesn't get a
        surprise upgrade."""
        monkeypatch.setenv("MEDIAMAN_HSTS_ENABLED", "true")
        monkeypatch.setenv("MEDIAMAN_FORCE_SECURE_COOKIES", "false")
        client = TestClient(_build_app(), base_url="https://testserver")
        resp = client.get("/ping")
        assert "Strict-Transport-Security" not in resp.headers

    def test_server_header_hidden(self):
        """Server banner is replaced with an opaque label."""
        client = TestClient(_build_app())
        resp = client.get("/ping")
        assert resp.headers.get("Server") == "mediaman"

    def test_headers_do_not_override_handler_values(self):
        """A route that intentionally sets one of the headers must win —
        the middleware uses ``setdefault`` so handlers can opt out."""
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/custom")
        def _custom():
            from starlette.responses import JSONResponse

            resp = JSONResponse({"ok": True})
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
            return resp

        client = TestClient(app)
        resp = client.get("/custom")
        assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"
        # Unrelated headers still get applied.
        assert resp.headers["X-Content-Type-Options"] == "nosniff"

    def test_middleware_can_be_added_directly(self):
        """``SecurityHeadersMiddleware`` can be used via ``add_middleware``
        without the helper — smoke test the public class path."""
        app = FastAPI()
        app.add_middleware(SecurityHeadersMiddleware)

        @app.get("/")
        def _root():
            return {"ok": True}

        client = TestClient(app)
        resp = client.get("/")
        assert resp.headers["X-Frame-Options"] == "DENY"


class TestCSRFOriginMiddleware:
    """The CSRF middleware rejects cross-origin state-changing requests."""

    def test_same_origin_post_allowed(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/api/thing")
        def _endpoint():
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/api/thing", headers={"Origin": "http://testserver"})
        assert resp.status_code == 200

    def test_cross_origin_post_rejected(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/api/thing")
        def _endpoint():
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/api/thing", headers={"Origin": "https://evil.example.com"})
        assert resp.status_code == 403

    def test_non_browser_request_allowed(self):
        """Requests without Origin/Referer (curl, scripts) are allowed."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/api/thing")
        def _endpoint():
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/api/thing")
        assert resp.status_code == 200

    def test_token_endpoints_exempt(self):
        """/keep/, /download/, /unsubscribe are exempt (they are token-authed)."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/keep/{token}")
        def _keep(token: str):
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/keep/abc", headers={"Origin": "https://mail.example.com"})
        assert resp.status_code == 200

    def test_get_not_checked(self):
        """GET is never state-changing — not checked."""
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/api/stats")
        def _stats():
            return {"ok": True}

        client = TestClient(app)
        resp = client.get("/api/stats", headers={"Origin": "https://evil.example.com"})
        assert resp.status_code == 200


class TestCSRFExemptAllowlist:
    """Per-route CSRF exemption — allowlisted paths only.

    Previously the exemption was prefix-based: any new POST under
    ``/download/...``, ``/keep/...``, or ``/unsubscribe/...`` would
    inherit the exemption silently.  The fix is to enumerate the
    exact (method, path-pattern) pairs that bypass the Origin check,
    so a future POST under one of those prefixes that isn't on the
    list is still CSRF-checked.
    """

    def test_post_download_token_exempt(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/download/{token}")
        def _download(token: str):
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/download/abc", headers={"Origin": "https://mail.example.com"})
        assert resp.status_code == 200

    def test_post_keep_token_exempt(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/keep/{token}")
        def _keep(token: str):
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/keep/abc", headers={"Origin": "https://mail.example.com"})
        assert resp.status_code == 200

    def test_post_unsubscribe_exact_exempt(self):
        """POST /unsubscribe — exempt (token-authenticated via form)."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/unsubscribe")
        def _unsubscribe():
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/unsubscribe", headers={"Origin": "https://mail.example.com"})
        assert resp.status_code == 200

    def test_new_post_under_download_prefix_is_checked(self):
        """A NEW POST under /download/ that isn't on the exempt list
        does NOT silently inherit exemption — regression for the
        prefix-based design that had this sharp edge."""
        app = FastAPI()
        register_security_middleware(app)

        # Hypothetical future endpoint, not on the exempt list because
        # the exempt regex requires a single token segment.
        @app.post("/download/{token}/extra")
        def _new_download(token: str):
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/download/abc/extra", headers={"Origin": "https://evil.example.com"})
        assert resp.status_code == 403, (
            "New POST under /download/ silently inherited CSRF exemption — "
            "this is exactly the regression we are guarding against."
        )

    def test_new_post_under_keep_prefix_is_checked(self):
        """Mirror of the above for /keep/."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/keep/{token}/forever")
        def _new_keep(token: str):
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/keep/abc/forever", headers={"Origin": "https://evil.example.com"})
        assert resp.status_code == 403

    def test_new_post_under_unsubscribe_prefix_is_checked(self):
        """A POST to /unsubscribe/<anything> is not exempt — only
        the exact path /unsubscribe is on the allowlist."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/unsubscribe/all")
        def _unsubscribe_all():
            return {"ok": True}

        client = TestClient(app)
        resp = client.post("/unsubscribe/all", headers={"Origin": "https://evil.example.com"})
        assert resp.status_code == 403


class TestCSPNonce:
    """Per-request CSP nonce — script-src, style-src, and style-src-attr.

    A 16-byte base64url nonce is minted for every request, exposed on
    ``request.state.csp_nonce`` for templates and route handlers, and
    woven into both ``script-src`` and ``style-src`` (for ``<script>``
    and ``<style>`` blocks respectively).

    Inline ``style="..."`` ATTRIBUTES are gated by a separate
    ``style-src-attr`` directive that uses ``'unsafe-inline'`` without a
    nonce. Chromium blocks inline-style attributes when ``style-src``
    contains a nonce, even with ``'unsafe-inline'`` listed alongside;
    splitting the directive avoids that pitfall while keeping the
    block-level lockdown.
    """

    def test_csp_header_contains_script_nonce(self):
        client = TestClient(_build_app())
        resp = client.get("/ping")
        csp = resp.headers["Content-Security-Policy"]
        assert "script-src 'self' 'nonce-" in csp
        # script-src has no 'unsafe-inline': a
        # stored XSS in a Jinja |safe interpolation cannot execute
        # script content.
        assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]

    def test_csp_header_contains_style_nonce(self):
        client = TestClient(_build_app())
        resp = client.get("/ping")
        csp = resp.headers["Content-Security-Policy"]
        # The ``<style>`` block source list is locked down to nonce only
        # — the previous ``'unsafe-inline'`` fallback was redundant
        # under CSP3 (the nonce overrides it for blocks anyway).
        # ``style-src`` directive comes first; ``style-src-attr`` adds
        # the attribute escape hatch separately.
        assert "style-src 'self' 'nonce-" in csp
        style_src_segment = csp.split("style-src ")[1].split(";")[0]
        assert "'unsafe-inline'" not in style_src_segment

    def test_csp_header_allows_inline_style_attributes_separately(self):
        """``style-src-attr 'unsafe-inline'`` keeps inline ``style=""``
        attributes working without re-opening ``<style>`` blocks.

        Reported: every modal that hides via ``style="display:none"``
        rendered visible-by-default after the directive split because
        Chromium honoured the nonce-overrides-unsafe-inline rule for
        attributes too.
        """
        client = TestClient(_build_app())
        resp = client.get("/ping")
        csp = resp.headers["Content-Security-Policy"]
        assert "style-src-attr 'unsafe-inline'" in csp

    def test_consecutive_requests_have_different_nonces(self):
        """Two consecutive requests must mint different nonces — a
        single fixed nonce would be no better than 'unsafe-inline'."""
        import re

        client = TestClient(_build_app())
        nonces: set[str] = set()
        for _ in range(3):
            resp = client.get("/ping")
            csp = resp.headers["Content-Security-Policy"]
            match = re.search(r"script-src [^;]*'nonce-([^']+)'", csp)
            assert match is not None, f"no nonce found in CSP: {csp!r}"
            nonces.add(match.group(1))
        assert len(nonces) == 3, f"nonce was reused across requests: {nonces!r}"

    def test_request_state_csp_nonce_accessible_in_handler(self):
        """A route handler can read the per-request nonce via
        ``request.state.csp_nonce`` and emit it in the body — this is
        the path Jinja templates use to attach ``nonce="..."`` to
        inline blocks.

        The handler is registered as a plain Starlette route so that
        FastAPI's parameter introspection (which sees stringified
        annotations under ``from __future__ import annotations`` and
        falls back to query-binding) doesn't intercept the ``request``
        argument.
        """
        from starlette.responses import JSONResponse

        app = FastAPI()
        register_security_middleware(app)

        async def _echo(req):
            return JSONResponse({"nonce": req.state.csp_nonce})

        app.router.add_route("/echo-nonce", _echo, methods=["GET"])

        client = TestClient(app)
        resp = client.get("/echo-nonce")
        body = resp.json()
        assert resp.status_code == 200, f"handler errored: {body!r}"
        body_nonce = body["nonce"]
        assert isinstance(body_nonce, str)
        assert len(body_nonce) >= 16
        # The nonce surfaced to the handler must match the nonce in the
        # outbound CSP header — otherwise templates couldn't reliably
        # mark inline blocks for the browser to accept them.
        csp = resp.headers["Content-Security-Policy"]
        assert f"'nonce-{body_nonce}'" in csp

    def test_nonce_format_is_base64url(self):
        """``secrets.token_urlsafe(16)`` produces a 22-character
        base64url-encoded value — no padding, only A-Z / a-z / 0-9 /
        - / _.  Anything else would be a CSP-injection liability."""
        import re

        client = TestClient(_build_app())
        resp = client.get("/ping")
        csp = resp.headers["Content-Security-Policy"]
        match = re.search(r"'nonce-([^']+)'", csp)
        assert match is not None
        nonce = match.group(1)
        assert re.fullmatch(r"[A-Za-z0-9_-]+", nonce), (
            f"nonce contains characters that could break out of the CSP directive: {nonce!r}"
        )
        # 16 bytes of base64url is 22 characters with no padding.
        assert len(nonce) == 22


class TestTrustedHostMiddleware:
    """``MEDIAMAN_ALLOWED_HOSTS`` pins the set of acceptable Host headers.

    An attacker who can set arbitrary ``Host:`` (e.g. by getting the
    target to visit ``http://attacker.example`` that proxies to the
    real origin) can poison anything we derive from ``request.url`` —
    CSRF host comparisons, cookie domains, mailgun-templated absolute
    URLs.  ``TrustedHostMiddleware`` rejects unknown hosts at the door
    so the request never reaches the rest of the middleware stack.
    """

    def test_default_wildcard_accepts_anything(self, monkeypatch):
        """When the env var is unset the app keeps
        accepting any Host (with a startup warning logged)."""
        monkeypatch.delenv("MEDIAMAN_ALLOWED_HOSTS", raising=False)
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/ping")
        def _ping():
            return {"ok": True}

        client = TestClient(app)
        resp = client.get("/ping", headers={"Host": "anything.example"})
        assert resp.status_code == 200

    def test_pinned_host_accepts_match(self, monkeypatch):
        """A request whose Host matches the allowlist is accepted."""
        monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "mediaman.example.com")
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/ping")
        def _ping():
            return {"ok": True}

        client = TestClient(app, base_url="http://mediaman.example.com")
        resp = client.get("/ping")
        assert resp.status_code == 200

    def test_pinned_host_rejects_mismatch(self, monkeypatch):
        """A request whose Host is outside the allowlist is rejected."""
        monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "mediaman.example.com")
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/ping")
        def _ping():
            return {"ok": True}

        client = TestClient(app, base_url="http://attacker.example")
        resp = client.get("/ping")
        assert resp.status_code == 400

    def test_a_rejected_host_gets_the_security_headers(self, monkeypatch):
        """The refusal is a response like any other, so it is dressed like any other."""
        monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "mediaman.example.com")
        resp = TestClient(_build_app(), base_url="http://attacker.example").get("/ping")

        assert resp.status_code == 400
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
        assert resp.headers["Cache-Control"] == "no-store, private"

    def test_multiple_hosts_accepted(self, monkeypatch):
        """Comma-separated entries are all accepted."""
        monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "mediaman.example.com, alt.example.com ")
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/ping")
        def _ping():
            return {"ok": True}

        for host in ("mediaman.example.com", "alt.example.com"):
            client = TestClient(app, base_url=f"http://{host}")
            resp = client.get("/ping")
            assert resp.status_code == 200, host

    def test_loopback_accepted_when_host_pinned(self, monkeypatch):
        """The in-container healthcheck probes ``http://localhost:PORT/healthz``
        (Host: localhost).  Pinning a public hostname must not reject that
        loopback probe, else the container reports unhealthy while serving
        real traffic fine."""
        monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "mediaman.example.com")
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/ping")
        def _ping():
            return {"ok": True}

        for host in ("localhost", "127.0.0.1"):
            client = TestClient(app, base_url=f"http://{host}")
            resp = client.get("/ping")
            assert resp.status_code == 200, host

    def test_startup_warning_logged_when_unconfigured(self, monkeypatch, caplog):
        """Operators who forget to pin a hostname get a logged warning
        on app build — silent wildcard acceptance is the bug we're
        avoiding."""
        import logging

        monkeypatch.delenv("MEDIAMAN_ALLOWED_HOSTS", raising=False)
        with caplog.at_level(logging.WARNING, logger="mediaman.web"):
            app = FastAPI()
            register_security_middleware(app)
        # ``register_security_middleware`` should have logged a warning.
        warned = [r for r in caplog.records if "MEDIAMAN_ALLOWED_HOSTS" in r.getMessage()]
        assert warned, "expected an MEDIAMAN_ALLOWED_HOSTS startup warning"


class TestBodySizeLimitMiddleware:
    """Cap total request body bytes to prevent OOM on a giant POST.

    The middleware is wired in by ``register_security_middleware`` and
    enforces a default of 8 MiB; operators can override the cap with
    ``MEDIAMAN_MAX_REQUEST_BYTES``.
    """

    def test_small_body_accepted(self):
        app = FastAPI()
        app.add_middleware(BodySizeLimitMiddleware, max_bytes=1024)

        # Use a Starlette route directly to avoid FastAPI's parameter
        # introspection from intercepting the ``request`` argument.
        async def handler(req):
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        resp = client.post("/echo", content=b"x" * 100)
        assert resp.status_code == 200
        assert resp.json() == {"len": 100}

    def test_oversize_body_returns_413(self):
        app = FastAPI()
        app.add_middleware(BodySizeLimitMiddleware, max_bytes=128)

        async def handler(req):
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        resp = client.post("/echo", content=b"x" * 1024)
        assert resp.status_code == 413
        assert b"Payload too large" in resp.content

    def test_content_length_over_cap_short_circuits(self):
        """An oversize Content-Length header is rejected before any
        body bytes are read.  We don't have an easy way to assert the
        handler was never called from the test client, but we can at
        least confirm the response is 413."""
        app = FastAPI()
        app.add_middleware(BodySizeLimitMiddleware, max_bytes=64)

        async def handler(req):  # pragma: no cover — should not run
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        resp = client.post(
            "/echo",
            content=b"x" * 256,
            headers={"Content-Length": "256"},
        )
        assert resp.status_code == 413

    def test_env_var_override(self, monkeypatch):
        """``MEDIAMAN_MAX_REQUEST_BYTES`` overrides the default."""
        monkeypatch.setenv("MEDIAMAN_MAX_REQUEST_BYTES", "32")
        app = FastAPI()
        # ``max_bytes=None`` means "read env on first request".
        app.add_middleware(BodySizeLimitMiddleware)

        async def handler(req):
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        resp = client.post("/echo", content=b"x" * 64)
        assert resp.status_code == 413

    def test_default_via_register_security_middleware(self):
        """The helper wires the body-size middleware in with the default
        cap (8 MiB), so a 9 MiB POST is rejected against a freshly built
        app."""
        app = FastAPI()
        register_security_middleware(app)

        async def handler(req):  # pragma: no cover — should not run
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        big = b"x" * (9 * 1024 * 1024)
        resp = client.post("/echo", content=big)
        assert resp.status_code == 413

    def test_zero_or_negative_cap_disables_limit(self, monkeypatch):
        """``MEDIAMAN_MAX_REQUEST_BYTES=0`` is treated as 'unlimited'.
        A negative value falls back to the default (with a warning)."""
        monkeypatch.setenv("MEDIAMAN_MAX_REQUEST_BYTES", "0")
        app = FastAPI()
        app.add_middleware(BodySizeLimitMiddleware)

        async def handler(req):
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        resp = client.post("/echo", content=b"x" * 65536)
        assert resp.status_code == 200

    def test_unparseable_env_falls_back_to_default(self, monkeypatch):
        """An unparseable ``MEDIAMAN_MAX_REQUEST_BYTES`` reverts to the
        8 MiB default — it must NOT silently disable the cap."""
        monkeypatch.setenv("MEDIAMAN_MAX_REQUEST_BYTES", "not-a-number")
        app = FastAPI()
        app.add_middleware(BodySizeLimitMiddleware)

        async def handler(req):  # pragma: no cover — should not run
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        big = b"x" * (9 * 1024 * 1024)
        resp = client.post("/echo", content=big)
        assert resp.status_code == 413

    def test_413_response_carries_security_headers(self):
        """A 413 Payload Too Large response must include the four
        mandatory security headers (X-Frame-Options, CSP,
        X-Content-Type-Options, Referrer-Policy).

        SecurityHeaders (BaseHTTPMiddleware) must be outermost of the pair;
        it captures BodySizeLimit's raw ASGI 413 via call_next and adds
        headers before egress.  This test pins that ordering so a future
        add_middleware reordering cannot silently regress it.
        """
        app = FastAPI()
        register_security_middleware(app)

        async def handler(req):  # pragma: no cover — should not run
            from starlette.responses import JSONResponse

            data = await req.body()
            return JSONResponse({"len": len(data)})

        app.router.add_route("/echo", handler, methods=["POST"])

        client = TestClient(app)
        # Force a 413 via Content-Length shortcut (no need to send 8 MiB).
        big = b"x" * (9 * 1024 * 1024)
        resp = client.post("/echo", content=big)
        assert resp.status_code == 413
        assert resp.headers.get("X-Frame-Options") == "DENY"
        assert "default-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


class TestCacheControlHeaders:
    """Cache-Control: no-store, private is applied broadly.

    All paths except ``/static/`` must receive it, so
    authenticated HTML routes (e.g. ``/library``, ``/dashboard``) are
    not cached by a misconfigured reverse proxy.
    """

    def _build_app_with_routes(self) -> FastAPI:
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/library")
        def _library():
            return {"page": "library"}

        @app.get("/dashboard")
        def _dashboard():
            return {"page": "dashboard"}

        @app.get("/api/data")
        def _api_data():
            return {"data": True}

        return app

    def test_html_route_gets_no_store_private(self):
        """An authenticated HTML route like /library must carry
        Cache-Control: no-store, private."""
        client = TestClient(self._build_app_with_routes())
        resp = client.get("/library")
        assert resp.status_code == 200
        cc = resp.headers.get("Cache-Control", "")
        assert "no-store" in cc, f"expected no-store in Cache-Control, got: {cc!r}"
        assert "private" in cc, f"expected private in Cache-Control, got: {cc!r}"

    def test_dashboard_route_gets_no_store_private(self):
        client = TestClient(self._build_app_with_routes())
        resp = client.get("/dashboard")
        assert resp.status_code == 200
        cc = resp.headers.get("Cache-Control", "")
        assert "no-store" in cc

    def test_api_route_still_gets_no_store_private(self):
        """/api/ routes must still receive the header (regression guard)."""
        client = TestClient(self._build_app_with_routes())
        resp = client.get("/api/data")
        assert resp.status_code == 200
        cc = resp.headers.get("Cache-Control", "")
        assert "no-store" in cc

    def test_static_path_cache_control_not_overridden(self):
        """A response that already carries its own Cache-Control must not
        be overridden — ``setdefault`` is used so poster/static handlers
        that set a longer TTL are left untouched.

        We simulate a /static/ handler that sets its own Cache-Control and
        verify the middleware does not clobber it."""
        from starlette.responses import JSONResponse

        app = FastAPI()
        register_security_middleware(app)

        @app.get("/static/style.css")
        def _static():
            r = JSONResponse({"ok": True})
            r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return r

        client = TestClient(app)
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        cc = resp.headers.get("Cache-Control", "")
        # The handler's value must survive; no-store must NOT be injected.
        assert "public" in cc, f"expected handler Cache-Control to survive, got: {cc!r}"
        assert "no-store" not in cc, f"middleware clobbered static Cache-Control: {cc!r}"


class TestNormaliseOrigin:
    """``_normalise_origin`` parses Origin/Referer/netloc strings into
    ``(scheme, host[:port])`` tuples for direct equality comparison.

    Two correctness fixes vs. the old prefix-strip logic:

    1. IPv6 hosts must round-trip cleanly — ``[2001:db8::1]:443`` →
       ``("https", "2001:db8::1")``, not ``"[2001:db8"``.
    2. Non-default ports must survive — ``example.com:8443`` stays
       ``"example.com:8443"`` so an Origin on a different port is
       not silently treated as same-origin.
    """

    def test_ipv6_origin_with_default_port(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        scheme, host = _normalise_origin("https://[2001:db8::1]:443")
        assert scheme == "https"
        assert host == "2001:db8::1"

    def test_ipv6_origin_with_custom_port(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        scheme, host = _normalise_origin("http://[::1]:8080")
        assert scheme == "http"
        # Bracketed re-stitch keeps host:port unambiguous.
        assert host == "[::1]:8080"

    def test_https_default_port_stripped(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        scheme, host = _normalise_origin("https://example.com:443")
        assert (scheme, host) == ("https", "example.com")

    def test_http_default_port_stripped(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        scheme, host = _normalise_origin("http://example.com:80")
        assert (scheme, host) == ("http", "example.com")

    def test_non_default_port_preserved(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        # Previously ``endswith(":443")`` failed and the host survived
        # as ``"example.com:8443"`` — that's correct here, AND it must
        # be different from ``"example.com"`` so a request on :8443
        # rejects an Origin on the bare host.
        scheme, host = _normalise_origin("https://example.com:8443")
        assert (scheme, host) == ("https", "example.com:8443")

    def test_lowercases_scheme_and_host(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        scheme, host = _normalise_origin("HTTPS://EXAMPLE.COM")
        assert (scheme, host) == ("https", "example.com")

    def test_bare_netloc_uses_default_scheme(self):
        from mediaman.web.middleware.csrf import _normalise_origin

        scheme, host = _normalise_origin("example.com:443", default_scheme="https")
        assert (scheme, host) == ("https", "example.com")

    def test_normalise_origin_host_drops_default_port(self):
        """``_normalise_origin`` returns ``(scheme, host)``; callers that only
        need the host portion index ``[1]``.  Default ports are stripped when
        the scheme is supplied via ``default_scheme``."""
        from mediaman.web.middleware.csrf import _normalise_origin

        assert _normalise_origin("example.com:443", default_scheme="https")[1] == "example.com"
        assert _normalise_origin("example.com")[1] == "example.com"
        # IPv6 round-trip: the host keeps its full address, not ``"[2001:db8"``.
        assert _normalise_origin("[2001:db8::1]:443", default_scheme="https")[1] == "2001:db8::1"


class TestCSRFHostOnly:
    """CSRF compares hosts only — see ``CSRFOriginMiddleware`` docstring.

    An earlier attempt to compare ``(scheme, host)``
    broke real reverse-proxy deployments where uvicorn sees
    ``request.url.scheme == "http"`` but the browser is on ``https://``
    and sets ``Origin: https://...``.  The cross-scheme attack the
    harden was guarding against is already closed by ``Secure`` cookie
    flag (browser refuses to send the cookie over HTTP) and
    ``SameSite=Lax`` on the session cookie.
    """

    def test_cross_scheme_same_host_accepted(self):
        """A reverse-proxy deployment where uvicorn sees ``http`` but
        the browser submits ``Origin: https://example.com`` is
        accepted as long as the host matches.  This is exactly the
        scenario where the previous strict-scheme check produced a
        spurious 403 on every login."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/api/thing")
        def _endpoint():
            return {"ok": True}

        client = TestClient(app, base_url="http://example.com")
        resp = client.post(
            "/api/thing",
            headers={"Origin": "https://example.com"},
        )
        assert resp.status_code == 200

    def test_same_scheme_same_host_accepted(self):
        """The trivial case continues to work."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/api/thing")
        def _endpoint():
            return {"ok": True}

        client = TestClient(app, base_url="https://example.com")
        resp = client.post(
            "/api/thing",
            headers={"Origin": "https://example.com"},
        )
        assert resp.status_code == 200

    def test_cross_host_rejected(self):
        """Different host is still rejected — that's the substantive
        CSRF check that wasn't reverted."""
        app = FastAPI()
        register_security_middleware(app)

        @app.post("/api/thing")
        def _endpoint():
            return {"ok": True}

        client = TestClient(app, base_url="https://example.com")
        resp = client.post(
            "/api/thing",
            headers={"Origin": "https://evil.com"},
        )
        assert resp.status_code == 403


class TestForcePasswordChangeHealthExempt:
    """``/healthz`` and ``/readyz`` are exempt from the
    ForcePasswordChangeMiddleware.  Probes never carry sessions, but
    a stale browser cookie sharing the same origin would redirect
    the probe away from a 200 response.  The probe paths are on
    the allowlist to prevent that."""

    def test_healthz_skipped_with_session(self):
        """Even with a flagged session_token cookie present, /healthz
        passes straight through to the handler."""
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/healthz")
        def _healthz():
            return {"status": "ok"}

        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, "any-stale-cookie")
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    def test_readyz_skipped_with_session(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/readyz")
        def _readyz():
            return {"status": "ready"}

        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, "any-stale-cookie")
        resp = client.get("/readyz")
        assert resp.status_code == 200


class TestCspDirectives:
    """Spot-checks on the static _CSP constant in security_headers."""

    def test_img_src_permissive_but_scoped(self):
        """img-src allows any HTTPS (posters come from many CDNs).

        The attack surface from a permissive img-src is limited —
        images can't execute code — and a strict allowlist breaks
        the Downloads/Library/Recommended pages whenever Radarr or
        Sonarr return a poster from a CDN we didn't enumerate.
        """
        # img-src accepts self, inline data, blobs, and any https: origin.
        assert "img-src 'self' data: blob: https:" in _CSP
        # script-src remains scoped (no wildcards beyond unsafe-inline).
        assert " https:" not in _CSP.split("script-src")[1].split(";")[0]

    def test_object_src_none(self):
        assert "object-src 'none'" in _CSP

    def test_frame_ancestors_none(self):
        assert "frame-ancestors 'none'" in _CSP


class TestCspImgSrc:
    """CSP img-src must not allow arbitrary https: images."""

    def test_csp_does_not_allow_arbitrary_https(self):
        # Parse out the img-src directive value and check it is not the
        # permissive bare-https: wildcard.  The new CSP has individual HTTPS
        # host entries; "https:" without a host suffix would match anything.
        import re

        m = re.search(r"img-src ([^;]+)", _CSP)
        assert m, "img-src directive not found in CSP"
        img_src_value = m.group(1).strip()
        # The bare scheme token "https:" allows any HTTPS host.
        # Ensure no bare https: appears (host-qualified https://host is fine).
        tokens = img_src_value.split()
        assert "https:" not in tokens, (
            f"img-src still contains bare 'https:' wildcard — tokens: {tokens}"
        )

    @pytest.mark.parametrize(
        "host",
        [
            "image.tmdb.org",
            "mediacover.radarr.video",
            "mediacover.sonarr.video",
            "artworks.thetvdb.com",
        ],
    )
    def test_csp_lets_in_no_picture_the_app_proxies_itself(self, host):
        assert host not in _CSP

    def test_csp_allows_ytimg(self):
        assert "i.ytimg.com" in _CSP


class TestObscure405:
    def test_api_405_becomes_401(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/api/thing")
        def _thing():
            return {"ok": True}

        c = TestClient(app)
        # DELETE on a GET-only route is a 405 at FastAPI level — our
        # middleware rewrites to 401 on /api/* paths to close the oracle.
        resp = c.delete("/api/thing")
        assert resp.status_code == 401

    def test_non_api_405_preserved(self):
        app = FastAPI()
        register_security_middleware(app)

        @app.get("/page")
        def _page():
            return {"ok": True}

        c = TestClient(app)
        # Non-/api path should still see a real 405.
        resp = c.delete("/page")
        assert resp.status_code == 405


class TestGoogleCastScripts:
    """Google's Cast script is allowed only where an admin has turned Chromecast on."""

    _PAGES = ("/", "/watch/play/101", "/watch/show/7", "/downloads")
    _ELSEWHERE = (
        "/watch",
        "/login",
        "/settings",
        "/account",
        "/history",
        "/watching",
        "/api/watch/progress",
    )

    def _csp(self, path: str) -> str:
        response = TestClient(_build_app()).get(path)
        return response.headers["Content-Security-Policy"]

    def _today(self, csp: str) -> str:
        nonce = csp.split("'nonce-", 1)[1].split("'", 1)[0]
        return (
            f"script-src 'self' 'nonce-{nonce}'; style-src 'self' 'nonce-{nonce}'; "
            "style-src-attr 'unsafe-inline'; default-src 'self'; "
            "img-src 'self' data: blob: https://i.ytimg.com https://www.gravatar.com; "
            "connect-src 'self'; media-src 'self' blob:; "
            "frame-src https://www.youtube-nocookie.com; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'self'; form-action 'self'"
        )

    @pytest.mark.parametrize("path", _PAGES)
    def test_off_unless_turned_on(self, conn, path):
        set_connection(conn)
        csp = self._csp(path)
        assert csp == self._today(csp)

    @pytest.mark.parametrize(
        "stored", ["false", "0", "1", '"true"', "yes", "", "{"], ids=lambda v: v or "empty"
    )
    def test_any_value_but_true_is_off(self, conn, stored):
        set_connection(conn)
        insert_settings(conn, google_cast_enabled=stored)
        csp = self._csp("/")
        assert csp == self._today(csp)

    def test_a_setting_that_cannot_be_read_is_off(self, conn):
        set_connection(conn)
        insert_settings(conn, google_cast_enabled="true")
        assert "gstatic" in self._csp("/")
        conn.execute("DROP TABLE settings")
        csp = self._csp("/")
        assert csp == self._today(csp)

    @pytest.mark.parametrize("path", _PAGES)
    def test_on_adds_three_script_sources_and_nothing_else(self, conn, path):
        set_connection(conn)
        insert_settings(conn, google_cast_enabled="true")
        csp = self._csp(path)
        added = (
            " https://www.gstatic.com/cv/js/sender/v1/cast_sender.js"
            " https://www.gstatic.com/cast/sdk/libs/sender/1.0/cast_framework.js"
            " https://www.gstatic.com/eureka/clank/"
        )
        assert csp.count(added) == 1
        assert csp.startswith("script-src 'self' 'nonce-")
        assert csp.split("; ", 1)[0].endswith(added)
        without = csp.replace(added, "")
        assert without == self._today(without)

    @pytest.mark.parametrize("path", _ELSEWHERE)
    def test_on_changes_no_other_page(self, conn, path):
        set_connection(conn)
        insert_settings(conn, google_cast_enabled="true")
        csp = self._csp(path)
        assert csp == self._today(csp)

    @pytest.mark.parametrize(("stored", "told"), [("true", True), ("false", False)])
    def test_the_page_is_told_what_its_header_allows(self, conn, stored, told):
        set_connection(conn)
        insert_settings(conn, google_cast_enabled=stored)
        app = _build_app()

        @app.get("/watch/told")
        def _told(request: Request) -> dict:
            return {"cast": request.state.google_cast}

        assert TestClient(app).get("/watch/told").json() == {"cast": told}


class TestExtraFormAction:
    """A page that posts to another origin names it, and no other page's policy changes."""

    def _app(self, origin: str | None) -> FastAPI:
        app = _build_app()

        @app.get("/posts-out")
        def _out(request: Request) -> dict:
            request.state.extra_form_action = origin
            return {}

        return app

    def test_the_origin_is_added_to_form_action_alone(self):
        csp = (
            TestClient(self._app("https://claude.ai"))
            .get("/posts-out")
            .headers["Content-Security-Policy"]
        )
        assert csp.endswith("form-action 'self' https://claude.ai")
        assert "frame-ancestors 'none'" in csp

    def test_a_loopback_origin_with_a_port_and_an_ipv6_one_are_allowed(self):
        for origin in ("http://127.0.0.1:5123", "http://[::1]:5123", "http://localhost:80"):
            assert _build_csp("n", extra_form_action=origin).endswith(
                f"form-action 'self' {origin}"
            )

    @pytest.mark.parametrize(
        "origin",
        ["https://a.test; script-src *", "https://a.test/path", "javascript:x", "*", "", "a b"],
    )
    def test_anything_but_a_plain_origin_is_left_out(self, origin):
        assert _build_csp("n", extra_form_action=origin) == _build_csp("n")

    def test_a_page_that_names_none_keeps_the_usual_policy(self):
        csp = TestClient(self._app(None)).get("/posts-out").headers["Content-Security-Policy"]
        assert csp.endswith("form-action 'self'")
