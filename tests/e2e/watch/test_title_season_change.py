"""A long show's page, scrolled down, when another season is chosen: the season's bar stays at the
top while the episodes are still on their way, and once they are in."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.parametrize("watch_state", ["long_show"], indirect=True)]

_AT_THE_BAR = """() => {
  const top = (s) => document.querySelector(s).getBoundingClientRect().top;
  return Math.abs(top('.tl-seasons') - top('.ttl')) <= 1;
}"""
_SCROLLED = "() => document.querySelector('.ttl').scrollTop"


@pytest.mark.parametrize("scrolled", [None, "keys-or-wheel", "finger"])
def test_a_link_to_a_season_lands_at_its_bar_unless_the_page_was_scrolled_meanwhile(
    browser: Any, watch_app: WatchApp, watch_state: WatchApp, scrolled: str | None
) -> None:
    if scrolled == "finger" and browser.browser_type.name != "chromium":
        pytest.skip("only Chromium can be driven by touch")
    found = watch_app.get_json(f"/api/watch/search?q={quote('Harbour Watch')}", who="amy")
    ref = next(i["ref"] for i in found["items"] if i["title"] == "Harbour Watch")
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    held: list[Any] = []
    try:
        page.route("**/api/watch/title/show-*/season/12", held.append)
        page.goto(f"{watch_app.url}/show/harbour-watch-{ref.split('-')[1]}/season-12")
        page.wait_for_selector(".ttl-epskels")
        # What stands above the bar goes on arriving while the season is read.
        page.wait_for_timeout(800)
        if scrolled:
            was = page.evaluate(_SCROLLED)
            if scrolled == "finger":
                # A real finger's drag down the screen, which no wheel or key event goes with.
                context.new_cdp_session(page).send(
                    "Input.synthesizeScrollGesture",
                    {"x": 195, "y": 500, "yDistance": 300, "gestureSourceType": "touch"},
                )
            # Mobile WebKit takes no wheel; a key is as much the person's own scroll.
            elif browser.browser_type.name == "webkit":
                page.keyboard.press("PageUp")
            else:
                page.mouse.move(195, 500)
                page.mouse.wheel(0, -300)
            page.wait_for_function(f"was => ({_SCROLLED})() !== was", arg=was)
            page.wait_for_timeout(300)
        left = page.evaluate(_SCROLLED)

        held[0].continue_()
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        if scrolled:
            assert page.evaluate(_SCROLLED) == left
        else:
            assert page.evaluate(_AT_THE_BAR)
    finally:
        capture.close(page)


@pytest.mark.parametrize("width", ["1440", "390"])
def test_a_season_not_yet_read_is_chosen_with_the_bar_left_at_the_top(
    browser: Any, watch_app: WatchApp, watch_state: WatchApp, width: str
) -> None:
    found = watch_app.get_json(f"/api/watch/search?q={quote('Harbour Watch')}", who="amy")
    ref = next(i["ref"] for i in found["items"] if i["title"] == "Harbour Watch")
    context = capture.new_context(
        browser, watch_app.url, viewport=width, token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    held: list[Any] = []
    try:
        page.route("**/api/watch/title/show-*/season/10", held.append)
        page.goto(f"{watch_app.url}/")
        page.evaluate("ref => window.MMWatch.detail.open(ref)", ref)
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        page.locator(".sl-step").evaluate("n => n.scrollIntoView({block: 'end'})")
        page.locator(".sa-pick").click()
        page.locator('.sa-rows [data-k="s10"] .sr__go').click()
        page.wait_for_selector(".ttl-epskels")

        page.wait_for_function(_AT_THE_BAR)

        held[0].continue_()
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        assert page.evaluate(_AT_THE_BAR)
    finally:
        capture.close(page)
