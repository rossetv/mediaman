"""The storage panel at the edges of what it shows, Chromium and WebKit: a sliver at either end of
the bar, a kind with no titles, nothing reclaimable, hundreds of TB, a disk that cannot be read or
where eviction stopped, and the heaviest titles' rows under a pointer, a key and a finger. Extreme
figures come from the stand-in's own answers, changed on their way to the page."""

from __future__ import annotations

import io
import json
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.capture import HOLD_AT_CLICK

pytestmark = pytest.mark.e2e

GB = 1 << 30
Stats = dict[str, Any]
# Phones capture.VIEWPORTS does not list, drawn as it draws its own phone.
PHONES = {"402": (402, 874), "440": (440, 956)}


def _open(
    browser: Any,
    app: WatchApp,
    viewport: str = "1280",
    stats: Callable[[Stats], None] | None = None,
    path: str = "/",
) -> Any:
    """*path* signed in as amy, every /api/dashboard/stats answer first changed by *stats*."""
    if viewport in PHONES:
        width, height = PHONES[viewport]
        context = browser.new_context(
            viewport={"width": width, "height": height},
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
        )
        context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    else:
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


def _no_free(s: Stats) -> None:
    s["kinds"]["other"]["size_bytes"] += s["free_bytes"]
    s["free_bytes"] = 0


