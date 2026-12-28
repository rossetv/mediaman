"""A long show's season bar on a phone 320 px wide, stuck beside Close: each of its presses is
there to be pressed."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.parametrize("watch_state", ["long_show"], indirect=True)]

# The presses of the bar that something else lies over, anywhere along their middle line.
_COVERED = """() => ['.sa-pick', '.sh .mk-season', '.sh .sa-more'].filter((s) => {
  const press = document.querySelector(s);
  const box = press.getBoundingClientRect();
  return [1, box.width / 2, box.width - 1].some(
    (x) => !press.contains(document.elementFromPoint(box.left + x, box.top + box.height / 2))
  );
})"""


def test_the_stuck_season_bar_keeps_every_press_clear_of_close_at_320(
    browser: Any, watch_app: WatchApp, watch_state: WatchApp
) -> None:
    found = watch_app.get_json(f"/api/watch/search?q={quote('Harbour Watch')}", who="amy")
    ref = next(i["ref"] for i in found["items"] if i["title"] == "Harbour Watch")
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    try:
        page.set_viewport_size({"width": 320, "height": 640})
        # A number of two figures makes the season's button its widest.
        page.goto(f"{watch_app.url}/show/harbour-watch-{ref.split('-')[1]}/season-10")
        page.wait_for_selector(".sl .watch-eprow")
        capture.settle(page)
        page.locator(".sl-step").evaluate("n => n.scrollIntoView({block: 'end'})")
        page.wait_for_selector(".sa-bar.is-stuck")
        capture.settle(page)

        assert page.evaluate(_COVERED) == []
    finally:
        capture.close(page)
