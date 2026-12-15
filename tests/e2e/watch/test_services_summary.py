"""The Services card's summary line in Settings, in Chromium and WebKit at a phone's width:
when it wraps, no line ends on a separator dot."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

LINE = "#ov-services-sum"

# Narrows the summary to 60% of its one-line width, so it must wrap whatever the font.
_NARROW = """(sel) => {
  const el = document.querySelector(sel);
  const range = document.createRange();
  el.style.whiteSpace = 'nowrap';
  range.selectNodeContents(el.firstChild);
  const natural = range.getBoundingClientRect().width;
  el.style.whiteSpace = '';
  el.style.width = natural * 0.6 + 'px';
}"""

# The text of each rendered line of the summary, read by where each character sits.
_LINES = """(sel) => {
  const node = document.querySelector(sel).firstChild;
  const range = document.createRange();
  const lines = [];
  let top = null;
  for (let i = 0; i < node.length; i++) {
    range.setStart(node, i);
    range.setEnd(node, i + 1);
    const rect = range.getClientRects()[0];
    if (!rect) continue;
    if (top === null || Math.abs(rect.top - top) > 4) { lines.push(''); top = rect.top; }
    lines[lines.length - 1] += node.data[i];
  }
  return lines.map((l) => l.trim());
}"""


@pytest.mark.parametrize("watch_state", ["mail"], indirect=True)
def test_no_line_of_the_summary_ends_with_a_separator(browser: Any, watch_state: WatchApp) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy")
    )
    # The checks are answered in the browser, so nothing leaves the machine: email and Plex fail, the rest work.
    context.route(
        "**/api/settings/test/**",
        lambda route: route.fulfill(
            content_type="application/json",
            body=json.dumps(
                {"ok": False, "error": "unreachable", "message": "No answer."}
                if route.request.url.split("?")[0].endswith(("/email", "/plex"))
                else {"ok": True}
            ),
        ),
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/?you=settings/overview")
        page.wait_for_function(
            "(s) => { const e = document.querySelector(s); return e && /connected/.test(e.textContent); }",
            arg=LINE,
        )
        capture.settle(page)
        page.evaluate(_NARROW, LINE)
        lines = page.evaluate(_LINES, LINE)
        assert len(lines) > 1, lines  # narrowed, so it wraps, which is what is under test
        assert not any(line.endswith("·") for line in lines), lines
    finally:
        capture.close(page)
