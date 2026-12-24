"""The top bar and what it opens, in real browsers, Chromium and WebKit: the panes under its right
edge, the phone sheets alike, the fade under it once the page has scrolled."""

from __future__ import annotations

import json
from itertools import pairwise
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import MANY, stand_in
from tests.e2e.watch.library import GB

pytestmark = pytest.mark.e2e

FILMS = (
    "Windward",
    "Sundial",
    "Tallow Hill",
    "Harbour Lights",
    "A Field in June",
    "Marrow",
    "The Understudy",
)

_RECT = """sel => {
  const r = document.querySelector(sel).getBoundingClientRect();
  return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
}"""
_STYLE = "([sel, prop]) => getComputedStyle(document.querySelector(sel))[prop]"


PHONES = {"402": (402, 874), "440": (440, 956)}


def _open(
    browser: Any,
    app: WatchApp,
    viewport: str,
    reduced: bool = False,
    path: str = "/",
) -> Any:
    if viewport in PHONES:
        width, height = PHONES[viewport]
        context = browser.new_context(
            viewport={"width": width, "height": height},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
            reduced_motion="reduce" if reduced else "no-preference",
        )
        context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    else:
        context = capture.new_context(
            browser, app.url, viewport=viewport, token=app.token("amy"), reduced=reduced
        )
    page = context.new_page()
    stand_in(page, MANY)
    page.goto(f"{app.url}{path}")
    capture.settle(page)
    return page


# Watches a sheet frame by frame from before it shuts until well after: on each frame once it has
# shut, what in it (itself, its parts and their drawn ::before and ::after) is still drawn. Read
# back with _DRAWN_AFTER once it is done.
_WATCH_SHUT = """wrap => {
  const sheet = document.querySelector(wrap);
  const drawn = [];
  const look = (el, alpha) => {
    const style = getComputedStyle(el);
    if (style.display === 'none') return;
    const a = alpha * parseFloat(style.opacity);
    for (const part of ['', '::before', '::after']) {
      const s = part ? getComputedStyle(el, part) : style;
      if (part && (s.content === 'none' || s.content === 'normal')) continue;
      const shown = (part ? a * parseFloat(s.opacity) : a) > 0 && s.visibility === 'visible';
      if (shown) drawn.push((el.className.baseVal ?? el.className) + part);
    }
    if (a > 0) for (const child of el.children) look(child, a);
  };
  window.__shut = { frames: [], done: false };
  let after = 0;
  const tick = () => {
    if (!sheet.matches('[open], .is-open')) {
      drawn.length = 0;
      look(sheet, 1);
      window.__shut.frames.push(drawn.slice());
      after += 1;
    }
    if (after < 24) requestAnimationFrame(tick); else window.__shut.done = true;
  };
  requestAnimationFrame(tick);
}"""


def _drawn_after_shut(page: Any) -> list[list[str]]:
    """What _WATCH_SHUT saw drawn on each frame after the sheet shut, those that drew any."""
    page.wait_for_function("() => window.__shut.done", timeout=5000)
    return [f for f in page.evaluate("() => window.__shut.frames") if f]


def _open_you(page: Any) -> None:
    page.click(".profile-btn")
    page.wait_for_selector(".you.is-open")
    capture.settle(page)


def _open_downloads(page: Any) -> None:
    page.click(".dl-chip")
    page.wait_for_selector(".dlp.is-open .la")
    capture.settle(page)


