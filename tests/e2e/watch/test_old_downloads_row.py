"""The one row for the folders old downloads left, Chromium and WebKit: the long names of releases
are read in full, and nothing of the panel is cut at its edge."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_LONG = "The.Longest.Harbour.Lights.Collection.Remastered.S01.2160p.WEB-DL.DDP5.1.Atmos.H.265-GRP"
_KEY = "past:c0ffee"
# What of the open row reaches past the list, by the words themselves.
_CUT = """() => {
  const row = document.querySelector('.dlp-row.is-open');
  const edge = row.closest('.dlp__list').getBoundingClientRect().right;
  return [...row.querySelectorAll('.dlp-fact')].filter(p => {
    const words = document.createRange();
    words.selectNodeContents(p);
    return [...words.getClientRects()].some(r => r.right > edge + 1);
  }).length;
}"""


def old_downloads(folders: int, **more: object) -> dict[str, Any]:
    names = [f"{n}.{_LONG}" for n in range(1, min(folders, 5) + 1)]
    return {
        "key": _KEY, "group": "back", "state": "kept", "kind": "film",
        "title": f"{folders} old downloads" if folders > 1 else "1 old download",
        "href": "", "poster_url": "", "percent": None, "minutes": None, "season": None,
        "episode": None, "ready": 0, "of": 0, "play": None, "mine": False, "can": ["remove"],
        "size": {"done": None, "total": 85899345920}, "folders": folders, "holds": names, **more,
    }  # fmt: skip


def open_row(browser: Any, app: WatchApp, viewport: str, items: list[dict[str, Any]]) -> Any:
    """The panel with *items*, and the row of old downloads open."""
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    listed = {"ok": True, "admin": True, "outage": None, "setup": "", "rate": 0, "items": items}
    context.route("**/api/downloads", lambda r: r.fulfill(json=listed))
    page = context.new_page()
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".dl-chip")
    page.click('.dlp [data-g="back"]')
    page.click(f'.dlp-row[data-k="{_KEY}"] [data-act="fold"]')
    page.wait_for_selector(".dlp-row.is-open .dlp-fact")
    return page


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_long_names_of_old_downloads_are_read_in_full(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    stays = [{"why": "the disk refused", "names": [f"1.{_LONG}"], "count": 1}]
    page = open_row(browser, watch_state, viewport, [old_downloads(99, stays=stays)])
    try:
        assert _LONG in (page.locator(".dlp-row.is-open .dlp-fact").text_content() or "")
        assert page.evaluate(_CUT) == 0
    finally:
        capture.close(page)
