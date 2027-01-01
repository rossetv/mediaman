"""Where a person scrolled a row to is where it stands when they come back, in Chromium and WebKit."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]


@pytest.mark.parametrize("watch_state", ["home_new"], indirect=True)
def test_a_row_scrolled_over_an_open_preview_is_put_back_there(
    browser: Any, watch_state: WatchApp
) -> None:
    # With less motion a notch moves the row at once.
    context = capture.new_context(
        browser, watch_state.url, token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    # The whole row is on the screen: a card under a page that has just scrolled opens no preview.
    page.set_viewport_size({"width": 1280, "height": 1600})
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        row = page.locator('[data-row-id="recent"] .watch-row__scroll')
        box = row.locator(".watch-card__poster").nth(2).bounding_box()
        page.mouse.move(100, 100)
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=4)
        page.wait_for_selector(".pv.is-settled")

        row.evaluate("(el) => { el.onscroll = () => { window.left = el.scrollLeft; }; }")
        page.mouse.wheel(300, 0)
        left = page.wait_for_function("window.left").json_value()

        page.reload()
        page.wait_for_function(
            """(left) => document.querySelector('[data-row-id="recent"] .watch-row__scroll')
              .scrollLeft === left""",
            arg=left,
        )
    finally:
        capture.close(page)
