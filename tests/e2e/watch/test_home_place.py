"""Where home stands after Back from All titles, deep in Watch next, in Chromium and WebKit."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# The first card of Watch next that starts on the screen, and where its top is.
_SEEN = """() => {
  const card = [...document.querySelectorAll('#watch-next .watch-card')]
    .find(c => c.getBoundingClientRect().height && c.getBoundingClientRect().top >= 100);
  const link = card.matches('[data-title-ref]') ? card : card.querySelector('[data-title-ref]');
  return [link.dataset.titleRef, card.getBoundingClientRect().top, scrollY];
}"""


@pytest.mark.parametrize("reduced", [False, True])
@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_back_from_all_titles_shows_the_card_that_was_on_screen(
    browser: Any, watch_state: WatchApp, viewport: str, reduced: bool
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy"), reduced=reduced
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.wait_for_function(
            """() => {
              scrollBy(0, 500);
              return document.querySelectorAll('#watch-next [data-title-ref]').length > 40 &&
                scrollY + innerHeight >= document.documentElement.scrollHeight - 2;
            }""",
            polling=100,
        )
        capture.settle(page)
        page.wait_for_timeout(300)
        ref, top, y = page.evaluate(_SEEN)
        page.evaluate(
            """() => [...document.querySelectorAll('[data-row-open="library"]')]
              .find(a => a.getClientRects().length).click()"""
        )
        page.wait_for_selector("#watch-all .watch-grid a[data-title-ref]")
        page.wait_for_function("() => document.getElementById('watch-browse').hidden")

        page.go_back()
        page.wait_for_function("() => document.getElementById('watch-all').hidden")
        page.wait_for_timeout(300)

        now = page.evaluate(_SEEN)
        assert now[0] == ref, (ref, y, now)
        assert abs(now[1] - top) < 3, (top, y, now)
    finally:
        context.close()
