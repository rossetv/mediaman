"""Nothing behind a pop-up or sheet moves as it opens where the page's scrollbar takes room, as on
Windows. Chromium only: headless WebKit draws no such scrollbar."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# How each is opened, and what shows that it is: one that holds the page with the shared code, and
# the two that had their own way.
_OPENS = {
    "confirm": ("() => { UIFeedback.confirm({ title: 'Sure?' }); }", ".ui-confirm-card"),
    # Not from "You asked for", where a card plays once its title is here.
    "title": (
        "() => document.querySelector('.watch-row:not(.asked-row) a.watch-card__link').click()",
        ".ttl",
    ),
    "storage": ("() => document.querySelector('.space-meter').click()", "#space .space__panel"),
}

# Cards sized by the window's width, the bar's button, and the closed account menu, which is fixed
# to the screen.
_BEHIND = """() => [...document.querySelectorAll('.watch-lead__go, .profile-btn, .profile-menu')]
  .map((n) => { const b = n.getBoundingClientRect(); return [n.className, b.left, b.width]; })"""


@pytest.fixture
def classic(playwright: Any, tmp_path: Path) -> Iterator[Any]:
    """Chromium whose scrollbars take room."""
    how: dict[str, Any] = {"ignore_default_args": ["--hide-scrollbars"]}
    if sys.platform == "darwin":
        # macOS draws overlay scrollbars unless the process's own arguments say otherwise, and
        # Playwright lets a launch add none that has no dash.
        wrapper = tmp_path / "chromium"
        exe = playwright.chromium.executable_path
        wrapper.write_text(f'#!/bin/sh\nexec "{exe}" "$@" -AppleShowScrollBars Always\n')
        wrapper.chmod(0o755)
        how["executable_path"] = str(wrapper)
    browser = playwright.chromium.launch(**how)
    yield browser
    browser.close()


@pytest.mark.parametrize("opened", list(_OPENS))
def test_nothing_behind_moves_as_it_opens(classic: Any, watch_state: WatchApp, opened: str) -> None:
    context = capture.new_context(
        classic, watch_state.url, token=watch_state.token("amy"), reduced=True
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        assert page.evaluate("() => innerWidth - document.documentElement.clientWidth") > 0
        before = page.evaluate(_BEHIND)
        press, shown = _OPENS[opened]
        page.evaluate(press)
        expect(page.locator(shown)).to_be_visible()
        capture.settle(page)
        assert page.evaluate(_BEHIND) == before
    finally:
        context.close()
