"""Watch next leads to What you like, for a viewer with no picks too: with no AI to make
picks of their own, nothing promises them any."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_CHECKIN = "dialog.ck[open]"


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
        section = page.locator("#watch-next")
        line = section.locator(".rec-line")
        taste = section.get_by_role("button", name="What you like")
        taste.wait_for()
        assert section.get_by_role("button", name="Make them yours").count() == 0
        assert section.locator("[data-own-refresh]").count() == 0
        said = line.locator(".rec-line__text").inner_text()
        assert "Refresh" not in said and "yours" not in said
        taste.tap()
        page.wait_for_selector(_CHECKIN)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
def test_a_person_reaches_what_you_like_from_watch_next_by_keyboard(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.locator("#watch-next").get_by_role("button", name="What you like").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(_CHECKIN)
    finally:
        capture.close(page)


# The line at 320px with its longest words, beside no Refresh, and with a Refresh waiting out its
# week beside the way to What you like.
_FEW = {
    "available": False,
    "reason": "not_enough_plays",
    "next_available_at": None,
    "running": False,
}
_COOLDOWN = {
    "available": False,
    "reason": "wait",
    "next_available_at": (datetime.fromisoformat(lib.NOW) + timedelta(days=6)).isoformat(),
    "running": False,
}


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
@pytest.mark.parametrize(
    ("mine", "drawn"),
    [
        (_FEW, '.rec-line__text:text-is("From what you told mediaman.")'),
        (_COOLDOWN, "[data-own-refresh][aria-disabled=true]"),
    ],
    ids=["few_plays", "cooldown"],
)
def test_the_line_keeps_to_the_room_held_for_it_on_the_narrowest_phone(
    browser: Any, watch_state: WatchApp, mine: dict[str, Any], drawn: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    page.set_viewport_size({"width": 320, "height": 700})

    def with_mine(route: Any) -> None:
        reply = route.fetch()
        route.fulfill(response=reply, json={**reply.json(), "my_refresh": mine})

    page.route("**/api/watch/recommended*", with_mine)
    try:
        # Where /recommended lands: AI picks chosen, under which the line says all it has.
        page.goto(f"{watch_state.url}/?row=recommended")
        capture.settle(page)
        section = page.locator("#watch-next")
        line = section.locator(".rec-line")
        section.locator(drawn).wait_for()
        section.get_by_role("button", name="What you like").wait_for()
        # The room the page holds for the line below 360px, so the row under it never moves.
        assert line.evaluate("(l) => l.getBoundingClientRect().height") <= 56
    finally:
        capture.close(page)
