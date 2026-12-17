"""Profile › What you like, for a portrait kept before its styles' anchors were found in TMDB: the
first read has them looked up behind the page, and from then on the portrait and its check-in
show their posters."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'


def _posters(app: WatchApp) -> list[str]:
    lanes = app.get_json("/api/account/taste/portrait", who="amy")["portrait"]["lanes"]
    return [a["poster"] for lane in lanes for a in lane["anchors"] if a["poster"]]


@pytest.mark.parametrize("watch_state", ["taste_old"], indirect=True)
def test_an_old_portrait_gets_its_posters_on_the_page_and_in_the_check_in(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        page.locator(f"{_VIEW}.is-on").wait_for()
        for _ in range(50):
            if _posters(watch_state):
                break
            page.wait_for_timeout(200)
        assert _posters(watch_state)

        page.reload()
        view = page.locator(f"{_VIEW}.is-on")
        expect(view.locator(".tp-pp img").first).to_be_visible()
        view.get_by_role("button", name="Check in").click()
        dialog = page.locator("dialog.ck")
        expect(dialog.locator(".ck-pp img").first).to_be_visible(timeout=5000)
    finally:
        capture.close(page)
