"""A season folded near the page's end stays under the finger that folded it: a second tap opens it
again, and never plays an episode that slid in under it."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

_HEAD = ".sl__s.is-open .sl__open"
# Scrolls the page as far down as shows the open season's head still, and gives its middle.
_AT_THE_FOOT = """(head) => {
  const page = document.querySelector('.ttl');
  page.scrollTop += head.getBoundingClientRect().top - 120;
  const r = head.getBoundingClientRect();
  return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
}"""
_UNDER = """([x, y]) => {
  const n = document.elementFromPoint(x, y);
  return { head: !!n.closest('.sl__open'), plays: !!n.closest('a[href^="/play"], .watch-ep') };
}"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_folded_season_stays_under_the_finger(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_app.url}/show/little-hours-3015")
        page.wait_for_selector(".sl__s.is-open .watch-eprow")
        page.wait_for_timeout(700)
        at = page.evaluate_handle(f"() => document.querySelector('{_HEAD}')").evaluate(_AT_THE_FOOT)
        page.mouse.click(at["x"], at["y"])
        page.wait_for_timeout(700)

        assert page.evaluate(_UNDER, [at["x"], at["y"]]) == {"head": True, "plays": False}
        page.mouse.click(at["x"], at["y"])
        page.wait_for_selector(_HEAD)

        # The room kept at the end goes once it is scrolled out of sight.
        page.mouse.click(at["x"], at["y"])
        page.wait_for_timeout(700)
        page.evaluate("() => { document.querySelector('.ttl').scrollTop = 0; }")
        page.wait_for_function(
            "() => ![...document.querySelectorAll('.ttl__sheet > [aria-hidden]')]"
            ".some((n) => !n.className && n.offsetHeight > 0)"
        )
    finally:
        capture.close(page)
