"""Typed searches in a real browser, Chromium and WebKit: what the results show from one animation
frame to the next while the library and TMDB answer. Each frame is read in the page as it is drawn;
either answer can be held back, as a slow disk or a slow TMDB would."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

# Each test starts in the usual state, whatever the one before it left.
pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# Holds the library's answers back by window.__delay.lib ms and TMDB's by .tmdb; window.__asked
# and window.__answered are when the last of each was asked and came.
_DELAY = """lib => {
  const f = window.fetch;
  window.__delay = { lib, tmdb: 0 };
  window.__asked = {};
  window.__answered = {};
  window.fetch = function (u, o) {
    const url = String((u && u.url) || u);
    const own = /\\/api\\/watch\\/search\\?/.test(url);
    const part = own ? 'lib' : /\\/api\\/watch\\/search\\/tmdb\\?/.test(url) ? 'tmdb' : '';
    if (!part) return f.call(this, u, o);
    window.__asked[part] = performance.now();
    const go = () => f.call(this, u, o).then(r => { window.__answered[part] = performance.now(); return r; });
    const ms = window.__delay[part];
    return ms ? new Promise(r => setTimeout(r, ms)).then(go) : go();
  };
}"""

# Every frame: each card of the results or fading out of them, with how much of it shows (the
# results' own dimming while they wait aside), how much of it shows apart from the grid's dimming
# while the library is slow to answer, its box and its words' boxes; each results grid's own
# opacity and whether it waits (aria-busy); the headings; the "No
# matches" lines, and whether each is fading out. window.__lineAt is when a line first showed.
_RECORD = """() => {
  const ids = new WeakMap();
  let next = 1;
  const id = n => { if (!ids.has(n)) ids.set(n, next++); return ids.get(n); };
  const box = n => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const shows = (n, stop) => {
    let o = 1;
    for (let e = n; e && e !== stop; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none' || s.visibility === 'hidden' || e.hidden) return 0;
      o *= parseFloat(s.opacity);
    }
    return o;
  };
  const read = () => {
    const f = { t: performance.now(), cards: [], grids: [], heads: [], lines: [], leaving: [], over: 0 };
    for (const c of document.querySelectorAll('.watch-card')) {
      const ghost = c.closest('.results-ghosts, .is-leaving');
      if (!ghost && !c.closest('#watch-results')) continue;
      const o = shows(c, ghost ? null : c.closest('.results-main'));
      if (o < 0.02) continue;
      const skel = c.classList.contains('watch-card--skel');
      const words = [...c.querySelectorAll(skel ? '.skel--line' : '.watch-card__sub, .watch-card__title')].map(box);
      const title = skel ? '' : (c.querySelector('.watch-card__title') || c).textContent.trim();
      const own = ghost ? o : shows(c, c.closest('.results-grid'));
      f.cards.push({ id: id(c), title, skel, ghost: !!ghost, o, own, box: box(c), words });
    }
    for (const g of document.querySelectorAll('#watch-results .results-grid')) {
      const busy = g.getAttribute('aria-busy') === 'true' || !!g.closest('[aria-busy="true"]');
      f.grids.push({ id: id(g), o: parseFloat(getComputedStyle(g).opacity), busy });
    }
    for (const h of document.querySelectorAll('#watch-results .results-group__title')) {
      const o = shows(h, null);
      if (o > 0.02) f.heads.push({ title: h.textContent.trim(), o, top: box(h)[1] });
    }
    for (const h of document.querySelectorAll('.is-leaving .results-group__title')) {
      f.leaving.push({ o: shows(h, null), top: box(h)[1] });
    }
    for (const n of document.querySelectorAll('#watch-sheet, #watch-browse')) {
      f.over = Math.max(f.over, shows(n, null));
    }
    for (const l of document.querySelectorAll('.watch-results__line')) {
      const o = shows(l, null);
      if (o < 0.02) continue;
      if (!window.__lineAt) window.__lineAt = performance.now();
      f.lines.push({ id: id(l), o, leaving: !!l.closest('.is-leaving') });
    }
    return f;
  };
  window.__frames = [];
  window.__lineAt = 0;
  const tick = () => { if (!window.__frames) return; window.__frames.push(read()); requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
}"""
_STOP = "() => { const f = window.__frames; window.__frames = null; return f; }"
_AT_REST = """() => !document.querySelector('.results-ghosts > *, .is-leaving')
  && document.getAnimations().every(a => a.playState !== 'running'
    || !Number.isFinite(a.effect.getComputedTiming().endTime))"""


def _open(browser: Any, app: WatchApp, viewport: str, slow_ms: int = 0) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), clock=False
    )
    context.add_init_script(f"({_DELAY})({slow_ms})")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.errors = errors  # type: ignore[attr-defined]
    page.goto(f"{app.url}/")
    capture.settle(page)
    if viewport == "390":
        page.click(".watch-search")
    page.click("#watch-search")
    return page


def _type(page: Any, text: str) -> None:
    page.keyboard.type(text, delay=100)


def _search(page: Any, text: str, title: str | None) -> None:
    """Type *text* and wait until the results, *title* among them, stand at rest; with no
    *title*, until "No matches" does."""
    _type(page, text)
    page.wait_for_function(
        "t => t === null ? !!document.querySelector('.watch-results__line')"
        " : [...document.querySelectorAll('#watch-results .watch-card__title')]"
        ".some(n => n.textContent.trim() === t)",
        arg=title,
    )
    page.wait_for_function(_AT_REST)


def _meet(a: list[float], b: list[float], margin: float = 4) -> bool:
    across = min(a[2], b[2]) - max(a[0], b[0])
    down = min(a[3], b[3]) - max(a[1], b[1])
    return across > margin and down > margin


def _centre(b: list[float]) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def _words_over_words(frames: list[dict]) -> list[str]:
    """Each frame where two cards that both show have words in the same place."""
    out = []
    for n, f in enumerate(frames):
        seen = [c for c in f["cards"] if c["o"] > 0.2]
        for i, a in enumerate(seen):
            for b in seen[i + 1 :]:
                if any(_meet(p, q) for p in a["words"] for q in b["words"]):
                    out.append(
                        f"frame {n}: {a['title'] or 'skeleton'} / {b['title'] or 'skeleton'}"
                    )
    return out


def _copies_out_of_place(frames: list[dict]) -> list[str]:
    """Each leaving copy first seen anywhere but where its card stood the frame before."""
    out, seen = [], set()
    for n, f in enumerate(frames[1:], 1):
        before = [c for c in frames[n - 1]["cards"] if not c["ghost"]]
        for c in f["cards"]:
            if not c["ghost"] or c["id"] in seen or not before:
                continue
            seen.add(c["id"])
            x, y = _centre(c["box"])
            if not any(
                b["skel"] == c["skel"]
                and b["title"] == c["title"]
                and abs(_centre(b["box"])[0] - x) < 4
                and abs(_centre(b["box"])[1] - y) < 4
                for b in before
            ):
                out.append(f"frame {n}: {c['title'] or 'skeleton'} at {c['box']}")
    return out


@pytest.mark.frames
@capture.steady_frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_skeletons_fade_where_they_stood_when_the_library_answers(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_app, viewport, slow_ms=700)
    page.evaluate(_RECORD)
    _search(page, "Tallow Hill", "Tallow Hill")
    frames = page.evaluate(_STOP)
    assert any(c["skel"] and c["ghost"] for f in frames for c in f["cards"]), "no skeleton left"
    assert _copies_out_of_place(frames) == []
    assert _words_over_words(frames) == []
    assert page.errors == []


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_no_matches_is_drawn_once_after_the_results_it_replaces_have_gone(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_app, viewport)
    _search(page, "Orchard", "Glass Orchard")
    page.keyboard.press("ControlOrMeta+a")
    page.evaluate(_RECORD)
    _type(page, "Quizzical")
    # The library had a second from the search's start to answer: a line still alone past that
    # was not drawn again when it ran out.
    page.wait_for_function("() => window.__lineAt && performance.now() - window.__lineAt > 1300")
    frames = page.evaluate(_STOP)
    lines = {line["id"] for f in frames for line in f["lines"]}
    assert len(lines) == 1
    over = [
        n
        for n, f in enumerate(frames)
        if any(line["o"] > 0.1 for line in f["lines"])
        and any(c["ghost"] and c["o"] > 0.1 for c in f["cards"])
    ]
    assert over == [], f"No matches drawn over the old results in frames {over}"
    assert page.errors == []


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_search_that_swaps_two_neighbours_keeps_every_card_in_its_section_and_clear(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_app, viewport)
    _search(page, "Orchard", "Glass Orchard")
    order = page.eval_on_selector_all(
        "#watch-results .watch-card__title", "ns => ns.map(n => n.textContent.trim())"
    )
    page.evaluate(_RECORD)
    _type(page, " H")
    page.wait_for_function(
        "o => { const now = [...document.querySelectorAll('#watch-results .watch-card__title')]"
        ".map(n => n.textContent.trim()); return now.length === o.length && now.join() !== o.join(); }",
        arg=order,
    )
    page.wait_for_function(_AT_REST)
    frames = page.evaluate(_STOP)
    first = {c["title"]: c["box"] for c in frames[0]["cards"] if not c["ghost"]}
    last = {c["title"]: c["box"] for c in frames[-1]["cards"] if not c["ghost"]}
    # Midnight at the Orchard and Orchard Street change places; the others stay.
    assert {t for t in last if first[t] != last[t]} == {"Midnight at the Orchard", "Orchard Street"}

    # All of them dim together while the library is slow to answer; neither of these fades as itself.
    for title in ("Orchard Hours", "Glass Orchard"):
        least = min(
            max([c["own"] for c in f["cards"] if c["title"] == title] or [0]) for f in frames
        )
        assert least > 0.9, f"{title} faded to {least:.2f} though it stays where it is"

    # The grid itself dims only to its wait dim and only while it waits; once the wait is over it
    # only comes back, so a swap that dims the grid as itself fails here.
    dim = 0.5
    seen: dict[int, float] = {}
    for n, f in enumerate(frames):
        for g in f["grids"]:
            assert g["o"] >= dim - 0.01, f"frame {n}: the grid dimmed to {g['o']:.2f}"
            before = seen.get(g["id"], 1.0)
            assert g["busy"] or g["o"] >= before - 0.01, (
                f"frame {n}: the grid dimmed from {before:.2f} to {g['o']:.2f} though nothing waits"
            )
            seen[g["id"]] = g["o"]

    def section(heads: list[dict], top: float) -> str:
        shown = sorted((h for h in heads if h["o"] > 0.3), key=lambda h: h["top"])
        above = [h["title"] for h in shown if h["top"] <= top]
        return above[-1] if above else ""

    end = {
        c["title"]: section(frames[-1]["heads"], c["box"][1])
        for c in frames[-1]["cards"]
        if not c["ghost"]
    }
    astray = [
        f"frame {n}: {c['title']} under {section(f['heads'], c['box'][1])}"
        for n, f in enumerate(frames)
        for c in f["cards"]
        if c["o"] > 0.3
        and c["title"] in end
        and section(f["heads"], c["box"][1]) != end[c["title"]]
    ]
    assert astray == []
    assert _words_over_words(frames) == []
    assert page.errors == []


@pytest.mark.frames
@capture.steady_frames
@pytest.mark.parametrize("scrolled", [False, True])
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_cleared_results_fade_where_they_stood_before_the_rows_and_sheet_come_in(
    browser: Any, watch_app: WatchApp, viewport: str, scrolled: bool
) -> None:
    page = _open(browser, watch_app, viewport)
    # Sixteen titles: the results are taller than the screen, to be scrolled.
    _search(page, "The", "The Salt Merchant")
    if scrolled:
        page.evaluate("() => window.scrollBy(0, 200)")
        page.wait_for_function("() => window.scrollY > 0")
    top = page.eval_on_selector(
        "#watch-results .results-group__title", "h => h.getBoundingClientRect().top"
    )
    page.evaluate(_RECORD)
    page.click("#watch-search-clear")
    page.wait_for_function("() => document.querySelector('.watch-sheet.is-on')")
    page.wait_for_function(_AT_REST)
    frames = page.evaluate(_STOP)
    leaving = [
        (n, f["leaving"][0])
        for n, f in enumerate(frames)
        if f["leaving"] and f["leaving"][0]["o"] > 0.02
    ]
    assert leaving, "the results did not fade"
    moved = [(n, h["top"]) for n, h in leaving if abs(h["top"] - top) > 1]
    assert moved == [], f"the leaving results stood at {top}, then {moved}"
    over = [(n, f["over"]) for n, h in leaving if h["o"] > 0.1 and (f := frames[n])["over"] > 0.05]
    assert over == [], f"the rows or the sheet came in over the leaving results: {over}"
    assert page.errors == []


@pytest.mark.frames
# A library a little slow to answer, as a busy one is, has the results go while what stands in
# for it is still rising.
@pytest.mark.parametrize("lib_ms", [0, 120])
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_old_results_waiting_on_a_slow_tmdb_never_brighten_as_they_go(
    browser: Any, watch_app: WatchApp, viewport: str, lib_ms: int
) -> None:
    page = _open(browser, watch_app, viewport)
    _search(page, "Salt", "Salt and Ember")
    page.evaluate(f"() => {{ window.__delay.tmdb = 800; window.__delay.lib = {lib_ms}; }}")
    page.keyboard.press("ControlOrMeta+a")
    page.evaluate(_RECORD)
    _search(page, "Quizzical", None)
    frames = page.evaluate(_STOP)
    brighter = []
    last: dict[int, float] = {}
    before: list[dict] = []
    for n, f in enumerate(frames):
        for c in f["cards"]:
            if not c["ghost"]:
                continue
            # A card fades as itself, or as a copy over the place it stood: skeletons share a title.
            x, y = _centre(c["box"])
            was = last.get(c["id"])
            if was is None:
                was = max(
                    (
                        b["o"]
                        for b in before
                        if b["title"] == c["title"]
                        and abs(_centre(b["box"])[0] - x) < 4
                        and abs(_centre(b["box"])[1] - y) < 4
                    ),
                    default=1,
                )
            if c["o"] > was + 0.02:
                brighter.append(f"frame {n}: {c['title'] or 'skeleton'} {was:.2f} -> {c['o']:.2f}")
        last.update((c["id"], c["o"]) for c in f["cards"])
        before = [c for c in f["cards"] if not c["ghost"]]
    assert brighter == []
    heads = {h["title"] for f in frames for h in f["heads"]}
    assert heads <= {"In your library"}, f"a heading over nothing: {heads}"
    assert page.errors == []


@pytest.mark.frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_no_matches_still_coming_in_never_brightens_as_it_goes(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_app, viewport)
    page.evaluate(_RECORD)
    _type(page, "Quizzical")
    # Replaced the moment it first shows, while it still rises.
    page.wait_for_function("() => window.__lineAt")
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("S")
    page.wait_for_function("() => !document.querySelector('.watch-results__line')")
    page.wait_for_function(_AT_REST)
    frames = page.evaluate(_STOP)
    brighter = []
    last: dict[int, float] = {}
    for n, f in enumerate(frames):
        for line in f["lines"]:
            was = last.get(line["id"], 1)
            if line["leaving"] and line["o"] > was + 0.02:
                brighter.append(f"frame {n}: {was:.2f} -> {line['o']:.2f}")
            last[line["id"]] = line["o"]
    assert brighter == []
    assert page.errors == []


@pytest.mark.frames
@capture.steady_frames
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_first_search_arrives_as_one_set_in_order_with_no_skeleton_for_a_quick_answer(
    browser: Any, watch_app: WatchApp, viewport: str
) -> None:
    # A library that answers in a few tens of milliseconds, as a busy one does.
    page = _open(browser, watch_app, viewport, slow_ms=60)
    page.evaluate(_RECORD)
    _search(page, "Orchard", "Glass Orchard")
    frames = page.evaluate(_STOP)
    quick = page.evaluate("() => window.__answered.lib - window.__asked.lib")
    if quick < 130:
        skeleton = max([c["o"] for f in frames for c in f["cards"] if c["skel"]] or [0])
        assert skeleton < 0.05, (
            f"a skeleton showed at {skeleton:.2f} for an answer in {quick:.0f} ms"
        )
    end = page.eval_on_selector_all(
        "#watch-results .results-group__title, #watch-results .watch-card__title",
        "ns => ns.map(n => n.textContent.trim())",
    )
    seen: dict[str, float] = {}
    for f in frames:
        for c in f["cards"]:
            if not c["ghost"] and c["title"] and c["o"] > 0.05:
                seen.setdefault(c["title"], f["t"])
        for h in f["heads"]:
            if h["o"] > 0.05:
                seen.setdefault(h["title"], f["t"])
    order = [seen[t] for t in end if t in seen]
    assert len(order) == len(end)
    assert order == sorted(order), f"arrived out of order: {sorted(end, key=lambda t: seen[t])}"
    assert page.errors == []
