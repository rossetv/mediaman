"""The Recommended row leads to What you like, for a viewer shown the picks for everyone too: with
no AI to make picks of their own, nothing promises them any."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"].is-on'


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
def test_a_viewer_who_cannot_have_picks_made_is_led_to_what_you_like_by_a_tap(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("bob"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        line = page.locator(".rec-line")
        line.get_by_text("For everyone.").wait_for()
        assert line.get_by_role("button", name="Make them yours").count() == 0
        line.get_by_role("button", name="What you like").tap()
        page.wait_for_selector(_VIEW)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
def test_a_person_reaches_what_you_like_from_the_row_by_keyboard(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.locator(".rec-line").get_by_role("button", name="What you like").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(_VIEW)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
@pytest.mark.parametrize("width", [320, 360, 390])
@pytest.mark.parametrize("refresh", [False, True], ids=["few_plays", "with_refresh"])
def test_the_line_keeps_to_the_room_held_for_it_on_a_phone(
    browser: Any, watch_state: WatchApp, width: int, refresh: bool
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": 800}, reduced_motion="reduce", has_touch=True
    )
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("bob"), "url": watch_state.url}]
    )
    page = context.new_page()
    # The longest words the line has, with and beside a Refresh.
    mine = (
        {"available": True, "reason": None, "next_available_at": None, "running": False}
        if refresh
        else {
            "available": False,
            "reason": "not_enough_plays",
            "next_available_at": None,
            "running": False,
        }
    )

    def with_mine(route: Any) -> None:
        reply = route.fetch()
        route.fulfill(response=reply, json={**reply.json(), "my_refresh": mine})

    page.route("**/api/watch/recommended*", with_mine)
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        line = page.locator(".rec-line")
        line.locator(".rec-line__text", has_text="For everyone").wait_for()
        held = line.evaluate("(l) => parseFloat(getComputedStyle(l).minHeight)")
        assert line.evaluate("(l) => l.getBoundingClientRect().height") <= held
    finally:
        capture.close(page)
