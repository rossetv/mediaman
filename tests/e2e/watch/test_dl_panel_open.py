"""The downloads panel opens once, in its final shape, in real browsers, Chromium and WebKit: the
rows it first draws are those it settles on, with their controls, who asked and Coming up,
however long the server takes to answer the panel's own asking."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.states import CALENDAR, SEARCHED

pytestmark = pytest.mark.e2e

# The panel's own askings take this long to be answered, as over a phone's network.
_SLOW_ASKING = """() => {
  const fetched = window.fetch;
  window.fetch = (url, options) => /\\/api\\/downloads(\\/coming-up)?(\\?|$)/.test(String(url))
    ? new Promise((done) => setTimeout(done, 600)).then(() => fetched(url, options))
    : fetched(url, options);
}"""

# Every frame from the click on the pill for a second and a half: whether the panel is open, each
# row's text and height, and each group's name, read back with _frames once it is done.
_WATCH_OPEN = """() => {
  const pop = document.querySelector('.dl-pop');
  const list = pop.querySelector('.dl-pop__list');
  window.__frames = { seen: [], done: false };
  const look = () => ({
    open: pop.hasAttribute('open'),
    groups: [...list.querySelectorAll('.dl-pop__label')].map((g) => g.textContent),
    rows: [...list.querySelectorAll('.dl-pop__row')].map((r) => ({
      text: r.textContent,
      // Laid out, not as drawn: the panel scales in as it opens.
      height: r.offsetHeight,
      acts: [...r.querySelectorAll('.dl-pop__act')].map((a) => a.getAttribute('data-act') || a.className),
    })),
    note: [...list.querySelectorAll('.dl-pop__note')].map((n) => n.textContent),
  });
  let started = 0;
  const tick = () => {
    window.__frames.seen.push(look());
    if (performance.now() - started > 1500) window.__frames.done = true;
    else requestAnimationFrame(tick);
  };
  // Caught before the pill hears it, so the first frame is the one the click is drawn in.
  document.querySelector('.dl-chip').addEventListener('click', () => {
    started = performance.now();
    requestAnimationFrame(tick);
  }, { capture: true, once: true });
}"""


def _answer_of(path: str) -> Any:
    return lambda response: urlparse(response.url).path == path


def _frames(page: Any) -> list[dict[str, Any]]:
    page.wait_for_function("() => window.__frames.done", timeout=5000)
    return page.evaluate("() => window.__frames.seen")


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("watch_state", ["searching"], indirect=True)
def test_the_downloads_panel_first_draws_the_rows_it_settles_on(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        # Opened once what the panel reads ahead is in, as it is by the time a person reaches it.
        with (
            page.expect_response(_answer_of("/api/downloads")),
            page.expect_response(_answer_of("/api/downloads/coming-up")),
        ):
            page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.evaluate(_SLOW_ASKING)
        page.evaluate(_WATCH_OPEN)
        page.click(".dl-chip")
        seen = _frames(page)
        assert seen[0]["open"] and seen[0]["rows"] and not seen[0]["note"]
        settled = seen[-1]
        assert [frame for frame in seen if frame != settled] == []
        searched = next(r for r in settled["rows"] if r["text"].startswith(SEARCHED[0]))
        assert "Asked by bob" in searched["text"]
        assert "searched 20×" in searched["text"]
        assert searched["acts"] == ["dl-pop__act is-arr", "abandon"]
        assert "Coming up" in "".join(settled["groups"])
        assert all(any(r["text"].startswith(c[0]) for r in settled["rows"]) for c in CALENDAR)
    finally:
        capture.close(page)
