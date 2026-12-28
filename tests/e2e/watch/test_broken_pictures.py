"""What is seen where a picture does not load, in Chromium and WebKit: the stand-in drawn for it,
or nothing, and never the browser's broken picture."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_answer_page import _QUESTION, answer, stub
from tests.e2e.watch.test_title_deep_link import FILM

pytestmark = pytest.mark.e2e

_MENU = """() => {
  const wrap = document.body.appendChild(document.createElement('div'));
  wrap.id = 'menu';
  wrap.style.cssText = 'position:fixed;top:0;left:0;z-index:2147483647';
  MM.tracks.create({ wraps: [wrap] }).set({ key: '1', title: 'Copper Lane', art: '/api/poster/1',
    audio_tracks: [{ id: '1', language: 'en' }], subtitle_tracks: [] });
}"""


def _page(browser: Any, app: WatchApp, who: str, viewport: str) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token(who), reduced=True
    )
    return context.new_page()


def _no_pictures(page: Any) -> None:
    page.route(
        "**/*",
        lambda r: r.abort() if r.request.resource_type == "image" else r.fallback(),
    )


def _shot(page: Any, browser: Any, frames: Path, name: str) -> None:
    page.screenshot(path=frames / f"{name}-{browser.browser_type.name}.png")


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_top_pick_with_no_poster_to_load_keeps_its_title_beside_a_stand_in(
    browser: Any, watch_state: WatchApp, viewport: str, frames: Path
) -> None:
    page = _page(browser, watch_state, "bob", viewport)
    try:
        stub(page, [answer()])
        _no_pictures(page)
        page.goto(f"{watch_state.url}/")
        page.focus("#watch-search")
        capture.settle(page)
        page.fill("#watch-search", _QUESTION)
        page.press("#watch-search", "Enter")
        shown = page.locator(".ask .rec-spot__slide.is-on")
        poster = shown.locator(".rec-spot__poster")
        expect(poster).to_have_attribute("data-noart", "")
        expect(poster).to_be_visible()
        expect(poster.locator("img")).to_be_hidden()
        assert poster.bounding_box()["width"] >= 84

        title = shown.locator(".rec-spot__title")
        # A font's letters may reach past their line; a line cut off is a whole one more.
        assert title.evaluate(
            "t => t.scrollHeight - t.clientHeight < parseFloat(getComputedStyle(t).lineHeight) / 2"
        )
        assert title.bounding_box()["width"] > 150
        expect(page.locator(".ask .rec-spot__thumb img").first).to_be_hidden()
        _shot(page, browser, frames, f"top-pick-{viewport}")
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_check_in_poster_that_does_not_load_says_its_title(
    browser: Any, watch_state: WatchApp, viewport: str, frames: Path
) -> None:
    page = _page(browser, watch_state, "amy", viewport)
    try:
        _no_pictures(page)
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator("dialog.ck")
        dialog.locator(".ck-tile").first.click()
        large = dialog.locator(".ck-art > .ck-pp:has(img)").first
        expect(large.locator("img")).to_be_hidden()
        expect(large.locator(".ck-pp__name")).to_be_visible()
        assert large.locator(".ck-pp__name").inner_text() == large.get_attribute("title")
        _shot(page, browser, frames, f"check-in-{viewport}")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_check_in_poster_that_loads_keeps_its_title_out_of_sight(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "amy", "390")
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator("dialog.ck")
        dialog.locator(".ck-tile").first.click()
        large = dialog.locator(".ck-art > .ck-pp:has(img)").first
        expect(large.locator("img")).to_be_visible()
        expect(large.locator(".ck-pp__name")).to_be_hidden()
    finally:
        capture.close(page)


def test_a_search_result_with_no_poster_to_load_shows_none(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "amy", "1280")
    try:
        _no_pictures(page)
        page.goto(f"{watch_state.url}/")
        page.focus("#watch-search")
        capture.settle(page)
        page.fill("#watch-search", "la")
        best = page.locator(".results-top")
        listed = page.locator(".results-body .watch-card__poster").first
        for picture in (
            best.locator(".results-top__art img"),
            best.locator(".results-top__tint"),
            listed.locator("img"),
        ):
            expect(picture).to_have_attribute("data-broken", "")
            expect(picture).to_be_hidden()
    finally:
        capture.close(page)


def test_a_copy_on_its_way_shows_no_picture_that_did_not_load(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "amy", "1280")
    info = {
        "languages": [{"code": "fr", "name": "French", "native": "Français"}],
        "copies": [{"id": 7, "language": "fr", "status": "downloading", "progress": 40}],
        "have": {"languages": ["en"]},
        "season": None,
    }
    try:
        _no_pictures(page)
        page.route("**/api/watch/languages/**", lambda r: r.fulfill(json=info))
        page.goto(f"{watch_state.url}{FILM}")
        page.wait_for_selector(".lp-door")
        # The player's whole menu, which lists the copies on their way, over this page.
        page.evaluate(_MENU)
        page.locator("#menu button").first.click()
        page.locator(".lp-pending").dispatch_event("click")
        for part in (".dw__art", ".dw__fill"):
            picture = page.locator(f".lp-onway-view {part}")
            expect(picture).to_have_attribute("data-broken", "")
            expect(picture).to_be_hidden()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_a_download_row_with_no_poster_to_load_shows_none(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "amy", "1280")
    try:
        _no_pictures(page)
        page.goto(f"{watch_state.url}/?q=ow")
        picture = page.locator(".results-downloads .results-dl .watch-mini img").first
        expect(picture).to_have_attribute("data-broken", "")
        expect(picture).to_be_hidden()
    finally:
        capture.close(page)
