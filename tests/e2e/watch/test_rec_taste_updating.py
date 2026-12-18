"""Recommended says so while the person's taste portrait is made again, then reads its picks in
place. The server's answers are changed by a route, so no model is asked and no run is waited for."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_taste_checkin import context

pytestmark = pytest.mark.e2e

_LINE = ".rec-line"
_SAYS = "Updating your taste…"


def _stand_in(page: Any, *, updating: bool) -> dict[str, Any]:
    """The picks and the portrait read as the server's would while a rewrite runs: ``state`` says
    whether it does, and ``asked`` counts each read of either."""
    state: dict[str, Any] = {"updating": updating, "recommended": 0, "portrait": 0}

    def recommended(route: Any) -> None:
        state["recommended"] += 1
        data = route.fetch().json()
        data["taste_updating"] = state["updating"]
        route.fulfill(json=data)

    def portrait(route: Any) -> None:
        state["portrait"] += 1
        data = route.fetch().json()
        data.update(updating=state["updating"], updating_by="person" if state["updating"] else None)
        route.fulfill(json=data)

    page.route("**/api/watch/recommended*", recommended)
    page.route("**/api/account/taste/portrait", portrait)
    return state


@pytest.mark.parametrize("size", ["402", "1440"])
@pytest.mark.parametrize("reduced", [True, False])
@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_the_line_under_recommended_says_the_taste_is_updating_until_it_is_made(
    browser: Any, watch_state: WatchApp, size: str, reduced: bool
) -> None:
    page = context(browser, watch_state, size, reduced=reduced).new_page()
    rewrite = _stand_in(page, updating=True)
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        line = page.locator(_LINE)
        expect(line.locator(".rec-line__text")).to_have_text(_SAYS)
        # It sits in the line's own place and breaks neither the line nor the page's width.
        box = line.bounding_box()
        assert (
            box is not None
            and box["x"] >= 0
            and box["x"] + box["width"] <= page.viewport_size["width"]
        )
        assert line.evaluate("(n) => n.scrollWidth <= n.clientWidth")
        # The AI mark twinkles with motion allowed, and is still without.
        glow = "(n) => getComputedStyle(n.querySelector('.ai-label'), '::before').animationName"
        assert line.evaluate(glow) == ("none" if reduced else "ai-twinkle-glow")
        # Refresh waits, in the room it is always given, and says why.
        refresh = line.locator("[data-own-refresh]")
        expect(refresh).to_have_attribute("aria-disabled", "true")
        expect(refresh).to_have_attribute("title", "Your taste is updating")
        # Disabled looks disabled on a phone, where there is no hover to say it: dimmed, not-allowed.
        look = "(n) => [getComputedStyle(n).opacity, getComputedStyle(n).cursor]"
        assert refresh.evaluate(look) == ["0.55", "not-allowed"]
        # No invitation to check in on a portrait that is being replaced.
        expect(page.locator(".rec-strip")).to_be_hidden()
        page.evaluate("window.__same_page = true")
        before = rewrite["recommended"]
        rewrite["updating"] = False
        page.clock.fast_forward(5000)
        expect(line.locator(".rec-line__text")).not_to_have_text(_SAYS)
        expect(refresh).not_to_have_attribute("aria-disabled", "true")
        assert refresh.evaluate(look)[0] == "1"
        expect(page.locator(".rec-strip")).to_be_visible()
        # The picks are read again in this page, not a new one, and nothing is asked after.
        assert page.evaluate("window.__same_page") is True
        assert rewrite["recommended"] > before
        asked = rewrite["portrait"]
        page.clock.fast_forward(60000)
        assert rewrite["portrait"] == asked
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_taste_that_is_not_being_updated_says_nothing_and_asks_nothing(
    browser: Any, watch_state: WatchApp
) -> None:
    page = context(browser, watch_state, "1440").new_page()
    rewrite = _stand_in(page, updating=False)
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        expect(page.locator(_LINE).locator(".rec-line__text")).not_to_have_text(_SAYS)
        # The page reads the portrait once for the strip over Recommended, and not again.
        asked = rewrite["portrait"]
        page.clock.fast_forward(30000)
        assert rewrite["portrait"] == asked
    finally:
        capture.close(page)
