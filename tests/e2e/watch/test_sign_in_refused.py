"""A refused sign-in in Chromium and WebKit: the page fades into the one that says no, and the
browser logs nothing, as Chromium did when the second page was not opted in to the fade. The page
that says no lets the fade go once it has arrived, so leaving it for a page that is not opted in,
by the wordmark or by signing in to another page, logs nothing either."""

from __future__ import annotations

import pytest

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# Each page records how it came in: "faded" when a fade from the page before played into it,
# "skipped" when one was started and dropped, "cut" when there was none.
_ARRIVAL = """
window.addEventListener('pagereveal', (e) => {
  const t = e.viewTransition;
  window.mmArrived = t
    ? t.ready.then(() => t.finished).then(() => 'faded', () => 'skipped')
    : Promise.resolve('cut');
});
"""


def open_logged(browser, *, reduced: bool = False):
    """A page at a phone's size, and what the browser logs on it."""
    context = browser.new_context(
        viewport={"width": 402, "height": 874},
        reduced_motion="reduce" if reduced else "no-preference",
    )
    context.add_init_script(_ARRIVAL)
    page = context.new_page()
    logged: list[str] = []
    page.on("pageerror", lambda e: logged.append(f"pageerror: {e}"))
    # A refusal is a 4xx, which the browser logs by itself as a failed resource: not what is checked.
    page.on(
        "console",
        lambda m: (
            logged.append(f"{m.type}: {m.text}")
            if m.type == "error" and "Failed to load resource" not in m.text
            else None
        ),
    )
    return context, page, logged


def arrival(page, ready: str) -> dict:
    """Once the page that has *ready* has come in and any fade into it is over: how it came in,
    and whether it is still opted in to a fade. Waited for by what it holds, as WebKit can give
    the new address while the page before is still the one asked."""
    page.locator(ready).wait_for()
    page.wait_for_function("() => window.mmArrived !== undefined")
    return page.evaluate(
        """async () => {
            const how = await window.mmArrived;
            await new Promise((r) => setTimeout(r));
            const rules = [...document.adoptedStyleSheets].flatMap((s) => [...s.cssRules]);
            return {how, optedIn: rules.some((r) => r.cssText.includes('view-transition'))};
        }"""
    )


def _refuse(page, url: str) -> dict:
    page.goto(url)
    page.fill("#username", "nobody")
    page.fill("#password", "wrong-wrong")
    with page.expect_navigation():
        page.click("button[type=submit]")
    return arrival(page, '.login-msg[role="alert"]:not([hidden])')


@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_a_refused_sign_in_fades_in_logs_no_error_and_shows_its_line(
    browser, watch_app: WatchApp, reduced
):
    context, page, logged = open_logged(browser, reduced=reduced)

    came = _refuse(page, watch_app.url + "/login")

    assert page.locator('.login-msg[role="alert"]:not([hidden])').is_visible()
    assert logged == []
    assert came["how"] == "faded"
    context.close()


def test_the_wordmark_leaves_a_refused_sign_in_without_an_error(browser, watch_app: WatchApp):
    context, page, logged = open_logged(browser)

    refused = _refuse(page, watch_app.url + "/login")
    with page.expect_navigation():
        page.click(".login-brand a")
    arrival(page, ".login-brand--drawn")

    assert page.locator(".login-page--signin").is_visible()
    assert logged == []
    assert refused["optedIn"] is False
    context.close()


def test_signing_in_to_another_page_after_a_refusal_logs_no_error(browser, watch_app: WatchApp):
    context, page, logged = open_logged(browser)

    refused = _refuse(page, watch_app.url + "/login?next=%2Fhistory")
    # The sign-in is answered with the page a right one leads to, signed in, without counting
    # against the attempt limit the refusals of other tests fill. Not by a redirect, which
    # WebKit's routes cannot answer with.
    context.add_cookies(
        [{"name": PLAIN_SESSION_COOKIE, "value": watch_app.token("amy"), "url": watch_app.url}]
    )
    page.route(
        "**/login?next=*",
        lambda route: (
            route.fulfill(response=route.fetch(url=watch_app.url + "/history", method="GET"))
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    page.fill("#username", "amy")
    page.fill("#password", "right-right")
    with page.expect_navigation():
        page.click("button[type=submit]")
    arrival(page, "body:not(:has(.login-page))")

    assert logged == []
    assert refused["optedIn"] is False
    context.close()
