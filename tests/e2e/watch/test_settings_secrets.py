"""A saved secret in Settings in a real browser, Chromium and WebKit, at a phone's width and a
laptop's: it stands as Saved, never as a mask in its input; Replace gives an empty input whose
Show reveals what is typed, and Cancel goes back to Saved with nothing to save. Remove stands as
removed until saved, with Undo back to Saved."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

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


# A browser's autofill writes the input itself, past the page's own reading of it.
_AUTOFILL = """(sel) => {
  const el = document.querySelector(sel);
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, 'e2e-autofilled');
  el.dispatchEvent(new Event('input', { bubbles: true }));
}"""


def _is_put(response: Any) -> bool:
    return response.request.method == "PUT" and response.url.endswith("/api/settings")


def _confirm_save(page: Any, app: WatchApp) -> None:
    """Save, say yes to removing, and give amy's password when it is asked for."""
    page.click("#btn-save")
    page.wait_for_selector(".ui-confirm-overlay.is-visible")
    capture.settle(page)
    page.wait_for_timeout(450)  # it takes no answer in its first moments
    with page.expect_response(_is_put) as first:
        page.locator(".ui-confirm-overlay").get_by_role("button", name="Remove and save").click()
    if first.value.status == 403:
        page.wait_for_selector(".reauth-sheet")
        page.fill(".reauth-sheet input", app.people["amy"]["password"])
        with page.expect_response(_is_put) as again:
            page.click(".reauth-sheet .btn--primary")
        assert again.value.status == 200, again.value.text()
    else:
        assert first.value.status == 200, first.value.text()
    capture.settle(page)


def _focused(page: Any, cls: str) -> None:
    page.wait_for_function(f"() => document.activeElement.classList.contains('{cls}')")


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_removed_token_stands_as_removed_until_undone_or_saved(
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

        # Show stands only beside what is typed.
        page.click(f"{CARD} .inp-replace")
        assert page.is_hidden(f"{CARD} .inp-reveal")
        page.keyboard.type("x")
        assert page.is_visible(f"{CARD} .inp-reveal")
        page.click(f"{CARD} .inp-cancel")
        page.wait_for_selector(f"{CARD} .inp-saved", state="visible")

        # What autofill writes under Saved is shown, as it is what a save would send.
        page.evaluate(_AUTOFILL, INPUT)
        page.wait_for_selector(INPUT, state="visible")
        assert page.is_hidden(f"{CARD} .inp-saved")
        page.click(f"{CARD} .inp-cancel")
        page.wait_for_selector("#setg-savebar.on", state="detached")

        page.click(f"{CARD} .inp-remove")
        page.wait_for_selector(f"{CARD} .inp-removed", state="visible")
        assert "Removed when you save" in page.inner_text(f"{CARD} .inp-removed")
        assert page.is_hidden(INPUT) and page.is_hidden(f"{CARD} .inp-saved")
        _focused(page, "inp-undo")
        # Focus moved to Undo, so the field's new state is read out with it.
        expect(page.locator(f"{CARD} .inp-undo")).to_have_accessible_description(
            "Removed when you save"
        )
        page.wait_for_selector("#setg-savebar.on")

        page.keyboard.press("Enter")
        page.wait_for_selector(f"{CARD} .inp-saved", state="visible")
        assert page.is_hidden(f"{CARD} .inp-removed")
        _focused(page, "inp-replace")
        page.wait_for_selector("#setg-savebar.on", state="detached")
        assert watch_state.get_json("/api/settings", who="amy")["tmdb_read_token"] == "****"

        page.click(f"{CARD} .inp-remove")
        _confirm_save(page, watch_state)
        assert not watch_state.get_json("/api/settings", who="amy").get("tmdb_read_token")
        # Saved, the field is an empty one as if never set, with its own placeholder.
        page.wait_for_selector(INPUT, state="visible")
        assert page.is_hidden(f"{CARD} .inp-removed") and page.is_hidden(f"{CARD} .inp-saved")
        assert page.get_attribute(INPUT, "placeholder") == "eyJhbGci…"
        assert errors == []
    finally:
        context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_a_removed_ai_key_reads_remove_key_and_says_it_goes_on_save(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    # The provider's own check of a key is answered in the browser, so nothing leaves the machine.
    context.route(
        "**/api/settings/test/**",
        lambda route: route.fulfill(content_type="application/json", body='{"ok": true}'),
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    box = "[data-key-of=anthropic]"
    try:
        page.goto(f"{watch_state.url}/?you=settings/integrations/ai")
        page.wait_for_selector("#intg-ai:not(.is-collapsed)")
        capture.settle(page)

        page.click(f"{box} .inp-remove")
        page.wait_for_selector(f"{box} .inp-removed", state="visible")
        assert page.inner_text(f"{box} [data-ai-key-btn]") == "Remove key"
        assert "removed when you save" in page.inner_text(f"{box} .ai2-note")
        page.click(f"{box} .inp-undo")
        page.wait_for_selector(f"{box} .inp-saved", state="visible")
        assert page.inner_text(f"{box} [data-ai-key-btn]") == "Test"
        assert errors == []
    finally:
        context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_a_saved_claude_key_is_checked_on_opening_without_leaving_the_machine(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    page = context.new_page()
    try:
        with page.expect_response("**/api/settings/test/anthropic*") as checked:
            page.goto(f"{watch_state.url}/?you=settings/integrations/ai")
        assert checked.value.json() == {"ok": True}
        assert watch_state.escaped() == []
    finally:
        context.close()
