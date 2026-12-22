"""The Activity tab and the weekly email card on a phone, Chromium and WebKit: what has to fit in
one row or inside the panel, and what a finger has to reach."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# How many rows of text an element's words take.
_ROWS = """(e) => { const r = document.createRange(); r.selectNodeContents(e);
  return new Set([...r.getClientRects()].map((c) => Math.round(c.top))).size; }"""


def _phone(browser: Any, app: WatchApp, width: int) -> Any:
    # With motion the live graphs slide on without end, so the page is never at rest.
    context = browser.new_context(
        viewport={"width": width, "height": 740},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    return context.new_page()


def _activity(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.url}/storage/activity")
    page.wait_for_selector("#space-activity .act-work")
    capture.settle(page)


@pytest.mark.parametrize("width", [320, 360])
def test_the_live_line_is_one_row(browser: Any, watch_state: WatchApp, width: int) -> None:
    page = _phone(browser, watch_state, width)
    _activity(page, watch_state)

    assert page.locator(".act-foot__say").evaluate(_ROWS) == 1
    page.context.route("**/api/activity", lambda route: route.abort())
    page.wait_for_selector(".act-foot.is-stale")
    assert page.locator(".act-foot__say").evaluate(_ROWS) == 1
    page.context.close()


def test_a_long_unbroken_name_stays_inside_the_panel(browser: Any, watch_state: WatchApp) -> None:
    def long_name(route: Any) -> None:
        got = route.fetch()
        body = got.json()
        body["work"]["care"] = [
            {"line": f"Making room for {'Very' * 30}", "why": "Evicting", "needs_you": False}
        ]
        route.fulfill(response=got, body=json.dumps(body))

    page = _phone(browser, watch_state, 360)
    page.context.route("**/api/activity", long_name)
    _activity(page, watch_state)

    assert page.locator("#space-activity").evaluate("(e) => e.scrollWidth - e.clientWidth") == 0
    page.context.close()


def test_the_tabs_leave_the_close_button_clear(browser: Any, watch_state: WatchApp) -> None:
    page = _phone(browser, watch_state, 360)
    _activity(page, watch_state)

    tab = page.locator("#space-tab-activity").bounding_box()
    close = page.locator(".space__close").bounding_box()
    assert tab["x"] + tab["width"] <= close["x"]
    page.context.close()


def test_the_way_to_set_up_the_weekly_email_is_a_fingers_size(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _phone(browser, watch_state, 360)
    page.goto(f"{watch_state.url}/settings/overview")
    link = page.locator("#ov-scan-when a")
    link.scroll_into_view_if_needed()
    capture.settle(page)

    box = link.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    page.context.close()
