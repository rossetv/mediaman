"""A refused delete in a real browser, Chromium and WebKit: where its reason is said, and that no
message lies over, or moves, what the person is about to press. The stand-in's titles have no files,
so the delete route is answered here."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

WHY = "2 files are still on disk: " + "A.Long.File.Name." * 6 + "mkv. Press Delete again."
FILM = "/movie/copper-lane-2021-1021"
SHOW = "/show/brightwater-3014"
_UNDO = "() => UIFeedback.toast('Kept it', { action: { label: 'Undo', onClick() {} } })"
_TOP = "sel => document.querySelector(sel).getBoundingClientRect().top"


def _refused(route: Any) -> None:
    route.fulfill(status=409, json={"ok": False, "error": "delete_unconfirmed", "message": WHY})


def _open(browser: Any, app: WatchApp, viewport: str, path: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    context.route("**/api/media/*/delete", _refused)
    page = context.new_page()
    page.goto(f"{app.url}{path}")
    page.wait_for_selector("#ttl" if path != "/all/library" else ".watch-all .watch-card")
    capture.settle(page)
    return page


def _yes(page: Any) -> None:
    page.wait_for_selector(".ui-confirm-card")
    page.wait_for_timeout(450)
    page.click(".ui-confirm-card .btn--danger")


def test_a_season_asked_about_again_has_the_last_refusal_out_of_its_way(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390", SHOW)
    try:
        delete = page.locator('[aria-label="Delete Season 1"]')
        delete.click()
        _yes(page)
        page.wait_for_selector(".ui-toast--error.is-visible")
        delete.click()
        page.wait_for_selector(".ui-confirm-card")
        # Sooner than it would leave by itself.
        page.wait_for_selector(".ui-toast--error", state="detached", timeout=3000)
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_refused_delete_from_the_admin_box_says_why_under_it(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, FILM)
    try:
        page.wait_for_selector(".adm-side :is([data-k='manage'], [data-k='delete']):visible")
        phone = page.locator(".adm-one").is_visible()
        if phone:
            page.locator(".adm-one").click()
        page.locator(
            "#title-sheet [data-k='delete']" if phone else ".adm-card [data-k='delete']"
        ).click()
        _yes(page)
        why = page.locator(".adm-side .adm-why")
        why.wait_for()
        capture.settle(page)
        assert why.inner_text() == f"Copper Lane: {WHY}"
        above = page.locator(".adm-one" if phone else ".adm-card [data-k='delete']")
        assert why.bounding_box()["y"] >= above.bounding_box()["y"] + above.bounding_box()["height"]
        seen = why.bounding_box()
        assert seen["y"] >= 0 and seen["y"] + seen["height"] <= page.viewport_size["height"]
        assert page.locator(".ui-toast--error").count() == 0
        # Asked again, the old reason is gone.
        if phone:
            page.locator(".adm-one").click()
        page.locator(
            "#title-sheet [data-k='delete']" if phone else ".adm-card [data-k='delete']"
        ).click()
        page.wait_for_selector(".ui-confirm-card")
        assert page.locator(".adm-why").count() == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_refused_delete_of_seasons_says_why_in_its_sheet(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, SHOW)
    try:
        page.wait_for_selector(".adm-side :is([data-k='manage'], [data-k='delete']):visible")
        phone = page.locator(".adm-one").is_visible()
        if phone:
            page.locator(".adm-one").click()
        page.locator(
            "#title-sheet [data-k='delete']" if phone else ".adm-card [data-k='delete']"
        ).click()
        page.locator("#title-sheet input[type=checkbox]").first.check()
        page.locator("#title-sheet [data-k='go']").click()
        _yes(page)
        why = page.locator("#title-sheet .adm-why")
        why.wait_for()
        capture.settle(page)
        assert "2 files are still on disk" in why.inner_text()
        assert (
            why.bounding_box()["y"] < page.locator("#title-sheet [data-k='go']").bounding_box()["y"]
        )
        assert page.locator(".ui-toast--error").count() == 0
    finally:
        capture.close(page)


def test_a_refused_delete_is_still_told_where_its_title_was_closed_meanwhile(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280", FILM)
    held: list[Any] = []
    try:
        page.route("**/api/media/*/delete", lambda route: held.append(route))
        page.locator(".adm-card [data-k='delete']").click()
        _yes(page)
        page.locator(".ttl__close").click()
        page.wait_for_selector("#ttl", state="hidden")
        _refused(held[0])
        page.wait_for_selector(".ui-toast--error:has-text('Copper Lane: 2 files')")
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["768", "1280"])
def test_messages_on_a_title_stay_where_they_stand(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, FILM)
    try:
        page.wait_for_selector(".adm-side :is([data-k='manage'], [data-k='quality']):visible")
        # With the title's sheet open, as after a choice made in it.
        if page.locator(".adm-one").is_visible():
            page.locator(".adm-one").click()
        else:
            page.locator(".adm-card [data-k='quality']").click()
        page.wait_for_selector("#title-sheet")
        page.evaluate(_UNDO)
        page.wait_for_selector(".ui-toast--undo.is-visible")
        page.wait_for_timeout(400)
        undo = page.evaluate(_TOP, ".ui-toast--undo")
        page.evaluate("() => UIFeedback.error('Couldn’t save that. Try again.')")
        page.wait_for_selector(".ui-toast--error.is-visible")
        page.wait_for_timeout(400)
        first = page.evaluate(_TOP, ".ui-toast--error")
        assert page.evaluate(_TOP, ".ui-toast--undo") == pytest.approx(undo, abs=0.5)
        page.evaluate("() => MM.title.sheet.close()")
        page.wait_for_selector("#title-sheet", state="detached")
        page.wait_for_timeout(400)
        assert page.evaluate(_TOP, ".ui-toast--error") == pytest.approx(first, abs=0.5)
        assert page.evaluate(_TOP, ".ui-toast--undo") == pytest.approx(undo, abs=0.5)
        # A later error comes and goes: the earlier one does not move for it.
        page.evaluate("() => { window.later = UIFeedback.error('Another thing failed.'); }")
        page.wait_for_timeout(400)
        stood = page.evaluate(_TOP, ".ui-toast--error")
        page.evaluate("() => UIFeedback.dismiss(window.later)")
        assert page.evaluate(_TOP, ".ui-toast--error") == pytest.approx(stood, abs=0.5)
    finally:
        capture.close(page)


def test_a_preview_comes_over_an_error_at_the_foot_of_all_titles(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280", "/all/library")
    try:
        page.evaluate(
            "() => UIFeedback.toast(%r, { variant: 'error', duration: 20000 })" % (WHY * 3)
        )
        page.wait_for_selector(".ui-toast--error.is-visible")
        page.wait_for_timeout(400)
        toast = page.locator(".ui-toast--error").bounding_box()
        x = toast["x"] + toast["width"] / 2
        # A card of the column over the message, scrolled so that it ends where the message begins.
        top = page.locator(".ui-toast--error").bounding_box()["y"]
        spot = page.locator(".watch-all .watch-card__poster").evaluate_all(
            """(posters, [x, top]) => {
              const card = posters.find(p => { const r = p.getBoundingClientRect();
                return r.left <= x && r.right >= x - 80 && r.bottom > top + 40; });
              scrollBy(0, card.getBoundingClientRect().bottom - top - 30);
              const r = card.getBoundingClientRect();
              return [r.left + r.width / 2, top - 40];
            }""",
            [x, top],
        )
        # A card under a page that has just scrolled opens nothing.
        page.wait_for_timeout(800)
        page.mouse.move(100, 100)
        page.mouse.move(*spot, steps=4)
        page.wait_for_selector(".pv.is-settled")
        capture.settle(page)
        under = page.evaluate(
            """() => {
              const t = document.querySelector('.ui-toast--error').getBoundingClientRect();
              const over = [...document.querySelectorAll('.pv.is-open :is(a, button)')].filter(b => {
                const r = b.getBoundingClientRect();
                return r.width && r.right > t.left && r.left < t.right && r.bottom > t.top && r.top < t.bottom;
              });
              return { overlapping: over.length, covered: over.filter(b => {
                const r = b.getBoundingClientRect();
                const at = document.elementFromPoint(Math.max(r.left + 2, t.left + 2), Math.max(r.top + 2, t.top + 2));
                return !at || !at.closest('.pv');
              }).length };
            }"""
        )
        assert under["overlapping"] > 0, "the preview does not reach the message"
        assert under["covered"] == 0
    finally:
        capture.close(page)