@pytest.mark.parametrize("viewport", ["768", "1280", "1920"])
def test_top_bar_the_pane_and_the_downloads_panel_end_where_the_bar_ends(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        bar = page.evaluate(_RECT, ".nav-end")["right"]
        _open_downloads(page)
        downloads = page.evaluate(_RECT, ".dlp .you__panel")["right"]
        page.keyboard.press("Escape")
        capture.settle(page)
        _open_you(page)
        you = page.evaluate(_RECT, ".you__panel")["right"]
        assert abs(downloads - bar) < 0.5
        assert abs(you - bar) < 0.5
        # One family of panels: the same corners.
        assert page.evaluate(_STYLE, [".you__panel", "borderTopLeftRadius"]) == "20px"
        page.evaluate("() => document.querySelector('.you__close').click()")
        capture.settle(page)
        _open_downloads(page)
        assert page.evaluate(_STYLE, [".dlp .you__panel", "borderTopLeftRadius"]) == "20px"
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["768", "1280", "1920"])
def test_top_bar_the_storage_panel_ends_where_the_bar_ends(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        bar = page.evaluate(_RECT, ".nav-end")["right"]
        page.click(".space-meter")
        page.wait_for_selector(".space.is-open .space-cat")
        capture.settle(page)
        panel = page.evaluate(_RECT, ".space__panel")
        assert abs(panel["right"] - bar) < 0.5
        # Never wider than the window leaves room for beside it.
        assert panel["left"] >= 12
        assert page.evaluate(_STYLE, [".space__panel", "borderTopLeftRadius"]) == "20px"
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "402", "440"])
def test_top_bar_the_phone_sheets_fill_the_width_and_sit_on_the_foot(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        width = page.evaluate("() => innerWidth")
        height = page.evaluate("() => innerHeight")
        _open_downloads(page)
        sheet = page.evaluate(_RECT, ".dlp .you__panel")
        corners = page.evaluate(_STYLE, [".dlp .you__panel", "borderTopLeftRadius"])
        bottom_corners = page.evaluate(_STYLE, [".dlp .you__panel", "borderBottomLeftRadius"])
        assert (sheet["left"], sheet["right"]) == (0, width)
        assert abs(sheet["bottom"] - height) < 0.5
        assert (corners, bottom_corners) == ("20px", "0px")
        page.click(".dlp .you__close")
        capture.settle(page)
        _open_you(page)
        pane = page.evaluate(_RECT, ".you__panel")
        assert (pane["left"], pane["right"]) == (sheet["left"], sheet["right"])
        assert abs(pane["bottom"] - sheet["bottom"]) < 0.5
        assert page.evaluate(_STYLE, [".you__panel", "borderTopLeftRadius"]) == corners
    finally:
        page.context.close()


@pytest.mark.parametrize("reduced", [False, True])
@pytest.mark.parametrize("viewport", ["768", "1280"])
def test_top_bar_fades_under_what_has_scrolled_and_is_gone_at_the_top(
    browser: Any, watch_state: WatchApp, viewport: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, viewport, reduced)
    try:

        def veil() -> tuple[str, float]:
            return page.evaluate(
                "() => { const s = getComputedStyle(document.querySelector('.nav-glass'), '::before');"
                " return [s.opacity, parseFloat(s.height)]; }"
            )

        opacity, _ = veil()
        assert opacity == "0"
        page.evaluate("() => window.scrollTo(0, 400)")
        page.wait_for_selector(".nav-glass.is-scrolled")
        capture.settle(page)
        opacity, tall = veil()
        bar = page.evaluate(_RECT, ".nav-glass")
        assert opacity == "1"
        # It runs on below the bar, so the page does not end in a hard line under the chips.
        assert tall > bar["bottom"] - bar["top"]
        if reduced:
            seconds = page.evaluate(
                "() => getComputedStyle(document.querySelector('.nav-glass'), '::before').transitionDuration"
            )
            assert float(seconds.removesuffix("s")) < 0.001
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_selector(".nav-glass:not(.is-scrolled)")
        capture.settle(page)
        assert veil()[0] == "0"
    finally:
        page.context.close()


@pytest.mark.frames
@pytest.mark.parametrize("reduced", [False, True])
def test_top_bar_downloads_sheet_has_a_handle_that_drags_it_shut_on_a_phone(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "390", reduced)
    try:
        _open_downloads(page)
        grab = page.locator(".dlp .you__grab")
        assert grab.is_visible()
        box = grab.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        handle_top = box["y"]
        # At the sheet's top, inside its 1px edge.
        assert abs(handle_top - page.evaluate(_RECT, ".dlp .you__panel")["top"]) <= 1
        # A nudge leaves it open, where it was.
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 12, steps=3)
        page.mouse.up()
        capture.settle(page)
        assert page.locator(".dlp.is-open").count() == 1
        assert abs(grab.bounding_box()["y"] - handle_top) < 1
        # Pulled well down, it follows the finger, then shuts and gives the focus back to the chip.
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 200, steps=8)
        assert grab.bounding_box()["y"] > handle_top + 150
        if reduced:
            page.evaluate(_WATCH_SHUT, ".dlp")
        page.mouse.up()
        if reduced:
            # Gone from where it was let go, on the first frame: never back at rest, nor fading.
            assert _drawn_after_shut(page) == []
            moving = page.evaluate(
                "() => document.querySelector('.dlp .you__panel').getAnimations()"
                ".filter(a => a.transitionProperty === 'transform').length"
            )
            assert moving == 0
        page.wait_for_selector(".dlp:not(.is-open)", state="attached")
        assert page.evaluate("() => document.activeElement.classList.contains('dl-chip')")
        # It opens again at rest, not where the drag left it.
        _open_downloads(page)
        assert abs(grab.bounding_box()["y"] - handle_top) < 1
        assert page.evaluate(_STYLE, [".dlp .you__panel", "opacity"]) == "1"
    finally:
        page.context.close()


