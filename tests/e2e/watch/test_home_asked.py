"""The home's row of what a person asked for, in Chromium and WebKit: what came can be played from
its poster, and what is still on its way fills with colour as it arrives."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_CARDS = """() => Object.fromEntries([...document.querySelectorAll('.asked-row .watch-card')].map((c) => [
  c.querySelector('.watch-card__title').textContent.trim(),
  { plays: !!c.querySelector('.asked-play'), grey: !!c.querySelector('.asked-grey'),
    fill: c.style.getPropertyValue('--fill'),
    cut: getComputedStyle(c.querySelector('.asked-colour') || c).clipPath },
]))"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_what_came_plays_and_what_is_on_its_way_fills_from_the_foot(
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

        assert cards["Quiet Engines"]["plays"] and not cards["Quiet Engines"]["grey"]
        assert cards["Marrow"]["grey"] and not cards["Marrow"]["plays"]
        assert cards["Marrow"]["fill"] == "40"
        # Sixty parts of a hundred are cut off its top.
        assert "60%" in cards["Marrow"]["cut"], cards["Marrow"]
        assert cards["Tallow Hill"]["grey"] and cards["Tallow Hill"]["fill"] == "0"
    finally:
        capture.close(page)
