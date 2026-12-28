"""A title opened from its own address, then closed, in Chromium and WebKit at a phone's, a
tablet's and a laptop's width: the focus lands where the person is, on the page's top or a card
on the screen, never on a card far down the page nor on nothing."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# How far below the screen the lowest of the cards leading to *href* stands.
_BELOW = """(href) => Math.max(...[...document.querySelectorAll('a[data-title-ref][href="' + href + '"]')]
  .filter((a) => a.getClientRects().length).map((a) => a.getBoundingClientRect().top - innerHeight))"""

# What has the focus: whether it is the main landmark or nothing, and whether it is on the screen.
_FOCUS = """() => {
  const el = document.activeElement;
  const r = el.getBoundingClientRect();
  return { main: el.id === 'main-content', body: el === document.body,
    seen: r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth,
    what: el.tagName + (el.className ? '.' + el.className : ''), scrollY: scrollY };
}"""


@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
# Each title's home card: its address, and the ref it carries.
@pytest.mark.parametrize(
    ("href", "ref"),
    [
        ("/show/salt-marsh-detectives-3005", "tmdb-tv-17005"),
        ("/movie/the-blue-hour-2019-1008", "tmdb-movie-5008"),
    ],
)
def test_closing_a_title_opened_from_its_address_leaves_the_focus_on_the_screen(
    browser: Any, watch_app: WatchApp, viewport: str, href: str, ref: str
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    try:
        page = context.new_page()
        card = f'a[data-title-ref="{ref}"][href="{href}"]'
        page.goto(f"{watch_app.url}/")
        page.wait_for_selector(card)
        # Else this would not test a card off the screen.
        assert page.evaluate(_BELOW, href) > 0

        # The address that names the title by the card's own ref: only then is the card its card.
        own = f"{href.rsplit('-', 1)[0]}-tmdb{ref.rsplit('-', 1)[1]}"
        page.goto(f"{watch_app.url}{own}")
        page.wait_for_function(
            "() => !document.getElementById('ttl').hidden"
            " && document.activeElement === document.getElementById('ttl-title')"
        )
        # The home's grid arrives by itself: without the card there is nothing to stray to.
        page.wait_for_selector(card, state="attached")
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('ttl').hidden")

        focus = page.evaluate(_FOCUS)
        assert not focus["body"], focus
        assert focus["main"] or focus["seen"], focus
        assert focus["scrollY"] == 0, focus
    finally:
        context.close()


# The ref of the page's first shown card none of whose title's cards is on the screen, and how
# far off the screen it is: above it, or past the side of a row scrolled sideways.
_AWAY = """() => {
  const seen = (n) => { const r = n.getBoundingClientRect();
    return r.width > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth; };
  const ref = (n) => n.getAttribute('data-title-ref');
  const away = [...document.querySelectorAll('.watch-card__link[data-title-ref]')].find((a) =>
    a.getBoundingClientRect().width > 0
    && ![...document.querySelectorAll('[data-title-ref="' + ref(a) + '"]')].some(seen));
  const r = away && away.getBoundingClientRect();
  return away && { ref: ref(away), off: Math.max(-r.bottom, r.top - innerHeight, -r.right, r.left - innerWidth) };
}"""


@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
def test_closing_a_title_whose_card_is_scrolled_away_leaves_the_focus_on_a_card_on_the_screen(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_app.url, viewport=viewport, token=watch_app.token("amy"), clock=False
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_app.url}/")
        # Its rows fill in as they come on the screen, which changes how far it can be scrolled.
        capture.settle(page)
        page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")
        capture.settle(page)
        page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")
        at = page.evaluate(_AWAY)
        assert at["off"] >= 0, at  # else this would not test a card off the screen

        page.evaluate("(ref) => { location.hash = 'title=' + ref; }", at["ref"])
        page.wait_for_function(
            "() => !document.getElementById('ttl').hidden"
            " && document.activeElement === document.getElementById('ttl-title')"
        )
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.getElementById('ttl').hidden")

        focus = page.evaluate(_FOCUS)
        assert focus["seen"] and focus["what"].startswith("A.watch-card__link"), focus
    finally:
        context.close()
