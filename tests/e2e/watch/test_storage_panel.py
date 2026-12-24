"""The storage meter and its panel in a real browser, Chromium and WebKit: opening it, a kind's
heaviest titles and back, Keep and Undo, Download again's steps, room being made, Allow and
Check the disk again, and the way to it from Settings. Each transition is filmed frame by frame;
under reduced motion nothing in it may move."""

from __future__ import annotations

import itertools
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.capture import HOLD_AT_CLICK

pytestmark = pytest.mark.e2e

PANEL = ".space.is-open .space__panel"


def _open(
    browser: Any,
    app: WatchApp,
    viewport: str = "1280",
    reduced: bool = False,
    clock: bool = True,
    insets: dict[str, int] | None = None,
) -> Any:
    """The home page signed in as amy. *insets*: the safe-area insets every stylesheet is given, as
    a phone with a notch reports them."""
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=reduced, clock=clock
    )
    if insets:

        def notched(route: Any) -> None:
            sheet = route.fetch()
            inset = r"env\(safe-area-inset-(\w+)(?:,[^()]*)?\)"
            body = re.sub(inset, lambda m: f"{insets[m[1]]}px", sheet.text())
            route.fulfill(response=sheet, body=body)

        context.route(re.compile(r".*\.css(\?.*)?$"), notched)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.errors = errors  # type: ignore[attr-defined]
    return page


def _panel(page: Any) -> None:
    page.click(".space-meter")
    page.wait_for_selector(".space-fig__one.is-on .space-count")
    page.wait_for_function(
        "() => !!document.querySelector('.space-cat .space-count')"
        " && document.querySelector('.space-cat .space-count').textContent !== ''"
    )
    capture.settle(page)


def _tab(page: Any, name: str) -> None:
    page.click(f"#space-tab-{name}")
    capture.settle(page)


def _text(page: Any, selector: str) -> str:
    return " ".join(page.inner_text(selector).replace(" ", " ").split())


def _moved(taken: capture.Frames, reduced: bool) -> None:
    pictures = {p.read_bytes() for p in taken.paths}
    if reduced:
        assert taken.properties & capture.MOVING == set(), taken.properties
    else:
        assert taken.properties & capture.MOVING and len(pictures) > 1, taken.properties


@pytest.mark.parametrize("viewport", ["390", "768", "1280", "1920"])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_the_meter_opens_the_panel_on_what_is_available(
    browser: Any, watch_state: WatchApp, frames: Path, viewport: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, viewport, reduced)
    try:
        assert page.get_attribute(".space-meter", "aria-label") == (
            "Storage: 1.17\u00a0TB available of 1.6\u00a0TB: 45\u00a0GB free and 1.16\u00a0TB reclaimable"
        )
        taken = capture.step_frames(
            page,
            lambda: page.click(".space-meter"),
            frames,
            name="storage-open",
            state="usual",
            viewport=viewport,
            reduced=reduced,
        )
        page.wait_for_selector(PANEL)
        assert _text(page, ".space-fig__one.is-on .space-fig__n") == "1.17 TB available of 1.6 TB"
        assert _text(page, "#space-rule") == "Evicts only when a disk needs room"
        assert page.locator(".space-tab").all_inner_texts() == [
            "Storage",
            "Reclaimable",
            "Evicted",
        ]
        _moved(taken, reduced)
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_a_kind_opens_its_heaviest_titles_and_escape_comes_back(
    browser: Any, watch_state: WatchApp, frames: Path, viewport: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, viewport, reduced)
    try:
        _panel(page)
        page.wait_for_selector(".space-cat[data-k='movie'] .space-peek .space-mini")
        into = capture.step_frames(
            page,
            lambda: page.click(".space-cat[data-k='movie']"),
            frames,
            name="storage-drill",
            state="usual",
            viewport=viewport,
            reduced=reduced,
        )
        page.wait_for_selector(".space-layer[data-layer='movie'] .space-heavy__row")
        assert _text(page, ".space-fig__one.is-on .space-fig__n") == "604 GB Movies"
        tags = page.locator(".space-layer[data-layer='movie'] .space-tag").all_inner_texts()
        assert set(tags) <= {"Kept", "Reclaimable", "Arrived today", "Not reclaimable"}
        assert len(tags) == 8
        back = capture.step_frames(
            page,
            lambda: page.keyboard.press("Escape"),
            frames,
            name="storage-drill-back",
            state="usual",
            viewport=viewport,
            reduced=reduced,
        )
        page.wait_for_selector(".space-layer[data-layer='all'] .space-cats")
        assert page.is_visible(PANEL)
        page.click(".space-seg--other")
        page.wait_for_selector(".space-other")
        assert "mediaman never evicts these" in _text(page, ".space-other")
        page.click(".space-layer:not(.is-off) .space-back")
        page.wait_for_selector(".space-layer[data-layer='all']:not(.is-off)")
        _moved(into, reduced)
        _moved(back, reduced)
    finally:
        capture.close(page)


def _line(page: Any) -> list[str]:
    rows = page.locator("[data-line='/media/movies'] .space-item:not([inert]) .space-item__title")
    return [t.replace(" ", " ") for t in rows.all_inner_texts()]