_TRACK = """() => { const t = document.querySelector('.space-bar__track').getBoundingClientRect();
  return { right: t.right, parts: [...document.querySelectorAll('.space-bar .space-seg')].map(e => {
    const r = e.getBoundingClientRect(); return [e.dataset.k, r.right, r.width]; }) }; }"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_a_thin_free_part_is_a_pill_and_no_free_part_is_drawn_at_zero(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    for case in (_slivers, _no_free):
        page = _open(browser, watch_state, viewport, stats=case)
        try:
            _panel(page)
            got = page.evaluate(_TRACK)
            kinds = [k for k, _, _ in got["parts"]]
            assert all(right <= got["right"] + 0.5 for _, right, _ in got["parts"]), got
            if case is _no_free:
                assert "free" not in kinds, kinds
            else:
                free = {k: w for k, _, w in got["parts"]}["free"]
                assert free >= 44, got
        finally:
            capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_free_at_zero_lights_nothing_and_cannot_be_pinned(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, stats=_no_free)
    try:
        _panel(page)
        free = ".space-stat[data-part='free']"
        assert "is-none" in page.get_attribute(free, "class")
        page.hover(free)
        assert page.get_attribute(".space-body", "data-show") is None
        page.click(free)
        assert page.get_attribute(".space-body", "data-show") is None
    finally:
        capture.close(page)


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
        capture.close(page)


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
        capture.close(page)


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
        capture.close(page)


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
        capture.close(page)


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
        capture.close(page)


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
        capture.close(page)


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
        # Drawn quieter than a kind that fills a part of the bar.
        name = "([sel]) => getComputedStyle(document.querySelector(sel)).color"
        assert page.evaluate(name, [f"{cat} b"]) != page.evaluate(
            name, [".space-cat[data-k='movie'] b"]
        )
        page.click(cat, force=True)
        capture.settle(page)
        assert page.locator(".space-layer[data-layer='all']:not(.is-off)").count() == 1
        assert page.locator(".space-skel__heavy").count() == 0
    finally:
        capture.close(page)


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
        capture.close(page)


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
        assert figure.is_visible() and figure.inner_text() == "175\u00a0TB"
        _panel(page)
        fig = " ".join(page.inner_text(".space-fig__one.is-on .space-fig__n").split())
        assert fig == "175 TB available of 240 TB", fig
        sizes = page.locator(".space-cat__size > .space-count").all_inner_texts()
        assert sizes[:2] == ["88.5\u00a0TB", "105\u00a0TB"], sizes
    finally:
        capture.close(page)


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
        assert (
            page.inner_text(".space-cat[data-k='free'] small") == "Each disk keeps 20\u00a0GB free"
        )
    finally:
        capture.close(page)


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
        capture.close(page)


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
        capture.close(page)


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


# The opacity of the layer that goes and of the one that comes, at a moment of the change.
_LAYERS = """() => {
  const at = k => document.querySelector(`.space-stage > .space-layer[data-layer='${k}']`);
  const o = n => n ? Number(getComputedStyle(n).opacity) : 0;
  return [o(at('all')), o(at('movie'))];
}"""


def _sampled(page: Any, action: Callable[[], object], to_ms: int = 320) -> list[list[float]]:
    page.evaluate(HOLD_AT_CLICK)
    action()
    page.evaluate(capture._TWO_FRAMES)
    seen = []
    for t in range(0, to_ms + 1, 10):
        page.evaluate(capture._SEEK, t)
        seen.append(page.evaluate(_LAYERS))
    page.evaluate(capture._RELEASE)
    return seen


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_the_whole_and_a_kind_cross_by_an_even_fade_with_no_blank_beat(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        into = _sampled(page, lambda: page.click(".space-cat[data-k='movie']"))
        page.wait_for_selector(".space-layer[data-layer='movie'] .space-heavy__row")
        capture.settle(page)
        back = _sampled(page, lambda: page.click(".space-layer:not(.is-off) .space-back"))
        for went, came, seen in ((0, 1, into), (1, 0, back)):
            # Evenly: two fifths of the way through its 100ms the going layer still shows over half.
            assert seen[4][went] > 0.5, seen[:12]
            # Never both gone for more than a beat: at most two samples 10ms apart show nothing.
            blank = [n for n, o in enumerate(seen) if max(o) < 0.1]
            assert len(blank) <= 2, (blank, seen[:16])
            assert seen[-1][came] == 1
    finally:
        capture.close(page)


# Real time, no seeking: the first frame after the click holds a 300ms task, as a slow machine's can,
# and each frame after notes [ms since the click, whole's opacity, kind's opacity] until 900ms.
_SLOW_FRAME = """() => { window.__crossed = new Promise(done => {
  document.addEventListener('click', () => {
    requestAnimationFrame(() => { const t = performance.now(); while (performance.now() - t < 300) {} });
    const t0 = performance.now();
    const log = [];
    const tick = () => {
      log.push([performance.now() - t0, ...(LAYERS)()]);
      if (performance.now() - t0 < 900) requestAnimationFrame(tick); else done(log);
    };
    requestAnimationFrame(tick);
  }, { once: true, capture: true });
}); }""".replace("LAYERS", _LAYERS)


@pytest.mark.frames
def test_storage_a_slow_frame_never_leaves_the_whole_and_a_kind_both_gone(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        _panel(page)
        page.evaluate(_SLOW_FRAME)
        page.click(".space-cat[data-k='movie']")
        log = page.evaluate("async () => await window.__crossed")
        blank, since = 0.0, None
        for t, whole, kind in log:
            if max(whole, kind) < 0.1:
                since = t if since is None else since
                blank = max(blank, t - since)
            else:
                since = None
        assert blank < 40, (blank, log[:12])
    finally:
        capture.close(page)


# Each heavy row's detail line: whether all of it shows, and how many lines it takes.
_DETAILS = """() => [...document.querySelectorAll('.space-layer:not(.is-off) .space-heavy__row > small')]
  .map(s => [s.scrollWidth <= s.clientWidth + 0.5,
    Math.round(s.getBoundingClientRect().height / parseFloat(getComputedStyle(s).lineHeight))])"""


@pytest.mark.parametrize("kind", ["tv", "anime"])
@pytest.mark.parametrize("viewport", ["390", "402", "440"])
def test_storage_a_heavy_row_s_detail_is_never_cut_on_a_phone(
    browser: Any, watch_state: WatchApp, viewport: str, kind: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        _kind(page, kind)
        details = page.evaluate(_DETAILS)
        assert details and all(whole for whole, _ in details), details
        assert all(lines <= 2 for _, lines in details), details
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["limit", "stopped"], indirect=True)
def test_storage_a_stopped_heavy_row_s_longer_detail_is_never_cut_on_a_phone(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "440")
    try:
        _panel(page)
        _kind(page, "tv")
        details = page.evaluate(_DETAILS)
        assert details and all(whole for whole, _ in details), details
    finally:
        capture.close(page)


# A heavy row's right edge, its padding there, and where its slot's Delete stands, if it has one.
_GUTTER = """() => [...document.querySelectorAll('.space-layer:not(.is-off) .space-heavy__slot')].map(slot => {
  const row = slot.querySelector('.space-heavy__row');
  const del = slot.querySelector('.space-heavy__del');
  const r = row.getBoundingClientRect();
  return { right: r.right, pad: parseFloat(getComputedStyle(row).paddingRight),
    left: parseFloat(getComputedStyle(row).paddingLeft),
    del: del ? [del.getBoundingClientRect().left, del.getBoundingClientRect().right] : null };
})"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_heavy_rows_keep_a_tight_gutter_for_delete_and_none_without_it(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)

    def no_deletes(route: Any) -> None:
        got = route.fetch()
        body = got.json()
        for item in body["items"]:
            item["media_ids"] = []
        route.fulfill(response=got, body=json.dumps(body))

    # The shows' list as one with nothing an admin may delete.
    page.context.route("**/api/dashboard/heaviest?kind=tv*", no_deletes)
    try:
        _panel(page)
        _kind(page, "movie")
        rows = page.evaluate(_GUTTER)
        dels = [r for r in rows if r["del"]]
        assert dels and len({r["pad"] for r in rows}) == 1, rows
        width = dels[0]["del"][1] - dels[0]["del"][0]
        assert rows[0]["pad"] == width + 8
        # Its Delete stands in the middle of the gutter.
        for r in dels:
            assert abs((r["right"] - r["del"][1]) - 4) < 0.5, r
        page.click(".space-layer:not(.is-off) .space-back")
        page.wait_for_selector(".space-layer[data-layer='all']:not(.is-off)")
        capture.settle(page)
        _kind(page, "tv")
        rows = page.evaluate(_GUTTER)
        # A list with no Delete keeps no room for one: its figures end where the rows' edge is.
        assert rows and all(not r["del"] and r["pad"] == r["left"] for r in rows), rows
    finally:
        capture.close(page)


