"""The top bar and what it opens, in real browsers, Chromium and WebKit: the panes under its right
edge, the phone sheets alike, the fade under it once the page has scrolled, the edge under the
downloads header, and the Activity filters a finger can hit."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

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
    browser: Any, app: WatchApp, viewport: str, reduced: bool = False, path: str = "/"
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
    page.goto(f"{app.url}{path}")
    capture.settle(page)
    return page


# The sheet over the frames just after a release: where it stands, how opaque, whether it shows.
_LEAVING = """async ([wrap, sel]) => {
  const frames = [];
  for (let i = 0; i < 12; i++) {
    const panel = document.querySelector(sel);
    frames.push({
      top: panel.getBoundingClientRect().top,
      opacity: parseFloat(getComputedStyle(panel).opacity),
      shown: getComputedStyle(document.querySelector(wrap)).visibility === 'visible',
    });
    await new Promise(r => requestAnimationFrame(r));
  }
  return frames;
}"""


def _left_from_where_it_was_dropped(frames: list[dict[str, Any]], rest_top: float) -> None:
    """Under reduced motion a sheet dragged shut never stands back at rest while it shows, and it
    is gone or fading by the end of the frames."""
    shown = [f for f in frames if f["shown"]]
    assert all(f["top"] > rest_top + 150 for f in shown), frames
    assert not frames[-1]["shown"] or frames[-1]["opacity"] < 0.9, frames


def _open_you(page: Any) -> None:
    page.click(".profile-btn")
    page.wait_for_selector(".you.is-open")
    capture.settle(page)


def _open_downloads(page: Any) -> None:
    page.click(".dl-chip")
    page.wait_for_selector(".dl-pop[open]")
    capture.settle(page)


@pytest.mark.parametrize("viewport", ["768", "1280", "1920"])
def test_top_bar_the_pane_and_the_downloads_panel_end_where_the_bar_ends(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        bar = page.evaluate(_RECT, ".nav-end")["right"]
        _open_downloads(page)
        downloads = page.evaluate(_RECT, ".dl-pop__panel")["right"]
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
        assert page.evaluate(_STYLE, [".dl-pop__panel", "borderTopLeftRadius"]) == "20px"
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
        sheet = page.evaluate(_RECT, ".dl-pop__panel")
        corners = page.evaluate(_STYLE, [".dl-pop__panel", "borderTopLeftRadius"])
        bottom_corners = page.evaluate(_STYLE, [".dl-pop__panel", "borderBottomLeftRadius"])
        assert (sheet["left"], sheet["right"]) == (0, width)
        assert abs(sheet["bottom"] - height) < 0.5
        assert (corners, bottom_corners) == ("20px", "0px")
        page.click(".dl-pop__close")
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

        def veil_reaches(opacity: str) -> None:
            # WebKit can report a finished fade's first value until its next frame of style.
            page.wait_for_function(
                "o => getComputedStyle(document.querySelector('.nav-glass'), '::before').opacity === o",
                arg=opacity,
                timeout=2000,
            )

        opacity, _ = veil()
        assert opacity == "0"
        page.evaluate("() => window.scrollTo(0, 400)")
        page.wait_for_selector(".nav-glass.is-scrolled")
        capture.settle(page)
        veil_reaches("1")
        opacity, tall = veil()
        bar = page.evaluate(_RECT, ".nav-glass")
        assert opacity == "1"
        # It runs on below the bar, so the page does not end in a hard line under the pills.
        assert tall > bar["bottom"] - bar["top"]
        if reduced:
            seconds = page.evaluate(
                "() => getComputedStyle(document.querySelector('.nav-glass'), '::before').transitionDuration"
            )
            assert float(seconds.removesuffix("s")) < 0.001
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_selector(".nav-glass:not(.is-scrolled)")
        capture.settle(page)
        veil_reaches("0")
        assert veil()[0] == "0"
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "402", "440"])
def test_top_bar_activity_filters_are_44px_to_a_finger_on_a_phone(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        page.click(".space-meter")
        page.wait_for_selector(".space.is-open .space__panel")
        page.click("#space-tab-activity")
        page.wait_for_selector(".act-period")
        capture.settle(page)
        count = page.locator(".act-period:visible").count()
        assert count >= 3
        for n in range(count):
            button = page.locator(".act-period:visible").nth(n)
            button.scroll_into_view_if_needed()
            box = button.bounding_box()
            for y in (box["y"] - 3.5, box["y"] + box["height"] + 3.5):
                hit = page.evaluate(
                    "([x, y]) => !!document.elementFromPoint(x, y).closest('.act-period')",
                    [box["x"] + box["width"] / 2, y],
                )
                assert hit, (n, y)
    finally:
        page.context.close()


@pytest.mark.parametrize("reduced", [False, True])
def test_top_bar_downloads_header_draws_an_edge_only_while_rows_are_under_it(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    for film in FILMS:
        watch_state.download(film, "downloading", 30)
    page = _open(browser, watch_state, "1280", reduced)
    try:
        page.set_viewport_size({"width": 1280, "height": 520})
        _open_downloads(page)
        room = page.evaluate(
            "() => { const l = document.querySelector('.dl-pop__list');"
            " return l.scrollHeight - l.clientHeight; }"
        )
        assert room > 100

        def edge() -> tuple[str, str]:
            """The line under the header, and how much of its shade is drawn."""
            return page.evaluate(
                "() => { const h = document.querySelector('.dl-pop__head');"
                " return [getComputedStyle(h).borderBottomColor,"
                " getComputedStyle(h, '::after').opacity]; }"
            )

        assert edge() == ["rgba(0, 0, 0, 0)", "0"]
        page.evaluate("() => { document.querySelector('.dl-pop__list').scrollTop = 120; }")
        page.wait_for_selector(".dl-pop__panel.is-scrolled")
        capture.settle(page)
        line, shade = edge()
        assert line != "rgba(0, 0, 0, 0)"
        assert shade == "1"
        page.evaluate("() => { document.querySelector('.dl-pop__list').scrollTop = 0; }")
        page.wait_for_selector(".dl-pop__panel:not(.is-scrolled)")
        capture.settle(page)
        assert edge() == ["rgba(0, 0, 0, 0)", "0"]
    finally:
        page.context.close()


@pytest.mark.parametrize("reduced", [False, True])
def test_top_bar_downloads_sheet_has_a_handle_that_drags_it_shut_on_a_phone(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "390", reduced)
    try:
        _open_downloads(page)
        grab = page.locator(".dl-pop__grab")
        assert grab.is_visible()
        box = grab.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        handle_top = box["y"]
        # At the sheet's top, inside its 1px edge.
        assert abs(handle_top - page.evaluate(_RECT, ".dl-pop__panel")["top"]) <= 1
        # A nudge leaves it open, where it was.
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 12, steps=3)
        page.mouse.up()
        capture.settle(page)
        assert page.locator(".dl-pop[open]").count() == 1
        assert abs(grab.bounding_box()["y"] - handle_top) < 1
        # Pulled well down, it follows the finger, then shuts and gives the focus back to the pill.
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 200, steps=8)
        assert grab.bounding_box()["y"] > handle_top + 150
        page.mouse.up()
        if reduced:
            frames = page.evaluate(_LEAVING, [".dl-pop", ".dl-pop__panel"])
            _left_from_where_it_was_dropped(frames, rest_top=handle_top)
            moving = page.evaluate(
                "() => document.querySelector('.dl-pop__panel').getAnimations()"
                ".filter(a => a.transitionProperty === 'transform').length"
            )
            assert moving == 0
        page.wait_for_selector(".dl-pop:not([open])")
        assert page.evaluate("() => document.activeElement.classList.contains('dl-chip')")
        # It opens again at rest, not where the drag left it.
        _open_downloads(page)
        assert abs(grab.bounding_box()["y"] - handle_top) < 1
        assert page.evaluate(_STYLE, [".dl-pop__panel", "opacity"]) == "1"
    finally:
        page.context.close()


def test_top_bar_profile_sheet_dragged_shut_with_reduced_motion_leaves_from_where_it_was_dropped(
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
        page.mouse.up()
        frames = page.evaluate(_LEAVING, [".profile-menu", ".profile-panel"])
        _left_from_where_it_was_dropped(frames, rest_top=rest_top)
        page.wait_for_selector(".profile-menu:not([open])", state="attached")
        assert page.evaluate("() => document.activeElement.classList.contains('profile-btn')")
        page.click(".profile-btn")
        page.wait_for_selector(".profile-menu[open]")
        capture.settle(page)
        assert abs(page.evaluate(_RECT, ".profile-panel")["top"] - rest_top) < 1
        assert page.evaluate(_STYLE, [".profile-panel", "opacity"]) == "1"
    finally:
        page.context.close()
