"""A title at the lead's foot that is not the lead's, marked as watched on its page over the
home, in Chromium and WebKit: the foot follows, with no reload."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.parametrize("watch_state", ["home_next"], indirect=True),
]


def _mark_from_its_page(page: Any, title: str, mark: str) -> None:
    """Open *title*'s page from its card at the foot, mark *mark* watched there and close it."""
    # The hover card's scroll is the mouse's way to the page; a press on the card plays.
    box = page.locator(f'.watch-lead__go[data-title="{title}"] .watch-lead__pic').bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y - 4)
    page.mouse.move(x, y, steps=4)
    page.wait_for_selector(f".pv.is-settled:has(.pv__title:text-is('{title}'))")
    # A scroll opens it only once it has stood open long enough to have been seen.
    page.wait_for_timeout(400)
    shell = page.locator(".pv__shell").bounding_box()
    page.mouse.move(shell["x"] + shell["width"] / 2, shell["y"] + 40, steps=4)
    for _ in range(8):
        page.mouse.wheel(0, 100)
        page.wait_for_timeout(16)
    page.locator(f'.ttl [data-mark-toggle="{mark}"]').click()
    page.locator(".ttl__close").click()
    page.locator(".ttl").wait_for(state="hidden")


def _home(browser: Any, app: WatchApp) -> Any:
    context = capture.new_context(
        browser, app.url, viewport="1280", token=app.token("amy"), zone="UTC", clock=False
    )
    page = context.new_page()
    page.goto(f"{app.url}/")
    capture.settle(page)
    return page


def test_a_film_marked_as_watched_leaves_the_foot_and_undo_brings_it_back(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _home(browser, watch_state)
    try:
        card = page.locator('.watch-lead__go[data-title="The Blue Hour"]')

        _mark_from_its_page(page, "The Blue Hour", "movie/1008")
        card.wait_for(state="detached")
        with page.expect_request("**/api/watch/asked*") as asked:
            page.get_by_role("button", name="Undo").click()

        card.wait_for()
        assert "up_next=movie-1008" in asked.value.url
    finally:
        capture.close(page)


@pytest.mark.parametrize("mark", ["episode/403102", "show/3003"], ids=["the-episode", "the-show"])
def test_a_show_marked_as_watched_goes_on_at_the_foot_or_leaves_it(
    browser: Any, watch_state: WatchApp, mark: str
) -> None:
    page = _home(browser, watch_state)
    try:
        card = page.locator('.watch-lead__go[data-title="Signal Fires"]')
        lead = page.locator(".watch-lead > .watch-banner__body .watch-banner__title")
        named = lead.inner_text()

        _mark_from_its_page(page, "Signal Fires", mark)

        if mark.startswith("episode/"):
            # The next one is said there, and is what a press plays.
            card.filter(has_text="S1 · E3").wait_for()
            assert card.get_attribute("data-play").startswith("/watch/play/403103")
            page.get_by_role("button", name="Undo").click()
            card.filter(has_text="S1 · E2").wait_for()
        else:
            card.wait_for(state="detached")
        assert lead.inner_text() == named
    finally:
        capture.close(page)
