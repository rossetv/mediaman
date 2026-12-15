"""Where the keyboard focus lands as the You pane steps between its views, in real browsers: on the
title of the view stepped into, and, stepping back, on the row that led to the view left; never on
the page's body or on something hidden."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_FOCUSED = """() => {
  const a = document.activeElement;
  if (!a || a === document.body) return 'BODY';
  if (a.dataset.youGo) return 'go:' + a.dataset.youGo;
  if (a.id) return '#' + a.id;
  if (a.dataset.sec) return 'sec:' + a.dataset.sec;
  return a.tagName + '.' + a.className;
}"""


def _open(
    browser: Any, watch_state: WatchApp, viewport: str, user: str, reduced: bool = False
) -> Any:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token(user), reduced=reduced
    )
    page = context.new_page()
    page.goto(f"{watch_state.url}/")
    capture.settle(page)
    page.click(".profile-btn")
    page.locator('.you-view[data-view="profile"].is-on').wait_for(state="visible")
    capture.settle(page)
    return page


def _press(page: Any, selector: str) -> None:
    page.focus(selector)
    page.keyboard.press("Enter")


def _shown(page: Any, view: str) -> None:
    page.wait_for_function(
        "v => { const el = document.querySelector('.you-view[data-view=\"' + v + '\"]');"
        " return el && el.classList.contains('is-on') && !el.inert; }",
        arg=view,
    )
    capture.settle(page)


@pytest.mark.parametrize(
    ("viewport", "user", "way", "reduced"),
    [
        ("1280", "amy", "button", False),
        ("1280", "amy", "browser", False),
        ("390", "amy", "button", False),
        ("390", "amy", "enter", False),
        ("390", "bob", "browser", False),
        ("1280", "amy", "button", True),
        ("1280", "amy", "browser", True),
        ("390", "amy", "button", True),
    ],
)
def test_stepping_back_from_a_profile_view_puts_the_focus_on_the_row_that_led_there(
    browser: Any, watch_state: WatchApp, viewport: str, user: str, way: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, viewport, user, reduced)
    try:
        row = '.you-view[data-view="profile"] [data-you-go="profile/notifications"]'
        _press(page, row)
        _shown(page, "profile/notifications")
        assert page.evaluate(_FOCUSED) == "#you-title"
        if way == "button":
            page.click(".you__back")
        elif way == "enter":
            _press(page, ".you__back")
        else:
            page.go_back()
        _shown(page, "profile")
        assert page.evaluate(_FOCUSED) == "go:profile/notifications"
    finally:
        capture.close(page)


@pytest.mark.parametrize("way", ["button", "enter", "browser"])
def test_stepping_back_from_the_picture_view_puts_the_focus_on_the_avatar_that_opened_it(
    browser: Any, watch_state: WatchApp, way: str
) -> None:
    page = _open(browser, watch_state, "1280", "amy")
    try:
        _press(page, "#pic-open")
        _shown(page, "profile/picture")
        assert page.evaluate(_FOCUSED) == "#you-title"
        if way == "button":
            page.click(".you__back")
        elif way == "enter":
            _press(page, ".you__back")
        else:
            page.go_back()
        _shown(page, "profile")
        assert page.evaluate(_FOCUSED) == "#pic-open"
    finally:
        capture.close(page)


@pytest.mark.parametrize("reduced", [False, True])
def test_a_settings_section_on_a_phone_takes_the_focus_to_its_title_and_back_to_its_link(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "390", "amy", reduced)
    try:
        _press(page, '.you-view[data-view="profile"] .yo-tile[data-you-go="settings"]')
        _shown(page, "settings")
        page.locator(".stx-link[data-sec=cleanup]").click()
        page.wait_for_function("() => document.querySelector('.stx__nav').inert")
        capture.settle(page)
        assert page.evaluate(_FOCUSED) == "#you-title"
        page.click(".you__back")
        page.wait_for_function("() => !document.querySelector('.stx__nav').inert")
        capture.settle(page)
        assert page.evaluate(_FOCUSED) == "sec:cleanup"
    finally:
        capture.close(page)


# The part of Settings a step on a phone sends away, read the moment the step has been taken.
_LEAVING = """into => {
  const stx = document.querySelector('.stx');
  if (stx.classList.contains('is-in') !== into) return null;
  return getComputedStyle(stx.querySelector(into ? '.stx__nav' : '.stx__body')).visibility;
}"""


def test_a_settings_step_on_a_phone_lets_what_it_sends_away_slide_out_before_it_hides(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390", "amy")
    try:
        _press(page, '.you-view[data-view="profile"] .yo-tile[data-you-go="settings"]')
        _shown(page, "settings")
        page.locator(".stx-link[data-sec=cleanup]").click()
        assert page.wait_for_function(_LEAVING, arg=True).json_value() == "visible"
        capture.settle(page)
        page.click(".you__back")
        assert page.wait_for_function(_LEAVING, arg=False).json_value() == "visible"
    finally:
        capture.close(page)
