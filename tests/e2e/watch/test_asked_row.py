"""The row of what a person asked for, in a real browser, Chromium and WebKit: its line under each
card says whole when its title came, at every width."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    ("width", "touch"),
    [(360, True), (390, True), (599, False), (600, True), (820, False), (1440, False)],
    ids=["touch-360", "touch-390", "mouse-599", "touch-600", "mouse-820", "mouse-1440"],
)
def test_arrived_13_days_ago_shows_whole(
    browser: Any, watch_state: WatchApp, width: int, touch: bool
) -> None:
    context = browser.new_context(viewport={"width": width, "height": 900}, has_touch=touch)
    # Eleven days on, the title that came two days before the app's day came 13 days ago.
    context.clock.install(time=datetime.fromisoformat(lib.NOW) + timedelta(days=11))
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        line = page.locator(".asked-state__text", has_text="Arrived 13 days ago").first
        assert line.evaluate("e => e.scrollWidth <= e.clientWidth")
    finally:
        context.close()


@pytest.mark.parametrize(
    ("note", "shown"),
    [
        ("10 of 12 episodes are ready", "10 of 12 ready"),
        ("12 episodes are still missing and wait for a check", "12 still missing"),
    ],
    ids=["count", "missing"],
)
def test_what_is_there_of_a_show_shows_whole_on_the_narrowest_card(
    browser: Any, watch_state: WatchApp, note: str, shown: str
) -> None:
    def partly_there(route: Any) -> None:
        answer = route.fetch()
        said = answer.json()
        for item in said["items"]:
            if item["state"] == "ready":
                item["ready_note"] = note
        route.fulfill(response=answer, json=said)

    context = browser.new_context(viewport={"width": 390, "height": 900})
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    try:
        page = context.new_page()
        page.route("**/api/watch/asked", partly_there)
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        line = page.locator(".asked-state__text", has_text=shown).first
        assert line.evaluate("e => e.scrollWidth <= e.clientWidth")
    finally:
        context.close()
