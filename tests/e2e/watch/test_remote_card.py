"""A card of the remote growing out of its pill and going back into it, in Chromium and WebKit:
its words are never seen while the glass's cut runs through any of them, from a small phone to a
big screen. Plex's TVs are faked in the page, one playing an episode with two audio tracks."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

# Each test starts in the usual state, whatever the one before it left.
pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

AUDIO = [
    {"id": "61", "label": "English", "language": "en", "language_name": "English", "channels": 6},
    {"id": "62", "label": "Deutsch", "language": "de", "language_name": "Deutsch", "channels": 2},
]
PLAY = {
    "play_id": "p1",
    "state": "playing",
    "title": "Glass Orchard",
    "year": 2022,
    "season": 1,
    "episode": 4,
    "episode_title": "The Grafting Knife",
    "duration_s": 2880,
    "markers": [],
    "chapters": [],
    "next": None,
    "upnext_in_s": None,
    "still_in_s": None,
    "still_since_s": None,
    "error": None,
    "rating_key": "9001",
    "position_s": 1200,
    "quality": "auto",
    "subtitle_tracks": [{"id": "11", "label": "English"}, {"id": "12", "label": "French"}],
    "subtitle": None,
    "audio": "61",
    "audio_tracks": AUDIO,
}
TV = {
    "id": 7,
    "name": "Living room",
    "on": True,
    "lost_s": None,
    "acked": 0,
    "volume": 0.4,
    "muted": False,
    "can_volume": True,
    "play": PLAY,
    "last": None,
}
SIZES = [(320, 568), (390, 844), (440, 956), (768, 1024), (1280, 900), (1920, 1080)]

# Presses *sel* (or the card's veil, for "veil") and, before any timer of the page can run, steps
# every animation through its first *span* ms, 1 ms at a time. At each step: the card's opacity,
# and how many px of its most cut word the card's clip-path cuts, its round corners counted.
_STEP = """async ([sel, span]) => {
  const press = sel === 'veil' ? document.querySelector('.tv-card-veil') : document.querySelector(sel);
  let el = sel === 'veil' ? document.querySelector('.tv-card') : null;
  press.click();
  // A card is grown once the press's own microtasks have drawn it.
  for (let n = 0; n < 5; n += 1) await Promise.resolve();
  el = el || document.querySelector('.tv-card');
  const runs = document.getAnimations().filter(a => a.timeline instanceof DocumentTimeline);
  runs.forEach(a => a.pause());
  const at = t => runs.forEach(a => { a.currentTime = t; });
  // The words where the card lays them out, before any transform: none moves the card's layout.
  at(1e6);
  const box = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  const sx = box.width / el.offsetWidth || 1;
  const words = [];
  const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n; (n = walk.nextNode());) {
    if (!n.textContent.trim() || !n.parentElement.getClientRects().length) continue;
    const r = document.createRange();
    r.selectNodeContents(n);
    for (const q of r.getClientRects()) {
      if (q.width < 1) continue;
      words.push({ l: (q.left - box.left) / sx, t: (q.top - box.top) / sx, r: (q.right - box.left) / sx, b: (q.bottom - box.top) / sx });
    }
  }
  const W = el.offsetWidth, H = el.offsetHeight;
  const cutOf = clip => {
    const m = /inset\\(([^)]*)\\)/.exec(clip);
    if (!m) return 0;
    const [sides, round] = m[1].split('round');
    const v = sides.trim().split(/\\s+/).map(parseFloat);
    const [t, r, b, l] = [v[0], v[1] ?? v[0], v[2] ?? v[0], v[3] ?? v[1] ?? v[0]].map(x => Math.max(0, x));
    const rad = round ? parseFloat(round) : 0;
    const L = l, T = t, R = W - r, B = H - b;
    let worst = 0;
    for (const w of words) {
      let cut = Math.max(T - w.t, w.b - B, L - w.l, w.r - R, 0);
      // A corner of the word inside the clip's rounded corner but outside its arc.
      const k = Math.min(rad, (R - L) / 2, (B - T) / 2);
      for (const [x, y, cx, cy] of [[w.l, w.t, L + k, T + k], [w.r, w.t, R - k, T + k], [w.l, w.b, L + k, B - k], [w.r, w.b, R - k, B - k]]) {
        if ((x - cx) * (cx - W / 2) > 0 && (y - cy) * (cy - H / 2) > 0) cut = Math.max(cut, Math.hypot(x - cx, y - cy) - k);
      }
      worst = Math.max(worst, cut);
    }
    return worst;
  };
  const out = [];
  for (let t = 0; t <= span; t += 1) {
    at(t);
    const c = getComputedStyle(el);
    out.push([t, parseFloat(c.opacity), cutOf(c.clipPath), c.clipPath]);
  }
  runs.forEach(a => a.play());
  return { words: words.length, steps: out };
}"""


def _remote(browser: Any, app: WatchApp, size: tuple[int, int]) -> Any:
    context = capture.new_context(browser, app.url, viewport="390", token=app.token("amy"))
    page = context.new_page()
    page.set_viewport_size({"width": size[0], "height": size[1]})

    def fake(route: Any) -> None:
        url = route.request.url
        if "/api/watch/tracks/" in url:
            route.fulfill(json={"remembered": False})
        elif url.split("?")[0].endswith("/api/tvs"):
            route.fulfill(json={"tvs": [TV]})
        else:
            route.fulfill(json={"tv": TV})

    page.route("**/api/tvs**", fake)
    page.route("**/api/watch/tracks/**", fake)
    page.goto(f"{app.url}/")
    page.wait_for_selector("#tv-mini:not([hidden])")
    page.click("#tv-mini")
    page.wait_for_selector("[data-av-btn]", state="visible")
    capture.settle(page)
    return page


def _seen_cut(steps: list[list[Any]]) -> list[list[Any]]:
    """The steps at which a word is both seen (over 1% opaque) and cut by more than half a px."""
    return [s for s in steps if s[1] > 0.01 and s[2] > 0.5]


@pytest.mark.parametrize("size", SIZES, ids=[f"{w}x{h}" for w, h in SIZES])
def test_a_cards_words_are_never_seen_cut_as_it_grows_or_goes_back(
    browser: Any, watch_app: WatchApp, size: tuple[int, int]
) -> None:
    page = _remote(browser, watch_app, size)
    try:
        grows = page.evaluate(_STEP, ["[data-av-btn]", 440])
        assert grows["words"] > 4
        assert _seen_cut(grows["steps"]) == []
        # The words do come, and the motion keeps its length: whole before it ends.
        assert grows["steps"][-1][1] == 1
        assert any(s[2] > 20 for s in grows["steps"]), "the glass grows from its pill"
        page.wait_for_timeout(600)
        goes = page.evaluate(_STEP, ["veil", 300])
        assert _seen_cut(goes["steps"]) == []
        assert goes["steps"][-1][1] == 0
    finally:
        page.context.close()
