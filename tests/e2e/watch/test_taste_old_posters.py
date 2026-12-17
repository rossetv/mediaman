"""What you like, for a portrait kept before its styles' anchors were found in TMDB: the first read
has them looked up behind the page, and the check-in shows their posters as they come, with no
reload and nothing moving; a lookup that outlasts its minute is let be, and the next one is
followed for a minute of its own."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_DIALOG = "dialog.ck"


def _page(browser: Any, app: WatchApp, viewport: str) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=True
    )
    return context.new_page()


@pytest.mark.parametrize("watch_state", ["taste_old"], indirect=True)
def test_an_old_portrait_gets_its_posters_in_the_check_in_as_they_come(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "390")
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        tile = dialog.locator(".ck-tile").first
        expect(tile).to_be_visible(timeout=8000)
        before = tile.bounding_box()

        # No reload: the check-in reads the portrait again while the posters are looked up.
        expect(tile.locator(".ck-pp img").first).to_be_visible(timeout=20000)
        assert tile.bounding_box() == before
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_old"], indirect=True)
def test_a_lookup_is_followed_for_a_minute_and_the_next_one_for_a_minute_of_its_own(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1280")
    reads: list[int] = []

    def slow(route: Any) -> None:
        # Every read finds the lookup still running, as a TMDB that never answers keeps it.
        reads.append(1)
        data = route.fetch().json()
        data["filling"] = True
        for lane in data["portrait"]["lanes"]:
            for anchor in lane["anchors"]:
                anchor["poster"] = None
        route.fulfill(json=data)

    try:
        page.clock.install()
        page.route("**/api/account/taste/portrait", slow)
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        expect(dialog.locator(".ck-tile").first).to_be_visible(timeout=8000)
        first = len(reads)

        # A read every few seconds, for a minute, and then none.
        for _ in range(20):
            page.clock.run_for(4100)
            page.wait_for_timeout(50)
        followed = len(reads) - first
        assert 10 <= followed <= 16, followed
        page.clock.run_for(60000)
        page.wait_for_timeout(300)
        assert len(reads) - first == followed

        # Opened again, the lookup still running is followed anew, not given up on at once.
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.evaluate("() => window.MMTaste.openCheckin({ from: 'button' })")
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=5000)
        again = len(reads)
        with page.expect_request("**/api/account/taste/portrait", timeout=5000):
            page.clock.run_for(4100)
        with page.expect_request("**/api/account/taste/portrait", timeout=5000):
            page.clock.run_for(4100)
        for _ in range(20):
            if len(reads) >= again + 2:
                break
            page.wait_for_timeout(100)
        assert len(reads) >= again + 2
    finally:
        capture.close(page)
