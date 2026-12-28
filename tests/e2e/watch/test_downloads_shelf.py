"""Downloads in the panel as a shelf of posters, in Chromium and WebKit: what only a real browser
shows, which is the order of the keyboard, where the tray comes to stand and that nothing moves
under reduced motion."""

from __future__ import annotations

import sys
from typing import Any

import pytest
from playwright.sync_api import Error, expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import row

pytestmark = pytest.mark.e2e

# A state's change reaches the page with its next read.
_READ = 10_000
_WHOLE = 0.99
_LIST = "#you [data-dl-list]"


class Feed:
    """What the strip answers with: *rows*, read anew at each ask."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def answer(self, route: Any) -> None:
        try:
            body = route.fetch().json()
        except Error:
            return  # the page that asked has gone, and its answer with it
        body.update(rows=self.rows, items=[], quiet=[])
        body["chip"].update(outage="", stops=[])
        route.fulfill(json=body)


def looking(n: int, title: str, **more: Any) -> dict[str, Any]:
    return row(
        n,
        title,
        **{
            "state": "looking",
            "percent": 0,
            "left": None,
            "none": "rules",
            "since": "2026-12-08T12:00:00Z",
            "next_look": "2026-12-16T12:00:00Z",
            "look": True,
            "copies": True,
            **more,
        },
    )


def shelf(count: int, **more: Any) -> list[dict[str, Any]]:
    return [looking(500 + n, f"Copper Lane {n}", **more) for n in range(1, count + 1)]


def _open(
    browser: Any,
    app: WatchApp,
    rows: list[dict[str, Any]],
    viewport: str = "1280",
    still: bool = False,
) -> tuple[Any, Feed]:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=still
    )
    feed = Feed(rows)
    context.route("**/api/downloads/strip*", feed.answer)
    page = context.new_page()
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".dl-chip")
    page.locator(f"{_LIST} .sh").first.wait_for()
    capture.settle(page)
    # A press within a moment of the panel appearing is dropped (core/dom.js).
    page.clock.run_for(500)
    return page, feed


def _read(page: Any) -> None:
    """Have the page ask again at once, its own short wait run out."""
    page.evaluate("() => MM.downloading.now()")
    page.clock.run_for(1000)


# What has left stays a moment as it goes, inert.
def _tile(page: Any, key: str) -> Any:
    return page.locator(f'{_LIST} .sh[data-row="{key}"]:not([inert])')


def _poster(page: Any, key: str) -> Any:
    return _tile(page, key).locator(".sh__b")


def _tray(page: Any, key: str) -> Any:
    return page.locator(f'{_LIST} .tr[data-row="{key}"]:not([inert])')


def _show_of_three_seasons() -> dict[str, Any]:
    eps = [
        {"season": s, "n": n, "state": "missing" if s == 2 and n == 3 else "there", "play": None}
        for s in (1, 2, 3)
        for n in (1, 2, 3)
    ]
    return looking(
        601, "Copper Kitchen", key="tv-601", kind="show", seasons=[1, 2, 3], ready=8, of=9, eps=eps
    )


def test_the_keyboard_goes_through_posters_seasons_and_buttons_as_they_are_read(
    browser: Any, watch_state: WatchApp
) -> None:
    show = _show_of_three_seasons()
    film = looking(602, "Salt Lamp", state="downloading", play="/play/602")
    page, _ = _open(browser, watch_state, [film, show])
    # Safari on a Mac skips buttons with plain Tab.
    safari = sys.platform == "darwin" and browser.browser_type.name == "webkit"

    def tab() -> str:
        page.keyboard.press("Alt+Tab" if safari else "Tab")
        return page.evaluate(
            "() => { const a = document.activeElement; const of = a.closest('[data-row]');"
            " return (of ? of.dataset.row + ':' : '') + (a.dataset.key || a.className); }"
        )

    try:
        _poster(page, "tv-601").focus()
        page.keyboard.press("Enter")
        tray = _tray(page, "tv-601")
        season = tray.get_by_role("group", name="Season").get_by_role("button")
        expect(season).to_have_count(3)
        expect(tray.locator('[aria-pressed="true"]')).to_contain_text("Season 2")
        expect(tray.get_by_role("list", name="Episodes of season 2")).to_be_visible()
        expect(_poster(page, "tv-601")).to_have_attribute("aria-expanded", "true")

        _poster(page, "movie-602").focus()
        assert [tab() for _ in range(9)] == [
            "movie-602:pic-play",
            "tv-601:row",
            "tv-601:s1",
            "tv-601:s2",
            "tv-601:s3",
            "tv-601:copies",
            "tv-601:look",
            "tv-601:title",
            "tv-601:stop",
        ]

        season.nth(2).focus()
        page.keyboard.press("Enter")
        expect(tray.get_by_role("list", name="Episodes of season 3")).to_be_visible()
        expect(season.nth(2)).to_be_focused()

    finally:
        capture.close(page)


_PLACE = """key => {
  const of = s => document.querySelector('#you [data-dl-list] ' + s + '[data-row="' + key + '"]');
  const tray = of('.tr').getBoundingClientRect();
  const posters = [...of('.sh').parentNode.querySelectorAll('.sh')].map(n => ({
    top: n.offsetTop, box: n.getBoundingClientRect(),
  }));
  const top = of('.sh').offsetTop;
  return {
    line: posters.filter(p => p.top === top).every(p => p.box.bottom <= tray.top),
    after: posters.filter(p => p.top > top).every(p => p.box.top >= tray.bottom),
  };
}"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_tray_opens_under_the_pressed_posters_line_and_can_be_seen_whole(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, _ = _open(browser, watch_state, shelf(14), viewport)
    try:
        # One of the second line of six on a wide screen, and the last of all. A phone has one line.
        for n in (7, 14):
            key = f"movie-{500 + n}"
            _poster(page, key).click()
            tray = _tray(page, key)
            expect(tray).to_be_in_viewport(ratio=_WHOLE)
            for act in tray.locator(".tr__act").all():
                expect(act).to_be_in_viewport(ratio=_WHOLE)
            capture.settle(page)
            expect(page.locator(f"{_LIST} .tr:not([inert])")).to_have_count(1)
            assert page.evaluate(_PLACE, key) == {"line": True, "after": True}
    finally:
        capture.close(page)


