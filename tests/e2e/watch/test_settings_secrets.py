"""A saved secret in Settings in a real browser, Chromium and WebKit, at a phone's width and a
laptop's: it stands as Saved, never as a mask in its input; Replace gives an empty input whose
Show reveals what is typed, and Cancel goes back to Saved with nothing to save."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

CARD = "#intg-tmdb"
INPUT = "#tmdb_read_token"

# What every input on the page holds itself, under any script's reading of it.
_TYPED = """() => {
  const own = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').get;
  return [...document.querySelectorAll('#you input')].map(el => own.call(el));
}"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_saved_token_is_replaced_shown_and_cancelled_back_to_saved(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{watch_state.url}/?you=settings/integrations/tmdb")
        page.wait_for_selector(f"{CARD}:not(.is-collapsed)")
        capture.settle(page)

        assert page.is_visible(f"{CARD} .inp-saved")
        assert page.is_hidden(INPUT) and page.is_hidden(f"{CARD} .inp-reveal")
        assert "****" not in page.evaluate(_TYPED)
        saved_height = page.locator(f"{CARD} .inp-saved").bounding_box()["height"]

        page.click(f"{CARD} .inp-replace")
        page.wait_for_function(
            f"() => document.activeElement === document.querySelector('{INPUT}')"
        )
        assert page.is_hidden(f"{CARD} .inp-saved")
        assert page.get_attribute(INPUT, "placeholder") == "New token"
        input_height = page.locator(INPUT).bounding_box()["height"]
        # The swap does not move what is under the field.
        assert abs(input_height - saved_height) <= 1, (input_height, saved_height)

        page.keyboard.type("e2e-typed")
        page.click(f"{CARD} .inp-reveal")
        assert page.get_attribute(INPUT, "type") == "text"
        assert page.inner_text(f"{CARD} .inp-reveal") == "Hide"
        assert "e2e-typed" in page.evaluate(_TYPED)
        page.wait_for_selector("#setg-savebar.on")

        page.click(f"{CARD} .inp-cancel")
        page.wait_for_selector(f"{CARD} .inp-saved", state="visible")
        assert page.is_hidden(INPUT)
        assert page.get_attribute(INPUT, "type") == "password"
        assert "e2e-typed" not in page.evaluate(_TYPED)
        page.wait_for_selector("#setg-savebar.on", state="detached")
        assert page.evaluate("() => document.activeElement.classList.contains('inp-replace')")
        # Nothing reached the server: the token is stored as it was.
        assert watch_state.get_json("/api/settings", who="amy")["tmdb_read_token"] == "****"
        assert errors == []
    finally:
        context.close()
