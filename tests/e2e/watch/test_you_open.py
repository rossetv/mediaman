"""The panel opening, in real browsers: the loading bars are gone for good the moment the view that
fades in over them has finished, not drawn once more at full strength first, and show again for a
page that is slow to come."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# What the loading bars look like at the instant their fade has run its course.
_AFTER_FADE = """() => new Promise(resolve => {
  const bars = document.querySelector('.you__wait');
  const start = performance.now();
  (function look() {
    const fade = bars.getAnimations().find(a => a.effect && a.effect.getComputedTiming().duration > 0);
    if (fade) {
      fade.finished.then(() => {
        const s = getComputedStyle(bars);
        resolve({ display: s.display, opacity: Number(s.opacity) });
      });
    } else if (performance.now() - start < 3000) {
      requestAnimationFrame(look);
    } else {
      resolve(null);
    }
  })();
  document.querySelector('.profile-btn').click();
})"""


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_you_open_loading_bars_stay_hidden_once_their_fade_ends(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        after = page.evaluate(_AFTER_FADE)
        assert after is not None, "the loading bars never faded"
        assert after["display"] == "none" or after["opacity"] == 0
    finally:
        context.close()


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_you_loading_bars_show_again_for_a_slow_group_after_the_fade(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        # Activity never comes, prefetched or asked for, so the panel has to wait for it.
        page.route("**/pane/activity*", lambda route: None)
        assert page.evaluate(_AFTER_FADE) is not None, "the loading bars never faded"
        page.locator('.you-view.is-on [data-you-go="history"]:visible').first.click()
        page.wait_for_selector(".you.is-loading .you__wait", state="visible", timeout=3000)
        page.wait_for_function(
            "() => Number(getComputedStyle(document.querySelector('.you__wait')).opacity) === 1",
            timeout=3000,
        )
    finally:
        context.close()


def test_profile_loading_asks_for_the_persons_tvs_once(browser: Any, watch_state: WatchApp) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    try:
        page = context.new_page()
        asked: list[str] = []
        page.on(
            "request",
            lambda r: asked.append(r.url) if r.url.endswith("/api/tvs") else None,
        )
        # The TV bar asks for the person's own as the page loads, and Profile takes that answer.
        with page.expect_response("**/api/tvs"):
            page.goto(f"{watch_state.url}/account")
        capture.settle(page)
        assert len(asked) == 1, asked
    finally:
        context.close()
