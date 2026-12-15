"""The link a title card gives to Downloads while the title downloads: the panel it opens is in
front of the page and usable, and the card has shut, in Chromium and WebKit."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _open_windward(page: Any) -> None:
    """Press Windward's card, far along its row, as a person reaches it. While the row fills, the
    page puts back any scroll of it that is not the person's, so a press scrolled to by script
    alone can land on another card: a key pressed on the card first makes the row the person's."""
    card = page.locator('a[data-title-ref]:has-text("Windward")').first
    card.press("Shift")
    card.click()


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
        _open_windward(page)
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


def test_opening_another_title_while_the_card_shuts_does_not_open_downloads_behind_it(
    browser: Any, watch_state: WatchApp
) -> None:
    watch_state.download("Windward", "downloading", 40)
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        _open_windward(page)
        page.wait_for_selector("#ttl:not([hidden]) [data-dl-open]")
        capture.settle(page)
        ref = page.locator('a[data-title-ref]:not(:has-text("Windward"))').first.get_attribute(
            "data-title-ref"
        )
        page.click("#ttl [data-dl-open]")
        # The page is clickable while the card shuts: open another title in that window.
        page.evaluate(
            """ref => {
              const a = [...document.querySelectorAll('a[data-title-ref="' + ref + '"]')]
                .find(n => n.getClientRects().length && !n.closest('#ttl'));
              a.click();
            }""",
            ref,
        )
        page.wait_for_function("() => !document.getElementById('ttl').hidden")
        page.wait_for_timeout(1200)
        capture.settle(page)
        assert not page.evaluate("() => document.getElementById('ttl').hidden")
        assert not page.evaluate("() => !!document.querySelector('.dl-pop[open]')")

        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('ttl').hidden")
        page.wait_for_timeout(600)
        assert not page.evaluate("() => !!document.querySelector('.dl-pop[open]')")
    finally:
        context.close()


def test_a_slow_step_back_through_the_history_still_opens_downloads_once_the_card_shuts(
    browser: Any, watch_state: WatchApp
) -> None:
    watch_state.download("Windward", "downloading", 40)
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        _open_windward(page)
        page.wait_for_selector("#ttl:not([hidden]) [data-dl-open]")
        capture.settle(page)
        # A busy browser can take most of a second to step back, so the card only starts to
        # shut late; the press must still be made once it has shut.
        page.evaluate(
            """() => {
              const go = history.go.bind(history);
              history.go = by => setTimeout(() => go(by), 800);
            }"""
        )
        page.click("#ttl [data-dl-open]")
        page.wait_for_function("() => document.getElementById('ttl').hidden")
        page.wait_for_selector(".dl-pop[open]")
        assert page.evaluate("() => !!document.activeElement.closest('.dl-pop')")
    finally:
        context.close()


def test_a_step_back_the_browser_never_makes_still_opens_downloads_once_the_card_shuts(
    browser: Any, watch_state: WatchApp
) -> None:
    watch_state.download("Windward", "downloading", 40)
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        _open_windward(page)
        page.wait_for_selector("#ttl:not([hidden]) [data-dl-open]")
        capture.settle(page)
        # A history lost to the browser: the step is given up and the card shut without it.
        page.evaluate("() => { history.go = () => {}; }")
        page.click("#ttl [data-dl-open]")
        page.wait_for_function("() => document.getElementById('ttl').hidden", timeout=5000)
        page.wait_for_selector(".dl-pop[open]")
        assert page.evaluate("() => !!document.activeElement.closest('.dl-pop')")
    finally:
        context.close()
