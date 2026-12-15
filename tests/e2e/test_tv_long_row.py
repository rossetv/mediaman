"""/tv on a season of thousands of episodes, in Chromium and WebKit: what a press along the row
changes is a few dozen cards, whatever the row's length, and the row still reads as one."""

from __future__ import annotations

import pytest

from tests.e2e import test_tv
from tests.e2e.test_tv import _EPISODE, HUGE, _home, _swell

# The stand-in app with its made-up library, and a TV paired on it, as test_tv.py makes them.
watch_app = test_tv.watch_app
evicted_tv = test_tv.evicted_tv

pytestmark = pytest.mark.e2e

# Cards drawn either side of the focus (title.js NEAR), and the first two and the last, which keep
# their places measured.
DRAWN = 2 * 30 + 1 + 3

# What a press costs the browser, read off the page: how many cards are laid out, how many children
# the element that slides has (WebKit styles each of them afresh when it moves), and the places of
# the focused card and the last, as a step from card to card would put them.
_LAID_OUT = """() => {
  const track = document.querySelector('.is-eps .tvt-track'), cards = [...track.children];
  const at = cards.indexOf(TV.focus.current()), last = cards[cards.length - 1];
  const step = cards[1].offsetLeft - cards[0].offsetLeft;
  let mover = track;
  while (mover && !(mover.style.transform || '').includes('translateX')) mover = mover.parentElement;
  return {
    laidOut: cards.filter((c) => getComputedStyle(c).display !== 'none').length,
    moverChildren: mover ? mover.children.length : -1,
    focused: [cards[at].offsetLeft, at * step],
    last: [last.offsetLeft, (cards.length - 1) * step],
    drawn: cards.filter((c) => getComputedStyle(c).visibility === 'visible').length,
  };
}"""


def _season(tv) -> None:
    found = tv.page.context.request.get(
        f"{tv.server.url}/api/tv/device/app/search?q=long", headers={"X-TV-Token": tv.token}
    ).json()
    ref = next(r["ref"] for r in found["library"] if r["title"] == "The Long Coast")
    tv.page.route("**/api/tv/device/app/title/**", _swell)
    _home(tv)
    tv.page.evaluate(f"() => TV.screen.push('title', {{ ref: {ref!r}, title: 'The Long Coast' }})")
    tv.page.wait_for_selector(
        f".is-eps .tvt-card:nth-child({HUGE})", state="attached", timeout=30000
    )
    tv.focus_shown()
    while tv.page.evaluate(_EPISODE) != 1:
        tv.press("ArrowDown")


def test_a_press_along_a_season_of_thousands_lays_out_only_the_cards_near_the_focus(evicted_tv):
    tv = evicted_tv
    _season(tv)
    for _ in range(45):
        tv.press("ArrowRight")
    seen = tv.page.evaluate(_LAID_OUT)
    assert tv.page.evaluate(_EPISODE) == 46
    assert seen["laidOut"] <= DRAWN, seen
    assert seen["moverChildren"] == 1, seen
    # The cards taken out of the layout leave their room: those still in it stand where they did.
    assert seen["focused"][0] == seen["focused"][1] and seen["last"][0] == seen["last"][1], seen
    assert seen["drawn"] == DRAWN - 3, seen


def test_a_card_taken_away_or_hidden_beside_the_focus_is_not_landed_on(evicted_tv):
    tv = evicted_tv
    _season(tv)
    tv.press("ArrowRight")
    tv.page.evaluate(
        """() => {
          const at = TV.focus.current();
          at.nextElementSibling.remove();
          at.nextElementSibling.setAttribute('hidden', '');
        }"""
    )
    tv.press("ArrowRight")
    # Episode 2 had the focus; 3 went and 4 is hidden, so the press lands on 5.
    cap = "() => TV.focus.current().querySelector('.tvt-cap').textContent"
    assert tv.page.evaluate(cap) == "Episode 5"
