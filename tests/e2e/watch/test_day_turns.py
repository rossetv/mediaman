"""A page left in view while the viewer's day turns, in Chromium and WebKit."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

# The lead's day, and the day on a card of You asked for, on the row and in its grid.
_SAID = """() => [
  document.querySelector('#watch-browse .watch-lead__why time').textContent,
  ...[...document.querySelectorAll('.watch-card--asked')]
    .filter((c) => c.querySelector('.watch-card__title').textContent.trim() === 'Quiet Engines')
    .map((c) => c.querySelector('.asked-state__text').textContent),
]"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_a_page_left_in_view_over_midnight_says_the_new_day(
    browser: Any, watch_state: WatchApp
) -> None:
    # A narrow screen, where the row has a grid to open.
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), zone="UTC"
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".asked-row .watch-card").first.wait_for()
        capture.settle(page)
        # The strip's next word would repaint the cards by itself.
        page.route("**/api/downloads/strip*", lambda route: route.abort())
        page.locator('[data-row-open="asked"]').first.click()
        page.locator(".watch-card--asked", has_text="Quiet Engines").nth(1).wait_for(
            state="attached"
        )
        assert page.evaluate(_SAID) == ["today", "Arrived yesterday", "Arrived yesterday"]

        # As after a sleep: the clock is past midnight, and no timer has fired for the gap.
        context.clock.set_system_time(datetime.fromisoformat(lib.NOW) + timedelta(days=1))
        # The server is asked again too, for its own words on what is still to come.
        with page.expect_request("**/api/watch/asked*"):
            page.clock.run_for(61_000)
        assert page.evaluate(_SAID) == ["yesterday", "Arrived 2 days ago", "Arrived 2 days ago"]
    finally:
        capture.close(page)
