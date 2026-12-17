"""The page a sign-in with a password that must change lands on, in Chromium and WebKit: it
fades in from the sign-in page, which opted in to the fade, and the browser logs nothing."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]


def test_the_page_a_sign_in_must_change_its_password_lands_on_logs_no_error(
    browser, watch_app: WatchApp
):
    conn = sqlite3.connect(watch_app.data / "mediaman.db")
    conn.execute("UPDATE admin_users SET must_change_password = 1 WHERE username = 'amy'")
    conn.commit()
    conn.close()

    context = browser.new_context(viewport={"width": 390, "height": 844})
    # Signed in as a refusal-free sign-in leaves the person; the form itself would be held up by
    # the attempt limit the refusals of other tests use.
    context.add_cookies(
        [
            {
                "name": PLAIN_SESSION_COOKIE,
                "value": watch_app.token("amy"),
                "url": watch_app.url,
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ]
    )
    page = context.new_page()
    logged: list[str] = []
    page.on("pageerror", lambda e: logged.append(f"pageerror: {e}"))
    page.on("console", lambda m: logged.append(m.text) if m.type == "error" else None)

    page.goto(watch_app.url + "/login")
    # What login.js does as the sign-in is sent.
    page.evaluate(
        """() => {
            const sheet = new CSSStyleSheet();
            sheet.replaceSync('@view-transition { navigation: auto; }');
            document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
            location.href = '/';
        }"""
    )
    page.wait_for_url("**/force-password-change")
    page.wait_for_load_state("networkidle")
    # Long enough for a transition that was started to have failed, or to have finished.
    page.wait_for_timeout(600)

    assert page.locator("#fpc-form").is_visible()
    assert logged == []
    context.close()
