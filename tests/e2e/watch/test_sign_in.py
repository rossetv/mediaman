"""Signing in, in Chromium and WebKit: a link from another site opens the app for a person
signed in, and the sign-in page never holds the TV remote of whoever is signed in."""

from __future__ import annotations

import http.server
import socket
import sqlite3
import threading
from urllib.parse import urlsplit

import pytest
from mediaman.domain.auth.session_store import create_session

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch.app import WatchApp

# Each test starts in the usual state, whatever the one before it left.
pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]


@pytest.fixture(scope="module")
def elsewhere(watch_app: WatchApp):
    """Another site, whose page links to the address it was opened at, on the app."""

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            link = f'<a id="go" target="_blank" href="{watch_app.url}{self.path}">mediaman</a>'
            body = f"<!doctype html><title>another site</title>{link}".encode()
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    site = http.server.ThreadingHTTPServer(("127.0.0.1", port), Page)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    # Another host than the app's 127.0.0.1, so another site.
    yield f"http://localhost:{port}"
    site.shutdown()
    site.server_close()


@pytest.fixture
def person(watch_app: WatchApp, browser):
    """A browser holding amy's cookie as it was issued before it was Lax: Strict. The app runs
    on plain http, where the cookie has no host prefix and is not Secure."""
    conn = sqlite3.connect(watch_app.data / "mediaman.db")
    conn.row_factory = sqlite3.Row
    with conn:
        token = create_session(conn, "amy")
        conn.execute("UPDATE admin_sessions SET lax_cookie = 0")
    conn.close()
    context = browser.new_context(viewport={"width": 390, "height": 844})
    context.add_cookies(
        [
            {
                "name": PLAIN_SESSION_COOKIE,
                "value": token,
                "url": watch_app.url,
                "httpOnly": True,
                "sameSite": "Strict",
            }
        ]
    )
    yield context
    context.close()


def _arrive(context, elsewhere: str, path: str):
    """The app's page that the link on another site opens, once it has settled."""
    outside = context.pages[0] if context.pages else context.new_page()
    outside.goto(elsewhere + path)
    with context.expect_page() as opened:
        outside.click("#go")
    page = opened.value
    page.wait_for_load_state("networkidle")
    return page


def _at(page) -> str:
    parts = urlsplit(page.url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def _same_site(context, app: WatchApp) -> list[str]:
    return [c["sameSite"] for c in context.cookies(app.url) if c["name"] == PLAIN_SESSION_COOKIE]


def test_a_link_from_another_site_opens_the_app_once_a_page_has_set_the_cookie_again(
    person, watch_app, elsewhere
):
    # The Strict cookie stays behind: the link shows the sign-in page, as it did.
    page = _arrive(person, elsewhere, "/")
    assert _at(page) == "/login"
    assert page.locator("#tv-remote").count() == 0

    # A page opened inside the site sets the cookie again, as Lax.
    page.goto(watch_app.url + "/")
    page.wait_for_load_state("networkidle")
    assert _at(page) == "/"
    assert _same_site(person, watch_app) == ["Lax"]

    page = _arrive(person, elsewhere, "/")
    assert _at(page) == "/"
    assert page.locator("#tv-remote").count() == 1


def test_the_sign_in_page_never_holds_the_remote_and_lets_a_person_signed_in_through(
    person, watch_app, elsewhere
):
    calls = []
    person.on("request", lambda r: calls.append(r.url) if "/api/tvs" in r.url else None)

    # A refused sign-in posts the Strict cookie along, as no link from elsewhere does.
    page = _arrive(person, elsewhere, "/")
    page.fill("#username", "nobody")
    page.fill("#password", "wrong-wrong")
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")
    assert _at(page) == "/login"
    assert page.locator("#tv-remote").count() == 0
    assert page.locator("#tv-mini").count() == 0
    assert calls == []

    page.goto(watch_app.url + "/login")
    page.wait_for_load_state("networkidle")
    assert _at(page) == "/"

    page = _arrive(person, elsewhere, "/login?next=%2Fprofile")
    assert _at(page) == "/profile"

    # Sent there by a page whose call was refused: the form, and no way round back.
    page.goto(watch_app.url + "/login?out=expired")
    page.wait_for_load_state("networkidle")
    assert urlsplit(page.url).path == "/login"
    assert page.locator("#password").is_visible()
    assert page.locator("#tv-remote").count() == 0
