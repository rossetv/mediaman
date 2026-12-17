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
