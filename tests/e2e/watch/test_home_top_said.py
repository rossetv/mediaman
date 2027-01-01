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


def _said(request: Any, name: str = "up_next") -> set[str]:
    return set(parse_qs(urlsplit(request.url).query).get(name, []))


# By wheel: until a person moves it or it has stood there for a second, a row is held at its start.
def _to_the_end(page: Any) -> None:
    row = page.locator('[data-row-id="recent"] .watch-row__scroll')
    row.hover()
    page.mouse.wheel(row.evaluate("(el) => el.scrollWidth"), 0)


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
        lead = page.locator(".watch-banner").get_attribute("data-lead-ref")
        assert _said(following.value, "lead") == {lead} != _said(first.value, "lead")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home_new"], indirect=True)
def test_you_asked_for_follows_what_leaves_and_enters_up_next(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), zone="UTC"
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".asked-row .watch-card").first.wait_for()
        capture.settle(page)
        asked = page.locator(".asked-row .watch-card", has_text="Midnight at the Orchard")
        dismiss = page.locator(".watch-banner:not([inert]) .watch-banner__dismiss")
        assert dismiss.get_attribute("data-mark-name") == "Midnight at the Orchard"
        assert asked.count() == 0
        # The strip's next word could have the row ask again by itself.
        page.route("**/api/downloads/strip*", lambda route: route.abort())

        dismiss.click()
        asked.wait_for()

        page.get_by_role("button", name="Undo").click()
        asked.wait_for(state="detached")
        assert page.locator(".watch-lead [data-lead-dismiss]", has_text="Midnight").count() == 1
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home_new"], indirect=True)
def test_you_asked_for_has_back_what_is_dismissed_from_a_card_at_the_foot(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), zone="UTC"
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".asked-row .watch-card").first.wait_for()
        capture.settle(page)
        asked = page.locator(".asked-row .watch-card", has_text="The Blue Hour")
        card = page.locator('.watch-lead__go[data-title="The Blue Hour"]')
        assert card.get_attribute("aria-current") is None
        assert asked.count() == 0
        # The strip's next word could have the row ask again by itself.
        page.route("**/api/downloads/strip*", lambda route: route.abort())

        box = card.locator(".watch-lead__pic").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y - 4)
        page.mouse.move(x, y, steps=4)
        page.locator(".pv.is-settled [data-preview-more]").click()
        page.get_by_role("menuitem", name="Dismiss").click()
        card.wait_for(state="detached")
        asked.wait_for()

        page.get_by_role("button", name="Undo").click()
        card.wait_for()
        asked.wait_for(state="detached")
    finally:
        capture.close(page)
