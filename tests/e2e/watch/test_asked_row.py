"""The row of what a person asked for, in a real browser, Chromium and WebKit: its line under each
card says whole where a card is narrowest."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    ("width", "touch"), [(599, False), (600, True)], ids=["mouse-599", "touch-600"]
)
def test_arrived_13_days_ago_shows_whole_where_a_card_is_narrowest(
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


# Where the first name of what is on its way ends, and where the line's words are cut off.
_FIRST_NAME = """() => {
  const names = document.querySelector('.asked-row .asked-way__names');
  if (!names || !names.getClientRects().length) return null;
  const text = names.firstChild;
  const range = document.createRange();
  range.setStart(text, 0);
  range.setEnd(text, text.data.indexOf(',') > 0 ? text.data.indexOf(',') : text.data.length);
  const shown = names.closest('.asked-way').getBoundingClientRect();
  const words = names.parentNode.getBoundingClientRect();
  return { ends: range.getBoundingClientRect().right, cut: Math.min(shown.right, words.right),
    said: range.toString() };
}"""


_WHOLE = """() => {
  const words = document.querySelector('.asked-row .asked-way__words');
  return words.scrollWidth <= words.clientWidth && words.scrollHeight <= words.clientHeight + 1;
}"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_on_a_phone_the_line_still_names_the_first_title_on_its_way(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.set_viewport_size({"width": 402, "height": 874})
        page.goto(f"{watch_state.url}/")
        page.wait_for_selector(".asked-row .asked-way:not([hidden])")
        first = page.evaluate(_FIRST_NAME)

        assert first is not None
        assert first["said"] == ": Marrow"
        assert first["ends"] <= first["cut"] + 0.5, first
        # No title after it is cut either: the line wraps between words.
        assert page.evaluate(_WHOLE), "the line of what is on its way is cut"
    finally:
        capture.close(page)
