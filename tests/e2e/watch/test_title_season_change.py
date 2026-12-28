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
# Stuck, the bar has its button clear of Close, whose strip would otherwise take the press.
_PRESSABLE = """() => {
  const button = document.querySelector('.sa-pick');
  const box = button.getBoundingClientRect();
  return button.contains(
    document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
}"""


def _caught(page: Any, held: list[Any]) -> Any:
    """The request for the season, once the page has sent it."""
    for _ in range(100):
        if held:
            return held[0]
        page.wait_for_timeout(50)
    raise AssertionError("the season was never asked for")


@pytest.mark.parametrize("by", ["link", "reload"])
def test_a_link_to_a_season_opens_the_show_at_its_top_with_that_season(
    browser: Any, watch_app: WatchApp, watch_state: WatchApp, by: str
) -> None:
    found = watch_app.get_json(f"/api/watch/search?q={quote('Harbour Watch')}", who="amy")
    ref = next(i["ref"] for i in found["items"] if i["title"] == "Harbour Watch")
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_app.url}/show/harbour-watch-{ref.split('-')[1]}/season-12")
        if by == "reload":
            page.wait_for_selector(".sl .watch-eprow")
            capture.settle(page)
            page.reload()
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        assert "Season 12" in page.locator(".sa-pick").inner_text()
        assert page.evaluate(_SCROLLED) == 0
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

        _caught(page, held).continue_()
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        assert page.evaluate(_AT_THE_BAR)
    finally:
        capture.close(page)


# A glide the browser drops, as WebKit does one still under way when the season's answer redraws
# the page and asks for it again.
_NO_GLIDE = """(() => {
  const to = Element.prototype.scrollTo;
  Element.prototype.scrollTo = function (o) { if (o.behavior !== 'smooth') to.call(this, o); };
})()"""


@pytest.mark.parametrize("size", [(390, 844), (844, 390)], ids=["upright", "landscape"])
@pytest.mark.parametrize("scrolled", [False, True], ids=["left-alone", "scrolled-meanwhile"])
def test_the_next_season_pressed_ends_at_its_bar_unless_the_page_was_scrolled_meanwhile(
    browser: Any,
    watch_app: WatchApp,
    watch_state: WatchApp,
    scrolled: bool,
    size: tuple[int, int],
) -> None:
    found = watch_app.get_json(f"/api/watch/search?q={quote('Harbour Watch')}", who="amy")
    ref = next(i["ref"] for i in found["items"] if i["title"] == "Harbour Watch")
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    held: list[Any] = []
    try:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        page.add_init_script(_NO_GLIDE)
        page.goto(f"{watch_app.url}/")
        page.evaluate("ref => window.MMWatch.detail.open(ref)", ref)
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        page.route("**/api/watch/title/show-*/season/*", held.append)
        page.locator(".sl-step").evaluate("n => n.scrollIntoView({block: 'end'})")
        page.locator(".sl-step__b--next").click()
        page.wait_for_selector(".ttl-epskels")
        if scrolled:
            was = page.evaluate(_SCROLLED)
            # Mobile WebKit takes no wheel; a key is as much the person's own scroll.
            if browser.browser_type.name == "webkit":
                page.keyboard.press("PageUp")
            else:
                page.mouse.move(195, 300)
                page.mouse.wheel(0, -300)
            page.wait_for_function(f"was => ({_SCROLLED})() !== was", arg=was)
            # Until the scroll has come to its end.
            while page.evaluate(_SCROLLED) != was:
                was = page.evaluate(_SCROLLED)
                page.wait_for_timeout(300)
        left = page.evaluate(_SCROLLED)

        _caught(page, held).continue_()
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        if scrolled:
            # A busy machine can hold the person's scroll up and let it end only now, further up:
            # what must not be is the page going back down to the bar.
            assert page.evaluate(_SCROLLED) <= left
        else:
            assert page.evaluate(_AT_THE_BAR)
            assert page.evaluate(_PRESSABLE)
    finally:
        capture.close(page)
