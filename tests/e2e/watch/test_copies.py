"""The page of a title's other copies in Chromium and WebKit, over the app's own answers: a list
opened again shows what was just found, and "Search again" looks anew."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import row, stand_in
from tests.e2e.watch.states import show_tmdb, title_ids

pytestmark = pytest.mark.e2e

_COPIES = '#you [data-dl-list] [data-act="copies"]'


def _opened(browser: Any, app: WatchApp, viewport: str, show: str, season: int) -> Any:
    """The panel on the other copies of *show*'s *season*."""
    tvdb = title_ids(f"{show} · Season {season}")[1]
    assert tvdb is not None
    wanted = row(
        1, show, key=f"tv-{show_tmdb(tvdb)}", kind="show", state="looking", percent=0, left=None,
        copies=True, season=season, seasons=[season],
        eps=[{"season": season, "n": n, "state": "missing"} for n in (1, 2)],
    )  # fmt: skip
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    stand_in(context, [wanted])
    page = context.new_page()
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".dl-chip")
    page.click(_COPIES)
    return page


def _reopen(page: Any) -> None:
    page.click("#you [data-you-back]")
    page.click(_COPIES)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_list_opened_again_is_what_was_found_until_a_new_look_is_asked_for(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _opened(browser, watch_state, viewport, "The Long Coast", 2)
    try:
        nothing = page.get_by_role("heading", name="No copies anywhere yet")
        expect(nothing).to_be_visible()
        watch_state.download("The Long Coast · Season 2", "ready")  # so a copy is posted since
        _reopen(page)
        expect(nothing).to_be_visible()
        page.get_by_role("button", name="Look again now").click()
        expect(page.locator(".cp")).to_have_count(1)
        page.get_by_role("button", name="Search again").click()
        expect(page.locator(".cp")).to_have_count(1)
        expect(page.locator(".cp-title")).to_be_focused()
        expect(page.locator('.cp-pane [role="status"]')).to_have_text(
            page.locator(".cp-sum").inner_text()
        )
    finally:
        capture.close(page)
