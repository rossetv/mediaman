"""The profile pane opening, in real browsers: the loading bars are gone for good the moment the
view that fades in over them has finished, not drawn once more at full strength first."""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image, ImageChops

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
        # History never comes, prefetched or asked for, so the pane has to wait for it.
        page.route("**/history?pane=1*", lambda route: None)
        assert page.evaluate(_AFTER_FADE) is not None, "the loading bars never faded"
        page.locator('.you-view.is-on [data-you-go="history"]:visible').first.click()
        page.wait_for_selector(".you.is-loading .you__wait", state="visible", timeout=3000)
        page.wait_for_function(
            "() => Number(getComputedStyle(document.querySelector('.you__wait')).opacity) === 1",
            timeout=3000,
        )
    finally:
        context.close()


def test_you_history_at_768_hides_the_watch_page_under_it(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="768", token=watch_state.token("amy")
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click(".profile-btn")
        page.wait_for_selector(".you.is-open")
        capture.settle(page)
        page.locator('.you-view.is-on [data-you-go="history"]:visible').first.click()
        page.wait_for_selector(".you.is-wide:not(.is-sizing)")
        capture.settle(page)
        panel = page.locator(".you__panel").bounding_box()
        # Inside its rounded corners.
        box = {
            "x": panel["x"] + 20,
            "y": panel["y"] + 20,
            "width": panel["width"] - 40,
            "height": panel["height"] - 40,
        }
        assert capture.shows_through(page, ".you", box) < 0.01
    finally:
        context.close()


@pytest.mark.parametrize("size", [(1000, 800), (1920, 1080)])
def test_you_history_on_a_wide_screen_hides_what_is_under_it_with_or_without_blur(
    browser: Any, watch_state: WatchApp, size: tuple[int, int]
) -> None:
    context = browser.new_context(viewport={"width": size[0], "height": size[1]})
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click(".profile-btn")
        page.wait_for_selector(".you.is-open")
        capture.settle(page)
        page.locator('.you-view.is-on [data-you-go="history"]:visible').first.click()
        page.wait_for_selector(".you.is-wide:not(.is-sizing)")
        capture.settle(page)
        panel = page.locator(".you__panel").bounding_box()
        box = {
            "x": panel["x"] + 20,
            "y": panel["y"] + 20,
            "width": panel["width"] - 40,
            "height": panel["height"] - 40,
        }
        with_page = Image.open(io.BytesIO(page.screenshot(clip=box))).convert("L")
        page.evaluate(capture._ONLY, ".you")
        page.evaluate(capture._TWO_FRAMES)
        without = Image.open(io.BytesIO(page.screenshot(clip=box))).convert("L")
        # The page's whitest words, under the pane, come through as no more than a faint tint.
        assert ImageChops.difference(with_page, without).getextrema()[1] <= 10
    finally:
        context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_profile_hub_row_opens_notification_settings(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click(".profile-btn")
        page.click('[data-you-go="profile/notifications"]')
        view = page.locator('.you-view[data-view="profile/notifications"]')
        view.wait_for(state="visible")
        assert page.url.endswith("/profile/notifications")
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
        # The list of everyone's is asked beside the person's own, by Profile alone.
        with page.expect_response("**/api/tvs/all"):
            page.goto(f"{watch_state.url}/account")
        capture.settle(page)
        assert len(asked) == 1, asked
    finally:
        context.close()
