"""Typed searches in a real browser, Chromium and WebKit: what the results show from one animation
frame to the next while the library and TMDB answer. Each frame is read in the page as it is drawn;
the library's answer can be held back, as a slow disk would."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# Holds the library's answers back by *ms*; TMDB's come as they come.
_SLOW_LIBRARY = """ms => {
  const f = window.fetch;
  window.fetch = function (u, o) {
    const url = String((u && u.url) || u);
    if (!/\\/api\\/watch\\/search\\?/.test(url)) return f.call(this, u, o);
    return new Promise(r => setTimeout(r, ms)).then(() => f.call(this, u, o));
  };
}"""

# Every frame: each card of the results or fading out of them, with how much of it shows (the
# results' own dimming while they wait aside), its box and its words' boxes; the headings; the
# "No matches" lines. window.__lineAt is when a line first showed.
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
    const f = { cards: [], heads: [], lines: [] };
    for (const c of document.querySelectorAll('.watch-card')) {
      const ghost = c.closest('.results-ghosts, .is-leaving');
      if (!ghost && !c.closest('#watch-results')) continue;
      const o = shows(c, ghost ? null : c.closest('.results-main'));
      if (o < 0.02) continue;
      const skel = c.classList.contains('watch-card--skel');
      const words = [...c.querySelectorAll(skel ? '.skel--line' : '.watch-card__sub, .watch-card__title')].map(box);
      const title = skel ? '' : (c.querySelector('.watch-card__title') || c).textContent.trim();
      f.cards.push({ id: id(c), title, skel, ghost: !!ghost, o, box: box(c), words });
    }
    for (const h of document.querySelectorAll('#watch-results .results-group__title')) {
      if (shows(h, null) > 0.3) f.heads.push({ title: h.textContent.trim(), top: box(h)[1] });
    }
    for (const l of document.querySelectorAll('.watch-results__line')) {
      const o = shows(l, null);
      if (o < 0.02) continue;
      if (!window.__lineAt) window.__lineAt = performance.now();
      f.lines.push({ id: id(l), o });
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
    if slow_ms:
        context.add_init_script(f"({_SLOW_LIBRARY})({slow_ms})")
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


def _search(page: Any, text: str, title: str) -> None:
    """Type *text* and wait until the results, *title* among them, stand at rest."""
    _type(page, text)
    page.wait_for_function(
        "t => [...document.querySelectorAll('#watch-results .watch-card__title')]"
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

    for title in ("Orchard Hours", "Glass Orchard"):
        least = min(max([c["o"] for c in f["cards"] if c["title"] == title] or [0]) for f in frames)
        assert least > 0.9, f"{title} faded to {least:.2f} though it stays where it is"

    def section(heads: list[dict], top: float) -> str:
        above = [h["title"] for h in sorted(heads, key=lambda h: h["top"]) if h["top"] <= top]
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
