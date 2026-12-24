"""The home's row of what a person asked for, in Chromium and WebKit: what is still on its
way fills with colour as it arrives, and a press on any card opens its title."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_CARDS = """() => Object.fromEntries([...document.querySelectorAll('.asked-row .watch-card')].map((c) => [
  c.querySelector('.watch-card__title').textContent.trim(),
  { grey: !!c.querySelector('.asked-grey'),
    fill: c.style.getPropertyValue('--fill'),
    cut: getComputedStyle(c.querySelector('.asked-colour') || c).clipPath },
]))"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_what_is_on_its_way_fills_from_the_foot(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".asked-row .watch-card", has_text="Marrow").wait_for()
        capture.settle(page)
        cards = page.evaluate(_CARDS)

        assert not cards["Quiet Engines"]["grey"]
        assert cards["Marrow"]["grey"]
        assert cards["Marrow"]["fill"] == "40"
        # Sixty parts of a hundred are cut off its top.
        assert "60%" in cards["Marrow"]["cut"], cards["Marrow"]
        assert cards["Tallow Hill"]["grey"] and cards["Tallow Hill"]["fill"] == "0"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("title", ["Quiet Engines", "Marrow"], ids=["here", "on-its-way"])
def test_a_press_on_a_card_opens_its_title(
    browser: Any, watch_state: WatchApp, viewport: str, title: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        card = page.locator(".asked-row .watch-card", has_text=title)
        card.wait_for()
        capture.settle(page)

        # Low on the right of the poster, as well as anywhere else on it.
        poster = card.locator(".watch-card__poster")
        poster.scroll_into_view_if_needed()
        box = poster.bounding_box()
        assert box
        poster.click(position={"x": box["width"] - 24, "y": box["height"] - 24})

        page.locator(".ttl", has_text=title).wait_for(timeout=8000)
        assert "/watch/play/" not in page.url
        assert not page.locator(".dlp.is-open").count()
    finally:
        capture.close(page)
