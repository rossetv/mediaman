"""Profile › What mediaman thinks you like, in real browsers: opened by mouse, keyboard and its own
address; the portrait or, for someone without one, what to expect; and a note saved that keeps
the focus and has the new portrait put in once it is made (by the stand-in's model)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture, states
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'
_ROW = '.you-view[data-view="profile"] [data-you-go="profile/taste"]'
_SIZES = ["390", "1920"]


def _page(browser: Any, app: WatchApp, viewport: str, who: str, path: str = "/") -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token(who), reduced=True
    )
    page = context.new_page()
    page.goto(f"{app.url}{path}")
    capture.settle(page)
    return page


def _shown(page: Any) -> Any:
    page.wait_for_selector(f"{_VIEW}.is-on")
    capture.settle(page)
    return page.locator(_VIEW)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", _SIZES)
def test_the_profile_row_opens_the_portrait_by_mouse_and_by_keyboard(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy")
    try:
        page.click(".profile-btn")
        page.click(_ROW)
        view = _shown(page)
        assert page.url.endswith("/profile/taste")
        assert view.locator(".tp-summary").is_visible()
        for lane in ("Slow-burn coastal drama", "Gentle period comedy", "Clever heists"):
            assert view.locator("#taste-portrait").get_by_text(lane).is_visible()
        assert view.get_by_role("heading", name="Less your thing").is_visible()
        assert view.get_by_role("heading", name="Something new").is_visible()
        assert view.locator(".tp-when time").is_visible()
        assert "Only you can see this" in view.locator(".tp-when").inner_text()

        page.click(".you__back")
        page.wait_for_selector('.you-view[data-view="profile"].is-on')
        capture.settle(page)
        page.focus(_ROW)
        page.keyboard.press("Enter")
        _shown(page)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", _SIZES)
def test_its_address_opens_the_portrait_and_someone_without_one_is_told_what_to_expect(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste")
    try:
        assert _shown(page).locator(".tp-summary").is_visible()
    finally:
        capture.close(page)
    page = _page(browser, watch_state, viewport, "bob", "/profile/taste")
    try:
        view = _shown(page)
        assert view.locator(".tp-empty").is_visible()
        assert view.locator(".tp-summary").count() == 0
        assert "after the next library scan" in view.locator(".tp-empty").inner_text()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", _SIZES)
def test_a_saved_note_keeps_the_focus_and_its_update_is_put_in_when_made(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy")
    try:
        # The note has a form of its own only while mediaman cannot talk it through.
        page.route(
            "**/api/account/taste/chat",
            lambda route: route.fulfill(json={"messages": [], "left": 0, "available": False}),
        )
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        page.fill("#taste-note", "I have gone off horror, and I love anything set at sea.")
        page.focus("#taste-note-save")
        page.keyboard.press("Enter")

        result = view.locator("#taste-note-result")
        result.get_by_text("Updating what mediaman thinks you like").wait_for()
        focused = page.evaluate("() => document.activeElement && document.activeElement.id")
        assert focused in ("taste-note-save", "taste-note")
        result.get_by_text("Updated from what you wrote.").wait_for(timeout=15000)
        summary = view.locator(".tp-summary")
        assert summary.inner_text() == states.NEW_PORTRAIT["summary"]
        assert view.locator("#taste-portrait[data-updating]").count() == 0
        focused = page.evaluate("() => document.activeElement && document.activeElement.id")
        assert focused in ("taste-note-save", "taste-note")
    finally:
        capture.close(page)
