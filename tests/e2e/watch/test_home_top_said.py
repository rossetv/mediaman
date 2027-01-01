"""What the home's later asks say stands in Up next, so that the server leaves it out, in
Chromium and WebKit."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_LATER = "**/api/watch/library/recent/row*"
_NEXT = "**/api/watch/next*"


def _said(request: Any) -> set[str]:
    return set(parse_qs(urlsplit(request.url).query).get("up_next", []))


def _to_the_end(page: Any) -> None:
    row = page.locator('[data-row-id="recent"] .watch-row__scroll')
    row.scroll_into_view_if_needed()
    row.evaluate("(el) => { el.scrollLeft = el.scrollWidth; }")


@pytest.mark.parametrize("watch_state", ["home_new"], indirect=True)
def test_the_later_asks_name_what_the_lead_s_foot_holds_by_then(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), zone="UTC"
    )
    page = context.new_page()
    try:
        with page.expect_request(_NEXT) as first:
            page.goto(f"{watch_state.url}/")
        capture.settle(page)
        foot = page.locator(".watch-lead [data-lead-dismiss]")
        there = {card.get_attribute("data-lead-dismiss") for card in foot.all()}
        assert len(there) > 1
        assert _said(first.value) == there

        with page.expect_request(_LATER) as later:
            _to_the_end(page)
        assert _said(later.value) == there

        button = page.locator(".watch-banner:not([inert]) .watch-banner__dismiss")
        gone = button.get_attribute("data-watch-dismiss")
        button.click()
        # The server's lead takes the old one's place, and the old one goes.
        page.locator(f'.watch-banner [data-watch-dismiss="{gone}"]').wait_for(state="detached")

        with page.expect_request(_LATER) as later:
            _to_the_end(page)
        assert _said(later.value) == there - {gone}
        with page.expect_request(_NEXT) as following:
            page.locator('[data-wn-filter="movie"]').click()
        assert _said(following.value) == there - {gone}
    finally:
        capture.close(page)
