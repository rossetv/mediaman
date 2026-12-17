"""Profile › What you like, for a portrait kept before its styles' anchors were found in TMDB: the
first read has them looked up behind the page, and the page and its check-in show their posters
as they come, with no reload and nothing moving."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'
# Waits, without a timer, until the page has taken more than *n* reads of the portrait.
_TAKEN = (
    "n => window.__read > n || new Promise(r =>"
    " document.addEventListener('mm:taste-portrait', () => r(true), { once: true }))"
)


@pytest.mark.parametrize("watch_state", ["taste_old"], indirect=True)
def test_an_old_portrait_gets_its_posters_on_the_page_and_in_the_check_in(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        view = page.locator(f"{_VIEW}.is-on")
        view.wait_for()
        tile = view.locator(".tp-lane .tp-pp").first
        hero = view.locator(".tp-hero")
        before = (tile.bounding_box(), hero.bounding_box())
        expect(hero.locator(".tp-hero__wall")).to_have_count(0)

        # No reload: the page reads the portrait again while the posters are looked up.
        expect(tile.locator("img")).to_be_visible(timeout=20000)
        expect(hero.locator(".tp-hero__wall img")).to_have_count(12)
        assert (tile.bounding_box(), hero.bounding_box()) == before
        view.get_by_role("button", name="Check in").click()
        dialog = page.locator("dialog.ck")
        expect(dialog.locator(".ck-pp img").first).to_be_visible(timeout=5000)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_old"], indirect=True)
def test_the_page_keeps_reading_while_a_slow_lookup_runs_and_then_stops(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    reads: list[int] = []

    def slow(route: Any) -> None:
        # The first reads find the lookup still running, as a slow TMDB keeps it for ~40s.
        reads.append(1)
        data = route.fetch().json()
        if len(reads) <= 10:
            data["filling"] = True
            for lane in data["portrait"]["lanes"]:
                for anchor in lane["anchors"]:
                    anchor["poster"] = None
        route.fulfill(json=data)

    try:
        page.clock.install()
        page.add_init_script(
            "window.__read = 0;"
            "document.addEventListener('mm:taste-portrait', function () { window.__read += 1; });"
        )
        page.route("**/api/account/taste/portrait", slow)
        page.goto(f"{watch_state.url}/profile/taste")
        view = page.locator(f"{_VIEW}.is-on")
        view.wait_for()
        tile = view.locator(".tp-lane .tp-pp").first
        page.evaluate(_TAKEN, 0)
        for n in range(1, 13):
            if tile.locator("img").count():
                break
            # Each read the page takes asks for the next a few seconds on, until the lookup ends.
            with page.expect_request("**/api/account/taste/portrait", timeout=5000):
                page.clock.run_for(4100)
            page.evaluate(_TAKEN, n)
        expect(tile.locator("img")).to_be_visible()

        # Done, it reads no more.
        settled = len(reads)
        page.clock.run_for(60000)
        page.wait_for_timeout(500)
        assert len(reads) == settled
    finally:
        capture.close(page)
