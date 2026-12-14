"""A card's preview scrolled open into its title, in Chromium and WebKit, held at points of the way:
the foot of the hero it is drawn over is never lighter than the picture above it or the glass below
it, with near-white pictures, where a light band or line shows most."""

from __future__ import annotations

from io import BytesIO
from typing import Any

import pytest
from PIL import Image

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# The carry's own motion is held still, so that a test draws it where it chooses.
_HOLD = """() => {
  window.MMWatch.carry.motion = (draw) => {
    window.__draw = draw;
    return { push() {}, go() {}, stop() {} };
  };
}"""
_FOOT = """() => {
  const r = document.querySelector('.cry-shade > i').getBoundingClientRect();
  return [r.left, r.width, r.bottom];
}"""
SLACK = 6  # of 255: what antialiasing and the picture's own grain may add


def _white_picture() -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 36), (244, 244, 240)).save(out, "PNG")
    return out.getvalue()


def _row(shot: Image.Image, left: float, width: float, y: float) -> float:
    """The row's middle luminance over the hero's right half, clear of the words on its left."""
    xs = range(int(left + width * 0.55), int(left + width * 0.95), 4)
    values = sorted(shot.getpixel((x, int(y))) for x in xs)
    return values[len(values) // 2]


@pytest.mark.parametrize("viewport", ["1280", "768"])
def test_the_carried_hero_s_foot_shows_no_light_band(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy"), clock=False
    )
    white = _white_picture()

    def picture(route: Any) -> None:
        request = route.request
        if request.resource_type == "image" and not request.url.endswith(".svg"):
            route.fulfill(body=white, content_type="image/png")
        else:
            route.continue_()

    page = context.new_page()
    try:
        page.route("**/*", picture)
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.evaluate(_HOLD)
        # A mouse that comes to rest on a poster opens its preview; a scroll over that carries it.
        poster = page.locator(".watch-card__link").nth(1)
        poster.scroll_into_view_if_needed()
        box = poster.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x - 40, y - 40)
        page.mouse.move(x, y, steps=20)
        preview = page.wait_for_selector(".pv.is-open", timeout=5000).bounding_box()
        page.mouse.move(preview["x"] + preview["width"] / 2, preview["y"] + 40, steps=5)
        # A scroll opens it only once it has stood open long enough to have been seen.
        page.wait_for_timeout(400)
        for _ in range(4):
            page.mouse.wheel(0, 40)
            page.wait_for_timeout(16)
        page.wait_for_function("() => window.__draw", timeout=5000)
        for at in (0.8, 0.95):
            page.evaluate(f"() => window.__draw({at})")
            page.evaluate(capture._TWO_FRAMES)
            left, width, foot = page.evaluate(_FOOT)
            shot = Image.open(BytesIO(page.screenshot())).convert("L")
            above = _row(shot, left, width, foot - 22)
            below = _row(shot, left, width, foot + 4)
            # Its last 16 px and the row where it ends.
            for dy in range(-16, 1):
                seen = _row(shot, left, width, foot + dy + 0.5)
                assert seen <= max(above, below) + SLACK, (at, dy, seen, above, below)
    finally:
        page.unroute_all(behavior="ignoreErrors")
        context.close()
