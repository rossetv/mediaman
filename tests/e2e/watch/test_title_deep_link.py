"""A film's page opened from its own address on a phone, in Chromium and WebKit: the languages
line, read from Plex after the page is drawn, comes in where room was kept for it, so nothing
under it moves."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

FILM = "/movie/copper-lane-2021-1021"  # in the library, so its languages are read

# Where the cast section's top sits in the page once nothing in it moves, or null while it moves.
_CAST_TOP = """() => {
  const cast = document.querySelector('.ttl__castsec');
  if (!cast || cast.getAnimations({ subtree: true }).some((a) => a.playState === 'running')) return null;
  const ttl = cast.closest('.ttl');
  return cast.getBoundingClientRect().top - ttl.getBoundingClientRect().top + ttl.scrollTop;
}"""


def test_a_deep_linked_film_keeps_room_for_its_languages_line_on_a_phone(
    browser: Any, watch_app: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("bob")
    )
    held: list[Any] = []
    try:
        context.route("**/api/watch/tracks/*", lambda route: held.append(route))
        page = context.new_page()
        page.goto(f"{watch_app.url}{FILM}")
        page.wait_for_function(f"() => ({_CAST_TOP})() !== null")
        assert held, "the languages were not asked for"
        before = page.evaluate(_CAST_TOP)

        held[0].continue_()
        page.wait_for_function(
            "() => /audio|subtitles/.test(document.querySelector('.lp-langs-words').textContent)"
        )
        page.wait_for_function(f"() => ({_CAST_TOP})() !== null")
        assert page.evaluate(_CAST_TOP) == pytest.approx(before, abs=1)
    finally:
        context.close()
