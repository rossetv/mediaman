"""The search's rows of what is on its way in a real browser, Chromium and WebKit: they are there
as the page comes, and the way to Downloads says of no title that it is downloading."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

# A film looked for and not found, and none downloading.
pytestmark = [pytest.mark.e2e, pytest.mark.parametrize("watch_state", ["searching"], indirect=True)]


def _open(browser: Any, app: WatchApp) -> Any:
    context = capture.new_context(browser, app.url, token=app.token("amy"))
    return context.new_page()


def test_a_search_the_page_opens_with_has_its_download_rows_before_the_strip_answers(
    browser: Any, watch_state: WatchApp
) -> None:
    watch_state.get_json("/api/downloads/strip", who="amy")  # what the page is then drawn with
    page = _open(browser, watch_state)
    held: list[Any] = []
    try:
        page.route("**/api/downloads/strip", held.append)  # not answered until asked for below
        page.goto(f"{watch_state.url}/?q=Northern")
        # Not the copy that fades where a row was, as the layout takes it elsewhere.
        row = page.locator(".results-downloads .results-dl")
        row.wait_for(timeout=10000)
        assert page.locator(".results-group__title").first.inner_text() == "Still looking"
        assert row.locator("small").inner_text() == "Still looking"
        card = page.locator(".results-top, .watch-results .watch-card:not(.watch-card--skel)").first
        card.wait_for()
        page.wait_for_function("() => !document.querySelector('.watch-card--skel')")
        top = card.bounding_box()["y"]

        with page.expect_response("**/api/downloads/strip"):
            while not held:
                page.wait_for_timeout(100)
            held.pop().continue_()
        page.wait_for_timeout(1000)

        assert card.bounding_box()["y"] == pytest.approx(top, abs=1)
    finally:
        capture.close(page)


def test_the_way_to_downloads_does_not_say_a_title_only_looked_for_is_downloading(
    browser: Any, watch_state: WatchApp
) -> None:
    watch_state.get_json("/api/downloads/strip", who="amy")
    page = _open(browser, watch_state)
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click("#watch-search")
        page.locator("#watch-option-downloads").wait_for()
        assert page.locator("#watch-option-downloads").inner_text().strip() == "Downloads"
    finally:
        capture.close(page)