def _gb(words: str) -> list[float]:
    """Every size in *words*, in GB."""
    return [
        float(n) * (1024 if unit == "TB" else 1)
        for n, unit in re.findall(r"([\d.]+)\s(GB|TB)", words.replace("\u00a0", " "))
    ]


@pytest.mark.parametrize("watch_state", ["untrusted"], indirect=True)
def test_storage_no_part_said_is_more_than_the_whole_while_a_disk_cannot_be_read(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        _panel(page)
        total = _gb(page.inner_text(".space-fig__one.is-on .space-fig__n small"))[0]
        strip = _gb(page.inner_text(".space-stats"))
        assert strip and max(strip) <= total, (strip, total)
        for k in ("tv", "anime"):
            row = page.inner_text(f".space-cat[data-k='{k}'] .space-cat__size")
            # The kinds on the disk that cannot be read are named as left out of the total.
            assert "not in the total" in row, row
        _kind(page, "tv")
        strip = _gb(page.inner_text(".space-stats"))
        assert all(n <= total for n in strip), (strip, total)
    finally:
        capture.close(page)


# The room the figure leaves under the line it shows.
_FIG_SPARE = """() => {
  const fig = document.querySelector('.space-fig').getBoundingClientRect();
  const line = document.querySelector('.space-fig__one.is-on .space-fig__line').getBoundingClientRect();
  return fig.bottom - line.bottom;
}"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("watch_state", ["limit", "stopped"], indirect=True)
def test_storage_a_kind_where_eviction_is_held_keeps_no_long_gap_above_the_bar(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        # The whole's long line, of the disk held or stopped, is not kept room for under a kind's.
        _kind(page, "tv")
        spare = page.evaluate(_FIG_SPARE)
        assert spare < 24, spare
        page.click(".space-layer:not(.is-off) .space-back")
        page.wait_for_selector(".space-layer[data-layer='all']:not(.is-off)")
        capture.settle(page)
        assert page.evaluate(_FIG_SPARE) < 2
    finally:
        capture.close(page)


# Each dot a reader sees in a heavy row's detail line, as [its left, its top, whether something of the
# line follows it on its own line, whether something comes before it there]: a dot written in the line
# or drawn before a part, left out where it falls outside what the line shows.
_DOTS = """() => [...document.querySelectorAll('.space-layer:not(.is-off) .space-heavy__row > small')].flatMap(s => {
  const clip = /inset\\(([^)]*)\\)/.exec(getComputedStyle(s).clipPath);
  const shown = s.getBoundingClientRect().left + (clip ? parseFloat(clip[1].split(' ').pop()) : 0);
  const parts = [];
  for (const n of s.childNodes) {
    const r = document.createRange();
    r.selectNodeContents(n);
    const text = n.textContent;
    const at = text.indexOf('·');
    if (n.nodeType === Node.TEXT_NODE) {
      if (at >= 0) { r.setStart(n, at); r.setEnd(n, at + 1); parts.push(['dot', r.getBoundingClientRect()]); }
      continue;
    }
    const box = n.getBoundingClientRect();
    if (getComputedStyle(n, '::before').content.includes('·')) {
      parts.push(['dot', new DOMRect(box.left, box.top, parseFloat(getComputedStyle(n).fontSize), box.height)]);
    }
    parts.push(['word', box]);
  }
  return parts.flatMap(([kind, box], i) => {
    if (kind !== 'dot' || box.left < shown - 0.5) return [];
    const line = (p) => p && p[0] === 'word' && Math.abs(p[1].top - box.top) < 2;
    return [[box.left, box.top, line(parts[i + 1]), parts.slice(0, i).some(line)]];
  });
})"""


def test_storage_a_heavy_row_s_detail_that_wraps_leaves_no_dot_at_a_line_s_end_or_start(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        _kind(page, "tv")
        details = page.evaluate(_DETAILS)
        assert any(lines == 2 for _, lines in details), details
        dots = page.evaluate(_DOTS)
        assert dots and all(after and before for _, _, after, before in dots), dots
    finally:
        capture.close(page)


_METER = """() => [...document.querySelectorAll('.space-meter')].filter(m => m.offsetWidth).map(m => {
  const r = m.getBoundingClientRect(); return [r.left, r.width, r.height]; })[0]"""


@pytest.mark.parametrize(
    "available", [5 * GB, 41 * GB // 2, 1200 * GB, None], ids=["5GB", "20.5GB", "1.17TB", "failed"]
)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_the_header_does_not_move_when_the_meter_s_figures_come_or_fail(
    browser: Any, watch_state: WatchApp, viewport: str, available: int | None
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    held: list[Any] = []
    context.route("**/api/dashboard/stats*", held.append)
    try:
        page = context.new_page()
        with page.expect_request("**/api/dashboard/stats*"):
            page.goto(f"{watch_state.url}/")
        # The bar has been fitted round the placeholder. The page cannot settle: the figures are held.
        page.wait_for_selector(".wbar.is-fit")
        page.evaluate("() => document.fonts.ready")
        before = page.evaluate(_METER)
        if available is None:
            held[0].fulfill(status=500)
        else:
            got = held[0].fetch()
            body = got.json()
            body["storage"]["available_bytes"] = available
            held[0].fulfill(response=got, body=json.dumps(body))
        page.wait_for_selector(".space-meter:not([aria-busy])")
        capture.settle(page)
        after = page.evaluate(_METER)
        assert after == pytest.approx(before, abs=1), (before, after)
    finally:
        capture.close(context.pages[0])
