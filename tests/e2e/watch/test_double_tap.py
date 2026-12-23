"""A double tap on a phone, in real browsers: its second tap does not press the button that has come
under the finger since the first, and a tap meant for that button still does."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _phone(browser: Any, watch_state: WatchApp) -> Any:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy")
    )
    return context.new_page()


def _middle(locator: Any) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _hold_clock(page: Any) -> None:
    """From here the page's time passes only as the test moves it on, however slow the machine."""
    page.clock.pause_at(page.evaluate("() => Date.now() + 1000"))


def test_a_double_tap_on_sign_out_signs_out_one_device_and_not_the_next(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _phone(browser, watch_state)
    try:
        when = "2026-12-12T09:00:00Z"
        devices = [
            {
                "public_id": f"device-{n}",
                "current": n == 0,
                "device_label": f"Browser {n} on macOS",
                "created_at": when,
                "last_used_at": when,
                "expires_at": "2027-12-12T09:00:00Z",
            }
            for n in range(4)
        ]
        signed_out: list[str] = []

        def answer(route: Any) -> None:
            if route.request.method == "DELETE":
                signed_out.append(route.request.url.rsplit("/", 1)[1])
            route.fulfill(
                content_type="application/json", body=json.dumps({"ok": True, "sessions": devices})
            )

        page.route("**/api/users/sessions**", answer)
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click(".profile-btn")
        page.locator('.you-view.is-on [data-you-go="profile/devices"]').click()
        buttons = page.locator("#account-sessions button")
        page.wait_for_function(
            "() => document.querySelectorAll('#account-sessions button').length === 3"
        )
        # The list may be read afresh as its view opens, and drawn again.
        page.wait_for_load_state("networkidle")
        capture.settle(page)
        page.evaluate(
            "() => document.querySelector('#account-sessions').scrollIntoView({block: 'center'})"
        )
        capture.settle(page)
        where = _middle(buttons.first)

        _hold_clock(page)
        page.touchscreen.tap(*where)
        # The next row slides up to where the first stood.
        page.wait_for_function(
            "() => document.querySelectorAll('#account-sessions button').length === 2"
        )
        assert _middle(buttons.first) == pytest.approx(where, abs=2)
        page.clock.run_for(300)
        page.touchscreen.tap(*where)
        page.clock.run_for(300)
        assert buttons.count() == 2
        assert signed_out == ["device-1"]

        page.touchscreen.tap(*where)
        page.wait_for_function(
            "() => document.querySelectorAll('#account-sessions button').length === 1"
        )
        assert signed_out == ["device-1", "device-2"]
    finally:
        capture.close(page)
