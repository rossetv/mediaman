"""An admin's facts on a library title's page, at a phone's and a laptop's width: they come in
where room was kept for them, so what stands below them, the episodes and the cast, does not move."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# The tops of what stands below the facts, in the sheet, once nothing in the title moves; null
# while something does (a placeholder's endless shimmer moves nothing).
_PLACES = """() => {
  const ttl = document.querySelector('.ttl');
  if (ttl.getAnimations({ subtree: true }).some((a) => a.playState === 'running'
    && a.effect.getTiming().iterations !== Infinity)) return null;
  const sheet = ttl.querySelector('.ttl__sheet').getBoundingClientRect().top;
  const top = (s) => { const n = ttl.querySelector(s); return n ? n.getBoundingClientRect().top - sheet : null; };
  const left = (s) => { const n = ttl.querySelector(s); return n ? n.getBoundingClientRect().left : null; };
  return { seasons: top('.ttl__seasons'), episode: top('.sl__s.is-open .watch-eprow'),
    cast: top('.ttl__castsec'), more: left('.sl__s.is-open .st .ep-more'), busy: !!ttl.querySelector('.adm-card [aria-busy="true"]') };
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


def _upgrading(app: WatchApp, ref: str) -> None:
    """Give the title *ref* a quality that may be bettered, as a library's title has: its open
    season then offers to fetch better copies."""
    _, body = app.get("/api/engine/quality-files", who="amy")
    rules = json.loads(body)["profiles"]
    profile = next(p for p in rules if p["kind"] == "tv" and p["upgrades_allowed"])
    status, _ = app.post(
        f"/api/watch/manage/{ref}/profile", {"profile_id": profile["id"]}, who="amy"
    )
    assert status == 200


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize(
    "href",
    # The second show is kept: its rows say other things, in fewer lines.
    ["/show/brightwater-3014", "/show/little-hours-3015", "/movie/copper-lane-2021-1021"],
)
def test_nothing_below_an_admin_s_facts_moves_when_they_come(
    browser: Any, watch_app: WatchApp, viewport: str, href: str
) -> None:
    if href.startswith("/show/"):
        _upgrading(watch_app, "show-" + href.rsplit("-", 1)[1])
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    held: list[Any] = []
    context.route("**/api/watch/admin/title/*", lambda route: held.append(route))
    try:
        page = context.new_page()
        page.goto(f"{watch_app.url}{href}")
        page.wait_for_function("() => document.fonts.status === 'loaded'")
        shown = "p.episode !== null" if href.startswith("/show/") else "true"
        before = _at_rest(page, f"p.busy && p.cast !== null && {shown}")

        held[0].fulfill(response=held[0].fetch())
        after = _at_rest(page, "!p.busy")

        for part in ("seasons", "episode", "cast", "more"):
            if before[part] is not None:
                assert after[part] == pytest.approx(before[part], abs=0.5), (part, before, after)
    finally:
        capture.close(page)
