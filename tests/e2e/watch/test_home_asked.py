"""The home's row of what a person asked for, in Chromium and WebKit: what came is in it, and the
line under its heading names what is still on its way."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_ROW = """() => {
  const row = document.querySelector('.asked-row');
  const way = row.querySelector('.asked-way');
  return {
    titles: [...row.querySelectorAll('.watch-card__title')].map((n) => n.textContent.trim()),
    way: way.hidden ? null : way.textContent.trim(),
    label: way.getAttribute('aria-label'),
    opens: way.hasAttribute('data-dl-open'),
  };
}"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_what_she_asked_for_is_there_and_what_is_on_its_way_is_named(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.wait_for_selector(".asked-row .asked-way:not([hidden])")
        row = page.evaluate(_ROW)

        assert "Quiet Engines" in row["titles"]
        assert row["way"] == "2 on their way: Marrow, Tallow Hill"
        assert row["label"] == "2 on their way, see Downloading"
        assert row["opens"] is True
    finally:
        capture.close(page)


_ORDER = """() => {
  const top = (sel) => document.querySelector(sel).getBoundingClientRect().top;
  return { title: top('.asked-row .watch-row__title'), line: top('.asked-row .asked-line'),
           way: top('.asked-row .asked-way') };
}"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_on_a_phone_what_is_on_its_way_comes_after_the_subtitle(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.wait_for_selector(".asked-row .asked-way:not([hidden])")
        at = page.evaluate(_ORDER)
        assert at["title"] < at["line"] < at["way"]
    finally:
        capture.close(page)


_GAPS = """(hidden) => {
  document.querySelector('.asked-row .asked-way').hidden = hidden;
  const box = (sel) => document.querySelector(sel).getBoundingClientRect();
  const line = box('.asked-row .asked-line');
  const way = box('.asked-row .asked-way');
  const cards = box('.asked-row .watch-row__viewport');
  return { toCards: cards.top - line.bottom, toWay: way.top - line.bottom };
}"""


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_on_a_phone_the_cards_keep_their_room_under_the_subtitle_with_or_without_the_note(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        page.wait_for_selector(".asked-row .asked-way:not([hidden])")
        assert page.evaluate(_GAPS, True)["toCards"] >= 10
        shown = page.evaluate(_GAPS, False)
        assert shown["toWay"] < 6 and shown["toCards"] >= 10
    finally:
        capture.close(page)
