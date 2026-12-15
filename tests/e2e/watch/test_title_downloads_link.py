"""The link a title card gives to Downloads while the title downloads: the panel it opens is in
front of the page and usable, and the card has shut, in Chromium and WebKit."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("reduced", [False, True])
@pytest.mark.parametrize("viewport", ["390", "1280", "1920"])
def test_following_a_downloading_title_to_downloads_shuts_the_card_and_leaves_the_panel_usable(
    browser: Any, watch_state: WatchApp, viewport: str, reduced: bool
) -> None:
    watch_state.download("Windward", "downloading", 40)
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy"), reduced=reduced
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.locator('a[data-title-ref]:has-text("Windward")').first.click()
        page.wait_for_selector("#ttl:not([hidden]) [data-dl-open]")
        capture.settle(page)
        page.click("#ttl [data-dl-open]")
        page.wait_for_selector(".dl-pop[open]")
        page.wait_for_function("() => document.getElementById('ttl').hidden")
        capture.settle(page)

        seen = page.evaluate(
            """() => {
              const panel = document.querySelector('.dl-pop__panel');
              const r = panel.getBoundingClientRect();
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 40);
              return { front: !!hit && panel.contains(hit),
                focus: !!document.activeElement.closest('.dl-pop'),
                url: location.search + location.hash, scroll: document.body.style.overflow };
            }"""
        )
        assert seen["front"], seen
        assert seen["focus"], seen
        assert "title" not in seen["url"], seen
        assert seen["scroll"] != "hidden" or viewport == "390", seen

        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.dl-pop').hasAttribute('open')")
        assert page.evaluate("() => getComputedStyle(document.body).overflow") != "hidden"
        assert page.evaluate("() => document.getElementById('ttl').hidden")
    finally:
        context.close()
