"""An admin's Delete on All titles in a real browser, Chromium and WebKit: after a few deletes the
server asks for the password, which is typed into the prompt before the delete goes through, and a
title that plays now is deleted only after a second yes. The stand-in's titles have no files, so the
delete route itself is answered here; the password check is the app's own."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_WORDS = "is playing now. Delete it anyway?"


def _answered(route: Any, status: int, body: dict[str, Any]) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _open(browser: Any, app: WatchApp, viewport: str) -> tuple[Any, list[dict[str, Any]]]:
    """All titles, signed in as amy, with the delete route answered by the test."""
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    page.errors = []  # type: ignore[attr-defined]
    page.on("pageerror", lambda e: page.errors.append(str(e)))  # type: ignore[attr-defined]
    sent: list[dict[str, Any]] = []
    page.goto(f"{app.url}/?all=library")
    page.wait_for_selector(".watch-all .watch-card")
    capture.settle(page)
    return page, sent


def _press_delete(page: Any) -> str:
    """Opens the menu of the first title that can be deleted and presses Delete, then Delete in the
    confirm; the title's name."""
    for card in page.locator(".watch-all .watch-card").all():
        card.hover()
        more = card.locator("[data-watch-more]")
        # On a touch screen the thumb opens a panel that holds the card's other buttons.
        if page.evaluate("() => matchMedia('(pointer: coarse)').matches"):
            card.locator(".card-tool--thumb").tap()
            more = page.locator(".card-over [data-watch-more]")
        more.click()
        entry = page.locator("[role=menuitem]", has_text="Delete…")
        if entry.count():
            name = (more.get_attribute("aria-label") or "").removeprefix("More for ")
            entry.first.click()
            page.wait_for_selector(".ui-confirm-card")
            page.wait_for_timeout(450)
            page.click(".ui-confirm-card .btn--danger")
            return name
        page.keyboard.press("Escape")
    raise AssertionError("no title can be deleted")


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_delete_that_wants_the_password_asks_for_it_and_then_goes_through(
    browser: Any, watch_state: WatchApp, viewport: str, tmp_path: Path
) -> None:
    page, sent = _open(browser, watch_state, viewport)
    try:
        due = {"yes": True}

        def delete(route: Any) -> None:
            sent.append(route.request.post_data_json or {})
            if due["yes"]:
                _answered(
                    route,
                    403,
                    {
                        "ok": False,
                        "error": "reauth_required",
                        "reauth_required": True,
                        "message": "Enter your password again to go on deleting.",
                    },
                )
            else:
                _answered(route, 200, {"ok": True})

        page.route("**/api/media/*/delete", delete)
        title = _press_delete(page)
        page.wait_for_selector(".reauth-sheet")
        capture.settle(page)
        shot = (
            capture.frames_dir(tmp_path)
            / f"delete-password-{viewport}-{browser.browser_type.name}.png"
        )
        page.screenshot(path=str(shot))
        assert page.inner_text(".reauth-title") == "Confirm it’s you"
        assert page.inner_text(".reauth-sheet .btn--danger") == "Confirm & delete"
        page.fill(".reauth-sheet input", "not the password")
        page.click(".reauth-sheet .btn--danger")
        page.wait_for_function("() => document.querySelector('.reauth-msg').textContent !== ''")
        assert len(sent) == 1
        due["yes"] = False
        page.fill(".reauth-sheet input", watch_state.people["amy"]["password"])
        page.click(".reauth-sheet .btn--danger")
        page.wait_for_selector(f".ui-toast:has-text('Deleted {title}.')")
        assert len(sent) == 2
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        page.unroute_all(behavior="ignoreErrors")
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_title_that_plays_now_is_deleted_only_after_a_second_yes(
    browser: Any, watch_state: WatchApp, viewport: str, tmp_path: Path
) -> None:
    page, sent = _open(browser, watch_state, viewport)
    try:

        def delete(route: Any) -> None:
            body = route.request.post_data_json or {}
            sent.append(body)
            if body.get("even_if_playing"):
                _answered(route, 200, {"ok": True})
            else:
                _answered(
                    route,
                    409,
                    {
                        "ok": False,
                        "error": "playing",
                        "playing": True,
                        "message": f"Brass Sparrow {_WORDS}",
                    },
                )

        page.route("**/api/media/*/delete", delete)
        title = _press_delete(page)
        page.wait_for_selector(".ui-confirm-card:has-text('Playing now')")
        page.wait_for_timeout(450)
        capture.settle(page)
        shot = (
            capture.frames_dir(tmp_path)
            / f"delete-playing-{viewport}-{browser.browser_type.name}.png"
        )
        page.screenshot(path=str(shot))
        assert page.inner_text(".ui-confirm-body") == f"Brass Sparrow {_WORDS}"
        page.click(".ui-confirm-card .btn--ghost")
        page.wait_for_selector(".ui-confirm-overlay", state="detached")
        assert sent == [{}]
        assert page.locator(".ui-toast:has-text('Couldn’t delete')").count() == 0
        _press_delete(page)
        page.wait_for_selector(".ui-confirm-card:has-text('Playing now')")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(f".ui-toast:has-text('Deleted {title}.')")
        assert sent[-1] == {"even_if_playing": True}
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        page.unroute_all(behavior="ignoreErrors")
        page.context.close()


