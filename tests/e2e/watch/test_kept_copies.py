"""A copy that may be another film's, in the Downloads panel and on the film's page: an admin says
what it is, and a viewer reads that an admin has to look, in Chromium and WebKit."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

#: Where to leave pictures of what is looked at; none are taken without it.
PICTURES = os.environ.get("KEPT_PICTURES", "")
WIDE = """() => [...document.querySelectorAll('.dlp__panel, .dlp__panel *')]
  .filter(n => n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).overflowX !== 'visible'
    && !n.matches('.dlp-row__name, .dlp-row__sub, .sr-only')).map(n => n.className)"""


def _picture(page: Any, name: str) -> None:
    if PICTURES:
        engine = page.context.browser.browser_type.name
        page.screenshot(path=str(Path(PICTURES) / f"{name}-{engine}.png"))


def _panel(browser: Any, app: WatchApp, viewport: str, who: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token(who))
    page = context.new_page()
    page.goto(f"{app.url}/?dl=1")
    page.wait_for_selector(".dlp.is-open .dlp-row")
    capture.settle(page)
    return page


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_an_admin_says_what_a_copy_in_doubt_is(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    watch_state.download("Windward", "in_doubt")
    page = _panel(browser, watch_state, viewport, "amy")
    try:
        row = page.locator(".dlp-row:has-text('Windward')")
        assert row.count() == 1
        why = row.locator(".dlp-row__why").inner_text()
        assert why.startswith("Is this Windward (2019)?") and "Windward (1998)" in why
        assert page.evaluate(WIDE) == []
        _picture(page, f"asked-{viewport}")

        row.locator("[data-act=remove]").click()
        page.wait_for_selector(".ui-confirm-card")
        capture.settle(page)
        _picture(page, f"remove-{viewport}")
        page.keyboard.press("Escape")
        page.wait_for_selector(".ui-confirm-card", state="detached")

        row.locator("[data-act=use]").click()
        page.wait_for_function(
            "() => !document.querySelector('.dlp-row [data-act=use]')", timeout=5000
        )
        capture.settle(page)
        assert "Nearly there" in row.inner_text()
        _picture(page, f"used-{viewport}")
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_copy_that_would_replace_one_says_so_before_the_press(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    watch_state.download("Windward", "ready")
    watch_state.download("Windward", "in_doubt")
    page = _panel(browser, watch_state, viewport, "amy")
    try:
        row = page.locator(".dlp-row:has([data-act=use])")
        assert "Using it replaces the copy you have." in row.inner_text()
        # The question is as wide as the row, though Play stands beside the title.
        wide = page.evaluate(
            """() => ['.dlp-row__why', '.dlp-row__help'].map(s => {
              const n = document.querySelector('.is-asking ' + s), css = getComputedStyle(n);
              return n.getBoundingClientRect().right - parseFloat(css.paddingRight);
            })"""
        )
        assert abs(wide[0] - wide[1]) <= 1
        play, name = (row.locator(s).bounding_box() for s in (".dlp-play", ".dlp-row__file"))
        assert play["y"] + play["height"] <= name["y"]
        _picture(page, f"replaces-{viewport}")
        row.locator("[data-act=use]").click()
        page.wait_for_selector(".ui-confirm-card")
        capture.settle(page)
        _picture(page, f"replace-{viewport}")
        page.locator(".ui-confirm-card .ui-confirm-actions button").last.click()
        page.wait_for_function("() => !document.querySelector('.dlp-row [data-act=use]')")
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("who", ["amy", "bob"])
def test_the_films_page_says_the_same_and_a_viewer_has_nothing_to_press(
    browser: Any, watch_state: WatchApp, viewport: str, who: str
) -> None:
    watch_state.download("Windward", "in_doubt")
    page = _panel(browser, watch_state, viewport, who)
    try:
        row = page.locator(".dlp-row:has-text('Windward')")
        if who == "bob":
            assert "An admin has to look at it first." in row.inner_text()
            assert row.locator("[data-act=use], [data-act=remove]").count() == 0
        _picture(page, f"list-{who}-{viewport}")
        row.locator("[data-act=fold]").click()
        row.locator("[data-act=open]").click()
        page.wait_for_selector("#ttl:not([hidden]) [data-dl-open]")
        capture.settle(page)
        words = page.locator("#ttl").inner_text()
        said = (
            "A copy was found that may be another title’s. An admin has to look at it first."
            if who == "bob"
            else "its name says Windward"
        )
        assert said in words
        _picture(page, f"title-{who}-{viewport}")
        page.locator("#ttl [data-dl-open]").first.click()
        page.wait_for_selector(".dlp.is-open")
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("who", ["amy", "bob"])
def test_a_copy_only_found_says_that_titles_may_go_for_it_and_a_viewer_reads_that_it_waits(
    browser: Any, watch_state: WatchApp, viewport: str, who: str
) -> None:
    watch_state.download("Windward", "found_in_doubt")
    page = _panel(browser, watch_state, viewport, who)
    try:
        row = page.locator(".dlp-row:has-text('Windward')")
        row.locator("[data-act=fold]").click()
        capture.settle(page)
        assert page.evaluate(WIDE) == []
        _picture(page, f"found-{who}-{viewport}")
        if who == "bob":
            assert "nothing is removed to make room for it" in row.inner_text()
            assert row.locator("[data-act=use], [data-act=remove]").count() == 0
            return
        assert "using it may remove titles." in row.inner_text()
        row.locator("[data-act=use]").click()
        page.wait_for_selector(".ui-confirm-card")
        capture.settle(page)
        _picture(page, f"found-room-{viewport}")
        page.locator(".ui-confirm-card .ui-confirm-actions button").last.click()
        page.wait_for_function("() => !document.querySelector('.dlp-row [data-act=use]')")
        capture.settle(page)
        _picture(page, f"found-used-{viewport}")
    finally:
        page.context.close()


def _twice(page: Any, button: Any, gap: int) -> None:
    """Two taps, or where there is no touch two clicks, on one place, *gap* ms apart."""
    box = button.bounding_box()
    at = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    touch = page.evaluate("() => matchMedia('(pointer: coarse)').matches || innerWidth < 700")
    page.wait_for_timeout(450)  # a person's next press
    for n in range(2):
        (page.touchscreen.tap if touch else page.mouse.click)(*at)
        if not n:
            page.wait_for_timeout(gap)


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("gap", [150, 700, 1500])
def test_the_rest_of_a_double_press_answers_for_no_other_copy(
    browser: Any, watch_state: WatchApp, viewport: str, gap: int
) -> None:
    for _ in range(3):
        watch_state.download("Windward", "in_doubt")
    page = _panel(browser, watch_state, viewport, "amy")
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
    try:
        row = page.locator(".dlp-row:has-text('Windward')")
        assert "Copy 1 of 3" in row.inner_text()
        _twice(page, row.locator("[data-act=use]"), gap)
        page.wait_for_timeout(600)
        assert len([url for url in sent if url.endswith("/use")]) == 1
        # On a wide screen the second one may land beside the panel, now shorter, and shut it.
        assert "Nearly there" in row.text_content()
        _picture(page, f"twice-{gap}-{viewport}")
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_double_press_on_remove_leaves_its_dialog_open(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    watch_state.download("Windward", "in_doubt")
    page = _panel(browser, watch_state, viewport, "amy")
    try:
        _twice(page, page.locator(".dlp-row [data-act=remove]"), 150)
        page.wait_for_timeout(600)
        assert page.locator(".ui-confirm-overlay:not(.is-leaving)").count() == 1
        assert "Windward (2019)" in page.locator(".ui-confirm-card").inner_text()
    finally:
        page.context.close()
