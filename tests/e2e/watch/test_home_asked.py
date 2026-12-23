"""The home's row of what a person asked for, in Chromium and WebKit: what came can be played from
its card, and what is still on its way has its bar."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_CARDS = """() => Object.fromEntries([...document.querySelectorAll('.asked-row .watch-card')].map((c) => [
  c.querySelector('.watch-card__title').textContent.trim(),
  { href: c.querySelector('.watch-card__link').getAttribute('href'),
    bar: c.querySelector('.asked-bar')?.getAttribute('value') ?? null },
]))"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_what_came_plays_and_what_is_on_its_way_has_its_bar(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".asked-row .asked-bar").first.wait_for()
        capture.settle(page)
        cards = page.evaluate(_CARDS)

        assert cards["Quiet Engines"]["href"].startswith("/watch/play/")
        assert cards["Quiet Engines"]["bar"] is None
        assert cards["Marrow"]["bar"] == "40"
        assert not cards["Marrow"]["href"].startswith("/watch/play/")
    finally:
        capture.close(page)
