"""The storage panel at the edges of what it shows, Chromium and WebKit: a sliver at either end of
the bar, a kind with no titles, nothing reclaimable, hundreds of TB, a disk that cannot be read or
where eviction stopped, and the heaviest titles' rows under a pointer, a key and a finger. Extreme
figures come from the stand-in's own answers, changed on their way to the page."""

from __future__ import annotations

import io
import json
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

GB = 1 << 30
Stats = dict[str, Any]


def _open(
    browser: Any,
    app: WatchApp,
    viewport: str = "1280",
    stats: Callable[[Stats], None] | None = None,
    path: str = "/",
) -> Any:
    """*path* signed in as amy, every /api/dashboard/stats answer first changed by *stats*."""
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


def _panel(page: Any) -> None:
    page.click(".space-meter")
    page.wait_for_selector(".space-fig__one.is-on .space-count")
    capture.settle(page)


def _kind(page: Any, k: str) -> None:
    page.click(f".space-cat[data-k='{k}']")
    page.wait_for_selector(f".space-layer[data-layer='{k}']:not(.is-off) .space-heavy__row")
    capture.settle(page)


def _slivers(s: Stats) -> None:
    """Movies all but a quarter GB reclaimable, so what stays is a sliver at the bar's left end;
    half a GB free, a sliver at its right."""
    movie = s["kinds"]["movie"]
    movie["reclaimable_bytes"] = movie["size_bytes"] - GB // 4
    s["kinds"]["other"]["size_bytes"] += s["free_bytes"] - GB // 2
    s["free_bytes"] = GB // 2


_BOX = """sel => { const r = document.querySelector(sel).getBoundingClientRect();
  return [r.left, r.top, r.width, r.height]; }"""


def _pixels(page: Any) -> tuple[Image.Image, list[float], list[float]]:
    """The bar as drawn, with where its 22px track lies in the picture: across the whole bar, in
    the middle of its height."""
    bar = page.evaluate(_BOX, ".space-bar")
    shot = Image.open(io.BytesIO(page.locator(".space-bar").screenshot())).convert("RGB")
    scale = shot.width / bar[2]
    return shot, [0, (bar[3] / 2 - 11) * scale, shot.width, 22 * scale], [scale]


