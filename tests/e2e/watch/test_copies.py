"""The copies on offer of a title in Chromium and WebKit, over the app's own answers: a list opened
again shows what was just found, "Search again" looks anew, and a long show's seasons open one after
another."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import row, stand_in
from tests.e2e.watch.states import show_tmdb, title_ids

pytestmark = pytest.mark.e2e

SHOW = "Paper Lighthouse"
SEASONS = list(range(1, 8))


def _opened(
    browser: Any, app: WatchApp, viewport: str, show: str, seasons: list[int]
) -> tuple[Any, list[int]]:
    """The home page with the copies of *show*'s *seasons* open, and how each look was answered."""
    tvdb = title_ids(f"{show} · Season {seasons[0]}")[1]
    assert tvdb is not None
    wanted = row(
        1, show, key=f"tv-{show_tmdb(tvdb)}", kind="show", state="looking", percent=0, left=None,
        copies=True, season=seasons[0] if len(seasons) == 1 else None, seasons=seasons,
        eps=[{"season": s, "n": n, "state": "missing"} for s in seasons for n in (1, 2)],
    )  # fmt: skip
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    stand_in(context, [wanted])
    page = context.new_page()
    answers: list[int] = []
    page.on("response", lambda r: "/copies" in r.url and answers.append(r.status))
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".dl-chip")
    page.click('.dlp [data-act="copies"]')
    return page, answers


def _reopen(page: Any) -> None:
    page.click(".dlp .you__back")
    page.click('.dlp [data-act="copies"]')


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_list_opened_again_is_what_was_found_until_a_new_look_is_asked_for(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, _ = _opened(browser, watch_state, viewport, "The Long Coast", [2])
    try:
        nothing = page.get_by_role("heading", name="No copies anywhere yet")
        expect(nothing).to_be_visible()
        watch_state.download("The Long Coast · Season 2", "ready")  # so a copy is posted since
        _reopen(page)
        expect(nothing).to_be_visible()
        page.get_by_role("button", name="Look again now").click()
        expect(page.locator(".cp")).to_have_count(1)
        page.get_by_role("button", name="Search again").click()
        expect(page.locator(".cp")).to_have_count(1)
        expect(page.locator(".cp-title")).to_be_focused()
        expect(page.locator('.cp-pane [role="status"]')).to_have_text(
            page.locator(".cp-sum").inner_text()
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_seven_seasons_opened_one_after_the_other_each_show_their_copies(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    for season in SEASONS:
        watch_state.download(f"{SHOW} · Season {season}", "queued")
    page, answers = _opened(browser, watch_state, viewport, SHOW, SEASONS)
    try:
        for _ in range(2):
            for season in SEASONS:
                page.get_by_role("button", name=f"Season {season}", exact=True).click()
                expect(page.locator(".cp__full")).to_have_text(
                    f"{SHOW} · Season {season}.2160p.WEB-DL"
                )
            _reopen(page)
        expect(page.locator(".cp")).to_have_count(1)
        assert len(answers) >= 2 * len(SEASONS)
        assert set(answers) == {200}
    finally:
        capture.close(page)
