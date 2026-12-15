"""An admin's facts on a library title's page, in Chromium and WebKit at a phone's, a tablet's and
a laptop's width, kept or not: they come in where their placeholder kept room for them, so what
stands below them, the seasons and the cast, does not move."""

from __future__ import annotations

import sqlite3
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


def _at_rest(page: Any, until: str) -> dict[str, Any]:
    """The places once they meet *until* (of ``p``) and are the same in ten frames running,
    as an animation may start a frame after what sets it off."""
    page.evaluate("() => { window.__was = null; window.__same = 0; }")
    page.wait_for_function(
        f"""() => {{
          const p = ({_PLACES})();
          const now = p && ({until}) ? JSON.stringify(p) : null;
          window.__same = now && now === window.__was ? window.__same + 1 : 0;
          window.__was = now;
          return window.__same >= 10;
        }}""",
        timeout=10_000,
    )
    return page.evaluate(_PLACES)


def _left_off(app: WatchApp, key: str) -> None:
    """amy's place in the film *key*, saved after any watch Plex knows of."""
    conn = sqlite3.connect(app.data / "mediaman.db")
    with conn:
        conn.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
            " duration_s, updated_at) VALUES ('amy', ?, ?, 2460, 6000, ?)",
            (key, key, "2026-12-12T10:00:00+00:00"),
        )
    conn.close()


@pytest.mark.parametrize("viewport", ["390", "768", "1280", "1920"])
@pytest.mark.parametrize(
    ("href", "watched"),
    [
        ("/show/brightwater-3014", None),
        ("/movie/copper-lane-2021-1021", None),
        # Kept, so its Cleanup row has no line of why under it.
        ("/show/little-hours-3015", None),
        ("/movie/glasswater-2019-1024", None),
        # Last watched by the admin, so its Last watched row says so on a second line.
        ("/movie/salt-and-ember-2019-1003", "1003"),
        # Evicted, last watched by the admin, its room taken for another film.
        ("/movie/the-lantern-keepers-2019-tmdb6001", None),
        # Evicted to keep a disk's room free, so its Evicted row says so on a second line.
        ("/movie/tallow-hill-tmdb6006", None),
    ],
)
def test_nothing_below_an_admin_s_facts_moves_when_they_come(
    browser: Any, watch_app: WatchApp, viewport: str, href: str, watched: str | None
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    held: list[Any] = []
    context.route("**/api/watch/admin/title/*", lambda route: held.append(route))
    try:
        if watched:
            _left_off(watch_app, watched)
        page = context.new_page()
        page.goto(f"{watch_app.url}{href}")
        page.wait_for_function("() => document.fonts.status === 'loaded'")
        before = _at_rest(page, "p.busy && p.cast !== null")
        assert held, "the facts were not asked for"

        held[0].fulfill(response=held[0].fetch())
        after = _at_rest(page, "!p.busy")

        for part in ("facts", "seasons", "cast"):
            if before[part] is not None:
                assert after[part] == pytest.approx(before[part], abs=0.5), (part, before, after)
    finally:
        context.close()
