"""A quality of its own for one title, in real browsers: chosen in Settings, kept for that title
alone, told on its page, and gone once it gets what its library gets again."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

VIEW = ".stx__body--view:not(.is-ahead)"


def _press(page: Any, what: str) -> None:
    """Press *what* in the view on show, once that has stood: just come in, it takes no press."""
    page.wait_for_selector(f"{VIEW} {what}")
    page.wait_for_timeout(800)
    page.click(f"{VIEW} {what}")


def _title_page(page: Any, app: WatchApp, path: str) -> Any:
    """The quality a title's page tells an admin."""
    page.goto(app.url + path)
    return page.locator(".adm-card [data-k='quality'] .yo-row__value")


@pytest.mark.parametrize("watch_state", ["files_titles"], indirect=True)
@pytest.mark.parametrize(
    ("name", "path", "library", "rules"),
    [
        ("Copper Lane", "/movie/copper-lane-2021-1021", "Films", "1080p films"),
        ("Brightwater", "/show/brightwater-3014", "TV", "1080p TV"),
    ],
    ids=["film", "show"],
)
def test_a_title_keeps_a_quality_of_its_own_until_it_gets_its_library_s_again(
    browser: Any, watch_state: WatchApp, name: str, path: str, library: str, rules: str
) -> None:
    def stored() -> dict[str, Any]:
        return watch_state.get_json("/api/engine/quality-files", who="amy")

    before = stored()
    assert name not in [t["name"] for t in before["own"]]
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy")
    )
    page = context.new_page()
    chosen = page.locator(f"{VIEW} [role='radio'][aria-checked='true']").first
    try:
        page.goto(f"{watch_state.url}/?you=settings/files")
        page.click("[data-you-go='settings/files/choose']")
        page.locator(f"{VIEW} .stxf-search").fill(name)
        _press(page, f"[data-found-at]:has-text('{name}')")
        expect(chosen).to_have_text("Full HD")
        _press(page, "[role='radio']:has-text('4K')")
        page.click("#setg-files-bar .stx-save__go")
        expect(page.locator(f"{VIEW} [data-same-as]")).to_be_visible()

        after = stored()
        own = [t for t in after["own"] if t not in before["own"]]
        assert [t["name"] for t in own] == [name]
        assert len(after["own"]) == len(before["own"]) + 1
        assert after["libraries"] == before["libraries"]
        made = next(p for p in after["profiles"] if p["id"] == own[0]["profile_id"])
        assert made["max_quality"] == "Bluray-2160p"
        assert [p for p in after["profiles"] if p != made] == before["profiles"]

        page.reload()
        expect(chosen).to_have_text("4K")
        expect(_title_page(page, watch_state, path)).to_have_text(name)

        page.goto(f"{watch_state.url}/?you=settings/files/title-{own[0]['ref'][5:]}")
        _press(page, "[data-same-as]")
        page.wait_for_selector(".ui-toast.is-visible")
        assert stored()["own"] == before["own"]
        page.goto(f"{watch_state.url}/?you=settings/files")
        page.wait_for_selector("[data-you-go='settings/files/choose']")
        assert page.locator("[data-files] .stxf-title", has_text=name).count() == 0
        expect(_title_page(page, watch_state, path)).to_have_text(rules)
    finally:
        capture.close(page)