def test_storage_each_tab_has_its_own_path_and_a_renamed_one_still_opens(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280", False)
    try:
        _panel(page)
        _tab(page, "evicted")
        assert page.evaluate("location.pathname + location.hash") == "/storage/evicted"
        _tab(page, "reclaimable")
        assert page.evaluate("location.pathname + location.hash") == "/storage/reclaimable"
        page.goto(f"{watch_state.url}/storage/deleted")
        capture.settle(page)
        assert page.evaluate("location.pathname") == "/storage/evicted"
        page.wait_for_selector("#space-tab-evicted[aria-selected='true']")
    finally:
        page.context.close()


@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_keep_takes_a_title_off_the_line_and_undo_puts_it_back(
    browser: Any, watch_state: WatchApp, frames: Path, reduced: bool
) -> None:
    app = watch_state
    page = _open(browser, app, "1280", reduced)
    try:
        _panel(page)
        _tab(page, "reclaimable")
        before = _line(page)
        assert before[0] == "Brass Sparrow"
        assert "Next" in _text(page, "[data-line='/media/movies'] .space-item .space-item__when")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        kept = capture.step_frames(
            page,
            lambda: page.click("#watch-keep-menu [data-days='7']"),
            frames,
            name="storage-keep",
            state="usual",
            viewport="1280",
            reduced=reduced,
        )
        page.wait_for_function("() => !document.querySelector('[data-space-keep=\"1000\"]')")
        assert _line(page)[0] == "Fourteen Summers"
        line = app.get_json("/api/dashboard/reclaimable?limit=1", who="amy")["disks"][0]["items"]
        assert line[0]["title"] == "Fourteen Summers"
        page.click(".ui-toast__action")
        page.wait_for_function("() => !!document.querySelector('[data-space-keep=\"1000\"]')")
        page.wait_for_selector("text=Keep undone for Brass Sparrow.")
        capture.settle(page)
        assert _line(page) == before
        line = app.get_json("/api/dashboard/reclaimable?limit=1", who="amy")["disks"][0]["items"]
        assert line[0]["title"] == "Brass Sparrow"
        _moved(kept, reduced)
    finally:
        capture.close(page)


def _along(page: Any, action: Any, measure: str, to_ms: int = 450, every_ms: int = 10) -> list[Any]:
    """Click with *action*, then what the page script *measure* answers at each moment of the
    motion it started, from its start to *to_ms*."""
    page.evaluate(HOLD_AT_CLICK)
    action()
    page.evaluate(capture._TWO_FRAMES)
    seen = []
    for t in range(0, to_ms + 1, every_ms):
        page.evaluate(capture._SEEK, t)
        seen.append(page.evaluate(measure))
    page.evaluate(capture._RELEASE)
    return seen


# The line's rows, each one's box; a row that is closing or opening is clipped to its own box.
_ROW_BOXES = """() => [...document.querySelectorAll("[data-line='/media/movies'] .space-item")]
  .map(li => li.getBoundingClientRect()).filter(r => r.height > 0.5).map(r => [r.top, r.bottom])"""


def _never_overlap(boxes: list[list[float]]) -> None:
    ordered = sorted(boxes)
    for above, below in itertools.pairwise(ordered):
        assert below[0] >= above[1] - 0.5, (above, below)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_keep_and_undo_never_set_one_row_over_another(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        _tab(page, "reclaimable")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        went = _along(page, lambda: page.click("#watch-keep-menu [data-days='7']"), _ROW_BOXES)
        page.wait_for_function("() => !document.querySelector('[data-space-keep=\"1000\"]')")
        capture.settle(page)
        page.wait_for_selector(".ui-toast__action")
        back = _along(page, lambda: page.click(".ui-toast__action"), _ROW_BOXES)
        # The rows closed up as one went and opened out as it came: some moment had both going.
        assert len({len(m) for m in went}) > 1 or len({len(m) for m in back}) > 1
        for boxes in went + back:
            _never_overlap(boxes)
        # The menu goes at once: none of its words are left to fade over the rows below.
        assert (
            page.evaluate(
                "() => getComputedStyle(document.querySelector('#watch-keep-menu')).opacity"
            )
            == "0"
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_a_tab_changes_without_two_panes_on_show_at_once(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        both = """() => [...document.querySelectorAll('.space-pane')]
          .map(p => parseFloat(getComputedStyle(p).opacity))"""
        seen = _along(page, lambda: page.click("#space-tab-reclaimable"), both, to_ms=400)
        # Whichever one is going has all but gone before the other starts to show.
        assert all(sorted(o)[-2] < 0.06 for o in seen), max(seen, key=lambda o: sorted(o)[-2])
        assert seen[0][0] > 0.9 and seen[-1][1] > 0.99
    finally:
        capture.close(page)


def _record(page: Any, action: Any, sample: str, done: str, timeout_ms: int = 20000) -> list[Any]:
    """One real animation frame at a time, *sample* (a page function) is read, from before *action*
    until *done* (a page function of the readings so far) holds. A motion that never ends is an
    error, not a short list."""
    page.evaluate(
        """([sample, done, ms]) => {
          const read = new Function('return (' + sample + ')')();
          const over = new Function('return (' + done + ')')();
          window.__rec = [];
          const t0 = performance.now();
          window.__fin = new Promise((resolve, reject) => {
            const tick = () => {
              window.__rec.push(read());
              if (over(window.__rec)) resolve();
              else if (performance.now() - t0 > ms) reject(new Error('the motion never ended'));
              else requestAnimationFrame(tick);
            };
            requestAnimationFrame(tick);
          });
        }""",
        [sample, done, timeout_ms],
    )
    action()
    page.evaluate("() => window.__fin")
    return page.evaluate("() => window.__rec")


# True while anything in the panel is still moving: a roll, a swap, a layer on its way out, or any
# animation or transition that has an end and runs on the clock (not the scroll-driven fade).
_BUSY = """!!document.querySelector('.space-roll, .space-layer.is-swap, .space-fig.is-rolling')
  || document.querySelectorAll('.space-stage > .space-layer').length > 1
  || document.querySelector('.space__panel').getAnimations({ subtree: true })
    .some(a => a.timeline instanceof DocumentTimeline && a.playState === 'running'
      && a.effect.getComputedTiming().iterations !== Infinity)"""

# One real frame of the figures: where the bar and the tiles stand, and for each pair of old and
# new words the part of each that shows through the clip that holds them.
_FILM = """() => {
  const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const cut = (r, c) => [Math.max(r[0], c[0]), Math.max(r[1], c[1]), Math.min(r[2], c[2]), Math.min(r[3], c[3])];
  const read = () => {
    const fig = document.querySelector('.space-fig');
    const fc = box(fig);
    const frame = { shown: [], still: ['.space-bar', '.space-stats', ...[0, 1, 2].map(i => `.space-stat:nth-child(${i + 1})`),
      '.space-fig'].map(q => box(document.querySelector(q))), pairs: [] };
    const on = [...fig.children].filter(e => parseFloat(getComputedStyle(e).opacity) > 0);
    if (on.length) frame.pairs.push(on.flatMap(e => [e.querySelector('.space-fig__n'), e.querySelector('.space-fig__line')])
      .map(e => cut(box(e), fc)));
    for (const w of document.querySelectorAll('.space-roll')) {
      const c = box(w);
      const lines = [...w.firstElementChild.children];
      frame.pairs.push(lines.map(e => cut(box(e), c)));
      const part = e => Math.max(0, Math.min(box(e)[3], c[3]) - Math.max(box(e)[1], c[1])) / (box(e)[3] - box(e)[1]);
      frame.shown.push(lines.map(part));
    }
    // The words of the list under the tiles that show, each with where it stands.
    const words = [];
    const walk = document.createTreeWalker(document.querySelector('.space-stage'), NodeFilter.SHOW_TEXT);
    for (let t = walk.nextNode(); t; t = walk.nextNode()) {
      const said = t.textContent.trim();
      if (!said) continue;
      let o = 1;
      for (let e = t.parentElement; e; e = e.parentElement) {
        const st = getComputedStyle(e);
        o *= parseFloat(st.opacity);
        if (st.visibility === 'hidden' || st.display === 'none') o = 0;
      }
      const r = document.createRange();
      r.selectNodeContents(t);
      const b = r.getBoundingClientRect();
      if (o > 0.05 && b.width > 0 && b.height > 0) words.push([said, b.left, b.top, b.right, b.bottom]);
    }
    frame.words = words;
    frame.free = document.querySelectorAll('.space-stat[data-part="free"] .space-roll').length;
    frame.busy = BUSY;
    return frame;
  };
  return read(); }""".replace("BUSY", _BUSY)


def _seen(rect: list[float]) -> bool:
    return rect[2] - rect[0] > 0.5 and rect[3] - rect[1] > 0.5


def _truly_rolls(rec: list[dict[str, Any]]) -> None:
    """On every frame the old words and the new are never in the same pixels, something shows
    wherever words are changing, and nothing outside the clips moves."""
    for frame in rec:
        assert frame["still"] == rec[0]["still"], (frame["still"], rec[0]["still"])
    rolled = 0
    for frame in rec:
        for words in frame["pairs"]:
            # Each pair is old then new: [old line, old line 2, new line, new line 2] or [old, new].
            half = len(words) // 2
            old, new = words[:half], words[half:]
            for a in old:
                for b in new:
                    both = _seen(a) and _seen(b)
                    over = min(a[3], b[3]) - max(a[1], b[1])
                    assert not (both and over > 1 and min(a[2], b[2]) - max(a[0], b[0]) > 1), (a, b)
            assert any(_seen(w) for w in words), "nothing shows where the words change"
            if len(words) > 1 and any(_seen(w) for w in old) and any(_seen(w) for w in new):
                rolled += 1
    assert rolled, "nothing rolled"
    # Each roll ends with the new words in full view, so the track really moves.
    most = max(len(f["shown"]) for f in rec)
    arrived = sum(1 for f in rec for old, new in f["shown"] if new > 0.9)
    assert most and arrived >= most, (most, arrived)


def _no_two_words_in_the_same_pixels(rec: list[dict[str, Any]], still: tuple[str, ...]) -> None:
    for frame in rec:
        words = frame["words"]
        for i, (a, *ra) in enumerate(words):
            for b, *rb in words[i + 1 :]:
                wide = min(ra[2], rb[2]) - max(ra[0], rb[0])
                high = min(ra[3], rb[3]) - max(ra[1], rb[1])
                assert not (wide > 1 and high > 1), (a, ra, b, rb)
    for said in still:
        stood = {tuple(round(x, 1) for x in w[1:]) for f in rec for w in f["words"] if w[0] == said}
        assert len(stood) <= 1, (said, stood)


def _film(page: Any, action: Any) -> list[dict[str, Any]]:
    """The figures as the page stands, then with every animation held from *action* on and moved
    on a step at a time, until nothing moves."""
    before = page.evaluate(_FILM)
    capture.hold(page)
    action()
    rec = capture.film(page, _FILM, until=f"() => !({_BUSY})", every_ms=10)
    capture.let_go(page)
    return [before, *rec]


@pytest.mark.parametrize("viewport", ["390", "768", "1280", "1920"])
@pytest.mark.parametrize("way", ["in", "kind", "back"])
def test_storage_figures_roll_one_above_the_other_as_a_kind_opens_changes_and_closes(
    browser: Any, watch_state: WatchApp, viewport: str, way: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        drill = ".space-cat[data-k='movie']"
        back = ".space-layer:not(.is-off) .space-back"
        if way == "back":
            # Back straight away is the hard case: the list that came has not yet shed its delay.
            capture.hold(page)
            page.click(drill)
            capture.move_on(page, 32)
        elif way == "kind":
            page.click(drill)
            page.wait_for_selector(back)
            capture.settle(page)
        if way == "kind":
            action = lambda: page.click(".space-seg[data-k='tv']")  # noqa: E731
        else:
            action = lambda: page.click(back if way == "back" else drill)  # noqa: E731
        rec = _film(page, action)
        _truly_rolls(rec)
        _no_two_words_in_the_same_pixels(rec, ("Heaviest first",) if way == "kind" else ())
        assert any(f["free"] for f in rec) == (way != "kind"), "the Free tile rolls with the others"
        capture.settle(page)
        free = page.inner_text(".space-stat[data-part='free'] .space-count")
        assert free == ("—" if way != "back" else "45\u00a0GB")
    finally:
        capture.close(page)


# Each title row of the list with how much of it shows: its opacity times every one above it.
_ROWS = """() => ({ busy: BUSY, rows: [...document.querySelectorAll('.space-stage .space-heavy__row')].map(r => {
  let o = 1;
  for (let e = r; e && !e.classList.contains('space-stage'); e = e.parentElement) o *= parseFloat(getComputedStyle(e).opacity);
  return [r.querySelector('b').textContent, o];
}) })""".replace("BUSY", _BUSY)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_a_kind_change_fades_the_old_rows_out_once_and_brings_the_new_in_once(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        page.click(".space-cat[data-k='movie']")
        page.wait_for_selector(".space-layer[data-layer='movie'] .space-heavy__row")
        capture.settle(page)
        old = {title for title, _ in page.evaluate(_ROWS)["rows"]}
        rec = [page.evaluate(_ROWS)]
        capture.hold(page)
        page.click(".space-seg[data-k='tv']")
        rec += capture.film(page, _ROWS, until=f"() => !({_BUSY})", every_ms=10)
        capture.let_go(page)
        runs: dict[str, list[float]] = {}
        for frame in rec:
            for title, seen in frame["rows"]:
                runs.setdefault(title, []).append(seen)
        new = set(runs) - old
        assert old and new, (old, new)
        for title in old:
            # From what it showed down to nothing: never a jump to nothing, never back up.
            going = runs[title]
            back_up = max(o - min(going[: i + 1]) for i, o in enumerate(going))
            assert back_up <= 1e-3, f"{title}: {going}"
            assert any(0.05 < o < 0.95 for o in going), f"{title}: {going}"
        for title in new:
            coming = runs[title]
            down = max(max(coming[: i + 1]) - o for i, o in enumerate(coming))
            assert down <= 1e-3, f"{title}: {coming}"
            assert coming[-1] > 0.99, f"{title}: {coming}"
    finally:
        capture.close(page)


# Every figure in the clip that holds them, as much of its words as shows through it.
_FIGS = """() => {
  const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const fig = document.querySelector('.space-fig');
  const c = box(fig);
  const shown = [...fig.children].filter(e => parseFloat(getComputedStyle(e).opacity) > 0.02).map(e => {
    const r = box(e);
    return [e.innerText.replace(/\\s+/g, ' ').trim(), Math.max(r[0], c[0]), Math.max(r[1], c[1]), Math.min(r[2], c[2]), Math.min(r[3], c[3])];
  }).filter(r => r[3] - r[1] > 0.5 && r[4] - r[2] > 0.5);
  return { busy: BUSY, shown };
}""".replace("BUSY", _BUSY)


@pytest.mark.parametrize("viewport", ["390", "768"])
@pytest.mark.parametrize("gap", [1, 2, 4], ids=["next-frame", "two-frames", "four-frames"])
def test_storage_kind_changes_close_together_never_print_two_figures_over_each_other(
    browser: Any, watch_state: WatchApp, viewport: str, gap: int
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        page.click(".space-cat[data-k='movie']")
        page.wait_for_selector(".space-layer[data-layer='movie'] .space-heavy__row")
        capture.settle(page)
        rec = [page.evaluate(_FIGS)]
        capture.hold(page)
        page.evaluate("() => document.querySelector(\".space-seg[data-k='anime']\").click()")
        # The second change comes *gap* frames into the first one.
        rec += capture.film(page, _FIGS, at_least_ms=16 * gap)
        page.evaluate("() => document.querySelector(\".space-seg[data-k='tv']\").click()")
        rec += capture.film(page, _FIGS, until=f"() => !({_BUSY})", every_ms=10)
        capture.let_go(page)
        capture.settle(page)
        for frame in rec:
            shown = frame["shown"]
            # One going and one coming at most, and never two in the same pixels.
            assert len(shown) <= 2, shown
            for a, b in itertools.combinations(shown, 2):
                wide = min(a[3], b[3]) - max(a[1], b[1])
                high = min(a[4], b[4]) - max(a[2], b[2])
                assert not (wide > 1 and high > 1), (a, b)
        assert _text(page, ".space-fig__one.is-on .space-fig__n") == "716 GB TV Shows"
        layer = ".space-layer:not(.is-off)"
        assert _text(page, f"{layer} .space-back-line > span") == "Heaviest first"
        assert _text(page, f"{layer} .space-all") == "See all 15 by size"
        assert page.locator(".space-layer[data-layer='tv'] .space-heavy__row").count() > 0
    finally:
        capture.close(page)


@pytest.mark.frames
def test_storage_keep_goes_from_its_dim_straight_into_the_collapse(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        _panel(page)
        _tab(page, "reclaimable")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        # From before the click until the row has gone, which it must have after dimming.
        rec = _record(
            page,
            lambda: page.click("#watch-keep-menu [data-days='7']"),
            """() => {
              const b = document.querySelector('[data-space-keep="1000"]');
              return b ? parseFloat(getComputedStyle(b.closest('.space-item')).opacity) : 0;
            }""",
            "rec => rec.some(o => o < 1) && rec[rec.length - 1] === 0",
        )
        seen = rec[next(i for i, o in enumerate(rec) if o < 1) :]
        assert all(b <= a + 1e-6 for a, b in itertools.pairwise(seen)), seen
        assert seen[-1] < 0.1
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_escape_closes_the_keep_menu_first_and_the_panel_on_the_second(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        _tab(page, "reclaimable")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        page.keyboard.press("Escape")
        page.wait_for_selector("#watch-keep-menu:not(.is-open)", state="attached")
        assert page.is_visible(PANEL)
        assert page.evaluate("() => document.activeElement.matches('[data-space-keep]')")
        page.keyboard.press("Escape")
        page.wait_for_selector(".space:not(.is-open)", state="attached")
    finally:
        capture.close(page)


@pytest.mark.frames
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_with_reduced_motion_a_tab_and_a_kind_change_in_one_frame(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "1280", reduced)
    try:
        _panel(page)
        sample = """() => [
          [...document.querySelectorAll('.space-pane')].map(p => parseFloat(getComputedStyle(p).opacity)),
          [...document.querySelectorAll('.space-fig__one')].map(n => parseFloat(getComputedStyle(n).opacity)),
        ]"""
        rec = _record(
            page,
            lambda: page.click("#space-tab-reclaimable"),
            sample,
            "rec => { const t = rec[rec.length - 1][0]; return t[0] === 0 && t[1] === 1; }",
        )
        gone = [i for i, (t, _) in enumerate(rec) if max(t) < 0.99]
        if reduced:
            assert gone == [], gone
        else:
            assert gone
        page.click("#space-tab-storage")
        capture.settle(page)
        if reduced:
            rec = _record(
                page,
                lambda: page.click(".space-cat[data-k='movie']"),
                sample,
                "rec => { const f = rec[rec.length - 1][1]; return f[0] === 0 && f[1] === 1; }",
            )
            flips = [f for _, f in rec if 0 < f[0] < 1 or 0 < f[1] < 1]
            assert flips == [], flips
            page.click(".space-seg[data-k='tv']")
            assert page.evaluate(
                "() => !document.querySelector('.space-layer.is-swap') && document.querySelectorAll('.space-layer').length === 1"
                " && !!document.querySelector('.space-layer[data-layer=\"tv\"] .space-heavy')"
            )
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["trial"], indirect=True)
def test_storage_on_a_phone_a_kind_and_its_count_never_break_for_the_long_figure(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        lines = page.evaluate(
            """() => [...document.querySelectorAll('.space-cat:not(.space-c--free)')].map(c => {
              const words = c.children[1];
              return [words.querySelector('b').getClientRects().length,
                Math.round(words.querySelector('b').getBoundingClientRect().height),
                Math.round(words.querySelector('small').getBoundingClientRect().height)];
            })"""
        )
        # One line each: a name of 20px or less, a count of 20px or less.
        assert all(height <= 20 and small <= 20 for _, height, small in lines), lines
    finally:
        capture.close(page)


def _stop_timers(page: Any) -> None:
    """The page's timers stand still from a moment ahead of its clock, which runs on while it is
    read: further ahead each time that moment has gone by before it is set."""
    ahead = 0.1
    while True:
        now = page.evaluate("() => Date.now()") / 1000
        try:
            page.clock.pause_at(datetime.fromtimestamp(now + ahead, UTC))
            return
        except PlaywrightError as e:
            if "to the past" not in str(e) or ahead > 10:
                raise
            ahead *= 4


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_undo_swaps_its_toast_without_two_toasts_on_show_at_once(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        _tab(page, "reclaimable")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        page.click("#watch-keep-menu [data-days='7']")
        page.wait_for_selector(".ui-toast__action")
        capture.settle(page)
        opacities = (
            "() => [...document.querySelectorAll('.ui-toast')]"
            ".map(t => parseFloat(getComputedStyle(t).opacity))"
        )
        # The hard case, whatever the machine: the answer is in before any of the old toast's fade
        # has run. The page's timers stand still and the click holds every animation it starts,
        # so the old toast is still there however long the answer takes; then the timers and the
        # animations go on together, 10 ms at a time.
        _stop_timers(page)
        page.evaluate(HOLD_AT_CLICK)
        page.evaluate("() => document.querySelector('.ui-toast__action').click()")
        # Asked from here: a wait in the page would run on its stopped timers.
        answered = "() => !!document.querySelector('.ui-toast:not(.is-leaving)')"
        for _ in range(500):
            if page.evaluate(answered):
                break
            time.sleep(0.02)
        else:
            raise AssertionError("the Undo was never answered")
        seen = []
        for t in range(0, 501, 10):
            page.evaluate(capture._SEEK, t)
            seen.append(page.evaluate(opacities))
            page.clock.run_for(10)
        page.evaluate(capture._RELEASE)
        page.clock.resume()
        assert any(len(o) == 2 for o in seen)
        assert seen[-1] == [1], seen
        assert all(sorted(o)[-2] < 0.06 for o in seen if len(o) == 2)
    finally:
        capture.close(page)


def test_storage_on_a_phone_a_toast_covers_no_row_and_moves_none(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        _tab(page, "reclaimable")
        pane = "document.querySelector('#space-reclaimable')"
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        page.click("#watch-keep-menu [data-days='7']")
        page.wait_for_selector(".ui-toast__action")
        capture.settle(page)
        # The pane ends above the toast once its own move is over.
        page.wait_for_function(
            f"() => {pane}.getBoundingClientRect().bottom"
            " <= document.querySelector('.ui-toast').getBoundingClientRect().top"
        )
        assert page.evaluate(f"() => {pane}.scrollTop") == 0
        page.click(".ui-toast__action")
        page.wait_for_selector("text=Keep undone for Brass Sparrow.")
        capture.settle(page)
        assert page.evaluate(f"() => {pane}.scrollTop") == 0
        under = page.evaluate(
            f"() => document.querySelector('[data-space-keep=\"1000\"]').closest('.space-item')"
            f".getBoundingClientRect().top - {pane}.getBoundingClientRect().top"
        )
        assert under >= 0
    finally:
        capture.close(page)


# The toast is clear of the panel, or wholly inside it below the end of the pane: between the pane
# and the foot, or over the foot.
_TOAST_CLEAR = """(notch) => {
  const r = q => document.querySelector(q).getBoundingClientRect();
  const panel = r('.space__panel'), t = r('.ui-toast'), pane = r('.space-pane.is-on');
  const off = b => b.left >= notch.left && b.right <= innerWidth - notch.right && b.bottom <= innerHeight - notch.bottom;
  if (!off(panel) || !off(t)) return false;
  const clear = t.right <= panel.left || t.left >= panel.right || t.bottom <= panel.top || t.top >= panel.bottom;
  const kept = t.left >= panel.left && t.right <= panel.right && pane.bottom <= t.top + 0.5 && t.bottom <= panel.bottom;
  return clear || kept;
}"""

# One real frame: each toast that shows, and every word or picture of the pane that shows under one.
_UNDER = """() => {
  const seen = e => { let o = 1; for (let x = e; x; x = x.parentElement) { const s = getComputedStyle(x);
    if (s.display === 'none' || s.visibility === 'hidden') return 0; o *= parseFloat(s.opacity); } return o; };
  const pane = document.querySelector('.space-pane.is-on');
  const p = pane.getBoundingClientRect();
  const toasts = [...document.querySelectorAll('.ui-toast')].filter(t => seen(t) > 0.05).map(t => t.getBoundingClientRect());
  const hits = [];
  const walk = document.createTreeWalker(pane, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const el = n.nodeType === 3 ? n.parentElement : n;
    if (n.nodeType === 3 ? !n.textContent.trim() : n.tagName !== 'IMG') continue;
    if (seen(el) < 0.05) continue;
    const g = document.createRange();
    g.selectNodeContents(n);
    for (const b of n.nodeType === 3 ? g.getClientRects() : [n.getBoundingClientRect()]) {
      const c = [Math.max(b.left, p.left), Math.max(b.top, p.top), Math.min(b.right, p.right), Math.min(b.bottom, p.bottom)];
      if (c[2] - c[0] < 1 || c[3] - c[1] < 1) continue;
      for (const t of toasts) {
        if (Math.min(c[2], t.right) - Math.max(c[0], t.left) > 1 && Math.min(c[3], t.bottom) - Math.max(c[1], t.top) > 1)
          hits.push([(n.textContent || n.alt || 'img').trim().slice(0, 30), Math.round(c[1]), Math.round(c[3]), Math.round(t.top)]);
      }
    }
  }
  const moving = document.getAnimations().some(a => a.playState === 'running' && a.effect
    && a.effect.getComputedTiming().iterations !== Infinity && a.timeline instanceof DocumentTimeline);
  return { hits, toasts: toasts.length, opacities: [...document.querySelectorAll('.ui-toast')].map(seen),
    leaving: document.querySelectorAll('.ui-toast.is-leaving').length,
    said: [...document.querySelectorAll('.ui-toast:not(.is-leaving)')].map(t => t.textContent).join(' '),
    bottom: Math.round(p.bottom), busy: moving };
}"""


def _toast_film(
    page: Any, action: Any, done: str, began: str = "f => true"
) -> list[dict[str, Any]]:
    """Every real frame from before *action* until the toasts and the pane are at rest and *done*
    (a page function of the last frame) holds, once some frame since the start was *began*."""
    return _record(
        page,
        action,
        _UNDER,
        f"rec => rec.some({began}) && !rec[rec.length - 1].busy && ({done})(rec[rec.length - 1])",
    )


def _covers_nothing(rec: list[dict[str, Any]], reduced: bool) -> None:
    for frame in rec:
        assert frame["hits"] == [], frame
    if reduced:
        # Nothing fades: a toast is there or not, and the pane's end moves in one step.
        assert all(o < 0.05 or o > 0.99 for f in rec for o in f["opacities"]), rec
        ends = [f["bottom"] for f in rec]
        assert len({b for a, b in itertools.pairwise(ends) if a != b}) <= 1, ends


_NONE = {"top": 0, "right": 0, "bottom": 0, "left": 0}
_SIDEWAYS = {"top": 0, "right": 47, "bottom": 21, "left": 47}


# A phone held upright; tablets and windows; phones on their side, notched, where the panel is short.
@pytest.mark.frames
@pytest.mark.parametrize(
    ("size", "notch", "reduced"),
    [
        ((390, 844), _NONE, False),
        ((600, 1024), _NONE, False),
        ((768, 1024), _NONE, False),
        ((900, 1024), _NONE, False),
        ((1024, 768), _NONE, False),
        ((1280, 1024), _NONE, False),
        ((1920, 1024), _NONE, False),
        ((844, 390), _NONE, False),
        ((844, 390), _SIDEWAYS, False),
        ((932, 430), _SIDEWAYS, False),
        ((768, 1024), _NONE, True),
        ((844, 390), _SIDEWAYS, True),
    ],
    ids=lambda v: (
        f"{v[0]}x{v[1]}"
        if isinstance(v, tuple)
        else ("reduced" if v else "motion")
        if isinstance(v, bool)
        else "notch"
        if v["left"]
        else "plain"
    ),
)
def test_storage_the_toast_never_sits_over_any_part_of_the_panel(
    browser: Any,
    watch_state: WatchApp,
    size: tuple[int, int],
    notch: dict[str, int],
    reduced: bool,
) -> None:
    # The page's own clock: the frames are read as they are drawn.
    viewport = "390" if size[0] == 390 else "1280"
    page = _open(browser, watch_state, viewport, reduced, clock=False, insets=notch)
    try:
        if size[0] != 390:
            page.set_viewport_size({"width": size[0], "height": size[1]})
        _panel(page)
        _tab(page, "reclaimable")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        # From the press, as it comes: the room is there before any of the toast shows.
        kept = _toast_film(
            page,
            lambda: page.click("#watch-keep-menu [data-days='7']"),
            "f => f.toasts === 1 && f.opacities[0] > 0.99",
        )
        _covers_nothing(kept, reduced)
        page.wait_for_function(_TOAST_CLEAR, arg=notch, timeout=5000)
        if size[1] <= 500:
            # Too short to give up any of the list: the toast stands over the foot instead.
            assert page.evaluate(
                "() => { const r = q => document.querySelector(q).getBoundingClientRect();"
                " return r('.space-pane.is-on').bottom >= r('.space__foot').top - 1; }"
            )
            # What it stands over is put away, so none of the foot reads through it.
            page.wait_for_function(
                "() => getComputedStyle(document.querySelector('.space__foot .btn')).visibility"
                " === 'hidden'",
                timeout=5000,
            )
        # Undo swaps it for the next; then that one goes, as it does when its time is up.
        undone = _toast_film(
            page,
            lambda: page.click(".ui-toast__action"),
            "f => f.leaving === 0 && f.toasts === 1 && f.opacities[0] > 0.99",
            "f => f.said.includes('Keep undone')",
        )
        _covers_nothing(undone, reduced)
        gone = _toast_film(
            page,
            lambda: page.evaluate(
                "() => window.UIFeedback.dismiss(document.querySelector('.ui-toast'))"
            ),
            "f => f.opacities.length === 0",
            "f => f.leaving > 0 || f.opacities.length === 0",
        )
        _covers_nothing(gone, reduced)
        assert page.evaluate(
            "() => { const b = document.querySelector('.space__foot .btn').getBoundingClientRect();"
            " const at = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);"
            " return !!at.closest('.space__foot .btn')"
            " && document.querySelector('.space-pane.is-on').getBoundingClientRect().bottom"
            " >= document.querySelector('.space__foot').getBoundingClientRect().top - 1; }"
        )
    finally:
        capture.close(page)


@pytest.mark.frames
@pytest.mark.parametrize("size", [(390, 844), (768, 1024)], ids=["390", "768x1024"])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_a_slow_undo_moves_the_pane_end_once(
    browser: Any, watch_state: WatchApp, size: tuple[int, int], reduced: bool
) -> None:
    page = _open(browser, watch_state, "390" if size[0] == 390 else "1280", reduced, clock=False)
    held: list[Any] = []
    try:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        _panel(page)
        _tab(page, "reclaimable")
        page.click("[data-space-keep]")
        page.wait_for_selector("#watch-keep-menu.is-open")
        page.click("#watch-keep-menu [data-days='7']")
        page.wait_for_selector(".ui-toast__action")
        page.wait_for_function(_TOAST_CLEAR, arg=_NONE, timeout=5000)
        page.route("**/api/media/*/unprotect", lambda route: held.append(route))
        # Every frame from the press until the next toast is in and all is at rest.
        page.evaluate(
            """(sample) => {
              const read = new Function('return (' + sample + ')')();
              window.__rec = [];
              const t0 = performance.now();
              window.__fin = new Promise((resolve, reject) => {
                const tick = () => {
                  const f = read();
                  window.__rec.push(f.bottom);
                  if (f.said.includes('Keep undone') && f.leaving === 0 && !f.busy
                      && f.opacities.every(o => o > 0.99)) resolve();
                  else if (performance.now() - t0 > 15000) reject(new Error('it never settled'));
                  else requestAnimationFrame(tick);
                };
                requestAnimationFrame(tick);
              });
            }""",
            _UNDER,
        )
        page.click(".ui-toast__action")
        # The answer is held well past the old toast's leaving.
        page.wait_for_timeout(1200)
        assert len(held) == 1
        held[0].continue_()
        page.evaluate("() => window.__fin")
        ends = page.evaluate("() => window.__rec")
        steps = [b - a for a, b in itertools.pairwise(ends) if a != b]
        # One way only: never out and back again.
        assert all(s > 0 for s in steps) or all(s < 0 for s in steps), ends
        if reduced:
            assert len(steps) <= 1, ends
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


def _button(page: Any) -> str:
    return _text(page, "#space-evicted .space-item[data-id] .space-go")


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_download_again_runs_the_way_back_and_the_row_leaves(
    browser: Any, watch_state: WatchApp, frames: Path, viewport: str
) -> None:
    app = watch_state
    page = _open(browser, app, viewport)
    try:
        _panel(page)
        _tab(page, "evicted")
        first = page.locator("#space-evicted .space-item").first
        assert "Windward" in first.inner_text()
        first.locator(".space-go").click()
        # Queued at once on the press, the old words fading where they stood.
        page.wait_for_function(
            "() => document.querySelector('#space-evicted .space-go').textContent.trim() === 'Queued'",
            timeout=1000,
        )
        page.wait_for_selector("text=Windward is queued.")
        app.download("Windward", "downloading", 40)
        page.wait_for_function(
            "() => document.querySelector('#space-evicted .space-go').textContent"
            ".includes('Downloading 40%')",
            timeout=10000,
        )
        app.download("Windward", "ready")
        page.wait_for_selector("text=Windward is ready to watch.", timeout=10000)
        page.wait_for_selector("#space-evicted .space-go.is-play", timeout=5000)
        assert page.get_attribute("#space-evicted .space-go.is-play", "aria-label") == (
            "Play Windward"
        )
        # A beat on Play, then the row leaves and the rows below slide up.
        taken = capture.timed_frames(
            page,
            lambda: None,
            frames,
            name="storage-again-leaves",
            state="usual",
            viewport=viewport,
            every_ms=200,
            frames=12,
        )
        page.wait_for_function(
            "() => ![...document.querySelectorAll('#space-evicted .space-item:not([inert])"
            " .space-item__title')].some(t => t.textContent === 'Windward')",
            timeout=8000,
        )
        assert len(taken.paths) == 13
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


@pytest.mark.frames
@pytest.mark.parametrize("watch_state", ["making_room"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_making_room_evicts_the_front_of_the_line_one_by_one(
    browser: Any, watch_state: WatchApp, frames: Path, viewport: str
) -> None:
    app = watch_state
    page = _open(browser, app, viewport)
    tv = "[data-line='/media/tv'] .space-item:not([inert]) .space-item__title"
    try:
        _panel(page)
        assert "Making room for Brightwater · Season 2." in _text(page, "#space-storage")
        _tab(page, "reclaimable")
        assert _text(page, "[data-line='/media/tv'] .space-item .space-item__when") == (
            "Evicting now"
        )
        seen = []
        for n in range(1, 5):
            front = page.locator(tv).first.inner_text().replace(" ", " ")
            app.step()
            taken = capture.timed_frames(
                page,
                lambda f=front: page.wait_for_function(
                    "f => ![...document.querySelectorAll("
                    "\"[data-line='/media/tv'] .space-item:not([inert]) .space-item__title\")]"
                    ".some(t => t.textContent.replace(/\\u00a0/g, ' ') === f)",
                    arg=f,
                    timeout=10000,
                ),
                frames,
                name=f"storage-making-{n}",
                state="making_room",
                viewport=viewport,
                every_ms=120,
                frames=6,
            )
            assert taken.paths
            seen.append(front)
            page.wait_for_function(
                "n => document.querySelector('#space-tab-evicted .space-tab__count')"
                ".textContent === String(n)",
                arg=n,
                timeout=5000,
            )
        assert seen == [
            "Dockside · Season 2",
            "Dockside · Season 1",
            "Iron Petal Academy · Season 1",
            "The Long Coast · Season 3",
        ]
        app.step()
        page.wait_for_selector(".space-notice--ok", timeout=10000)
        assert "Evicted 4 titles" in _text(page, "#space-reclaimable .space-notice--ok")
        _tab(page, "evicted")
        assert page.inner_text("#space-tab-evicted .space-tab__count") == ""
        assert "Just now" in _text(page, "#space-evicted .space-group")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["limit"], indirect=True)
def test_storage_the_held_figure_under_reclaimable_stays_on_one_line_on_a_phone(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _panel(page)
        cap = ".space-stat[data-part='room'] small"
        for width in (390, 440):
            page.set_viewport_size({"width": width, "height": 844})
            capture.settle(page)
            assert re.fullmatch(r"[\d.]+ [GT]B held", _text(page, cap)), _text(page, cap)
            lines = page.evaluate(
                "s => { const e = document.querySelector(s);"
                " return e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight); }",
                cap,
            )
            assert lines < 1.5, (width, lines)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["limit"], indirect=True)
def test_storage_allow_lets_the_held_download_go_on(
    browser: Any, watch_state: WatchApp, frames: Path
) -> None:
    app = watch_state
    page = _open(browser, app)
    try:
        _panel(page)
        page.wait_for_selector(".space-meter.space-meter--warn")
        assert "does not count while eviction is held there by today’s limit." in _text(
            page, ".space-fig__one.is-on .space-fig__line"
        )
        taken = capture.step_frames(
            page,
            lambda: page.click("[data-act='allow']"),
            frames,
            name="storage-allow",
            state="limit",
            viewport="1280",
            span_ms=600,
        )
        page.wait_for_selector(".space-notice--ok")
        assert _text(page, ".space-notice--ok").startswith(
            "Allowed 250 GB more today on TV & Anime."
        )
        page.wait_for_function(
            "() => document.querySelector('#space-rule').textContent.includes('Evicts only')",
            timeout=20000,
        )
        assert taken.paths
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["stopped"], indirect=True)
def test_storage_check_the_disk_again_starts_eviction_there_again(
    browser: Any, watch_state: WatchApp, frames: Path
) -> None:
    app = watch_state
    page = _open(browser, app)
    try:
        _panel(page)
        assert _text(page, "#space-rule") == "Eviction stopped on TV & Anime"
        assert "Eviction has stopped on TV & Anime." in _text(page, "#space-storage .space-notice")
        assert "Brightwater · Season 2 is waiting." in _text(page, "#space-storage .space-notice")
        page.click("[data-act='check']")
        page.wait_for_selector(".space-notice--ok")
        assert (
            _text(page, ".space-notice--ok")
            == "TV & Anime is fine again. Its free space rose by the 11 GB, so eviction carries on there."
        )
        disks = app.get_json("/api/dashboard/stats", who="amy")["storage"]["disks"]
        assert disks[1]["state"] != "stopped"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["trial"], indirect=True)
def test_storage_a_saved_trial_run_reads_as_off(browser: Any, watch_state: WatchApp) -> None:
    page = _open(browser, watch_state)
    try:
        _panel(page)
        assert _text(page, ".space-fig__one.is-on .space-fig__n") == "45 GB available of 1.6 TB"
        assert _text(page, "#space-storage .space-notice").startswith("Automatic eviction is off.")
        _tab(page, "evicted")
        assert "Dockside" not in _text(page, "#space-evicted")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["upgrade"], indirect=True)
def test_storage_the_upgrade_notice_is_shown_once(browser: Any, watch_state: WatchApp) -> None:
    app = watch_state
    page = _open(browser, app)
    try:
        _panel(page)
        assert "Cleanup works differently now." in _text(page, "#space-storage .space-notice")
        page.click("[data-act='seen']")
        page.wait_for_selector("#space-storage .space-notice", state="detached")
        notices = app.get_json("/api/dashboard/stats", who="amy")["notices"]
        assert [n["kind"] for n in notices] == []
    finally:
        capture.close(page)


def test_storage_settings_opens_the_panel_over_itself_and_escape_returns(
    browser: Any, watch_state: WatchApp, frames: Path
) -> None:
    page = _open(browser, watch_state)
    try:
        page.goto(f"{watch_state.url}/settings")
        capture.settle(page)
        page.click("text=Evict only when a disk needs room")
        page.wait_for_selector("#you .set-now__open")
        capture.settle(page)
        page.click("#you .set-now__open")
        page.wait_for_selector(PANEL)
        capture.settle(page)
        box = page.locator(".space__panel").bounding_box()
        top = page.evaluate(
            "([x, y]) => !!document.elementFromPoint(x, y).closest('.space__panel')",
            [box["x"] + box["width"] / 2, box["y"] + 40],
        )
        assert top
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.space.is-open')")
        assert page.is_visible("#you.is-open")
    finally:
        capture.close(page)


_MOVIES = ".space-layer[data-layer='movie']"


def _movies(page: Any) -> None:
    _panel(page)
    page.click(".space-cat[data-k='movie']")
    page.wait_for_selector(f"{_MOVIES} .space-heavy__row")
    capture.settle(page)


def _shown_tags(page: Any) -> list[str]:
    capture.settle(page)
    return page.locator(
        f"{_MOVIES} .space-heavy__slot:not(.is-moving) .space-tag"
    ).all_inner_texts()


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_in_a_kind_stays_and_reclaimable_cut_its_titles_and_a_second_press_undoes_it(
    browser: Any, watch_state: WatchApp, viewport: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, viewport, reduced)
    try:
        _movies(page)
        room = ".space-stat[data-part='room']"
        stays = ".space-stat[data-part='stays']"
        page.click(room)
        page.wait_for_function(
            f'() => document.querySelector("{_MOVIES} .space-back-line > span").textContent'
            " === 'Reclaimable, heaviest first'"
        )
        assert set(_shown_tags(page)) == {"Reclaimable"}
        assert page.get_attribute(room, "aria-pressed") == "true"
        page.click(stays)
        page.wait_for_function(
            f'() => document.querySelector("{_MOVIES} .space-back-line > span").textContent'
            " === 'Staying, heaviest first'"
        )
        tags = _shown_tags(page)
        assert tags and "Reclaimable" not in tags
        assert page.get_attribute(room, "aria-pressed") == "false"
        page.click(stays)
        page.wait_for_function(
            f'() => document.querySelector("{_MOVIES} .space-back-line > span").textContent'
            " === 'Heaviest first'"
        )
        assert len(_shown_tags(page)) == 8
        # Out of a kind, Reclaimable still opens its tab.
        page.keyboard.press("Escape")
        page.wait_for_selector(".space-layer[data-layer='all']:not(.is-off)")
        page.click(room)
        page.wait_for_selector(".space-tab[aria-selected='true']:has-text('Reclaimable')")
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


def _gone_on_delete(page: Any) -> set[str]:
    """Deletes are answered yes, and the heaviest titles leave out what was deleted, as the
    server's would: the harness's titles have no files to delete."""
    gone: set[str] = set()

    def delete(route: Any) -> None:
        gone.add(route.request.url.split("/api/media/")[1].split("/")[0])
        route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    def heaviest(route: Any) -> None:
        got = route.fetch()
        body = got.json()
        body["items"] = [i for i in body["items"] if str(i["media_item_id"]) not in gone]
        route.fulfill(response=got, json=body)

    page.route("**/api/media/*/delete", delete)
    page.route("**/api/dashboard/heaviest*", heaviest)
    return gone


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_storage_delete_asks_first_then_the_title_leaves_its_kind(
    browser: Any, watch_state: WatchApp, viewport: str, reduced: bool
) -> None:
    page = _open(browser, watch_state, viewport, reduced)
    try:
        gone = _gone_on_delete(page)
        _movies(page)
        rows = f"{_MOVIES} .space-heavy__slot:not(.is-moving)"
        # A kept title cannot be deleted, so it has no Delete.
        for slot in page.locator(rows).all():
            kept = slot.locator(".space-tag").inner_text() == "Kept"
            assert slot.locator(".space-heavy__del").count() == (0 if kept else 1)
        slot = page.locator(rows).filter(has=page.locator(".space-heavy__del")).first
        title = slot.locator(".space-heavy__row b").inner_text()
        slot.hover()
        slot.locator(".space-heavy__del").click()
        page.wait_for_selector(".ui-confirm-card")
        assert _text(page, ".ui-confirm-title") == f"Delete {title}?"
        assert "It can’t be undone." in _text(page, ".ui-confirm-body")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--ghost")
        page.wait_for_selector(".ui-confirm-overlay", state="detached")
        assert gone == set()
        slot.hover()
        slot.locator(".space-heavy__del").click()
        page.wait_for_selector(".ui-confirm-card")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(f".ui-toast:has-text('Deleted {title}.')")
        page.wait_for_function(
            't => ![...document.querySelectorAll("' + rows + ' .space-heavy__row b")]'
            ".some(b => b.textContent === t)",
            arg=title,
        )
        assert len(gone) == 1
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


def test_storage_a_season_come_since_the_list_is_in_the_question_before_a_delete(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        sent = _deletes_answer(page, [])
        _panel(page)
        page.click(".space-cat[data-k='tv']")
        rows = ".space-layer[data-layer='tv'] .space-heavy__slot.can-delete"
        page.wait_for_selector(rows)
        capture.settle(page)
        slot = page.locator(rows).first
        show = slot.locator(".space-heavy__row b").inner_text()
        listed = int(re.search(r"(\d+) season", slot.inner_text())[1])  # type: ignore[index]
        row = slot.element_handle()
        watch_state.add_season(show)
        slot.hover()
        slot.locator(".space-heavy__del").click()
        page.wait_for_selector(".ui-confirm-card")
        assert f"all {listed + 1} seasons" in _text(page, ".ui-confirm-card")
        page.clock.run_for(16_000)  # a poll, which draws the row again under the question
        page.wait_for_function("row => !row.isConnected", arg=row)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(f".ui-toast:has-text('Deleted {show}.')")
        (body,) = sent
        assert len(body["shown"]) == listed + 1
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


def test_storage_lists_whose_first_reading_is_slow_load_on_and_then_fill(
    browser: Any, watch_state: WatchApp
) -> None:
    watch_state.hold_reading()
    try:
        page = _open(browser, watch_state, clock=False)
        try:
            # Refused, as the reading is held: the list is now one that did not come.
            with page.expect_response(
                lambda got: "/api/dashboard/reclaimable" in got.url and got.status == 503
            ):
                page.click(".space-meter")
                page.click("#space-tab-reclaimable")
            page.wait_for_selector("#space-reclaimable .space-skel")
            assert "Couldn’t load" not in _text(page, ".space")
            watch_state.release_reading()
            page.wait_for_selector("#space-reclaimable .space-item")
            assert page.errors == []  # type: ignore[attr-defined]
        finally:
            capture.close(page)
    finally:
        watch_state.release_reading()


def test_storage_a_list_at_its_end_stays_whole_above_the_toast_of_a_delete(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _gone_on_delete(page)
        _movies(page)
        pane = "document.querySelector('.space-pane.is-on')"
        page.evaluate(f"() => {{ const p = {pane}; p.scrollTop = p.scrollHeight; }}")
        page.locator(f"{_MOVIES} .space-heavy__del").last.click()
        page.wait_for_selector(".ui-confirm-card")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(".ui-toast.is-visible")
        capture.settle(page)
        # Nothing of the list is behind the toast or faded under the pane's end.
        assert (
            page.evaluate(f"() => {pane}.scrollHeight - {pane}.clientHeight - {pane}.scrollTop")
            <= 1
        )
        assert page.evaluate(
            f"() => getComputedStyle({pane}).getPropertyValue('--space-fade')"
        ) == ("0px")
    finally:
        capture.close(page)


def test_storage_a_list_at_its_end_does_not_jump_for_a_long_error(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        _movies(page)
        pane = "document.querySelector('.space-pane.is-on')"
        page.evaluate(f"() => {{ const p = {pane}; p.scrollTop = p.scrollHeight; }}")
        stood = page.evaluate(f"() => {pane}.scrollTop")
        page.evaluate("() => UIFeedback.error('2 files are still on disk. '.repeat(12))")
        page.wait_for_selector(".ui-toast.is-visible")
        capture.settle(page)
        # The pane ends above the message, and what was on show has not moved.
        assert page.evaluate(
            f"() => {pane}.getBoundingClientRect().bottom"
            " <= document.querySelector('.ui-toast').getBoundingClientRect().top"
        )
        assert page.evaluate(f"() => {pane}.scrollTop") == stood
    finally:
        capture.close(page)


def test_storage_a_delete_the_server_refuses_leaves_the_title_where_it_was(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        _movies(page)
        slot = (
            page.locator(f"{_MOVIES} .space-heavy__slot")
            .filter(has=page.locator(".space-heavy__del"))
            .first
        )
        title = slot.locator(".space-heavy__row b").inner_text()
        slot.hover()
        slot.locator(".space-heavy__del").click()
        page.wait_for_selector(".ui-confirm-card")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(f".ui-toast--error:has-text('{title}: ')")
        capture.settle(page)
        assert title in page.locator(f"{_MOVIES} .space-heavy__row b").all_inner_texts()
        assert page.locator(f"{_MOVIES} .space-heavy__slot.is-deleting").count() == 0
    finally:
        capture.close(page)


_REAUTH_JS = (Path(__file__).parents[3] / "src/mediaman/web/static/js/core/reauth.js").read_text()
_NEEDS_PASSWORD = {
    "status": 403,
    "body": {"ok": False, "error": "reauth_required", "reauth_required": True, "message": "Again."},
}
_PLAYING = {
    "status": 409,
    "body": {
        "ok": False,
        "error": "playing",
        "playing": True,
        "message": "It is playing now. Delete it anyway?",
    },
}


def _deletes_answer(page: Any, replies: list[dict[str, Any]]) -> list[Any]:
    """What each delete the page sends is answered, in turn, with what is left going through; the
    bodies it sent are returned. The password is accepted as it would be."""
    sent: list[Any] = []

    def delete(route: Any) -> None:
        sent.append(route.request.post_data_json)
        reply = replies.pop(0) if replies else {"status": 200, "body": {"ok": True}}
        route.fulfill(status=reply["status"], content_type="application/json", json=reply["body"])

    # The page may not load the password prompt itself yet; the page is open, so it is run in it.
    page.evaluate("() => {" + _REAUTH_JS + "}")
    page.route("**/api/media/*/delete", delete)
    page.route(
        "**/api/auth/reauth",
        lambda r: r.fulfill(status=200, content_type="application/json", json={"ok": True}),
    )
    return sent


def _press_delete(page: Any, kind: str = "movie", many: bool = False) -> str:
    """Opens *kind*, presses Delete on a title (a show with several seasons when *many*), says yes
    to the first question and returns the title."""
    _panel(page)
    page.click(f".space-cat[data-k='{kind}']")
    layer = f".space-layer[data-layer='{kind}']"
    page.wait_for_selector(f"{layer} .space-heavy__row")
    capture.settle(page)
    slots = page.locator(f"{layer} .space-heavy__slot").filter(
        has=page.locator(".space-heavy__del")
    )
    if many:
        slots = slots.filter(has_text="seasons")
    slot = slots.first
    title = slot.locator(".space-heavy__row b").inner_text()
    slot.hover()
    slot.locator(".space-heavy__del").click()
    page.wait_for_selector(".ui-confirm-card")
    page.wait_for_timeout(450)
    page.click(".ui-confirm-card .btn--danger")
    return title


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_a_delete_that_wants_the_password_asks_for_it_then_goes_through(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        sent = _deletes_answer(page, [_NEEDS_PASSWORD])
        title = _press_delete(page)
        page.wait_for_selector(".reauth-sheet", state="attached")
        assert _text(page, ".reauth-title") == "Confirm it’s you"
        assert _text(page, ".reauth-actions .btn--danger") == "Confirm & delete"
        page.fill(".reauth-sheet input[type=password]", "a password")
        page.click(".reauth-actions .btn--danger")
        page.wait_for_selector(f".ui-toast:has-text('Deleted {title}.')")
        assert len(sent) == 2
    finally:
        capture.close(page)


def test_storage_backing_out_of_the_password_puts_the_title_back_without_a_word(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        sent = _deletes_answer(page, [_NEEDS_PASSWORD])
        title = _press_delete(page)
        page.wait_for_selector(".reauth-sheet", state="attached")
        page.click(".reauth-actions .btn--ghost")
        page.wait_for_selector(".reauth-sheet", state="detached")
        capture.settle(page)
        assert page.locator(".ui-toast").count() == 0
        assert title in page.locator(f"{_MOVIES} .space-heavy__row b").all_inner_texts()
        assert page.locator(f"{_MOVIES} .space-heavy__slot.is-deleting").count() == 0
        assert len(sent) == 1
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_a_title_that_is_playing_is_deleted_only_after_a_second_yes(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        sent = _deletes_answer(page, [_PLAYING])
        title = _press_delete(page)
        page.wait_for_function(
            "() => document.querySelector('.ui-confirm-title')?.textContent === 'Playing now'"
        )
        assert "Delete it anyway?" in _text(page, ".ui-confirm-body")
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--danger")
        page.wait_for_selector(f".ui-toast:has-text('Deleted {title}.')")
        first, second = sent
        assert set(first) == {"shown"} and second == {**first, "even_if_playing": True}
    finally:
        capture.close(page)


def test_storage_saying_no_to_a_playing_title_puts_it_back_without_a_word(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        sent = _deletes_answer(page, [_PLAYING])
        title = _press_delete(page)
        page.wait_for_function(
            "() => document.querySelector('.ui-confirm-title')?.textContent === 'Playing now'"
        )
        page.wait_for_timeout(450)
        page.click(".ui-confirm-card .btn--ghost")
        page.wait_for_selector(".ui-confirm-overlay", state="detached")
        capture.settle(page)
        assert page.locator(".ui-toast").count() == 0
        assert title in page.locator(f"{_MOVIES} .space-heavy__row b").all_inner_texts()
        assert page.locator(f"{_MOVIES} .space-heavy__slot.is-deleting").count() == 0
        assert len(sent) == 1
    finally:
        capture.close(page)


def test_storage_a_whole_show_is_deleted_in_one_request(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        sent = _deletes_answer(page, [])
        title = _press_delete(page, "tv", many=True)
        page.wait_for_selector(f".ui-toast:has-text('Deleted {title}.')")
        assert len(sent) == 1 and len(sent[0]["seasons"]) >= 1, sent
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["390", "768", "1280", "1920"])
def test_storage_evicted_download_is_a_short_button_and_full_history_opens_the_evictions(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport)
    try:
        _panel(page)
        _tab(page, "evicted")
        assert page.get_attribute("#space-evicted .space-more", "href") == ("/history")
        button = page.locator("#space-evicted .space-item .space-go").first
        assert _text(page, "#space-evicted .space-item .space-go") == "Re-download"
        title = button.evaluate(
            "b => b.closest('.space-item').querySelector('.space-item__title').textContent"
        )
        assert button.get_attribute("aria-label") == f"Re-download {title}"
        # It sizes to its word, and sits inside its row.
        box = button.bounding_box()
        row = button.locator("xpath=..").bounding_box()
        assert box is not None and row is not None
        assert box["width"] < 140
        assert box["height"] <= 44  # one line, still a pill
        assert box["x"] + box["width"] <= row["x"] + row["width"] + 1
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", ["768", "1280"])
def test_storage_a_download_s_button_keeps_one_width_through_every_step_so_the_title_stays(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    app = watch_state
    page = _open(browser, app, viewport, reduced=True)

    def sizes() -> tuple[float, float]:
        return (
            page.locator(go).bounding_box()["width"],
            page.locator(title).bounding_box()["width"],
        )

    try:
        _panel(page)
        _tab(page, "evicted")
        row = page.locator("#space-evicted .space-item[data-id]").first
        assert "Windward" in row.inner_text()
        at = f'#space-evicted .space-item[data-id="{row.get_attribute("data-id")}"]'
        go, title = f"{at} .space-go", f"{at} .space-item__title"
        idle = sizes()
        page.locator(go).click()
        page.wait_for_function(
            f"() => document.querySelector('{go}').textContent.trim() === 'Queued'", timeout=1000
        )
        seen = {"Queued": sizes()}
        for pct in (5, 40, 100):
            app.download("Windward", "downloading", pct)
            page.wait_for_function(
                f"() => document.querySelector('{go}').textContent.includes('Downloading {pct}%')",
                timeout=10000,
            )
            seen[f"{pct}%"] = sizes()
        # From the press on, one width: no step moves the title beside it or where it is cut.
        assert len(set(seen.values())) == 1, seen
        # At rest it is the short button, and never wider than the steps it makes room for.
        assert idle[0] < 140 and idle[0] <= seen["Queued"][0], (idle, seen)
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)


# Every tab is whole, in the panel, clear of the close button and pressable, and the pill sits
# under the one on show.
_TABS_AMISS = """() => {
  const q = s => document.querySelector(s);
  const box = e => e.getBoundingClientRect();
  const panel = box(q('.space__panel')), shut = box(q('.space__close')), amiss = [];
  for (const tab of document.querySelectorAll('.space-tab')) {
    const r = box(tab);
    const over = r.right > shut.left && r.bottom > shut.top && r.top < shut.bottom;
    const out = r.left < panel.left || r.right > panel.right;
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (over || out || !tab.contains(hit)) amiss.push(`${tab.id} at ${Math.round(r.left)}..${Math.round(r.right)}, close at ${Math.round(shut.left)}`);
  }
  const on = box(q('.space-tab[aria-selected="true"]')), ink = box(q('.space__ink'));
  if (Math.abs(ink.left - on.left) > 1 || Math.abs(ink.right - on.right) > 1 || ink.top < on.top - 1 || ink.bottom > on.bottom + 1)
    amiss.push(`pill at ${[ink.left, ink.top]}, tab at ${[on.left, on.top]}`);
  return amiss;
}"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_storage_tabs_at_twice_the_text_size_stay_clear_of_the_close_button(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, reduced=True)
    try:
        _panel(page)
        # 28px is what the tabs' own 14px comes to when a person's text size is doubled.
        page.evaluate(
            "() => document.querySelectorAll('.space-tab').forEach(t => t.style.fontSize = '28px')"
        )
        for name in ("storage", "evicted"):
            _tab(page, name)
            assert page.evaluate(_TABS_AMISS) == [], name
        assert page.errors == []  # type: ignore[attr-defined]
    finally:
        capture.close(page)
