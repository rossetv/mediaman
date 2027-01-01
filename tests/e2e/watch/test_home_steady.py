"""The home as its parts load, in Chromium and WebKit: what stands in the place of the storage
figure and of the asked row is the size of what comes, so nothing beside or under them moves."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

# Watch next's first titles are in, and every animation with an end has ended.
_LANDED = """() => !!document.querySelector('#watch-next-grid .watch-card') && document.getAnimations().every(
  (a) => a.playState !== 'running' || !Number.isFinite(a.effect.getComputedTiming().endTime))"""

# How wide the storage meter is.
_METER = "() => document.querySelector('.space-meter').getBoundingClientRect().width"

# How far under the asked row, or its place, the first row after it begins.
_UNDER = """() => {
  const drawn = (n) => n.getClientRects().length;
  const top = (selector) => [...document.querySelectorAll(selector)].find(drawn)
    .getBoundingClientRect().top;
  return top('[data-row-id="recent"], [aria-labelledby="watch-library-title"]') - top('.asked-row, .asked-skel');
}"""


def _held(browser: Any, app: WatchApp, width: int, url: str) -> tuple[Any, list[Any]]:
    """The home at *width* with the answers to *url* held back, and those held."""
    context = capture.new_context(browser, app.url, token=app.token("amy"))
    page = context.new_page()
    page.set_viewport_size({"width": width, "height": 900})
    held: list[Any] = []
    page.route(url, lambda route: held.append(route))
    with page.expect_request(url):
        page.goto(f"{app.url}/", wait_until="domcontentloaded")
    # A line's height is its face's, and the rows of the answers not held rise into place as they
    # come: nothing is measured before the faces are in and those rows are at rest.
    page.evaluate("document.fonts.ready.then(() => true)")
    page.wait_for_function(_LANDED)
    return page, held


def _let_go(page: Any, held: list[Any]) -> None:
    for route in held:
        route.continue_()
    capture.settle(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("width", [390, 768, 1440])
def test_the_storage_meter_keeps_its_width_as_its_figure_comes(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    page, held = _held(browser, watch_state, width, "**/api/dashboard/stats")
    try:
        before = page.evaluate(_METER)
        _let_go(page, held)
        page.wait_for_selector(".space-meter:not([aria-busy])")

        assert page.evaluate(_METER) == pytest.approx(before, abs=0.5)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("width", [390, 768, 1440])
def test_the_rows_under_the_asked_row_stay_put_as_it_comes(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    page, held = _held(browser, watch_state, width, "**/api/watch/asked*")
    try:
        before = page.evaluate(_UNDER)
        _let_go(page, held)
        page.wait_for_selector(".asked-row .watch-card")
        capture.settle(page)

        assert page.evaluate(_UNDER) == pytest.approx(before, abs=1.5)
    finally:
        capture.close(page)
