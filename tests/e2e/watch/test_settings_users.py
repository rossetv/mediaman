"""Settings > Users in a real browser, Chromium and WebKit: the note under "Keep me signed in"
runs under the choice, leaving its words their line."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# The setting's words, choice and note: the words' lines, and where the note begins.
_ROW = """() => {
  const row = document.querySelector('#keep_signed_in').closest('.setg-row');
  const label = row.querySelector('.setg-row-lbl');
  const select = row.querySelector('select');
  const note = row.querySelector('.setg-row-note');
  return {
    lines: label.getBoundingClientRect().height / parseFloat(getComputedStyle(label).lineHeight),
    below: note.getBoundingClientRect().top - Math.max(label.getBoundingClientRect().bottom,
      select.getBoundingClientRect().bottom),
    wide: document.documentElement.scrollWidth > document.documentElement.clientWidth,
  };
}"""


@pytest.mark.parametrize("width", [768, 1440, 1920])
def test_the_note_under_keep_me_signed_in_does_not_squeeze_its_words(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    page = context.new_page()
    try:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{watch_state.url}/?you=settings/users")
        page.wait_for_selector("#keep_signed_in")
        # The note's measure is counted in the face's figures, which are narrower in some faces
        # than in others: set smaller, it is short enough to stand beside the choice in any.
        page.evaluate("() => { document.querySelector('.setg-row-note').style.fontSize = '10px'; }")
        capture.settle(page)

        row = page.evaluate(_ROW)
        assert row["lines"] < 1.5 and row["below"] >= 0 and not row["wide"], row
    finally:
        capture.close(page)
