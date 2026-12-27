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
