"""Recommended's spotlight and its New marks, in Chromium and WebKit: a New mark never crowds a
card's download badge, the spotlight's Download follows a download begun on the title's page, and
its New chip reads clearly over the picture."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_PICKS = "/?all=recommended"

# The grid's cards that show New, by title (the spotlight's pick is not among them).
_NEW_TITLES = """() => [...document.querySelectorAll('.watch-grid .watch-card__poster:has(.rec-new)')]
  .map((p) => p.closest('a').querySelector('.watch-card__title').textContent)"""

# The boxes of a card's New mark and its download badge, null for one not drawn.
_BADGES = """(title) => {
  const box = (n) => {
    if (!n || !n.getClientRects().length) return null;
    const r = n.getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
  };
  const card = [...document.querySelectorAll('.watch-grid a[data-title-ref]')]
    .find((a) => a.querySelector('.watch-card__title')?.textContent === title);
  const poster = card.querySelector('.watch-card__poster');
  return { state: box(poster.querySelector('.watch-badge--state')),
    fresh: box(poster.querySelector('.rec-new')) };
}"""

# The spotlight's New chip: its colour and the colour under it, as the browser computed them.
_CHIP = """() => {
  const s = getComputedStyle(document.querySelector('.rec-spot__kicker > .rec-new'));
  return { color: s.color, background: s.backgroundColor };
}"""


def _channels(css: str) -> tuple[float, float, float, float]:
    """(r, g, b, alpha) of a computed colour, 0-1, from rgb()/rgba() or color(srgb ...)."""
    inner = css[css.index("(") + 1 : css.rindex(")")].replace("/", " ").replace(",", " ")
    parts = inner.split()
    if parts[0] == "srgb":
        values = [float(p) for p in parts[1:]]
    else:
        values = [float(p) / 255 for p in parts[:3]] + [float(p) for p in parts[3:]]
    return values[0], values[1], values[2], values[3] if len(values) > 3 else 1.0


def _luminance(rgb: tuple[float, float, float]) -> float:
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _open(browser: Any, app: WatchApp, viewport: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    page.goto(f"{app.url}{_PICKS}")
    page.wait_for_selector(".rec-spot .rec-spot__get:not(.is-waiting)")
    return page


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768"])
def test_a_new_pick_now_downloaded_shows_its_download_badge_clear_of_new(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        title = page.evaluate(_NEW_TITLES)[0]
        # Ready: the badge that reaches furthest across a phone's narrow poster.
        watch_state.download(title, "ready")
        page.reload()
        page.wait_for_selector(".rec-spot .rec-spot__get:not(.is-waiting)")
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


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_the_spotlight_s_download_follows_a_download_begun_on_its_title_s_page(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        get = page.locator(".rec-spot__get")
        assert get.inner_text().strip() == "Download"

        page.click(".rec-spot__more")
        page.locator(".ttl button:has-text('Download')").first.click()
        page.wait_for_selector(".ui-toast")
        page.keyboard.press("Escape")

        page.wait_for_function(
            "() => document.querySelector('.rec-spot__get').textContent.trim() === 'Queued'"
        )
        assert get.get_attribute("aria-disabled") == "true"
        posts: list[str] = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        get.click(force=True)
        page.wait_for_timeout(300)
        assert posts == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768", "1920"])
def test_the_spotlight_s_new_chip_reads_at_aa_whatever_picture_is_behind_it(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        chip = page.evaluate(_CHIP)

        *ink, ink_alpha = _channels(chip["color"])
        *fill, fill_alpha = _channels(chip["background"])
        # A see-through fill takes on the picture's colours, which no contrast can be sure of.
        assert fill_alpha == 1 and ink_alpha == 1, chip
        light, dark = sorted((_luminance(tuple(ink)), _luminance(tuple(fill))), reverse=True)
        assert (light + 0.05) / (dark + 0.05) >= 4.5, chip
    finally:
        capture.close(page)


# The grid's cards by title, the spotlight's apart, and whether the page is wider than the window.
_POOL = """() => ({
  cards: [...document.querySelectorAll('.watch-grid a[data-title-ref] .watch-card__title')]
    .map((t) => t.textContent),
  spot: document.querySelector('.rec-spot') !== null,
  wide: document.documentElement.scrollWidth > document.documentElement.clientWidth,
})"""


@pytest.mark.parametrize("watch_state", ["picks_pool"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_grid_lists_every_pick_once_the_latest_first_and_her_oldest_last(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        capture.settle(page)
        shown = page.evaluate(_POOL)

        # Her 44 own, one of them in the spotlight, and the three shared, with no dates between.
        assert shown["spot"] and len(shown["cards"]) == 43 + 3
        assert len(set(shown["cards"])) == len(shown["cards"])
        assert page.locator(".watch-all .grid-group").count() == 0
        # Her four oldest are past the latest's pool of 40, so they come last.
        oldest = {"The Silver Winter", "The Late Winter", "The Broken Winter", "The Golden Winter"}
        assert set(shown["cards"][-4:]) == oldest
        assert not shown["wide"]
    finally:
        capture.close(page)
