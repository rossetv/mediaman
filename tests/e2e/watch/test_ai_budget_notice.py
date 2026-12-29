"""The AI budget's warning in a real browser, Chromium and WebKit, with this month's AI spending at
85% of its cap: amy, an admin, sees a red dot on the way into Settings and a pop-up once, which
stays dismissed; bob, a viewer, sees neither and cannot dismiss one."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

TOAST = ".ui-toast--closable"
DISMISS = "**/api/settings/ai-budget/dismiss"


def _open(
    browser: Any, app: WatchApp, who: str, path: str = "/", viewport: str = "1280", **kw: Any
) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token(who), **kw)
    page = context.new_page()
    page.errors = []  # type: ignore[attr-defined]
    page.on("pageerror", lambda e: page.errors.append(str(e)))  # type: ignore[attr-defined]
    page.goto(f"{app.url}{path}")
    return page


def _no_toast_after_its_wait(page: Any) -> None:
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1500)
    assert page.locator(TOAST).count() == 0


@pytest.mark.parametrize("watch_state", ["ai_budget_near"], indirect=True)
def test_an_admin_is_told_once_and_a_dismissed_pop_up_stays_dismissed(browser, watch_state):
    page = _open(browser, watch_state, "amy")
    toast = page.wait_for_selector(f"{TOAST}.is-visible")
    words = " ".join(toast.inner_text().replace(" ", " ").split())
    assert "$170 of this month’s $200 AI budget is spent" in words
    assert "1 January" in words
    # Read out: it comes into the toasts' live region.
    assert page.locator(f"#ui-toast-host[aria-live] {TOAST}").count() == 1

    page.focus(f"{TOAST} .ui-toast__close")
    with page.expect_response(DISMISS) as answered:
        page.keyboard.press("Enter")
    assert answered.value.status == 200

    page.reload()
    page.wait_for_selector(".profile-btn .ai-dot")
    _no_toast_after_its_wait(page)
    assert page.errors == []  # type: ignore[attr-defined]
    capture.close(page)


@pytest.mark.parametrize("watch_state", ["ai_budget_near"], indirect=True)
def test_view_in_settings_opens_the_ai_page_where_the_limit_is_said(browser, watch_state):
    page = _open(browser, watch_state, "amy", "/pair")
    # Off Watch, the profile menu's Settings has the dot.
    assert "near its limit" in page.get_attribute(".profile-btn", "aria-label")
    assert page.locator(".profile-item[href='/settings'] .ai-dot").count() == 1
    # The key answers: the page tests it as it opens, and the stand-in reaches no provider.
    page.route("**/api/settings/test/openai*", lambda route: route.fulfill(json={"ok": True}))

    with page.expect_response(DISMISS):
        page.click(f"{TOAST} .ui-toast__action")
    view = page.locator('#you .you-view[data-view="settings/ai"]')
    expect(view.get_by_text("This month’s AI spending is near its limit")).to_be_visible()
    capture.close(page)


@pytest.mark.parametrize("watch_state", ["ai_budget_near"], indirect=True)
def test_a_viewer_sees_no_dot_no_pop_up_and_cannot_dismiss_one(browser, watch_state):
    page = _open(browser, watch_state, "bob")
    _no_toast_after_its_wait(page)
    assert page.locator(".ai-dot, #ai-budget-notice").count() == 0
    assert "near its limit" not in page.get_attribute(".profile-btn", "aria-label")
    status, _ = watch_state.post(DISMISS.strip("*"), {"level": "warn"}, who="bob")
    assert status == 403
    capture.close(page)


@pytest.mark.parametrize("watch_state", ["ai_budget_near"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768", "1280", "1920"])
def test_the_pop_up_fits_every_screen_and_never_covers_the_bar(browser, watch_state, viewport):
    page = _open(browser, watch_state, "amy", viewport=viewport)
    toast = page.wait_for_selector(f"{TOAST}.is-visible")
    capture.settle(page)
    box = toast.bounding_box()
    width, height = capture.VIEWPORTS[viewport]
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert box["y"] >= 0 and box["y"] + box["height"] <= height
    # Its buttons are inside it and a finger's size on a phone.
    for button in (".ui-toast__action", ".ui-toast__close"):
        inner = page.locator(f"{TOAST} {button}").bounding_box()
        assert (
            inner["x"] >= box["x"] - 1
            and inner["x"] + inner["width"] <= box["x"] + box["width"] + 1
        )
        if viewport == "390":
            assert inner["height"] >= 44 and inner["width"] >= 44
    # Under the bar, never over the profile button that holds the dot.
    profile = page.locator(".profile-btn").bounding_box()
    assert box["y"] >= profile["y"] + profile["height"] or box["y"] + box["height"] <= profile["y"]
    capture.close(page)


@pytest.mark.parametrize("watch_state", ["ai_budget_near"], indirect=True)
def test_the_pop_up_plays_no_motion_under_reduced_motion(browser, watch_state):
    page = _open(browser, watch_state, "amy", reduced=True)
    page.wait_for_selector(f"{TOAST}.is-visible")
    longest = page.evaluate(
        """() => Math.max(...getComputedStyle(document.querySelector('.ui-toast--closable'))
             .transitionDuration.split(',').map(t => parseFloat(t) * (t.trim().endsWith('ms') ? 1 : 1000)))"""
    )
    assert longest < 1
    capture.close(page)
