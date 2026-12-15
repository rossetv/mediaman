"""A title opened from its own address, then closed, in Chromium and WebKit at a phone's, a
tablet's and a laptop's width: the focus lands where the person is, on the page's top or a card
on the screen, never on a card far down the page nor on nothing."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# How far below the screen the lowest of the cards leading to *href* stands.
_BELOW = """(href) => Math.max(...[...document.querySelectorAll('a[data-title-ref][href="' + href + '"]')]
  .filter((a) => a.getClientRects().length).map((a) => a.getBoundingClientRect().top - innerHeight))"""

# What has the focus: whether it is the main landmark or nothing, and whether it is on the screen.
_FOCUS = """() => {
  const el = document.activeElement;
  const r = el.getBoundingClientRect();
  return { main: el.id === 'main-content', body: el === document.body,
    seen: r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth,
    what: el.tagName + (el.className ? '.' + el.className : ''), scrollY: scrollY };
}"""


@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
@pytest.mark.parametrize("href", ["/show/little-hours-3015", "/movie/the-blue-hour-2019-1008"])
def test_closing_a_title_opened_from_its_address_leaves_the_focus_on_the_screen(
    browser: Any, watch_app: WatchApp, viewport: str, href: str
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_app.url}/")
        page.wait_for_selector(f'a[data-title-ref][href="{href}"]')
        # Else this would not test a card off the screen.
        assert page.evaluate(_BELOW, href) > 0

        page.goto(f"{watch_app.url}{href}")
        page.wait_for_function(
            "() => !document.getElementById('ttl').hidden"
            " && document.activeElement === document.getElementById('ttl-title')"
        )
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('ttl').hidden")

        focus = page.evaluate(_FOCUS)
        assert not focus["body"], focus
        assert focus["main"] or focus["seen"], focus
        assert focus["scrollY"] == 0, focus
    finally:
        context.close()
