"""A link from the panel's Downloads page to a title, in Chromium and WebKit: it leads where it
says, and the browser's own Back and Forward keep step."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import row, stand_in

pytestmark = pytest.mark.e2e

_ON_DOWNLOADS = "() => !!document.querySelector('#you.is-open [data-dl-list] .tr')"


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_link_to_a_title_leads_there_and_back_returns_to_downloads(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    stand_in(context, [row(501, "Salt Lamp")])
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click(".dl-chip")
        # The only title is open from the start.
        page.wait_for_function(_ON_DOWNLOADS)
        capture.settle(page)
        page.clock.run_for(500)  # a press within a moment of its appearing is dropped
        page.click('#you [data-dl-list] .tr a[href="/movie/salt-lamp-501"]')
        page.wait_for_url("**/movie/salt-lamp-501")

        page.go_back()
        page.wait_for_url(f"{watch_state.url}/downloads")
        page.wait_for_function(_ON_DOWNLOADS)

        page.go_forward()
        page.wait_for_url("**/movie/salt-lamp-501")
    finally:
        capture.close(page)
