"""A film's page opened from its own address on a phone, in Chromium and WebKit: the languages
line, read from Plex after the page is drawn, comes in where room was kept for it, so nothing
under it moves, whatever it says and whether Plex has the film or not."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

# Each test starts in the usual state, whatever the one before it left.
pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

FILM = "/movie/copper-lane-2021-1021"  # in the library, so its languages are read
HELD_MS = 1500

# Where the cast section's top sits in the page once every motion with an end has ended, or null
# till then: the sheet that holds it rises from the screen's foot, and a slow machine may still be
# drawing the last pixels of that rise.
_CAST_TOP = """() => {
  const cast = document.querySelector('.ttl__castsec');
  const moving = document.getAnimations().some((a) =>
    a.playState === 'running' && Number.isFinite(a.effect.getComputedTiming().endTime));
  if (!cast || moving) return null;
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

LANGS = ["en", "fr", "es", "de", "ja", "it", "pt", "pl", "ru", "ko", "nl", "sv", "zh", "ar"]

# Its words as cut to its two lines: whether they overflow them, and its words' box's height in lines.
_WORDS = """() => {
  const w = document.querySelector('.lp-langs-words');
  const line = parseFloat(getComputedStyle(w).lineHeight);
  return { cut: w.scrollHeight > w.clientHeight + 1, lines: Math.round(w.clientHeight / line), text: w.textContent };
}"""


def _tracks(n: int) -> dict[str, list[dict[str, str]]]:
    return {
        "audio_tracks": [{"id": str(i), "language": c} for i, c in enumerate(LANGS[:n], 1)],
        "subtitle_tracks": [{"id": str(i), "language": c} for i, c in enumerate(LANGS[:n], 101)],
    }


# Three of each, by names too long for two lines at a phone's width, so the words must be cut.
_LONG = [
    "Norwegian Bokmål (Norway)",
    "Chinese (Traditional, Hong Kong)",
    "Portuguese (Brazil, dubbed)",
]
LONG = {
    "audio_tracks": [{"id": str(i), "language_name": n} for i, n in enumerate(_LONG, 1)],
    "subtitle_tracks": [{"id": str(i), "language_name": n} for i, n in enumerate(_LONG, 11)],
}


def _answer_and_watch(page: Any, route: Any, tracks: dict[str, Any]) -> dict[str, Any]:
    """Answers the held languages with *tracks* while the cast's top is watched; what it saw."""
    page.evaluate(_WATCH_CAST)
    page.wait_for_timeout(300)
    real = route.fetch()
    route.fulfill(response=real, json={**real.json(), **tracks})
    page.wait_for_selector(".lp-langs:not(.is-reading)", timeout=5_000)
    page.wait_for_timeout(300)
    return page.evaluate(_SEEN)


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
    # The loading page has a cast section too; the languages line comes only with the film's own.
    page.wait_for_function(
        f"() => !!document.querySelector('.lp-langs') && ({_CAST_TOP})() !== null", timeout=10_000
    )
    # They are asked for as the line is drawn, and word of it may reach here a moment later.
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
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


@pytest.mark.parametrize("width", [390, 440])
def test_a_film_with_many_languages_names_its_subtitles_within_two_lines_and_moves_nothing(
    browser: Any, watch_app: WatchApp, width: int
) -> None:
    context, page, held = _film(browser, watch_app, width)
    try:
        seen = _answer_and_watch(page, held[0], _tracks(len(LANGS)))
        words = page.evaluate(_WORDS)

        assert f"subtitles in {len(LANGS)}" in words["text"]
        assert not words["cut"], words
        assert max(seen["tops"]) - min(seen["tops"]) <= 1, seen["tops"]
        assert seen["shifts"] < 0.001
    finally:
        context.close()


def test_a_summary_too_long_for_two_lines_is_cut_short_and_moves_nothing(
    browser: Any, watch_app: WatchApp
) -> None:
    context, page, held = _film(browser, watch_app, 390)
    try:
        seen = _answer_and_watch(page, held[0], LONG)
        words = page.evaluate(_WORDS)

        assert words["cut"] and words["lines"] == 2, words
        assert max(seen["tops"]) - min(seen["tops"]) <= 1, seen["tops"]
        assert seen["shifts"] < 0.001
        # The words cut from sight are still there for a screen reader.
        assert _LONG[-1] in words["text"]
    finally:
        context.close()


def test_a_long_unbroken_word_in_a_film_s_overview_stays_within_a_phone_s_width(
    browser: Any, watch_app: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("bob"), clock=False
    )

    def long_word(route: Any) -> None:
        real = route.fetch()
        body = real.json()
        body["overview"] = (
            "A town called Llanfairpwllgwyngyllgogerychwyrndrobwllllantysiliogogogoch."
        )
        route.fulfill(response=real, json=body)

    context.route("**/api/watch/title/*", long_word)
    page = context.new_page()
    try:
        page.goto(f"{watch_app.url}{FILM}")
        overview = page.wait_for_selector(".ttl__overview", timeout=10_000)
        assert "Llanfair" in overview.text_content()
        width = page.evaluate("() => document.documentElement.clientWidth")
        right = page.evaluate("(n) => n.getBoundingClientRect().right", overview)
        scroll, client = page.evaluate("(n) => [n.scrollWidth, n.clientWidth]", overview)

        assert scroll <= client, (scroll, client)
        assert right <= width, (right, width)
    finally:
        context.close()


# How far the title and the lines under it sit below the kind line above the title, once what
# moves them has finished: the kind line rises as it fades in. The head's own foot moves with
# what else fills in, so only these distances say whether the title's placeholder kept the room
# of its line.
_BELOW_KIND = """async () => {
  const parts = ['.ttl__kind', '.ttl__title', '.ttl__tagline', '.ttl__meta'].map((s) => document.querySelector(s));
  const moving = document.getAnimations().filter((a) => {
    const t = a.effect && a.effect.target;
    return t && parts.some((p) => t === p || t.contains(p));
  });
  await Promise.all(moving.map((a) => a.finished.catch(() => null)));
  const top = (n) => n.getBoundingClientRect().top;
  return parts.slice(1).map((n) => top(n) - top(parts[0]));
}"""


@pytest.mark.parametrize("width", [390, 1280, 1920])
def test_a_deep_linked_title_s_placeholder_takes_the_room_of_its_one_line(
    browser: Any, watch_app: WatchApp, width: int
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("bob"), clock=False
    )
    held: list[Any] = []
    context.route("**/api/watch/title/*", lambda route: held.append(route))
    page = context.new_page()
    page.set_viewport_size({"width": width, "height": 900})
    try:
        page.goto(f"{watch_app.url}{FILM}")
        page.wait_for_selector(".ttl__title-skel", timeout=10_000)
        assert held, "the title was not asked for"
        page.wait_for_timeout(HELD_MS)  # the page's own opening motion is over
        before = page.evaluate(_BELOW_KIND)

        held[0].continue_()
        page.wait_for_function("() => !document.querySelector('.ttl__title-skel')", timeout=5_000)
        after = page.evaluate(_BELOW_KIND)

        assert max(abs(a - b) for a, b in zip(after, before, strict=True)) <= 0.5, (before, after)
    finally:
        context.close()


# How far the foot of a title's buttons sits below the kind line above its title.
_BUTTONS_FOOT = """() => document.querySelector('.ttl__actions').getBoundingClientRect().bottom
  - document.querySelector('.ttl__kind').getBoundingClientRect().top"""
# The same once every motion with an end has ended: what comes in rises 4px as it fades in, and a
# slow machine may not have played a frame of that rise for a while.
_BUTTONS_FOOT_AT_REST = f"""async () => {{
  const moving = () => document.getAnimations().filter((a) =>
    a.playState !== 'finished' && Number.isFinite(a.effect.getComputedTiming().endTime));
  for (let now = moving(); now.length; now = moving()) {{
    await Promise.all(now.map((a) => a.finished.catch(() => null)));
  }}
  return ({_BUTTONS_FOOT})();
}}"""
_BUTTONS_CAME = """() => document.querySelector('.ttl__actions .watch-btn--play')
  && !document.querySelector('.ttl__actions .skel')"""
TRAILER = "aBcDeFgHiJk"


# Nothing yet says whether a deep-linked film has a trailer. Most do, so room is kept for one:
# on a phone, where a trailer takes a row of its own, a film without one loses that row.
@pytest.mark.parametrize(
    ("width", "trailer"),
    [
        (390, TRAILER),
        (768, TRAILER),
        (1280, TRAILER),
        (1920, TRAILER),
        (768, None),
        (1280, None),
        (1920, None),
    ],
)
def test_a_deep_linked_film_s_button_placeholders_take_the_room_of_its_buttons(
    browser: Any, watch_app: WatchApp, width: int, trailer: str | None
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("bob"), clock=False
    )
    held: list[Any] = []
    context.route("**/api/watch/title/*", lambda route: held.append(route))
    page = context.new_page()
    page.set_viewport_size({"width": width, "height": 900})
    try:
        page.goto(f"{watch_app.url}{FILM}")
        page.wait_for_selector(".ttl__title-skel", timeout=10_000)
        assert held, "the title was not asked for"
        page.wait_for_timeout(HELD_MS)
        before = page.evaluate(_BUTTONS_FOOT_AT_REST)

        real = held[0].fetch()
        held[0].fulfill(response=real, json={**real.json(), "trailer_key": trailer})
        page.wait_for_function(_BUTTONS_CAME, timeout=5_000)
        after = page.evaluate(_BUTTONS_FOOT_AT_REST)

        assert abs(after - before) <= 1, (before, after)
    finally:
        context.close()


@pytest.mark.parametrize("trailer", [TRAILER, None])
def test_a_film_asked_for_ahead_keeps_room_for_a_trailer_only_if_it_has_one(
    browser: Any, watch_app: WatchApp, trailer: str | None
) -> None:
    context = capture.new_context(
        browser,
        watch_app.url,
        viewport="390",
        token=watch_app.token("bob"),
        reduced=True,
        clock=False,
    )

    def answer(route: Any) -> None:
        real = route.fetch()
        route.fulfill(response=real, json={**real.json(), "trailer_key": trailer})

    context.route("**/api/watch/title/*", answer)
    page = context.new_page()
    try:
        page.goto(f"{watch_app.url}/")
        page.wait_for_function("() => window.MMWatch && window.MMWatch.detail", timeout=10_000)
        page.evaluate("(ref) => window.MMWatch.detail.ahead(ref).promise", "movie-1021")
        # Its placeholders are drawn as it opens, before its reply is taken in.
        before = page.evaluate(
            f"(ref) => {{ window.MMWatch.detail.open(ref); return ({_BUTTONS_FOOT})(); }}",
            "movie-1021",
        )
        page.wait_for_function(_BUTTONS_CAME, timeout=5_000)
        after = page.evaluate(_BUTTONS_FOOT_AT_REST)

        assert (page.locator(".ttl__actions .ttl__trailer").count() == 1) == bool(trailer)
        assert abs(after - before) <= 1, (before, after)
    finally:
        context.close()
