"""The disks card on Cleanup and the path fields in a real browser, Chromium and WebKit: each
disk's bar is the storage panel's, round at both ends and every part drawn the bar's height; and
every path field, on a library's page and under its folders, is drawn in one style."""

from __future__ import annotations

import io
import math
import sys
from typing import Any

import pytest
from PIL import Image

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _open(browser: Any, app: WatchApp, viewport: str, path: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    page.goto(f"{app.url}{path}")
    capture.settle(page)
    return page


_PARTS = """row => {
  const box = row.getBoundingClientRect();
  const at = (e) => { const r = e.getBoundingClientRect(); return [r.left - box.left, r.top - box.top, r.width, r.height]; };
  const bar = row.querySelector('.space-disk__bar');
  return { bar: at(bar), parts: [...bar.children].map(at) };
}"""


def _near(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    return max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 12


@pytest.mark.parametrize("watch_state", ["settings_near"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_cleanups_disk_bars_are_round_at_both_ends_and_every_part_shows_at_full_height(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, "/?you=settings/cleanup")
    try:
        page.wait_for_selector("#set-disks:not(.is-loading) .space-disk__bar")
        rows = page.locator("#set-disks .dsk-row")
        assert rows.count() == 2
        for row in rows.all():
            row.scroll_into_view_if_needed()
            where = row.evaluate(_PARTS)
            shot = Image.open(io.BytesIO(row.screenshot())).convert("RGB")
            scale = shot.width / row.evaluate("row => row.getBoundingClientRect().width")
            bx, by, bw, bh = (n * scale for n in where["bar"])
            ground = shot.getpixel((int(bx + bw / 2), int(by - 3 * scale)))
            # In each outer corner of the bar lies the card, not a square end. Sampled no further
            # in than one CSS pixel, where at scale 1 the curve's smoothed edge already shades.
            inset = int(scale) - 1
            for cx in (math.ceil(bx) + inset, math.floor(bx + bw) - 1 - inset):
                assert _near(shot.getpixel((cx, math.ceil(by) + inset)), ground), cx
            assert len(where["parts"]) == 2
            for x, _, w, _ in where["parts"]:
                # Down the middle of each part, it is drawn from the bar's top edge to its bottom.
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


@pytest.mark.parametrize("watch_state", ["settings_full"], indirect=True)
def test_tabbing_to_cleanups_disks_card_shows_a_ring(browser: Any, watch_state: WatchApp) -> None:
    page = _open(browser, watch_state, "1280", "/?you=settings/cleanup")
    try:
        page.wait_for_selector("#set-disks:not(.is-loading) [data-space-open]")
        # Safari on a Mac skips buttons with plain Tab.
        mac_safari = sys.platform == "darwin" and browser.browser_type.name == "webkit"
        reached = "() => !!document.activeElement.closest('#set-disks [data-space-open]')"
        for _ in range(60):
            page.keyboard.press("Alt+Tab" if mac_safari else "Tab")
            if page.evaluate(reached):
                break
        assert page.evaluate(reached)
        assert (
            page.evaluate("() => getComputedStyle(document.activeElement).outlineStyle") != "none"
        )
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


@pytest.mark.parametrize("watch_state", ["files"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_every_path_field_is_drawn_in_one_style(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    field = ".stxf-own input[data-field='path']"
    page = _open(browser, watch_state, viewport, "/?you=settings/libraries/library-1")
    try:
        page.wait_for_selector(field)
        library = page.evaluate(_FIELD, field)
        assert "monospace" in library[0]
        page.route("**/api/engine/downloading", _finished_unseen)
        page.goto(f"{watch_state.url}/?you=settings/libraries/paths")
        page.wait_for_selector("[data-files] input.inp--mono")
        capture.settle(page)
        assert page.evaluate(_FIELD, "[data-files] input.inp--mono") == library
    finally:
        capture.close(page)