def test_the_password_sheet_on_a_phone_hides_the_page_under_it(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(browser, watch_state, "390")
    try:
        page.evaluate(
            "() => { MM.reauth.openModal({ onSubmit: () => {}, confirmLabel: 'Confirm & delete' }); }"
        )
        page.wait_for_selector(".reauth-sheet")
        capture.settle(page)
        sheet = page.locator(".reauth-sheet").bounding_box()
        # Inside its rounded corners.
        box = {
            "x": sheet["x"] + 24,
            "y": sheet["y"] + 24,
            "width": sheet["width"] - 48,
            "height": sheet["height"] - 48,
        }
        assert capture.shows_through(page, ".reauth-backdrop", box) < 0.01
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_long_delete_error_leaves_keep_and_delete_on_a_title_clear(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    why = "2 files are still on disk: " + "A.Long.File.Name." * 6 + "mkv. Press Delete again."
    page.route(
        "**/api/media/*/delete",
        lambda r: _answered(r, 409, {"ok": False, "error": "delete_unconfirmed", "message": why}),
    )
    try:
        page.goto(f"{watch_state.url}/movie/copper-lane-2021-1021")
        page.wait_for_selector(".adm-side :is([data-k='manage'], [data-k='delete']):visible")
        capture.settle(page)
        # A message with an Undo is up already, about to be pressed.
        page.evaluate(
            "() => UIFeedback.toast('Kept for 30 days', { action: { label: 'Undo', onClick() {} } })"
        )
        page.wait_for_selector(".ui-toast--undo.is-visible")
        page.wait_for_timeout(500)
        undo = "() => document.querySelector('.ui-toast__action').getBoundingClientRect().top"
        stood = page.evaluate(undo)
        # On a phone the button is a row's sheet away.
        phone = page.locator(".adm-one").is_visible()
        if phone:
            page.locator(".adm-one").click()
        delete = page.locator(
            "#title-sheet [data-k='delete']" if phone else ".adm-card [data-k='delete']"
        )
        # At the foot of the screen, as a person scrolling down to the button leaves it.
        if not phone:
            delete.evaluate("b => b.scrollIntoView({block: 'end'})")
        page.wait_for_timeout(500)
        delete.click()
        page.wait_for_selector(".ui-confirm-card")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(".ui-toast--error.is-visible")
        capture.settle(page)
        covered = page.evaluate(
            """() => {
              const toast = document.querySelector('.ui-toast--error').getBoundingClientRect();
              return [...document.querySelectorAll('.adm-side button')].filter(b => {
                const r = b.getBoundingClientRect();
                return r.top < toast.bottom && r.bottom > toast.top && r.left < toast.right && r.right > toast.left;
              }).map(b => b.textContent.trim());
            }"""
        )
        assert covered == []
        assert page.evaluate(undo) == pytest.approx(stood, abs=0.5)

        # Pressed again, the error is done with, and lies over nothing that opens.
        if phone:
            page.locator(".adm-one").click()
            page.wait_for_selector(".ui-toast--error", state="detached")
    finally:
        capture.close(page)
