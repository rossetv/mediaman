"""An admin's facts on a library title's page, in Chromium and WebKit at a phone's, a tablet's and
a laptop's width, kept or not: they come in where their placeholder kept room for them, so what
stands below them, the seasons and the cast, does not move."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# The facts box's height and the tops of what stands below it, in the sheet, once nothing in the
# title moves; null while something does (a placeholder's endless shimmer moves nothing).
_PLACES = """() => {
  const ttl = document.querySelector('.ttl');
  if (ttl.getAnimations({ subtree: true }).some((a) => a.playState === 'running'
    && a.effect.getTiming().iterations !== Infinity)) return null;
  const sheet = ttl.querySelector('.ttl__sheet').getBoundingClientRect().top;
  const top = (s) => { const n = ttl.querySelector(s); return n ? n.getBoundingClientRect().top - sheet : null; };
  const facts = ttl.querySelector('.ttl-facts');
  return { facts: facts && facts.getBoundingClientRect().height, seasons: top('.ttl__seasonsec'),
    cast: top('.ttl__castsec'), busy: !!ttl.querySelector('.ttl-facts[aria-busy="true"]') };
}"""


@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
@pytest.mark.parametrize(
    "href",
    [
        "/show/brightwater-3014",
        "/movie/copper-lane-2021-1021",
        # Kept, so its Cleanup row has no line of why under it.
        "/show/little-hours-3015",
        "/movie/glasswater-2019-1024",
    ],
)
def test_nothing_below_an_admin_s_facts_moves_when_they_come(
    browser: Any, watch_app: WatchApp, viewport: str, href: str
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    held: list[Any] = []
    context.route("**/api/watch/admin/title/*", lambda route: held.append(route))
    try:
        page = context.new_page()
        page.goto(f"{watch_app.url}{href}")
        page.wait_for_function(
            f"() => {{ const p = ({_PLACES})(); return p && p.busy && p.cast !== null; }}",
            timeout=10_000,
        )
        page.wait_for_function("() => document.fonts.status === 'loaded'")
        before = page.evaluate(_PLACES)
        assert held, "the facts were not asked for"

        held[0].fulfill(response=held[0].fetch())
        page.wait_for_function(
            f"() => {{ const p = ({_PLACES})(); return p && !p.busy; }}", timeout=10_000
        )
        after = page.evaluate(_PLACES)

        for part in ("facts", "seasons", "cast"):
            if before[part] is not None:
                assert after[part] == pytest.approx(before[part], abs=0.5), (part, before, after)
    finally:
        context.close()
