"""AI picks under Watch next are one list: no menu of batches over it, and scrolling on brings the
older batches' picks after the newest, each title once."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_SECTION = "#watch-next"
# Where /recommended lands: the home with AI picks chosen.
_PICKS = "/?row=recommended"

_TITLES = """() => [...document.querySelectorAll('#watch-next-grid .watch-card__title')]
  .map((t) => t.textContent)"""
_COUNT = "(n) => document.querySelectorAll('#watch-next-grid .watch-card').length > n"

# amy's own picks of the three batches before the latest, as the state names them.
_OLDER = [
    f"The {a} {b}"
    for b in ("Harbour", "Signal", "Orchard", "Winter", "Lantern")
    for a in ("Quiet", "Northern", "Paper", "Silver", "Late", "Broken", "Golden", "Distant")
][:31]


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
@pytest.mark.parametrize("who", ["amy", "bob"])
def test_ai_picks_offer_no_choice_of_batches(browser: Any, watch_state: WatchApp, who: str) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token(who), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}{_PICKS}")
        # bob has no picks of his own: it says so, and has no menu either.
        page.wait_for_selector(_SECTION)
        capture.settle(page)
        assert page.locator(_SECTION).locator("[aria-haspopup]").count() == 0
        assert page.get_by_text(re.compile(r"Latest picks|Picks of")).count() == 0
        assert page.get_by_role("menu").count() == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
def test_ai_picks_go_on_into_older_batches_each_title_once(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    try:
        page.goto(f"{watch_state.url}{_PICKS}")
        page.wait_for_selector("#watch-next-grid .watch-card")
        capture.settle(page)
        first = page.evaluate(_TITLES)
        titles = first
        while not set(_OLDER) <= set(titles):
            page.evaluate("() => scrollTo(0, document.body.scrollHeight)")
            # Times out if no more ever come.
            page.wait_for_function(_COUNT, arg=len(titles))
            titles = page.evaluate(_TITLES)
        # An older batch was asked for by itself: the newest alone holds none of these.
        assert any("/api/watch/recommended?batch=" in url for url in asked)
        assert titles[: len(first)] == first
        assert len(titles) == len(set(titles))
    finally:
        capture.close(page)