@pytest.mark.frames
def test_top_bar_profile_sheet_dragged_shut_with_reduced_motion_is_gone_from_where_it_was_dropped(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390", reduced=True, path="/pair")
    try:
        page.click(".profile-btn")
        page.wait_for_selector(".profile-menu[open]")
        capture.settle(page)
        rest_top = page.evaluate(_RECT, ".profile-panel")["top"]
        box = page.locator(".profile-panel > .profile-handle").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 200, steps=8)
        assert page.evaluate(_RECT, ".profile-panel")["top"] > rest_top + 150
        page.evaluate(_WATCH_SHUT, ".profile-menu")
        page.mouse.up()
        # Gone on the first frame: no handle bar, close or icon left where it was dropped.
        assert _drawn_after_shut(page) == []
        page.wait_for_selector(".profile-menu:not([open])", state="attached")
        assert page.evaluate("() => document.activeElement.classList.contains('profile-btn')")
        page.click(".profile-btn")
        page.wait_for_selector(".profile-menu[open]")
        capture.settle(page)
        assert abs(page.evaluate(_RECT, ".profile-panel")["top"] - rest_top) < 1
        assert page.evaluate(_STYLE, [".profile-panel", "opacity"]) == "1"
    finally:
        page.context.close()


@pytest.mark.frames
@pytest.mark.parametrize("way", ["close", "dim", "escape"])
def test_top_bar_downloads_sheet_shut_with_reduced_motion_is_gone_at_once_and_lets_taps_through(
    browser: Any, watch_state: WatchApp, way: str
) -> None:
    page = _open(browser, watch_state, "390", reduced=True)
    try:
        _open_downloads(page)
        panel = page.evaluate(_RECT, ".dlp .you__panel")
        page.evaluate(_WATCH_SHUT, ".dlp")
        if way == "close":
            page.click(".dlp .you__close")
        elif way == "dim":
            page.wait_for_timeout(450)  # a person's next press
            page.touchscreen.tap(195, panel["top"] / 2)
        else:
            page.keyboard.press("Escape")
        page.wait_for_selector(".dlp:not(.is-open)", state="attached")
        assert page.evaluate("() => document.activeElement.classList.contains('dl-chip')")
        # A tap where the sheet stood, straight away, is the page's.
        page.evaluate(
            "() => document.addEventListener('pointerdown', e => { window.__tapped = e.target; },"
            " { capture: true, once: true })"
        )
        page.touchscreen.tap(195, (panel["top"] + panel["bottom"]) / 2)
        assert page.evaluate(
            "() => !!window.__tapped && !document.querySelector('.dlp').contains(window.__tapped)"
        )
        assert _drawn_after_shut(page) == []
    finally:
        page.context.close()


