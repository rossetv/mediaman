"""The link a title card gives to Downloads while the title downloads: the panel it opens is in
front of the page and usable, and the card has shut, in Chromium and WebKit."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_DOWNLOADS = "#you.is-open .you-view.is-on[data-view='downloads']"


def _open_windward(page: Any) -> None:
    """Press Windward's card, far down the home grid, as a person reaches it: scrolled until the
    grid has loaded it, the focus brought to it (WebKit gives a link no focus on a click), then the
    press."""
    page.wait_for_function(
        """() => {
          const there = [...document.querySelectorAll('a[data-title-ref]')]
            .some((a) => a.textContent.includes('Windward'));
          if (!there) scrollTo(0, document.documentElement.scrollHeight);
          return there;
        }""",
        polling=200,
    )
    card = page.locator('a[data-title-ref]:has-text("Windward")').first
    card.focus()
    card.click()
    page.wait_for_selector("#ttl:not([hidden]) [data-dl-open]")
    capture.settle(page)
    # The page drops a press on a button that has only just been drawn or moved.
    page.wait_for_timeout(800)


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
        page.click("#ttl [data-dl-open]")
        page.wait_for_selector(_DOWNLOADS)
        page.wait_for_function("() => document.getElementById('ttl').hidden")
        capture.settle(page)

        seen = page.evaluate(
            """() => {
              const panel = document.querySelector('#you .you__panel');
              const r = panel.getBoundingClientRect();
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 40);
              return { front: !!hit && panel.contains(hit),
                focus: !!document.activeElement.closest('#you'),
                url: location.search + location.hash };
            }"""
        )
        assert seen["front"], seen
        assert seen["focus"], seen
        assert "title" not in seen["url"], seen

        # Up to the tiles, then out; the page behind scrolls again.
        page.keyboard.press("Escape")
        page.wait_for_selector("#you .you-view.is-on[data-view='settings']")
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('#you.is-open')")
        assert page.evaluate("() => !document.documentElement.classList.contains('page-held')")
        assert page.evaluate("() => document.getElementById('ttl').hidden")
    finally:
        context.close()


# The card shuts in two stages: first the step back through the history is on its way, then the
# card plays its way out. Each press of the other title is made by what marks its stage.
_PRESS_BOTH = {
    "before the step back": "downloads.click(); other.click();",
    "as the card shuts": """new MutationObserver((_, seen) => {
          if (!ttl.classList.contains('is-leaving')) return;
          seen.disconnect();
          other.click();
        }).observe(ttl, { attributeFilter: ['class'] });
        downloads.click();""",
}


@pytest.mark.parametrize("when", _PRESS_BOTH)
def test_opening_another_title_while_the_card_shuts_does_not_open_downloads_behind_it(
    browser: Any, watch_state: WatchApp, when: str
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
        ref = page.locator('a[data-title-ref]:not(:has-text("Windward"))').first.get_attribute(
            "data-title-ref"
        )
        page.evaluate(
            """ref => {
              const ttl = document.getElementById('ttl');
              const downloads = ttl.querySelector('[data-dl-open]');
              const other = [...document.querySelectorAll('a[data-title-ref="' + ref + '"]')]
                .find(n => n.getClientRects().length && !n.closest('#ttl'));
              PRESS
            }""".replace("PRESS", _PRESS_BOTH[when]),
            ref,
        )
        # Long enough for the step back, or for it to be given up.
        page.wait_for_timeout(1200)
        capture.settle(page)
        assert not page.evaluate("() => document.getElementById('ttl').hidden")
        assert page.evaluate("location.pathname").endswith("-" + ref.rsplit("-", 1)[1])
        assert not page.evaluate("() => !!document.querySelector('#you.is-open')")

        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('ttl').hidden")
        page.wait_for_timeout(600)
        assert not page.evaluate("() => !!document.querySelector('#you.is-open')")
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
        page.wait_for_selector(_DOWNLOADS)
        assert page.evaluate("() => !!document.activeElement.closest('#you')")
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
        # A history lost to the browser: the step is given up and the card shut without it.
        page.evaluate("() => { history.go = () => {}; }")
        page.click("#ttl [data-dl-open]")
        page.wait_for_function("() => document.getElementById('ttl').hidden", timeout=5000)
        page.wait_for_selector(_DOWNLOADS)
        assert page.evaluate("() => !!document.activeElement.closest('#you')")
    finally:
        context.close()


def test_a_step_back_that_comes_after_it_was_given_up_leaves_the_title_opened_since(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        cards = page.locator("#watch-browse a[data-title-ref]:visible")
        first = cards.first.get_attribute("data-title-ref")
        cards.first.click()
        page.wait_for_selector("#ttl:not([hidden])")
        capture.settle(page)
        # The step is given up after a second; the browser makes it once the next title is open.
        page.evaluate(
            """() => {
              const go = history.go.bind(history);
              history.go = by => { history.go = go; window.lateStep = () => go(by); };
            }"""
        )
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('ttl').hidden", timeout=5000)
        page.evaluate(
            """ref => [...document.querySelectorAll('#watch-browse a[data-title-ref]')]
              .find(n => n.getClientRects().length && n.dataset.titleRef !== ref).click()""",
            first,
        )
        page.wait_for_function("() => !document.getElementById('ttl').hidden")
        capture.settle(page)
        at = page.evaluate("location.pathname")
        page.evaluate("""() => {
          window.steps = 0;
          addEventListener('popstate', () => window.steps++);
          window.lateStep();
        }""")
        page.wait_for_function("() => window.steps === 2")
        capture.settle(page)
        assert page.evaluate("location.pathname") == at
        assert not page.evaluate("document.getElementById('ttl').hidden")

        page.go_back()
        page.wait_for_function("() => document.getElementById('ttl').hidden")
    finally:
        context.close()