def _near(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    return max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 12


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_the_bar_s_ends_are_round_however_thin_the_part_at_either_end(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, stats=_slivers)
    try:
        _panel(page)
        shot, (x, y, w, h), (scale,) = _pixels(page)
        ground = shot.getpixel((int(x + w / 2), max(0, int(y - 8 * scale))))
        # Just inside each outer corner of the track lies the glass, not a square end of a part.
        for cx in (x + scale, x + w - 2 * scale):
            above = shot.getpixel((int(cx), max(0, int(y - 8 * scale))))
            assert _near(shot.getpixel((int(cx), int(y + scale))), above), cx
        # The parts themselves are drawn: the middle of the left end is Movies' colour.
        assert not _near(shot.getpixel((int(x + 6 * scale), int(y + h / 2))), ground)
    finally:
        page.context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_a_kind_s_part_keeps_the_bar_s_height_and_its_round_end(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, stats=_slivers)
    try:
        _panel(page)
        _kind(page, "movie")
        shot, (x, y, w, h), (scale,) = _pixels(page)
        seg = page.evaluate(_BOX, ".space-seg[data-k='movie']")
        mid = (seg[0] - page.evaluate(_BOX, ".space-bar")[0] + seg[2] / 2) * scale
        # Nothing of the chosen part shows above or below the track.
        above = shot.getpixel((int(mid), max(0, int(y - 12 * scale))))
        assert _near(shot.getpixel((int(mid), int(y - 3 * scale))), above)
        below = shot.getpixel((int(mid), int(y + h + 12 * scale)))
        assert _near(shot.getpixel((int(mid), int(y + h + 2 * scale))), below)
        assert not _near(shot.getpixel((int(mid), int(y + h / 2))), above)
        corner = shot.getpixel((int(x + scale), max(0, int(y - 12 * scale))))
        assert _near(shot.getpixel((int(x + scale), int(y + scale))), corner)
    finally:
        page.context.close()


def test_storage_a_finger_on_a_thin_part_s_edge_or_above_the_track_opens_that_part(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        seg = page.evaluate(_BOX, ".space-seg[data-k='anime']")
        assert seg[2] < 44, seg
        bar = page.evaluate(_BOX, ".space-bar")
        # Just past the thin part's left edge, on its neighbour, and above the track.
        page.mouse.click(seg[0] - 4, bar[1] + 6)
        page.wait_for_selector(".space-layer[data-layer='anime']:not(.is-off)")
        assert page.get_attribute(".space-seg[data-k='anime']", "aria-expanded") == "true"
    finally:
        page.context.close()


_ROW = """() => {
  const slot = document.querySelector('.space-layer:not(.is-off) .space-heavy__slot.can-delete');
  const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(n => Math.round(n * 10) / 10); };
  const row = slot.querySelector('.space-heavy__row');
  const del = slot.querySelector('.space-heavy__del');
  return { size: box(row.querySelector('.space-heavy__size')), line: box(row.querySelector('.space-line')),
    title: box(row.querySelector('b')), row: box(row), del: box(del), shown: getComputedStyle(del).opacity,
    stats: box(document.querySelector('.space-stats')) };
}"""


def test_storage_pointing_at_a_heavy_row_moves_nothing_and_stays_in_the_column(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        _panel(page)
        _kind(page, "movie")
        before = page.evaluate(_ROW)
        assert before["shown"] == "0"
        page.hover(".space-layer:not(.is-off) .space-heavy__slot.can-delete .space-heavy__row")
        capture.settle(page)
        after = page.evaluate(_ROW)
        assert after["shown"] == "1"
        for part in ("size", "line", "title", "row"):
            assert after[part] == before[part], part
        # The lit row and its Delete lie inside the column the stats above them fill.
        assert after["row"][0] >= after["stats"][0] and after["row"][2] <= after["stats"][2]
        assert after["del"][2] <= after["row"][2] and after["del"][0] >= after["size"][2]
    finally:
        page.context.close()


def test_storage_the_keyboard_reaches_a_heavy_row_s_delete(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        _panel(page)
        _kind(page, "movie")
        page.focus(".space-layer:not(.is-off) .space-heavy__slot.can-delete .space-heavy__row")
        page.keyboard.press("Tab")
        capture.settle(page)
        focused = page.evaluate("() => document.activeElement.className")
        assert "space-heavy__del" in focused
        assert page.evaluate(_ROW)["shown"] == "1"
    finally:
        page.context.close()


def test_storage_on_a_phone_delete_and_download_again_are_a_finger_s_size(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        _kind(page, "movie")
        row = page.evaluate(_ROW)
        assert row["shown"] == "1"
        assert row["del"][2] - row["del"][0] >= 44 and row["del"][3] - row["del"][1] >= 44
        # The detail line has the width under the size too, so it is not cut short.
        detail = page.evaluate(
            """() => [...document.querySelectorAll('.space-layer:not(.is-off) .space-heavy__row > small')]
              .map(s => s.scrollWidth <= s.clientWidth)"""
        )
        assert all(detail), detail
        page.click("#space-tab-evicted")
        capture.settle(page)
        go = page.evaluate(_BOX, ".space-item--evicted .space-go")
        words = page.evaluate(_BOX, ".space-item--evicted .space-item__text")
        assert go[3] >= 44
        # Under the words, so a title keeps the row's width.
        assert go[1] >= words[1] + words[3] and abs(go[0] - words[0]) < 1
    finally:
        page.context.close()


def _no_anime(s: Stats) -> None:
    anime = s["kinds"]["anime"]
    s["kinds"]["other"]["size_bytes"] += anime["size_bytes"]
    for key in ("size_bytes", "reclaimable_bytes", "titles", "kept", "reclaimable_titles"):
        anime[key] = 0


def test_storage_a_kind_with_no_titles_says_so_and_opens_nothing(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, stats=_no_anime)
    try:
        _panel(page)
        cat = ".space-cat[data-k='anime']"
        assert page.get_attribute(cat, "aria-disabled") == "true"
        assert page.inner_text(f"{cat} small") == "No shows yet"
        page.click(cat, force=True)
        capture.settle(page)
        assert page.locator(".space-layer[data-layer='all']:not(.is-off)").count() == 1
        assert page.locator(".space-skel__heavy").count() == 0
    finally:
        page.context.close()


def _nothing_reclaimable(s: Stats) -> None:
    s["available_bytes"] -= s["reclaimable_bytes"]
    s["reclaimable_bytes"] = 0
    for kind in s["kinds"].values():
        kind["reclaimable_bytes"] = 0
        kind["kept"] = 0


def test_storage_nothing_reclaimable_and_none_kept_are_said_in_words(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390", stats=_nothing_reclaimable)
    try:
        _panel(page)
        line = page.inner_text(".space-fig__one.is-on .space-fig__line")
        assert "0 GB" not in line and "nothing is reclaimable" in line, line
        subs = page.locator(".space-cat > span:nth-child(2) > small").all_inner_texts()
        assert subs and not any("0 kept" in s for s in subs), subs
    finally:
        page.context.close()


def _huge(s: Stats) -> None:
    def times(o: Any) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                if k.endswith("_bytes") and isinstance(v, int):
                    o[k] = v * 150
                else:
                    times(v)
        elif isinstance(o, list):
            for v in o:
                times(v)

    times(s)


def test_storage_hundreds_of_tb_keep_three_figures_and_the_phone_s_meter_keeps_its_figure(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390", stats=_huge)
    try:
        figure = page.locator(".wbar .space-meter .space-count")
        assert figure.is_visible() and figure.inner_text() == "175 TB"
        _panel(page)
        fig = " ".join(page.inner_text(".space-fig__one.is-on .space-fig__n").split())
        assert fig == "175 TB available of 240 TB", fig
        sizes = page.locator(".space-cat__size > .space-count").all_inner_texts()
        assert sizes[:2] == ["88.5 TB", "105 TB"], sizes
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["untrusted"], indirect=True)
def test_storage_a_disk_that_cannot_be_read_is_left_out_of_the_bar_as_of_the_total(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        _panel(page)
        parts = page.locator(".space-bar .space-seg").evaluate_all(
            "s => s.map(e => e.getAttribute('data-k'))"
        )
        # TV and Anime lie on the disk that cannot be read, which the total of 700 GB leaves out.
        assert parts == ["movie", "other", "free"], parts
        assert page.inner_text(".space-cat[data-k='free'] small") == "Each disk keeps 20 GB free"
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["stopped", "limit"], indirect=True)
def test_storage_a_kind_where_eviction_stopped_says_so_rather_than_none_of_it(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        _panel(page)
        _kind(page, "tv")
        room = " ".join(page.inner_text(".space-stat[data-part='room']").split())
        stays = page.inner_text(".space-stat[data-part='stays'] small")
        assert "none of it" not in room and room.endswith(("eviction stopped", "held for today"))
        assert stays != "won’t be evicted"
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["trial", "off"], indirect=True)
def test_storage_words_that_never_change_keep_no_room_above_the_bar(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        fig = page.evaluate(_BOX, ".space-fig")
        line = page.evaluate(_BOX, ".space-fig__one.is-on .space-fig__line")
        assert fig[1] + fig[3] - (line[1] + line[3]) < 2
    finally:
        page.context.close()


def test_storage_opening_storage_by_its_address_asks_for_each_list_once(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("amy"))
    asked: Counter[str] = Counter()
    context.on(
        "request",
        lambda r: (
            asked.update([r.url.split("?")[0].split("/api/dashboard/")[1]])
            if "/api/dashboard/" in r.url
            else None
        ),
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/storage")
        page.wait_for_selector(".space.is-open .space-cat")
        capture.settle(page)
        assert asked["stats"] == 1 and asked["reclaimable"] == 1 and asked["evicted"] == 1, asked
    finally:
        context.close()