# Watches the bar's islands frame by frame, from before a phone sheet shuts until 12 frames after:
# on each frame, the fill each island on the page draws. Read back once window.__isles.done.
_WATCH_ISLANDS = """() => {
  const isles = [];
  for (const sel of ['.nav-end', '.nav-back', '.nav-noscript']) {
    const el = document.querySelector('.nav-glass ' + sel);
    if (el && getComputedStyle(el).display !== 'none') isles.push([el, null]);
  }
  for (const sel of ['.brand', '.watch-search']) {
    const el = document.querySelector('.nav-glass ' + sel);
    if (el) isles.push([el, '::before']);
  }
  const fills = () => isles.map(([el, part]) => getComputedStyle(el, part).backgroundColor);
  window.__isles = { count: isles.length, frames: [fills()], done: false };
  let after = 0;
  const tick = () => {
    window.__isles.frames.push(fills());
    if (!document.documentElement.classList.contains('has-nav-sheet')) after += 1;
    if (after < 12) requestAnimationFrame(tick); else window.__isles.done = true;
  };
  requestAnimationFrame(tick);
}"""

# Each phone sheet on a page with the way back: how it opens, what it is when open, its close
# button, its handle and its panel.
_SHEETS = {
    "profile": (
        ".profile-btn",
        ".profile-menu[open]",
        ".profile-close",
        ".profile-panel > .profile-handle",
        ".profile-panel",
    ),
    "downloads": (
        ".dl-chip",
        ".dlp.is-open",
        ".dlp .you__close",
        ".dlp .you__grab",
        ".dlp .you__panel",
    ),
}


def _shut_sheet(page: Any, sheet: str, way: str) -> None:
    """Shut the open *sheet* by *way*, with the islands watched from just before it goes."""
    _, _, close, handle, panel = _SHEETS[sheet]
    if way == "drag":
        box = page.locator(handle).bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 200, steps=8)
        page.evaluate(_WATCH_ISLANDS)
        page.mouse.up()
        return
    page.evaluate(_WATCH_ISLANDS)
    if way == "close":
        page.click(close)
    elif way == "outside":
        page.wait_for_timeout(450)  # a person's next press
        page.touchscreen.tap(195, page.evaluate(_RECT, panel)["top"] / 2)
    else:
        page.keyboard.press("Escape")


@pytest.mark.frames
@pytest.mark.parametrize(
    ("path", "sheet", "way"),
    [("/", "profile", "escape"), ("/", "downloads", "escape")]
    + [("/pair", s, w) for s in _SHEETS for w in ("close", "outside", "escape", "drag")],
)
def test_top_bar_islands_turn_back_to_glass_on_the_same_frame_with_reduced_motion(
    browser: Any, watch_state: WatchApp, path: str, sheet: str, way: str
) -> None:
    page = _open(browser, watch_state, "390", reduced=True, path=path)
    try:
        if path == "/" and sheet == "profile":
            _open_you(page)
        else:
            opener, shown = _SHEETS[sheet][:2]
            page.click(opener)
            page.wait_for_selector(shown)
            capture.settle(page)
        # A tap that comes too soon after the one that opened it is not taken as a close (nav.js).
        page.wait_for_timeout(600)
        _shut_sheet(page, sheet, way)
        page.wait_for_function("() => window.__isles.done", timeout=5000)
        isles = page.evaluate("() => window.__isles")
        assert isles["count"] >= 3
        frames = isles["frames"]
        assert [f for f in frames if len(set(f)) > 1] == []
        # It did go from solid back to glass while watched.
        assert frames[0] != frames[-1]
    finally:
        page.context.close()


_METER = """() => ({
  fit: ['is-snug', 'is-tight'].filter(c => document.querySelector('.wbar').classList.contains(c)),
  words: getComputedStyle(document.querySelector('.space-meter__free')).display !== 'none',
  island: Math.round(document.querySelector('.nav-end').getBoundingClientRect().width),
})"""


