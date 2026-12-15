"""The mediaman name at the top left, in Chromium and WebKit: a click on it leads home, to the
top of the page with nothing open over it, from far down the page and from far down a grid,
and Back from there leads to where the person was."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

# Home, at its top, with no title, grid or panel open over it.
_HOME = """() => location.pathname === '/' && !location.search && !location.hash && scrollY === 0
  && document.getElementById('ttl').hidden && !document.getElementById('watch-all')?.getClientRects().length"""


def _page(browser: Any, app: WatchApp, reduced: bool = False) -> tuple[Any, Any]:
    context = capture.new_context(
        browser, app.url, viewport="1280", token=app.token("amy"), reduced=reduced, clock=False
    )
    return context, context.new_page()


def _hold_on_first_poster(page: Any) -> None:
    """Holds a finger still on the first poster until its preview opens."""
    poster = page.locator("#watch-all .watch-grid a[data-title-ref] .watch-card__poster").first
    box = poster.bounding_box()
    assert box
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    poster.dispatch_event(
        "pointerdown",
        {"pointerType": "touch", "isPrimary": True, "pointerId": 7, "clientX": x, "clientY": y},
    )
    page.wait_for_selector(".pv--finger")


def _far_down(page: Any) -> float:
    page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_function("() => scrollY > innerHeight")
    return float(page.evaluate("scrollY"))


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
@pytest.mark.parametrize("reduced", [False, True])
def test_the_name_from_far_down_home_goes_to_its_top_without_a_new_entry(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    context, page = _page(browser, watch_state, reduced)
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        _far_down(page)
        entries = page.evaluate("history.length")
        page.click(".brand")
        page.wait_for_function(_HOME)
        assert page.evaluate("history.length") == entries
    finally:
        context.close()


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_the_name_from_a_grid_far_down_goes_home_and_back_returns_to_the_grid(
    browser: Any, watch_state: WatchApp
) -> None:
    context, page = _page(browser, watch_state)
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.goto(f"{watch_state.url}/?all=library")
        page.wait_for_selector("#watch-all .watch-grid a[data-title-ref]")
        grid_at = page.evaluate("location.pathname + location.search")
        _far_down(page)
        page.click(".brand")
        page.wait_for_function(_HOME)
        page.go_back()
        page.wait_for_function("(at) => location.pathname + location.search === at", arg=grid_at)
        page.wait_for_selector("#watch-all .watch-grid a[data-title-ref]")
    finally:
        context.close()


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_one_tap_on_the_name_closes_a_held_preview_and_goes_home_on_a_phone(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), clock=False
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/?all=library")
        page.wait_for_selector("#watch-all .watch-grid a[data-title-ref]")
        capture.settle(page)
        _hold_on_first_poster(page)
        page.tap(".brand")
        page.wait_for_function(_HOME)
        page.wait_for_selector(".pv--finger", state="detached")
    finally:
        context.close()
