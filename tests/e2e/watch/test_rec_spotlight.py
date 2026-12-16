"""Recommended's top picks and their New marks, in Chromium and WebKit: a New mark never crowds a
card's download badge, the hero's Download follows a download begun on the title's page, its New
chip reads clearly over the picture, and the hero of five fits the screen and turns in place."""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_PICKS = "/?all=recommended"

# The grid's cards that show New, by title (the hero's picks are not among them).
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

# The hero's New chip: its colour and the colour under it, as the browser computed them.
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


_SHOWN = ".rec-spot .is-on.rec-spot__slide"


def _open(browser: Any, app: WatchApp, viewport: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    page.goto(f"{app.url}{_PICKS}")
    page.wait_for_selector(f"{_SHOWN} .rec-spot__get:not(.is-waiting)")
    return page


def _still(page: Any) -> None:
    """Pause the hero, so the pick shown stays while a test works with it."""
    page.click(".rec-spot__pause")
    # The first click: the press holds the hero, which must not lose the click that follows.
    assert page.get_attribute(".rec-spot__pause", "aria-label") == "Play the top picks"
    assert "is-running" not in (page.get_attribute(".rec-spot", "class") or "")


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
        page.wait_for_selector(f"{_SHOWN} .rec-spot__get:not(.is-waiting)")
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
        _still(page)
        get = page.locator(f"{_SHOWN} .rec-spot__get")
        assert get.inner_text().strip() == "Download"

        page.click(f"{_SHOWN} .rec-spot__more")
        page.locator(".ttl button:has-text('Download')").first.click()
        page.wait_for_selector(".ui-toast")
        page.keyboard.press("Escape")

        page.wait_for_function(
            "(s) => document.querySelector(s + ' .rec-spot__get').textContent.trim() === 'Queued'",
            arg=_SHOWN,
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


# The grid's cards by title, the hero's apart, and whether the page is wider than the window.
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

        # Her 44 own, five of them in the hero, and the three shared, with no dates between.
        assert shown["spot"] and len(shown["cards"]) == 39 + 3
        assert len(set(shown["cards"])) == len(shown["cards"])
        assert page.locator(".watch-all .grid-group").count() == 0
        # Her four oldest are past the latest's pool of 40, so they come last.
        oldest = {"The Silver Winter", "The Late Winter", "The Broken Winter", "The Golden Winter"}
        assert set(shown["cards"][-4:]) == oldest
        assert not shown["wide"]
    finally:
        capture.close(page)


# The hero's boxes: its own, the strip's tabs, the actions of the pick shown, the grid's first
# card, and whether the page is wider than the window.
_HERO = """() => {
  const box = (n) => { const r = n.getBoundingClientRect(); return { top: r.top + scrollY, bottom: r.bottom + scrollY, left: r.left, right: r.right, width: r.width, height: r.height }; };
  const shown = document.querySelector('.rec-spot .is-on.rec-spot__slide');
  return {
    hero: box(document.querySelector('.rec-spot')),
    tabs: [...document.querySelectorAll('.rec-spot__tab')].map(box),
    selected: [...document.querySelectorAll('.rec-spot__tab')].findIndex((t) => t.getAttribute('aria-selected') === 'true'),
    title: shown.querySelector('.rec-spot__title').textContent,
    actions: [...shown.querySelectorAll('.rec-spot__actions > *')].map(box),
    card: box(document.querySelector('.watch-grid .watch-card')),
    wide: document.documentElement.scrollWidth > document.documentElement.clientWidth,
  };
}"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_hero_of_five_fits_the_screen_and_turns_to_a_pick_without_moving_the_page(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        capture.settle(page)
        first = page.evaluate(_HERO)

        assert len(first["tabs"]) == 5 and first["selected"] == 0
        assert all(t["height"] >= 44 and t["width"] >= 44 for t in first["tabs"])
        # The pick's actions stand on one line, and the strip under them is on the first screen.
        assert len({round(a["top"]) for a in first["actions"]}) == 1
        assert first["tabs"][0]["bottom"] <= capture.VIEWPORTS[viewport][1]
        assert not first["wide"]

        page.click(".rec-spot__tab >> nth=2")
        page.wait_for_function(
            "() => getComputedStyle(document.querySelector('.rec-spot .is-on.rec-spot__slide')).opacity === '1'"
        )
        third = page.evaluate(_HERO)

        assert third["selected"] == 2 and third["title"] != first["title"]
        assert third["hero"]["height"] == first["hero"]["height"]
        assert third["card"]["top"] == first["card"]["top"]
        assert page.get_attribute(".rec-spot__slides", "aria-live") == "polite"
    finally:
        capture.close(page)


def _white(page: Any) -> None:
    """Every picture the page asks for is plain white: the brightest a backdrop can be."""
    out = io.BytesIO()
    Image.new("RGB", (64, 36), "white").save(out, "PNG")
    body = out.getvalue()
    page.route("**/api/watch/img/**", lambda r: r.fulfill(body=body, content_type="image/png"))


# The boxes of the words of the pick shown, with their colours, and its grey buttons' colours.
_WORDS = """() => {
  const shown = document.querySelector('.rec-spot .is-on.rec-spot__slide');
  const box = (n) => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const words = ['.rec-spot__title', '.rec-spot__facts > span', '.rec-spot__reason']
    .map((s) => shown.querySelector(s)).filter(Boolean)
    .map((n) => ({ box: box(n), color: getComputedStyle(n).color }));
  const buttons = [...shown.querySelectorAll('.watch-btn--grey')].map((b) => {
    const s = getComputedStyle(b);
    return { color: s.color, background: s.backgroundColor };
  });
  return { words, buttons };
}"""


def _contrast(a: float, b: float) -> float:
    light, dark = max(a, b), min(a, b)
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("width", [1024, 1280])
def test_the_hero_s_words_and_grey_buttons_read_at_aa_over_a_white_picture(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    page = context.new_page()
    try:
        page.set_viewport_size({"width": width, "height": 768 if width == 1024 else 900})
        _white(page)
        page.goto(f"{watch_state.url}{_PICKS}")
        page.wait_for_selector(f"{_SHOWN} .rec-spot__get:not(.is-waiting)")
        _still(page)
        page.mouse.move(2, 2)
        capture.settle(page)
        found = page.evaluate(_WORDS)

        # What is under the words, with the words themselves taken away.
        page.evaluate("() => { document.querySelector('.rec-spot__slides').style.opacity = '0'; }")
        shot = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
        for word in found["words"]:
            left, top, right, bottom = (round(v) for v in word["box"])
            under = shot.crop((left, top, right, bottom)).getextrema()
            brightest = tuple(high / 255 for _low, high in under)
            *ink, alpha = _channels(word["color"])
            drawn = tuple(alpha * i + (1 - alpha) * b for i, b in zip(ink, brightest, strict=True))
            ratio = _contrast(_luminance(drawn), _luminance(brightest))
            assert ratio >= 4.5, (word, brightest, round(ratio, 2))
        # The grey buttons are solid, so what is under them never shows through.
        for button in found["buttons"]:
            *ink, _ = _channels(button["color"])
            *fill, fill_alpha = _channels(button["background"])
            assert fill_alpha == 1, button
            assert _contrast(_luminance(tuple(ink)), _luminance(tuple(fill))) >= 4.5, button
    finally:
        capture.close(page)


# Each name in the strip: whether it shows in full, and the box of the picture beside it.
_STRIP = """() => [...document.querySelectorAll('.rec-spot__tab')].map((t) => {
  const name = t.querySelector('.rec-spot__name');
  const thumb = t.querySelector('.rec-spot__thumb').getBoundingClientRect();
  const img = t.querySelector('.rec-spot__thumb img');
  return { shown: name.getClientRects().length > 0 && getComputedStyle(name).clipPath === 'none',
    cut: name.scrollWidth > name.clientWidth + 1 || name.scrollHeight > name.clientHeight + 1,
    width: thumb.width, height: thumb.height, src: img.currentSrc };
})"""


# Long titles, as real picks have, in place of the first two names of the strip.
_LONG_NAMES = """() => {
  const names = document.querySelectorAll('.rec-spot__name');
  names[0].textContent = 'The Lord of the Rings: The Return of the King';
  names[1].textContent = 'Everything Everywhere All at Once';
}"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_each_name_in_the_strip_reads_in_full_however_long_at_any_width(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "768")
    try:
        page.evaluate(_LONG_NAMES)
        for width, height in ((600, 900), (768, 1024), (1024, 768), (1200, 800), (1280, 800)):
            page.set_viewport_size({"width": width, "height": height})
            capture.settle(page)
            tabs = page.evaluate(_STRIP)

            assert len(tabs) == 5 and all(t["shown"] for t in tabs), (width, tabs)
            assert not any(t["cut"] for t in tabs), (width, tabs)
    finally:
        capture.close(page)


# The posters of the picks shown large.
_POSTERS = """async () => {
  const picks = await (await fetch('/api/watch/recommended')).json();
  return picks.top_picks.map((ref) => picks.items.find((i) => i.pick_ref === ref).poster_url);
}"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
def test_on_a_phone_the_strip_shows_each_title_s_poster(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        capture.settle(page)
        tabs = page.evaluate(_STRIP)

        # Tall, as a poster is, and the poster's own picture, which carries the title.
        assert all(t["height"] > t["width"] * 1.4 for t in tabs), tabs
        posters = page.evaluate(_POSTERS)
        # The picks come in an order of their own on each load: each poster once, in any order.
        assert sorted(t["src"].removeprefix(watch_state.url) for t in tabs) == sorted(posters)
    finally:
        capture.close(page)


# The room held for the hero while it is on its way, against the hero that came.
_ROOM = """() => {
  const room = document.querySelector('.rec-spot-room');
  const held = room.parentNode.insertBefore(document.createElement('div'), room);
  held.className = 'rec-spot-room is-waiting';
  const out = { held: held.getBoundingClientRect().height, came: room.getBoundingClientRect().height };
  held.remove();
  return out;
}"""


@pytest.mark.parametrize("watch_state", ["picks"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
def test_the_room_held_for_the_hero_is_the_room_it_takes(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        capture.settle(page)
        room = page.evaluate(_ROOM)

        # The grid under it does not jump as it comes.
        assert abs(room["held"] - room["came"]) <= 4, room
    finally:
        capture.close(page)
