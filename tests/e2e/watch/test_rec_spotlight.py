"""Recommended's top picks, in Chromium and WebKit: one row of large ranked cards, as many as fit
the window and never wider, a card that grows into its preview when pointed at or reached by the
keyboard, a tap that opens the title on a phone, the grid of the rest under it, and a New mark
that never crowds a card's download badge."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_PICKS = "/?all=recommended"

# The grid's cards that show New, by title.
_NEW_TITLES = """() => [...document.querySelectorAll('#watch-all .watch-grid .watch-card__poster:has(.rec-new)')]
  .map((p) => p.closest('a').querySelector('.watch-card__title').textContent)"""

# The boxes of a card's New mark and its download badge, null for one not drawn.
_BADGES = """(title) => {
  const box = (n) => {
    if (!n || !n.getClientRects().length) return null;
    const r = n.getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
  };
  const card = [...document.querySelectorAll('#watch-all .watch-grid a[data-title-ref]')]
    .find((a) => a.querySelector('.watch-card__title')?.textContent === title);
  const poster = card.querySelector('.watch-card__poster');
  return { state: box(poster.querySelector('.watch-badge--state')),
    fresh: box(poster.querySelector('.rec-new')) };
}"""

# The top row: its cards' boxes and refs, whether it or the page scrolls sideways, and the
# refs of the grid's own cards still shown.
_ROW = """() => {
  const scroller = document.querySelector('.rec-top .watch-row__scroll');
  const cards = [...scroller.querySelectorAll('.rec-top__card')];
  return {
    tops: cards.map((c) => Math.round(c.getBoundingClientRect().top)),
    rights: cards.map((c) => c.getBoundingClientRect().right),
    edge: scroller.getBoundingClientRect().right,
    lefts: cards.map((c) => c.getBoundingClientRect().left),
    ...(() => {
      // The box the grid lays its cards out in.
      const grid = [...document.querySelectorAll('.watch-grid > .watch-card')]
        .find((c) => c.getClientRects().length).parentNode;
      const box = grid.getBoundingClientRect();
      const style = getComputedStyle(grid);
      return { gridLeft: box.left + parseFloat(style.paddingLeft),
        gridRight: box.right - parseFloat(style.paddingRight) };
    })(),
    refs: cards.map((c) => c.querySelector('[data-pick-ref]').getAttribute('data-pick-ref')),
    scrolls: scroller.scrollWidth > scroller.clientWidth,
    wide: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    grid: [...document.querySelectorAll('.watch-grid > .watch-card')]
      .filter((c) => c.getClientRects().length)
      .map((c) => c.querySelector('[data-pick-ref]').getAttribute('data-pick-ref')),
  };
}"""


def _open(browser: Any, app: WatchApp, viewport: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    page.goto(f"{app.url}{_PICKS}")
    page.wait_for_selector(".rec-top .rec-top__card")
    capture.settle(page)
    return page


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("width", [390, 1024, 1280, 1440, 1920])
def test_the_top_row_holds_as_many_as_fit_on_one_line_and_the_grid_the_rest(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    page = _open(
        browser, watch_state, "390" if width < 600 else "1920" if width == 1920 else "1280"
    )
    try:
        if width not in (390, 1280, 1920):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_function("(w) => document.documentElement.clientWidth <= w", arg=width)
            capture.settle(page)
        row = page.evaluate(_ROW)

        assert len(row["refs"]) >= 2
        assert len(set(row["tops"])) == 1, row["tops"]
        assert max(row["rights"]) <= row["edge"] + 0.5
        # The cards share the width: the row starts and ends where the grid under it does.
        assert abs(min(row["lefts"]) - row["gridLeft"]) <= 1, row
        assert abs(max(row["rights"]) - row["gridRight"]) <= 1, row
        assert not row["scrolls"] and not row["wide"]
        # Each pick once: in the row or in the grid under it.
        assert not set(row["refs"]) & set(row["grid"])
        assert page.locator(".rec-top__more-title").inner_text() == "More picks"
    finally:
        capture.close(page)


# Keeps how many cards the top row held in each frame as it was painted, and the layout shifts
# the page has made, summed as Chromium scores them (WebKit scores none). A frame is read where
# resize observers are told, after its callbacks and layout and before it is painted: a timer set
# in the frame can run once an answer has since put cards on the page that no frame has shown.
_PAINTED = """(() => {
  window.__counts = new Set();
  window.__shifts = 0;
  if (PerformanceObserver.supportedEntryTypes.includes('layout-shift')) {
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) if (!e.hadRecentInput) window.__shifts += e.value;
    }).observe({ type: 'layout-shift', buffered: true });
  }
  addEventListener('DOMContentLoaded', () => {
    // Its width changes every frame, so the observer is told of every frame.
    const beat = document.body.appendChild(document.createElement('div'));
    beat.style.position = 'absolute';
    new ResizeObserver(() => {
      const cards = document.querySelectorAll('.rec-top__card').length;
      if (cards) window.__counts.add(cards);
    }).observe(beat);
    let turns = 0;
    const turn = () => {
      beat.style.width = (++turns % 2 + 1) + 'px';
      requestAnimationFrame(turn);
    };
    turn();
  });
})()"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("width", [768, 1440])
def test_the_top_row_is_never_painted_with_more_cards_than_fit(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    # The browser's own clock, whose frames are the ones painted.
    context = capture.new_context(
        browser, watch_state.url, token=watch_state.token("amy"), clock=False
    )
    page = context.new_page()
    try:
        page.set_viewport_size({"width": width, "height": 900})
        page.add_init_script(_PAINTED)
        page.goto(f"{watch_state.url}{_PICKS}")
        page.wait_for_selector(".rec-top .rec-top__card")
        capture.settle(page)

        assert page.evaluate("[...window.__counts]") == [page.locator(".rec-top__card").count()]
        assert page.evaluate("window.__shifts") < 0.02
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_a_narrower_window_takes_cards_out_of_the_row_and_gives_them_to_the_grid(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1920")
    try:
        wide = page.evaluate(_ROW)
        page.set_viewport_size({"width": 1024, "height": 768})
        page.wait_for_function(
            "(n) => document.querySelectorAll('.rec-top__card').length < n", arg=len(wide["refs"])
        )
        narrow = page.evaluate(_ROW)

        gone = wide["refs"][len(narrow["refs"]) :]
        assert narrow["refs"] == wide["refs"][: len(narrow["refs"])]
        assert set(gone) <= set(narrow["grid"])
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_a_card_pointed_at_grows_into_its_preview_with_why_and_what_can_be_done(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        card = page.locator(".rec-top__card").nth(1)
        name = card.locator(".watch-card__title").inner_text()
        card.hover()
        page.wait_for_selector(".rec-peek.is-open")
        peek = page.locator(".rec-peek.is-open")

        assert peek.locator(".rec-peek__title").inner_text() == name
        assert peek.locator(".rec-peek__why").inner_text()
        assert peek.locator(".rec-peek__acts .rec-spot__get").count() == 1
        assert peek.locator(".rec-peek__acts .rec-spot__more").count() == 1
        assert peek.locator(".rec-peek__foot .rate__b").count() == 4
        # Fully opaque: nothing of the card under it shows through.
        assert peek.evaluate("e => getComputedStyle(e).backgroundColor").startswith("rgb(")

        page.mouse.move(5, 5)
        page.wait_for_function("() => !document.querySelector('.rec-peek.is-open')")
    finally:
        capture.close(page)


# Every preview open on the page: the row's own, and the one any card on Watch grows into.
_PREVIEWS = """() => document.querySelectorAll('.rec-peek.is-open, .pv.is-open').length"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_a_card_of_the_row_rested_on_opens_its_own_preview_and_no_other(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        poster = page.locator(".rec-top__card").nth(1).locator(".watch-card__poster")
        box = poster.bounding_box()
        # A mouse that moves on the picture and comes to rest, as a person's does.
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.move(box["x"] + box["width"] / 2 + 6, box["y"] + box["height"] / 2 + 4)
        page.wait_for_selector(".rec-peek.is-open")
        # Past the time the other preview takes to open under a resting mouse.
        page.wait_for_timeout(1500)

        assert page.evaluate(_PREVIEWS) == 1
        assert page.locator(".rec-peek.is-open").count() == 1
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_the_keyboard_moves_along_the_row_down_into_a_preview_and_back(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        page.keyboard.press("Shift")
        page.focus(".rec-top__card >> nth=0 >> .watch-card__link")
        page.keyboard.press("ArrowRight")
        second = page.locator(".rec-top__card").nth(1).locator(".watch-card__link")
        page.wait_for_function("(a) => document.activeElement === a", arg=second.element_handle())
        page.wait_for_selector(".rec-peek.is-open")

        page.keyboard.press("ArrowDown")
        assert page.evaluate("() => document.activeElement.closest('.rec-peek') !== null")
        page.keyboard.press("Escape")

        assert page.evaluate("(a) => document.activeElement === a", second.element_handle())
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_on_a_phone_a_tap_opens_the_title_and_no_preview_grows(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        card = page.locator(".rec-top__card").first
        title = card.locator(".watch-card__title").inner_text()
        card.tap()
        page.wait_for_selector(".ttl", state="visible")

        assert page.locator(".rec-peek.is-open").count() == 0
        # The address names the title, not what a screen reader is told of the card;
        # a film's address carries its year after the name.
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        path = urlsplit(page.url).path
        assert re.match(rf"/(show/{slug}|movie/{slug}(-\d{{4}})?)-pick\d+$", path), page.url
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768"])
def test_a_new_pick_now_downloaded_shows_its_download_badge_clear_of_new(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        title = page.evaluate(_NEW_TITLES)[-1]
        # Ready: the badge that reaches furthest across a phone's narrow poster.
        watch_state.download(title, "ready")
        page.reload()
        page.wait_for_selector(".rec-top .rec-top__card")
        capture.settle(page)

        badges = page.evaluate(_BADGES, title)

        assert badges["state"] is not None, "the download badge is not shown"
        fresh, state = badges["fresh"], badges["state"]
        if fresh is not None:
            gap = max(
                state["left"] - fresh["right"],
                fresh["top"] - state["bottom"],
                state["top"] - fresh["bottom"],
            )
            assert gap >= 4, (fresh, state)
    finally:
        capture.close(page)


# The height of the room for the top row: held while the picks are on their way, or taken.
_ROOM = "() => document.querySelector('.rec-top-room').getBoundingClientRect().height"


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
# None: the titles as they are, one line each.
@pytest.mark.parametrize("title", [None, "The Lighthouse at the End of Winter"])
def test_the_room_held_for_the_top_row_is_the_room_it_takes(
    browser: Any, watch_state: WatchApp, viewport: str, title: str | None
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    waiting: list[Any] = []
    let_go: list[bool] = []

    def answer(route: Any) -> None:
        if title is None:
            route.continue_()
            return
        response = route.fetch()
        picks = response.json()
        for item in picks["items"]:
            item["title"] = title
        route.fulfill(response=response, json=picks)

    def hold(route: Any) -> None:
        if let_go:
            answer(route)
        else:
            waiting.append(route)

    page.route("**/api/watch/recommended*", hold)
    try:
        page.goto(f"{watch_state.url}{_PICKS}")
        page.wait_for_selector(".rec-top-room.is-waiting")
        page.wait_for_function(
            "() => document.querySelector('.rec-top-room').style.getPropertyValue('--top-card-w')"
        )
        held = page.evaluate(_ROOM)
        let_go.append(True)
        for route in waiting:
            answer(route)
        # The visit's answer asks for every pick, which now goes straight through.
        page.wait_for_selector(".rec-top .rec-top__card")
        capture.settle(page)
        came = page.evaluate(_ROOM)
        lines = page.locator(".rec-top__card .watch-card__title").first.evaluate(
            "(t) => Math.round(t.clientHeight / parseFloat(getComputedStyle(t).lineHeight))"
        )

        assert lines == (1 if title is None else 2)
        # The grid under it does not jump as it comes.
        assert abs(held - came) <= 4, (held, came)
    finally:
        capture.close(page)
