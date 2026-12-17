"""Recommended's row is one list of picks, newest first: no menu of batches over it, and paging
on along it brings the older batches' picks after the newest, each title once."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_ROW = '[data-discover-row="recommended"]'

# The row's titles, in order, once it has been scrolled to its end and nothing more comes.
_TITLES = """() => [...document.querySelectorAll('[data-discover-row="recommended"] .watch-card__title')]
  .map((t) => t.textContent)"""

# A sideways wheel takes the row as a person's scroll does: else, just after the page has drawn,
# the row is still held at its start, and a jump to its end is put back before the loader sees it.
_TO_END = """() => {
  const s = document.querySelector('[data-discover-row="recommended"] .watch-row__scroll');
  s.scrollIntoView({ block: 'center' });
  s.dispatchEvent(new WheelEvent('wheel', { deltaX: 1, bubbles: true }));
  s.scrollLeft = s.scrollWidth;
}"""

# Whether the row's loader has gone on since it held *n* cards: more came, or it says it is done.
_ON = """(n) => {
  const row = document.querySelector('[data-discover-row="recommended"]');
  const v = row.querySelector('.watch-row__viewport');
  return row.querySelectorAll('.watch-card').length > n || !v.hasAttribute('data-row-more');
}"""

# amy's own picks of the three batches before the latest, as the state names them.
_OLDER = [
    f"The {a} {b}"
    for b in ("Harbour", "Signal", "Orchard", "Winter", "Lantern")
    for a in ("Quiet", "Northern", "Paper", "Silver", "Late", "Broken", "Golden", "Distant")
][:31]


def _to_the_end(page: Any) -> None:
    """Scroll the row on until its loader says there is no more."""
    more = '[data-discover-row="recommended"] .watch-row__viewport[data-row-more]'
    for _ in range(10):
        if page.locator(more).count() == 0:
            return
        before = len(page.evaluate(_TITLES))
        page.evaluate(_TO_END)
        page.wait_for_function(_ON, arg=before)
    raise AssertionError("the row never came to its end")


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
@pytest.mark.parametrize("who", ["amy", "bob"])
def test_the_row_offers_no_choice_of_batches(browser: Any, watch_state: WatchApp, who: str) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token(who), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        # bob has no picks of his own: his row says so, and has no menu either.
        page.wait_for_selector(_ROW)
        capture.settle(page)
        row = page.locator(_ROW)
        assert row.locator("[aria-haspopup]").count() == 0
        assert page.get_by_text(re.compile(r"Latest picks|Picks of")).count() == 0
        assert page.get_by_role("menu").count() == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
def test_the_row_pages_on_into_older_batches_each_title_once(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.wait_for_selector(f"{_ROW} .watch-card")
        capture.settle(page)
        first = page.evaluate(_TITLES)
        _to_the_end(page)
        titles = page.evaluate(_TITLES)
        assert len(titles) > len(first)
        assert titles[: len(first)] == first
        assert set(_OLDER) <= set(titles)
        assert len(titles) == len(set(titles))
    finally:
        capture.close(page)
