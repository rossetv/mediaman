"""A person's own pick is told opened however its title opens: a card pressed, opened by script, or
a preview carried open; and once a page, not once for the card and again for the title."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_CARDS = ".watch-grid a[data-pick-ref^='pick-']"

# From now, every pick told opened, in the order the page tells them.
_SPY = """() => {
  window.__told = [];
  const post = MM.api.post;
  MM.api.post = function (url) {
    if (/\\/opened$/.test(url)) window.__told.push(url.split('/')[4]);
    return post.apply(this, arguments);
  };
}"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_a_pick_is_told_opened_once_whichever_way_its_title_opens(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/?all=recommended")
        page.wait_for_selector(_CARDS, state="attached")
        refs = page.eval_on_selector_all(
            _CARDS, "ns => ns.map((n) => n.getAttribute('data-pick-ref'))"
        )
        page.evaluate(_SPY)

        # Carried open from its preview: drawn first, which is not yet opening it.
        page.evaluate("(ref) => MMWatch.detail.draw(ref, {})", refs[0])
        assert page.evaluate("() => window.__told") == []
        page.evaluate("() => MMWatch.detail.openDrawn()")
        # Opened by script, as another part of the page may.
        page.evaluate("(ref) => MMWatch.detail.open(ref)", refs[1])
        # A card pressed, under the title now open.
        page.evaluate(
            "(sel) => document.querySelector(sel).click()", f"{_CARDS}[data-pick-ref='{refs[2]}']"
        )
        # The first again: told already.
        page.evaluate("(ref) => MMWatch.detail.open(ref)", refs[0])

        ids = [ref.removeprefix("pick-") for ref in refs[:3]]
        assert page.evaluate("() => window.__told") == ids
    finally:
        context.close()
