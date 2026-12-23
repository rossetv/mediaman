"""A pane or a title opened by its own address, in Chromium and WebKit: its own content is asked
for before the pictures and rows of the home behind it, which come once it is drawn or shut."""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_HOME_ONLY = re.compile(r"/api/(poster/|watch/(img/|discover|recommended))")
_PANE = re.compile(r"[?&]pane=1")
_TITLE = re.compile(r"/api/watch/title/(movie|show)-[0-9]+$")
_TITLE_OR_ITS_ART = re.compile(r"/api/watch/title/movie-1021$|/api/poster/1021\?kind=art")
_LEAD_DRAWN = """() => {
  const picture = document.querySelector('.watch-banner__bg--art');
  return picture.checkVisibility() && picture.complete && picture.naturalWidth > 0;
}"""
_ROWS_DRAWN = "() => !!document.querySelector('.watch-discover .watch-card')"


def _opened(
    browser: Any,
    app: WatchApp,
    at: str,
    viewport: str,
    answer: re.Pattern[str] = _PANE,
    until: str = "load",
) -> tuple[Any, list[str], list[Any]]:
    """The page at the address *at* with the *answer* for what it opens held back: the page, what
    it has asked for of the home alone, and the answer held."""
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    asked: list[str] = []
    page.on("request", lambda r: _HOME_ONLY.search(r.url) and asked.append(r.url))
    held: list[Any] = []
    page.route(answer, lambda route: held.append(route))
    # WebKit asks for the pictures of the row of what was asked for even while they are hidden. An
    # error is an answer: none at all would have the other reads wait until mediaman is back.
    page.route("**/api/watch/asked", lambda route: route.fulfill(status=500, json={"ok": False}))
    page.goto(f"{app.url}{at}", wait_until=until)
    # The request is told of before its route has it, so what is held is waited for itself.
    deadline = time.monotonic() + 30
    while not held:
        assert time.monotonic() < deadline, "what the address names was never asked for"
        page.wait_for_timeout(20)
    return page, asked, held


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize(
    ("at", "viewport"),
    [
        ("/settings/overview", "390"),
        ("/settings/overview", "1280"),
        ("/profile/plex", "390"),
        ("/history", "1280"),
    ],
)
def test_a_pane_comes_before_the_home_behind_it(
    browser: Any, watch_state: WatchApp, at: str, viewport: str
) -> None:
    page, asked, held = _opened(browser, watch_state, at, viewport)
    try:
        assert asked == []

        held[0].continue_()
        expect(page.locator(".you-view.is-on")).to_be_visible()
        page.wait_for_function(_LEAD_DRAWN)
        page.wait_for_function(_ROWS_DRAWN)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_shutting_a_pane_that_still_loads_brings_the_home_at_once(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _asked, _held = _opened(browser, watch_state, "/settings/overview", "390")
    try:
        # No timer fires from here on, so nothing but the shutting can bring it.
        page.clock.pause_at(datetime.fromisoformat(lib.NOW) + timedelta(minutes=1))
        lead = page.locator(".watch-banner__bg--art")
        expect(lead).to_be_hidden()

        with page.expect_request("**/api/watch/discover"):
            page.locator(".you [aria-label=Close]").click()

        expect(lead).to_be_visible()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize(
    ("at", "viewport", "key"),
    [("/movie/x-1021", "390", "1021"), ("/show/little-hours-3015", "1280", "3015")],
)
def test_a_title_comes_before_the_home_behind_it(
    browser: Any, watch_state: WatchApp, at: str, viewport: str, key: str
) -> None:
    page, asked, held = _opened(browser, watch_state, at, viewport, _TITLE)
    try:
        # Its own picture may be asked for by now; nothing of the home.
        assert [url for url in asked if f"/api/poster/{key}?kind=art" not in url] == []

        held[0].continue_()
        page.wait_for_function(_LEAD_DRAWN)
        page.wait_for_function(_ROWS_DRAWN)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_the_home_waits_for_a_title_s_picture_too(browser: Any, watch_state: WatchApp) -> None:
    # A held picture holds the load event back with it.
    page, asked, held = _opened(
        browser, watch_state, "/movie/x-1021", "390", _TITLE_OR_ITS_ART, "domcontentloaded"
    )
    try:

        def one(part: str) -> Any:
            deadline = time.monotonic() + 30
            while not (found := [route for route in held if part in route.request.url]):
                assert time.monotonic() < deadline, f"{part} was never asked for"
                page.wait_for_timeout(20)
            return found[0]

        one("/title/").continue_()
        picture = one("kind=art")
        expect(page.locator(".ttl")).not_to_have_attribute("aria-busy", "true")
        # Far longer than the quiet the home comes after.
        page.clock.run_for(3000)
        assert not any("/api/watch/discover" in url for url in asked)

        picture.continue_()
        page.wait_for_function("() => document.querySelector('.ttl__art').complete")
        page.clock.run_for(3000)
        # Waited for to the end, so that nothing of it is in flight as the next test starts.
        page.wait_for_function(_ROWS_DRAWN)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_shutting_a_title_that_still_loads_brings_the_home_at_once(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _asked, _held = _opened(browser, watch_state, "/movie/x-1021", "390", _TITLE)
    try:
        # No timer fires from here on, so nothing but the shutting can bring it.
        page.clock.pause_at(datetime.fromisoformat(lib.NOW) + timedelta(minutes=1))
        lead = page.locator(".watch-banner__bg--art")
        expect(lead).to_be_hidden()

        with page.expect_request("**/api/watch/discover"):
            page.locator(".ttl__close").click()

        expect(lead).to_be_visible()
    finally:
        capture.close(page)
