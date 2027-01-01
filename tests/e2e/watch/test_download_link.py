"""The page a mail's Download link opens, in Chromium and WebKit, signed out."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def test_a_show_found_under_its_other_listing_is_followed_by_that_one(
    browser: Any, watch_app: WatchApp
) -> None:
    watch_app.state("usual")
    page = capture.new_context(browser, watch_app.url, viewport="390").new_page()
    already = {
        "ok": False, "error": "x", "poll_token": "of-the-held-one", "tmdb_id": 990002,
        "download_state": "queued", "notify_by_email": False,
    }  # fmt: skip
    page.route("**/download/*", lambda route: (
        route.fulfill(status=409, json=already)
        if route.request.method == "POST" else route.continue_()
    ))  # fmt: skip
    page.goto(watch_app.show_link("Salt Road", 990001))

    with page.expect_request("**/api/download/status?*") as asked:
        page.click("[data-dl]")

    assert "tmdb_id=990002&poll_token=of-the-held-one" in asked.value.url
