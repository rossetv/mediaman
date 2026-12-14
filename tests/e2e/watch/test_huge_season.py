"""A show's page whose season has thousands of episodes, in Chromium and WebKit: it opens and
answers at once, the rest of its rows come as they are needed, and the keyboard reaches them."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

HUGE = 9999
# The longest the page may go without answering, in ms; drawing every row at once took seconds.
STALL_MS = 1000

# From the page's first script on, the longest gap between two ticks of a 10 ms timer: how long
# the page went without answering.
_HEARTBEAT = """(() => {
  window.__stall = 0;
  let last = performance.now();
  setInterval(() => {
    const now = performance.now();
    window.__stall = Math.max(window.__stall, now - last);
    last = now;
  }, 10);
})();"""

_ROWS = "() => document.querySelectorAll('.ttl .watch-eprow').length"


def _open_show(browser: Any, app: WatchApp, n: int, viewport: str = "1280") -> Any:
    """A show's page whose season on show is told to have *n* episodes."""
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    context.add_init_script(_HEARTBEAT)
    page = context.new_page()

    def swell(route: Any) -> None:
        answer = route.fetch()
        data = json.loads(answer.text())
        one = data["episodes"][0]
        data["episodes"] = [
            {
                **one,
                "number": i,
                "title": f"Episode {i}",
                "key": f"{one['key']}-{i}",
                "href": f"{one['href']}?n={i}",
                "watched": False,
                "state": None,
            }
            for i in range(1, n + 1)
        ]
        route.fulfill(response=answer, body=json.dumps(data))

    page.route("**/api/watch/title/*", swell)
    page.goto(f"{app.url}/")
    show = page.locator('a[href^="/show/"]').first.get_attribute("href")
    page.goto(f"{app.url}{show}")
    page.wait_for_selector(".ttl .watch-eprow", timeout=60000)
    return page


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_season_of_thousands_of_episodes_opens_without_a_long_stall(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, HUGE)
    page.wait_for_timeout(1500)
    stall = page.evaluate("() => window.__stall")
    rows = page.evaluate(_ROWS)
    page.context.close()
    assert stall < STALL_MS
    assert rows < HUGE


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_scrolling_to_the_last_row_drawn_brings_more_and_leaves_the_rows_on_screen_still(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, HUGE, viewport="390")
    capture.settle(page)
    first = page.evaluate(_ROWS)
    seen = page.evaluate(
        """() => {
          const ttl = document.querySelector('.ttl');
          const last = [...ttl.querySelectorAll('.watch-eprow')].pop();
          ttl.scrollTop += last.getBoundingClientRect().bottom - ttl.clientHeight;
          return [ttl.scrollTop, last.getBoundingClientRect().top];
        }"""
    )
    page.wait_for_function(f"() => ({_ROWS})() > {first}", timeout=10000)
    now = page.evaluate(
        """n => {
          const ttl = document.querySelector('.ttl');
          return [ttl.scrollTop, ttl.querySelectorAll('.watch-eprow')[n - 1].getBoundingClientRect().top];
        }""",
        first,
    )
    page.context.close()
    assert now == seen


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_tab_goes_on_from_the_last_row_drawn_into_the_rows_after_it(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, HUGE)
    first = page.evaluate(_ROWS)
    page.locator(".ttl .watch-eprow .watch-ep").nth(first - 1).focus()
    for _ in range(6):
        page.keyboard.press("Tab")
    at = page.evaluate(
        """() => {
          const row = document.activeElement.closest('.watch-eprow');
          return row && [row.getAttribute('aria-posinset'), row.getAttribute('aria-setsize')];
        }"""
    )
    page.context.close()
    assert at is not None
    assert int(at[0]) > first
    assert at[1] == str(HUGE)
