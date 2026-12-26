"""The browser's Back with the Downloads panel open, Chromium and WebKit: it shuts the panel and
stays on the page, however often the panel was opened before, and a link in the panel still leads
where it says."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import MANY, row, stand_in

pytestmark = pytest.mark.e2e

_PANEL_OPEN = "() => MM.downloads.panel.isOpen()"
_PANEL_SHUT = "() => !MM.downloads.panel.isOpen()"


def _follow(page: Any) -> None:
    """Press Salt Lamp's way to its own page, which its tray holds: opened first if it is shut."""
    head = page.locator('.dlp .sh[data-row="movie-501"] .sh__b')
    head.wait_for()
    # A press within a moment of the panel appearing is dropped (core/dom.js).
    page.clock.run_for(500)
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    page.click('.dlp a[href="/movie/salt-lamp-501"]')


def _open(browser: Any, app: WatchApp, viewport: str) -> Any:
    """A page that came to the home page from All titles, so that leaving it can be told."""
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    stand_in(context, MANY)
    page = context.new_page()
    page.goto(f"{app.url}/settings")
    capture.settle(page)
    page.goto(f"{app.url}/")
    capture.settle(page)
    return page


def _show(page: Any) -> None:
    page.click(".dl-chip")
    page.wait_for_function(_PANEL_OPEN)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_back_shuts_the_panel_and_the_next_back_leaves_the_page(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        for _ in range(3):
            _show(page)
            page.click(".dlp .you__close")
            page.wait_for_function("() => !history.state || !history.state.mmDl")
        _show(page)
        page.go_back()
        page.wait_for_function(_PANEL_SHUT)
        assert page.url == f"{watch_state.url}/"
        assert (
            page.evaluate("() => document.documentElement.classList.contains('has-dlp')") is False
        )
        page.go_back()
        page.wait_for_url(f"{watch_state.url}/settings")
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("path", ["/", "/all/library"])
def test_a_link_in_the_panel_leads_where_it_says_and_back_returns(
    browser: Any, watch_state: WatchApp, viewport: str, path: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        if path != "/":
            page.goto(f"{watch_state.url}{path}")
            capture.settle(page)
        _show(page)
        _follow(page)
        page.wait_for_url("**/movie/salt-lamp-501")
        page.wait_for_function(_PANEL_SHUT)
        page.go_back()
        page.wait_for_url(f"{watch_state.url}{path}")
        page.wait_for_function("() => !!window.MM && !history.state?.mmDl")
        assert page.evaluate(_PANEL_SHUT) is True
        # One more Back goes on to where the person was before, not to this page again.
        page.go_back()
        page.wait_for_url(f"{watch_state.url}{'/settings' if path == '/' else '/'}")
    finally:
        capture.close(page)


def test_a_link_that_came_with_the_first_answer_opens_at_the_first_press(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    late: list[Any] = []
    try:
        page.route("**/api/downloads/strip", late.append)
        with page.expect_request("**/api/downloads/strip"):
            page.goto(f"{watch_state.url}/")
        # With no answer yet, only the placeholder stands.
        _show(page)
        page.locator(".dlp .dl-skel").wait_for()
        body = late[0].fetch().json()
        late[0].fulfill(json={**body, "rows": [row(501, "Salt Lamp")]})
        page.unroute("**/api/downloads/strip")

        _follow(page)

        page.wait_for_url("**/movie/salt-lamp-501")
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_forward_returns_to_the_title_a_link_in_the_panel_led_to(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _show(page)
        _follow(page)
        page.wait_for_url("**/movie/salt-lamp-501")
        page.go_back()
        page.wait_for_url(f"{watch_state.url}/")
        page.go_forward()
        page.wait_for_url("**/movie/salt-lamp-501")
        page.wait_for_selector(".ttl")
    finally:
        capture.close(page)


def test_a_press_outside_the_panel_shuts_it_and_leaves_no_step_behind(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        _show(page)
        # A press within a moment of the pane appearing is dropped (core/dom.js).
        page.wait_for_timeout(400)
        # Left of the pane, which stands at the right of a wide screen.
        page.mouse.click(60, 450)
        page.wait_for_function(_PANEL_SHUT)
        page.wait_for_function("() => !history.state?.mmDl")
        assert page.url == f"{watch_state.url}/"
        page.go_back()
        page.wait_for_url(f"{watch_state.url}/settings")
    finally:
        capture.close(page)