# Every animation the panel starts that takes any time, of a style or a script.
_NOTE_MOTION = """() => {
  window.__moved = [];
  const note = (node, what) => node.closest && node.closest('[data-dl-list]') && window.__moved.push(what);
  const lasts = (node, kind) => getComputedStyle(node)[kind].split(',').some(d => parseFloat(d) > 0.001);
  addEventListener('transitionrun',
    e => lasts(e.target, 'transitionDuration') && note(e.target, e.propertyName), true);
  addEventListener('animationstart',
    e => lasts(e.target, 'animationDuration') && note(e.target, e.animationName), true);
  const animate = Element.prototype.animate;
  Element.prototype.animate = function () {
    note(this, 'animate ' + this.className);
    return animate.apply(this, arguments);
  };
}"""


def test_with_reduced_motion_nothing_in_the_panel_moves(
    browser: Any, watch_state: WatchApp
) -> None:
    rows = [row(601, "Salt Lamp"), _show_of_three_seasons(), looking(603, "Amber Harbour")]
    page, feed = _open(browser, watch_state, rows, still=True)
    try:
        page.evaluate(_NOTE_MOTION)
        _poster(page, "tv-601").click()
        _tray(page, "tv-601").get_by_role("button", name="Season 3").click()
        _poster(page, "movie-603").click()
        feed.rows = [{**rows[0], "state": "placing", "step": "checking"}, rows[2]]
        _read(page)
        expect(_poster(page, "movie-601").locator(".sh__step")).to_be_visible(timeout=_READ)
        expect(_poster(page, "tv-601")).to_have_count(0)
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )

        assert page.evaluate("() => window.__moved") == []
    finally:
        capture.close(page)
