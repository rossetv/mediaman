"""A card's preview scrolled open into its title, in Chromium and WebKit, held at points of the way:
the foot of the hero it is drawn over is never lighter than the picture above it or the glass below
it, and no line of it is lighter than both lines beside it: near its end with near-white pictures,
where a light band or line shows most, and all the way with mid-tone ones, over which the glass's
tone shows while the glass is still thin."""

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
FLAT_SLACK = 2  # the same over a picture of one colour, which has no grain
# The hero's last rows, smoothed against the glass, which only the picture and the glass bound.
EDGE_ROWS = 2


def _picture(rgb: tuple[int, int, int], size: tuple[int, int] = (64, 36)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, rgb).save(out, "PNG")
    return out.getvalue()


def _row(shot: Image.Image, left: float, width: float, y: float) -> float:
    """The row's middle luminance over the hero's right half, clear of the words on its left."""
    xs = range(int(left + width * 0.55), int(left + width * 0.95), 4)
    values = sorted(shot.getpixel((x, int(y))) for x in xs)
    return values[len(values) // 2]


def _carried_foot(
    browser: Any,
    watch_state: WatchApp,
    viewport: str,
    picture_for: Any,
    places: tuple[float, ...],
    rows: range,
    slack: int,
) -> None:
    """Opens the second card's preview at *viewport*, each picture as *picture_for* its URL gives
    (None for none), carries it to each of *places* and checks every row *rows* from the hero's
    foot is no lighter than both the picture above the foot and the glass below it, nor, above the
    hero's edge, than both the rows beside it."""
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy"), clock=False
    )

    def picture(route: Any) -> None:
        request = route.request
        if request.resource_type == "image" and not request.url.endswith(".svg"):
            body = picture_for(request.url)
            if body is None:
                route.fulfill(status=404)
            else:
                route.fulfill(body=body, content_type="image/png")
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
        for at in places:
            page.evaluate(f"() => window.__draw({at})")
            page.evaluate(capture._TWO_FRAMES)
            left, width, foot = page.evaluate(_FOOT)
            shot = Image.open(BytesIO(page.screenshot())).convert("L")
            above = _row(shot, left, width, foot - 22)
            below = _row(shot, left, width, foot + 4)
            seen = {
                dy: _row(shot, left, width, foot + dy + 0.5)
                for dy in range(rows.start - 1, rows.stop + 1)
            }
            for dy in rows:
                assert seen[dy] <= max(above, below) + slack, (at, dy, seen[dy], above, below)
                beside = max(seen[dy - 1], seen[dy + 1])
                if dy < -EDGE_ROWS:
                    assert seen[dy] <= beside + slack, (at, dy, seen[dy], beside)
    finally:
        page.unroute_all(behavior="ignoreErrors")
        context.close()


# In a short window the picture goes on past the hero's foot on its way.
@pytest.mark.parametrize(
    ("viewport", "wide"),
    [("1280", False), ("1280-short", False), ("1280-short", True), ("768", False)],
)
def test_the_carried_hero_s_foot_shows_no_light_band(
    browser: Any, watch_state: WatchApp, viewport: str, wide: bool
) -> None:
    white = _picture((244, 244, 240))
    # Wide art narrower than 700 px is taken for a broken one and not shown.
    art = _picture((244, 244, 240), (1280, 720)) if wide else white
    # Its last 16 px, the row where it ends and the one past it.
    _carried_foot(
        browser,
        watch_state,
        viewport,
        lambda url: art if "kind=art" in url else white,
        (0.8, 0.95),
        range(-16, 2),
        SLACK,
    )


@pytest.mark.parametrize(
    ("viewport", "wide"), [("1280", True), ("1280", False), ("768", False), ("1920", True)]
)
def test_the_hero_s_foot_shows_no_light_band_on_the_way(
    browser: Any, watch_state: WatchApp, viewport: str, wide: bool
) -> None:
    poster = _picture((60, 80, 150))
    # Wide art narrower than 700 px is taken for a broken one and not shown.
    art = _picture((90, 110, 170), (1280, 720)) if wide else None

    def picture_for(url: str) -> bytes | None:
        return art if "kind=art" in url else poster

    # Its last 16 px and the two rows past it, from early on to near its end.
    places = (0.2, 0.35, 0.5, 0.65, 0.8)
    _carried_foot(browser, watch_state, viewport, picture_for, places, range(-16, 2), FLAT_SLACK)
