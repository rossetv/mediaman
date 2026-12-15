"""The email panel of the You pane in real browsers: saving an address while the password check is
already held leaves the views where they are, and the note under the field, with no mail set up,
reads as one run of text."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_SIDEWAYS = "() => document.querySelector('.you__views').scrollLeft"
_PATCH = lambda r: r.request.method == "PATCH" and r.url.endswith("/api/users/me/email")  # noqa: E731


def _open_email(browser: Any, app: WatchApp, viewport: str) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=False
    )
    page = context.new_page()
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".profile-btn")
    page.locator('.you-view[data-view="profile"].is-on').wait_for(state="visible")
    page.click("#account-row-email")
    page.locator('.you-view[data-view="profile/notifications"].is-on').wait_for(state="visible")
    capture.settle(page)
    return page


@pytest.mark.parametrize("watch_state", ["mail"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
def test_saving_an_email_with_the_password_check_held_does_not_scroll_the_views_sideways(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open_email(browser, watch_state, viewport)
    try:
        page.fill("#account-email", "first@example.com")
        with page.expect_response(_PATCH) as first:
            page.click("#account-submit-email")
        if first.value.status == 403:
            page.wait_for_selector(".reauth-sheet")
            page.fill(".reauth-sheet input", watch_state.people["amy"]["password"])
            with page.expect_response(_PATCH):
                page.click(".reauth-sheet .btn--primary")
        capture.settle(page)
        page.fill("#account-email", "second@example.com")
        with page.expect_response(_PATCH) as second:
            page.click("#account-submit-email")
        assert second.value.status in (200, 429)
        capture.settle(page)
        # The views waiting off to the side must not let anything slide the box they are clipped by.
        page.evaluate("() => { document.querySelector('.you__views').scrollLeft = 20; }")
        assert page.evaluate(_SIDEWAYS) == 0
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_note_with_no_mail_set_up_flows_as_one_block_of_text(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open_email(browser, watch_state, viewport)
    try:
        assert "isn’t set up" in page.inner_text("#account-email-sub")
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('account-email-sub')).display"
        ) in ("block", "flow-root")
    finally:
        page.context.close()