@pytest.mark.parametrize("reduced", [False, True])
@pytest.mark.parametrize("way", ["tab", "escape", "tap"])
def test_top_bar_meter_gets_its_words_back_once_a_phone_search_is_left(
    browser: Any, watch_state: WatchApp, way: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, "390", reduced)
    try:
        before = page.evaluate(_METER)
        assert before["words"] and "is-tight" not in before["fit"]
        page.tap(".watch-search__input")
        page.wait_for_selector(".watch-search.is-focus")
        capture.settle(page)
        if way == "tab":
            page.keyboard.press("Tab")
        elif way == "escape":
            page.keyboard.press("Escape")
        else:
            page.wait_for_timeout(450)  # a person's next press
            page.touchscreen.tap(8, 830)
        page.wait_for_selector(".watch-search:not(.is-focus, .is-open, .is-shutting)")
        capture.settle(page)
        page.wait_for_timeout(100)  # past the next frames, however few the browser draws
        assert page.evaluate(_METER) == before
    finally:
        page.context.close()


def test_top_bar_downloads_sheet_shut_by_turning_the_phone_gives_the_focus_back_to_the_pill(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _open_downloads(page)
        assert page.evaluate(
            "() => document.querySelector('.dlp').contains(document.activeElement)"
        )
        page.set_viewport_size({"width": 844, "height": 390})
        page.wait_for_selector(".dlp:not(.is-open)", state="attached")
        page.wait_for_function(
            "() => document.activeElement.classList.contains('dl-chip')", timeout=3000
        )
    finally:
        page.context.close()


_BAR = """() => Object.fromEntries(['.brand', '.space-meter', '.dl-chip', '.profile-btn'].map((sel) => {
  const r = document.querySelector('.nav-glass ' + sel).getBoundingClientRect();
  return [sel, [r.left, r.top, r.width, r.height]];
}))"""


@pytest.mark.parametrize("available", [5 * GB, 1200 * GB], ids=["5GB", "1.17TB"])
@pytest.mark.parametrize("width", [320, 390, 1440])
def test_top_bar_stands_still_as_the_storage_figures_come_and_downloads_opens_from_it(
    browser: Any, watch_state: WatchApp, width: int, available: int
) -> None:
    phone = width < 700
    context = browser.new_context(
        viewport={"width": width, "height": 900}, is_mobile=phone, has_touch=phone
    )
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    held: list[Any] = []
    context.route("**/api/dashboard/stats*", held.append)
    stand_in(context, MANY)
    page = context.new_page()
    try:
        with page.expect_request("**/api/dashboard/stats*"):
            page.goto(f"{watch_state.url}/")
        page.wait_for_selector(".wbar.is-fit")
        page.evaluate("() => document.fonts.ready")
        # The rows put in by hand reach the chip after the page is drawn.
        page.wait_for_selector(".dl-chip.is-on", state="attached")
        page.wait_for_function(
            "() => !document.querySelector('.dl-chip').getAnimations({subtree: true})"
            ".some((a) => a.playState === 'running')"
        )
        before = page.evaluate(_BAR)
        # Side by side in the bar, none over another or past its edge.
        ends = [(left, left + wide) for left, _, wide, _ in before.values()]
        assert all(a[1] <= b[0] + 0.5 for a, b in pairwise(ends)), before
        assert ends[0][0] >= 0 and ends[-1][1] <= width, before

        got = held[0].fetch()
        body = got.json()
        body["storage"]["available_bytes"] = available
        held[0].fulfill(response=got, body=json.dumps(body))
        page.wait_for_selector(".space-meter:not([aria-busy])")
        capture.settle(page)
        after = page.evaluate(_BAR)
        for part, place in before.items():
            assert after[part] == pytest.approx(place, abs=1), (part, before, after)

        _open_downloads(page)
        panel = page.evaluate(_RECT, ".dlp .you__panel")
        if phone:
            assert (panel["left"], panel["right"]) == (0, width)
        else:
            assert abs(panel["right"] - page.evaluate(_RECT, ".nav-end")["right"]) < 0.5
    finally:
        capture.close(page)


# The bar's parts from left to right, those drawn; whether the control's word and count are; and
# whether the meter's figure is all there, or null where it is not drawn.
_HELD = """() => {
  const drawn = (sel) => [...document.querySelectorAll('.nav-glass ' + sel)].filter((n) => n.offsetWidth);
  const free = drawn('.space-meter__free')[0];
  return {
    parts: ['.brand', '.watch-search', '.space-meter', '.dl-chip', '.profile-btn'].flatMap(drawn)
      .map((n) => { const r = n.getBoundingClientRect(); return [n.classList[0], r.left, r.right]; }),
    says: drawn('.dl-chip__say').length === 1,
    counts: drawn('.dl-chip__n').length === 1,
    whole: free ? free.scrollWidth <= free.clientWidth + 1 : null,
  };
}"""


def _mine(state: str) -> dict[str, Any]:
    return {
        "key": "movie-501",
        "tmdb_ref": "tmdb-movie-501",
        "kind": "movie",
        "title": "Salt Lamp",
        "href": "/movie/salt-lamp-501",
        "poster_url": "",
        "mine": True,
        "state": state,
    }


# The header control at rest, with its longest time and a two-figure count, just ready, and with
# all of it held: its look, and what the strip answers.
_STANDS: list[tuple[str, dict[str, Any]]] = [
    (".dl-chip:not(.has-say)", {}),
    (
        ".dl-chip.is-on",
        {"rows": [{**MANY[0], "left": 10}, *MANY[1:]], "items": [_mine("downloading")]},
    ),
    (".dl-chip.is-ready", {"items": [_mine("ready")]}),
    (".dl-chip.is-stopped", {"rows": MANY, "outage": "paused"}),
]


@pytest.mark.parametrize("person", ["amy", "bob"])
@pytest.mark.parametrize("width", [320, 360, 390, 430, 460])
def test_top_bar_on_a_phone_holds_the_control_the_meter_and_the_profile_button_whole(
    browser: Any, watch_state: WatchApp, width: int, person: str
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True
    )
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token(person), "url": watch_state.url}]
    )
    told: dict[str, Any] = {}

    def answer(route: Any) -> None:
        body = route.fetch().json()
        body.update(rows=told.get("rows", []), items=told.get("items", []), quiet=[], own=[])
        body["chip"]["outage"] = told.get("outage", "")
        route.fulfill(json=body)

    context.route("**/api/downloads/strip*", answer)
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        if person == "amy":
            page.wait_for_selector(".space-meter:not([aria-busy])")
        meters = []
        for look, says in _STANDS:
            told.clear()
            told.update(says)
            page.evaluate("() => MM.downloading.now()")
            page.wait_for_selector(look)
            held = page.evaluate(_HELD)
            parts = held["parts"]
            assert all(a[2] <= b[1] + 0.5 for a, b in pairwise(parts)), (look, parts)
            assert parts[0][1] >= 0 and parts[-1][2] <= width, (look, parts)
            assert [p[0] for p in parts][-2:] == ["dl-chip", "profile-btn"]
            if person == "amy":
                # Never cut: under 390 the bar has no room for it, and the meter is its little bar.
                assert held["whole"] is (True if width >= 390 else None), look
                assert not held["says"] and not held["counts"], look
                meters += [p[1:] for p in parts if p[0] == "space-meter"]
            else:
                # The narrowest phone has room for the ring alone, the next for no count.
                assert held["says"] == (look != _STANDS[0][0] and width >= 340), look
                assert held["counts"] == (look == ".dl-chip.is-on" and width >= 360), look
        # It neither moves nor changes its width as the control's state does.
        assert all(m == pytest.approx(meters[0], abs=0.5) for m in meters), meters
    finally:
        capture.close(page)
