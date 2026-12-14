"""A film's page opened from its own address on a phone, in Chromium and WebKit: the languages
line, read from Plex after the page is drawn, comes in where room was kept for it, so nothing
under it moves, whatever it says and whether Plex has the film or not."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

FILM = "/movie/copper-lane-2021-1021"  # in the library, so its languages are read
HELD_MS = 1500

# Where the cast section's top sits in the page once nothing in it moves, or null while it moves.
_CAST_TOP = """() => {
  const cast = document.querySelector('.ttl__castsec');
  if (!cast || cast.getAnimations({ subtree: true }).some((a) => a.playState === 'running')) return null;
  const ttl = cast.closest('.ttl');
  return cast.getBoundingClientRect().top - ttl.getBoundingClientRect().top + ttl.scrollTop;
}"""

# The layout shifts the page has made, summed as Chromium scores them (WebKit scores none).
_SHIFTS = """() => {
  window.__shifts = 0;
  if (!PerformanceObserver.supportedEntryTypes.includes('layout-shift')) return;
  new PerformanceObserver((list) => {
    for (const e of list.getEntries()) if (!e.hadRecentInput) window.__shifts += e.value;
  }).observe({ type: 'layout-shift', buffered: true });
}"""

# From now, the cast section's top in each frame drawn; returns at once.
_WATCH_CAST = """() => {
  const cast = document.querySelector('.ttl__castsec');
  const ttl = cast.closest('.ttl');
  window.__tops = [];
  window.__shiftsBefore = window.__shifts;
  const look = () => {
    window.__tops.push(cast.getBoundingClientRect().top - ttl.getBoundingClientRect().top + ttl.scrollTop);
    window.__watching = requestAnimationFrame(look);
  };
  look();
}"""

_SEEN = """() => {
  cancelAnimationFrame(window.__watching);
  return { tops: window.__tops, shifts: window.__shifts - window.__shiftsBefore };
}"""

LANGS = ["en", "fr", "es", "de", "ja"]


def _tracks(n: int) -> dict[str, list[dict[str, str]]]:
    return {
        "audio_tracks": [{"id": str(i), "language": c} for i, c in enumerate(LANGS[:n], 1)],
        "subtitle_tracks": [{"id": str(i), "language": c} for i, c in enumerate(LANGS[:n], 11)],
    }


def _film(browser: Any, app: WatchApp, width: int) -> tuple[Any, Any, list[Any]]:
    """The film's page at *width*, its languages held unanswered; the context, page and held."""
    context = capture.new_context(
        browser, app.url, viewport="390", token=app.token("bob"), clock=False
    )
    held: list[Any] = []
    context.route("**/api/watch/tracks/*", lambda route: held.append(route))
    context.add_init_script(f"({_SHIFTS})()")
    page = context.new_page()
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{app.url}{FILM}")
    page.wait_for_function(f"() => ({_CAST_TOP})() !== null", timeout=10_000)
    assert held, "the languages were not asked for"
    return context, page, held


@pytest.mark.parametrize("width", [390, 440])
@pytest.mark.parametrize("answer", ["one", "two", "five", "gone"])
def test_nothing_under_a_deep_linked_film_s_languages_line_moves_when_they_come(
    browser: Any, watch_app: WatchApp, width: int, answer: str
) -> None:
    context, page, held = _film(browser, watch_app, width)
    try:
        page.evaluate(_WATCH_CAST)
        page.wait_for_timeout(HELD_MS)
        route = held[0]
        if answer == "gone":
            route.fulfill(status=404, json={"ok": False, "error": "not_found"})
        else:
            real = route.fetch()
            body = {**real.json(), **_tracks({"one": 1, "two": 2, "five": 5}[answer])}
            route.fulfill(response=real, json=body)
        page.wait_for_selector(".lp-langs:not(.is-reading)", timeout=5_000)
        page.wait_for_timeout(300)
        seen = page.evaluate(_SEEN)

        assert max(seen["tops"]) - min(seen["tops"]) <= 1, seen["tops"]
        assert seen["shifts"] < 0.001
        assert page.locator(".lp-langs-words").inner_text().strip()
    finally:
        context.close()


def test_a_deep_linked_film_s_languages_line_says_it_is_loading_till_they_come(
    browser: Any, watch_app: WatchApp
) -> None:
    context, page, held = _film(browser, watch_app, 390)
    try:
        line = page.locator(".lp-langs")
        assert line.get_attribute("aria-busy") == "true"
        assert "Loading" in line.text_content()

        held[0].continue_()
        page.wait_for_selector(".lp-langs:not([aria-busy])", timeout=5_000)
        assert "Loading" not in line.text_content()
        assert "audio" in line.text_content()
    finally:
        context.close()
