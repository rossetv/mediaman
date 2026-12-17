"""A refused sign-in in Chromium and WebKit: the page fades into the one that says no, and the
browser logs nothing, as Chromium did when the second page was not opted in to the fade."""

from __future__ import annotations

import pytest

from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]


@pytest.mark.parametrize("width", [390, 768, 1280])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_a_refused_sign_in_logs_no_error_and_shows_its_line(
    browser, watch_app: WatchApp, width, reduced
):
    context = browser.new_context(
        viewport={"width": width, "height": 844},
        reduced_motion="reduce" if reduced else "no-preference",
    )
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

    page.goto(watch_app.url + "/login")
    page.fill("#username", "nobody")
    page.fill("#password", "wrong-wrong")
    with page.expect_navigation():
        page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")
    # Long enough for a transition that was started to have failed, or to have finished.
    page.wait_for_timeout(600)

    assert page.locator('.login-msg[role="alert"]:not([hidden])').is_visible()
    assert logged == []
    context.close()
