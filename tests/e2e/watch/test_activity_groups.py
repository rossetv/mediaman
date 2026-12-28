"""Activity in a real browser, Chromium and WebKit, on a desktop and a phone: related events share
a row that opens to each of them, and the search and filters work over three days of events."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture, states_admin
from tests.e2e.watch.app import WatchApp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.parametrize("watch_state", ["activity"], indirect=True),
]

WIDTHS = pytest.mark.parametrize("width", ["1280", "390"])
_WAIT_MS = 30_000
_TOGETHER = "Maya and Theo finished The Salt Road"

# What reaches past a side of the pane, and whether the pane scrolls sideways.
_TOO_WIDE = """() => {
  const pane = MM.you.scroller('history');
  const sides = pane.getBoundingClientRect();
  const out = [...pane.querySelectorAll('*')].filter(node => {
    const box = node.getBoundingClientRect();
    return node.checkVisibility() && box.width > 1 && box.height > 1
      && (box.left < sides.left - 0.5 || box.right > sides.right + 0.5);
  }).map(node => node.tagName + '.' + node.getAttribute('class'));
  if (pane.scrollWidth > pane.clientWidth) out.push('the pane scrolls sideways');
  return out;
}"""


@pytest.fixture
def page(browser: Any, watch_state: WatchApp, width: str) -> Iterator[Any]:
    """A page at *width* with nobody signed in."""
    context = capture.new_context(browser, watch_state.url, viewport=width)
    context.set_default_timeout(_WAIT_MS)
    opened = context.new_page()
    try:
        yield opened
    finally:
        capture.close(opened)


def _activity(page: Any, app: WatchApp, query: str = "") -> None:
    page.goto(f"{app.url}/history{query}")
    # Only the script sorts the events into days.
    expect(page.locator(".hx-day .hist").first).to_be_visible(timeout=_WAIT_MS)
    capture.settle(page, _WAIT_MS)


def _admin(page: Any, app: WatchApp, query: str = "") -> None:
    page.context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    _activity(page, app, query)


def _together(page: Any) -> Any:
    return page.locator(".hist--lot.is-people", has_text="The Salt Road")


@WIDTHS
def test_a_group_opens_to_its_events_and_each_to_its_details(
    page: Any, watch_state: WatchApp
) -> None:
    _admin(page, watch_state)
    lot = _together(page)
    expect(lot.locator(":scope > summary .hx-l1")).to_have_text(_TOGETHER)
    expect(lot.locator(":scope > summary .hx-n")).to_have_text("2 events")
    events = lot.locator(":scope > .hist-body > .hist")
    expect(events).to_have_count(2)
    expect(events.first).to_be_hidden()

    lot.locator(":scope > summary").click()
    expect(events.first).to_be_visible()
    expect(events.last).to_be_visible()

    events.first.locator("summary").click()
    expect(events.first.locator(".hist-fields")).to_be_visible()
    expect(events.first.get_by_role("button", name="Copy details")).to_be_visible()
    expect(events.last.locator(".hist-fields")).to_be_hidden()

    capture.settle(page, _WAIT_MS)
    assert page.evaluate(_TOO_WIDE) == []


@WIDTHS
def test_an_events_address_opens_its_group_and_the_event(page: Any, watch_state: WatchApp) -> None:
    listed = watch_state.get_json("/api/history?action=sign_ins", who="amy")["items"]
    failed = [item["id"] for item in listed if item["action"] == "sec:login.failed"]
    assert len(failed) == 2

    _admin(page, watch_state, f"?event={failed[1]}")

    lot = page.locator(f'.hist--lot:has([data-event="{failed[1]}"])')
    expect(lot).to_have_attribute("open", "")
    expect(lot.locator(f'[data-event="{failed[1]}"] .hist-fields')).to_be_visible()
    expect(lot.locator(f'[data-event="{failed[0]}"] .hist-fields')).to_be_hidden()


@WIDTHS
def test_the_filters_stand_beside_the_search_on_a_desktop_and_under_it_on_a_phone(
    page: Any, watch_state: WatchApp, width: str
) -> None:
    _admin(page, watch_state)
    search = page.locator(".hx-search").bounding_box()
    chips = page.locator(".hx-chip")
    expect(chips).to_have_text(["Type", "Person", "Title", "Day"])

    for box in [chips.nth(n).bounding_box() for n in range(4)]:
        if width == "1280":
            middle = box["y"] + box["height"] / 2
            assert search["y"] < middle < search["y"] + search["height"], (search, box)
            assert box["x"] >= search["x"] + search["width"], (search, box)
        else:
            assert box["y"] >= search["y"] + search["height"], (search, box)
    assert page.evaluate(_TOO_WIDE) == []


@WIDTHS
def test_type_filters_in_two_presses(page: Any, watch_state: WatchApp) -> None:
    _admin(page, watch_state)
    expect(_together(page)).to_have_count(1)

    page.locator('[data-menu="action"]').click()
    page.locator('.hx-menu [data-v="sign_ins"]').click()

    expect(_together(page)).to_have_count(0)
    expect(page.locator(".hist--lot", has_text="Sign-in failed twice for Theo")).to_be_visible()
    expect(page.locator('[data-menu="action"]')).to_have_text("Sign-ins")
    assert "sign_ins" in page.url


@WIDTHS
def test_a_viewer_sees_only_their_own_events_and_has_no_person_filter(
    page: Any, watch_state: WatchApp
) -> None:
    page.goto(f"{watch_state.url}/login")
    page.fill("#username", "Maya")
    page.fill("#password", states_admin._PASSWORD)
    page.press("#password", "Enter")
    page.wait_for_url(lambda url: "/login" not in url)

    _activity(page, watch_state)

    expect(page.locator(".hx-chip")).to_have_text(["Type", "Title", "Day"])
    shown = page.locator(".hx-list").text_content()
    assert "The Salt Road" in shown
    for someone in ("Theo", "Nora", "Idris", "amy", "bob"):
        assert someone not in shown, (someone, shown)
    assert page.evaluate(_TOO_WIDE) == []
