"""The page a sign-in with a password that must change lands on, in Chromium and WebKit: it
fades in from the sign-in page, which opted in to the fade, the browser logs nothing, and once
in it lets the fade go, so leaving it for a page that is not opted in logs nothing either."""

from __future__ import annotations

import sqlite3

import pytest

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_sign_in_refused import arrival, open_logged

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]


def _must_change(watch_app: WatchApp, flag: int) -> None:
    conn = sqlite3.connect(watch_app.data / "mediaman.db")
    with conn:
        conn.execute(
            "UPDATE admin_users SET must_change_password = ? WHERE username = 'amy'", (flag,)
        )
    conn.close()


@pytest.fixture
def must_change(watch_app: WatchApp):
    """amy must change her password, until the test is over: the state the app is put in does
    not touch it, and the tests after this one sign in as her."""
    _must_change(watch_app, 1)
    yield
    _must_change(watch_app, 0)


@pytest.mark.usefixtures("must_change")
def test_the_page_a_sign_in_must_change_its_password_lands_on_fades_in_and_logs_no_error(
    browser, watch_app: WatchApp
):
    context, page, logged = open_logged(browser)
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

    page.goto(watch_app.url + "/login")
    # What login.js does as the sign-in is sent. A page that leaves before it has drawn itself
    # opted in starts no fade, so the move waits for that frame, as a sign-in's answer does.
    page.evaluate(
        """async () => {
            const sheet = new CSSStyleSheet();
            sheet.replaceSync('@view-transition { navigation: auto; }');
            document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            location.href = '/';
        }"""
    )
    page.wait_for_url("**/force-password-change")
    came = arrival(page, "#fpc-form")

    assert logged == []
    assert came == {"how": "faded", "optedIn": False}
    context.close()
