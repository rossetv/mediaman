"""Settings' Cleanup strip and path fields in a real browser, Chromium and WebKit: the strip's
bar is the storage panel's, round at both ends and every part drawn the bar's height, however thin
a part is; and every path field, on Libraries and in Quality & Files, is drawn in one style.
Extreme figures come from the stand-in's own answers, changed on their way to the page."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

Stats = dict[str, Any]


def _tiny_room(s: Stats) -> None:
    """Reclaimable a sliver of the whole, far under a pixel of the bar."""
    room = s["total_bytes"] // 5000
    s["stays_bytes"] += s["reclaimable_bytes"] - room
    s["available_bytes"] += room - s["reclaimable_bytes"]
    s["reclaimable_bytes"] = room


def _tiny_free(s: Stats) -> None:
    """Free a sliver of the whole, at the bar's right end."""
    free = s["total_bytes"] // 5000
    s["stays_bytes"] += s["free_bytes"] - free
    s["free_bytes"] = free
    s["above_keep_free_bytes"] = 0
    s["available_bytes"] = s["reclaimable_bytes"]


def _all_free(s: Stats) -> None:
    s["free_bytes"] = s["above_keep_free_bytes"] = s["available_bytes"] = s["total_bytes"]
    s["stays_bytes"] = s["reclaimable_bytes"] = 0


def _open(
    browser: Any,
    app: WatchApp,
    viewport: str,
    path: str,
    stats: Callable[[Stats], None] | None = None,
) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    if stats:

        def changed(route: Any) -> None:
            got = route.fetch()
            body = got.json()
            stats(body["storage"])
            route.fulfill(response=got, body=json.dumps(body))

        context.route("**/api/dashboard/stats*", changed)
    page = context.new_page()
    page.goto(f"{app.url}{path}")
    capture.settle(page)
    return page


_PARTS = """() => {
  const box = document.querySelector('#set-now').getBoundingClientRect();
  const at = (e) => { const r = e.getBoundingClientRect(); return [r.left - box.left, r.top - box.top, r.width, r.height]; };
  return { bar: at(document.querySelector('#set-now-bar')),
           parts: [...document.querySelectorAll('#set-now-bar > *')].map(at) };
}"""


def _near(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    return max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 12


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize(
    "case", [_tiny_room, _tiny_free, _all_free], ids=["room", "free", "all-free"]
)
def test_cleanup_strip_bar_is_round_at_both_ends_and_every_part_shows_at_full_height(
    browser: Any, watch_state: WatchApp, viewport: str, case: Callable[[Stats], None]
) -> None:
    page = _open(browser, watch_state, viewport, "/?you=settings/cleanup", case)
    try:
        page.wait_for_selector("#set-now:not(.is-loading)")
        where = page.evaluate(_PARTS)
        shot = Image.open(io.BytesIO(page.locator("#set-now").screenshot())).convert("RGB")
        scale = shot.width / page.evaluate(
            "() => document.querySelector('#set-now').getBoundingClientRect().width"
        )
        bx, by, bw, bh = (n * scale for n in where["bar"])
        ground = shot.getpixel((int(bx + bw / 2), int(by - 5 * scale)))
        # Just inside each outer corner of the bar lies the card, not a square end of a part.
        for cx in (bx + scale, bx + bw - 2 * scale):
            assert _near(shot.getpixel((int(cx), int(by + scale))), ground), cx
        if case is _tiny_free:
            # The outlined part is wider than the bar is tall, so it is not read as a letter.
            assert where["parts"][-1][2] >= 24, where
        for x, _, w, _ in where["parts"]:
            # A part far under a pixel is still drawn wide enough to see.
            assert w >= 8, where
            # Down the middle of each part, it is drawn from the bar's top edge to its bottom one.
            mid = int((x + w / 2) * scale)
            column = [
                not _near(shot.getpixel((mid, int(by + dy))), ground)
                for dy in range(-2 * int(scale), int(bh) + 2 * int(scale))
            ]
            drawn = [i for i, on in enumerate(column) if on]
            assert drawn, (x, w)
            top, bottom = drawn[0] - 2 * int(scale), drawn[-1] - 2 * int(scale)
            assert abs(top) <= scale and abs(bottom - (bh - 1)) <= scale, (x, top, bottom, bh)
    finally:
        capture.close(page)


def test_tabbing_to_cleanups_strip_shows_a_ring(browser: Any, watch_state: WatchApp) -> None:
    page = _open(browser, watch_state, "1280", "/?you=settings/cleanup")
    try:
        page.wait_for_selector("#set-now:not(.is-loading) .set-now__open")
        # Safari on a Mac skips buttons with plain Tab.
        mac_safari = sys.platform == "darwin" and browser.browser_type.name == "webkit"
        for _ in range(60):
            page.keyboard.press("Alt+Tab" if mac_safari else "Tab")
            if page.evaluate("() => document.activeElement.classList.contains('set-now__open')"):
                break
        ring = page.evaluate(
            "() => getComputedStyle(document.activeElement, '::before').outlineStyle"
        )
        assert ring == "solid"
    finally:
        capture.close(page)


_FIELD = """sel => { const s = getComputedStyle(document.querySelector(sel));
  return [s.fontFamily, s.fontSize, s.lineHeight, s.padding, s.borderRadius, s.borderWidth,
          document.querySelector(sel).getBoundingClientRect().height]; }"""


def _finished_unseen(route: Any) -> None:
    """Downloading as it is, but for the folder of finished downloads, which mediaman cannot find."""
    body = route.fetch().json()
    problem = {"code": "folder_unseen", "level": "stop", "about": "folder", "text": "Away.",
               "kinds": [], "path": "/downloads/done", "id": None}  # fmt: skip
    body |= {"nzbget": {**(body["nzbget"] or {}), "id": 1}, "problems": [problem]}
    route.fulfill(json=body)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_every_path_field_is_drawn_in_one_style(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, "/?you=settings/libraries")
    try:
        page.wait_for_selector("#disk-threshold-rows input[data-field='path']")
        library = page.evaluate(_FIELD, "#disk-threshold-rows input[data-field='path']")
        assert "monospace" in library[0]
        page.route("**/api/engine/downloading", _finished_unseen)
        page.goto(f"{watch_state.url}/?you=settings/files/paths")
        page.wait_for_selector("[data-files] input.inp--mono")
        capture.settle(page)
        assert page.evaluate(_FIELD, "[data-files] input.inp--mono") == library
    finally:
        capture.close(page)
