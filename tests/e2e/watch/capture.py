"""Frames of a screen's motion, in real browsers, for a person or a test to look at.

Two ways to take them:

- ``step_frames``: deterministic. After the action, every CSS animation and transition is
  paused and moved to evenly spaced moments of its run, a picture at each. Animations that
  start later (after a timer, say) are caught at the step they appear and run from there.
- ``timed_frames``: real time, a picture every few milliseconds, for motion driven by script.

A test that reads the motion itself can ``hold`` the page's animations, and with them its paused
clock, and ``film`` what a page function answers as they are moved on a step at a time.

Video is a context option (``new_context(..., video=dir)``). Frames are named
``<page>-<state>-<browser>[-reduced]-<width>-frameNN.png`` under ``frames_dir()``.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

from tests.e2e.server import AT_HOME, pair_tv, polled_number
from tests.e2e.watch import library as lib

# Name: (width, height). The TV is a desktop-sized screen seen from the sofa.
VIEWPORTS = {
    "390": (390, 844),
    "1440": (1440, 900),
    "768": (768, 1024),
    "1280": (1280, 900),
    "1280-short": (1280, 800),
    "1920": (1920, 1080),
    "tv": (1920, 1080),
}

FRAMES_ENV = "WATCH_FRAMES_DIR"

# CSS properties whose change moves something, rather than fading or recolouring it.
MOVING = frozenset(
    {"transform", "translate", "scale", "rotate", "top", "right", "bottom", "left", "inset"}
)

# Pauses every animation on the page and puts each at *t* ms after the action, counting an
# animation first seen later from the moment it was seen. Answers the end of the longest finite
# run, and the properties animated for longer than 1 ms. An animation on a scroll timeline is
# left alone: its time is a share of the scroll, not milliseconds, and setting one throws.
_SEEK = """t => {
  const seen = window.__watchSeen || (window.__watchSeen = new Map());
  const skip = new Set(['offset', 'computedOffset', 'easing', 'composite']);
  let longest = 0;
  const props = new Set();
  for (const a of document.getAnimations()) {
    if (!(a.timeline instanceof DocumentTimeline)) continue;
    if (!seen.has(a)) seen.set(a, t);
    a.pause();
    a.currentTime = Math.max(0, t - seen.get(a));
    const end = a.effect ? a.effect.getComputedTiming().endTime : 0;
    if (!Number.isFinite(end)) continue;
    longest = Math.max(longest, seen.get(a) + end);
    if (end <= 1) continue;
    if (a.transitionProperty) props.add(a.transitionProperty);
    else for (const k of a.effect.getKeyframes()) for (const p of Object.keys(k)) {
      if (!skip.has(p)) props.add(p.replace(/[A-Z]/g, c => '-' + c.toLowerCase()));
    }
  }
  return [longest, [...props]];
}"""
_RELEASE = """() => {
  for (const a of document.getAnimations()) a.play();
  window.__watchSeen = undefined;
}"""
# WebKit can call a transition finished a frame or two before it applies the end, and until then
# its target's computed style reads the start: so a finished transition counts only once it does.
# Not in content skipped off screen (content-visibility: auto), which is not drawn and where
# WebKit leaves the style wherever the fade was when it was skipped.
_AT_REST = """() => document.getAnimations().every(a => {
  if (a.playState === 'running') return !Number.isFinite(a.effect.getComputedTiming().endTime);
  const prop = a.transitionProperty;
  const { target, pseudoElement } = a.effect;
  if (a.playState !== 'finished' || !prop) return true;
  if (!target.checkVisibility({ contentVisibilityAuto: true })) return true;
  const key = prop.startsWith('--') ? prop : prop.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
  const end = (a.effect.getKeyframes().at(-1) || {})[key];
  return end === undefined || getComputedStyle(target, pseudoElement).getPropertyValue(prop) === end;
})"""
_TWO_FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
# An animation reads finished in the first task after its end, but its finish event is sent only
# with the next frame: what the page does then (a fold shut on `onfinish`) is not yet done. Two
# frames on, it is; then whether the page is still at rest, as a finish handler may start more.
# The frames are told by animations of no element, which a paused page clock and `hold` leave be.
_ENDS_HEARD = f"""async () => {{
  for (let i = 0; i < 2; i++) {{
    const probe = new Animation(new KeyframeEffect(null, [], {{ duration: 1 }}), document.timeline);
    probe.play();
    await probe.finished;
  }}
  return ({_AT_REST})();
}}"""
# Once a click's handlers have run, every animation it started is held at its first moment, so the
# frames a slow machine takes before the first reading cannot play the motion on unseen.
HOLD_AT_CLICK = """() => addEventListener('click', () => {
  const seen = window.__watchSeen = new Map();
  for (const a of document.getAnimations()) {
    if (!(a.timeline instanceof DocumentTimeline)) continue;
    seen.set(a, 0);
    a.pause();
    a.currentTime = 0;
  }
}, { once: true })"""
# Holds every animation and transition on the page still, from the moment it is made, and keeps
# the time each has run, for `move_on` to move on by hand. A held one is at playback rate 0, so the
# page reads it as running, as it would mid-motion; a rate the page sets is kept for when it runs
# again. One the page pauses stays paused. One that reaches its end is finished, so whatever the page
# does when it ends is done. Anything made in a click, a key or a timer the page clock fires is held
# before a frame is drawn.
_HOLD = """() => {
  if (window.__held) return;
  const rate = Object.getOwnPropertyDescriptor(Animation.prototype, 'playbackRate');
  const animate = Element.prototype.animate;
  const h = window.__held = { rates: new Map(), ran: new Map(), done: new WeakSet(), probes: new WeakSet(),
    ended: 0, rate, animate };
  const hold = (a, ran) => {
    if (h.rates.has(a) || h.done.has(a) || h.probes.has(a) || !(a.timeline instanceof DocumentTimeline)) return;
    h.rates.set(a, rate.get.call(a));
    h.ran.set(a, ran);
    rate.set.call(a, 0);
    a.currentTime = ran;
  };
  h.on = dt => {
    // One held at its very end leaves getAnimations() in Chromium, so the held are kept apart too.
    for (const a of new Set([...document.getAnimations(), ...h.rates.keys()])) {
      if (h.done.has(a) || h.probes.has(a) || !(a.timeline instanceof DocumentTimeline) || !a.effect) continue;
      if (a.playState === 'finished' && !h.rates.has(a)) { h.done.add(a); continue; }
      if (!h.rates.has(a)) { hold(a, a.currentTime || 0); continue; }
      if (a.playState === 'paused') continue;
      const r = h.rates.get(a);
      const ran = h.ran.get(a) + dt * r;
      h.ran.set(a, ran);
      const end = a.effect.getComputedTiming().endTime;
      if (r > 0 && Number.isFinite(end) && ran >= end - 1e-6) {
        rate.set.call(a, r);
        h.rates.delete(a);
        h.done.add(a);
        a.finish();
        h.ended++;
      } else a.currentTime = ran;
    }
  };
  Object.defineProperty(Animation.prototype, 'playbackRate', {
    configurable: true,
    get() { return h.rates.has(this) ? h.rates.get(this) : rate.get.call(this); },
    set(r) { if (h.rates.has(this)) h.rates.set(this, r); else rate.set.call(this, r); },
  });
  Element.prototype.animate = function () {
    const a = animate.apply(this, arguments);
    hold(a, 0);
    return a;
  };
  h.now = () => h.on(0);
  h.types = ['input', 'keydown', 'keyup', 'click', 'pointerdown', 'pointerup', 'focusin', 'focusout', 'scroll'];
  for (const t of h.types) addEventListener(t, h.now, { passive: true });
  // Two real frames: what a finished animation's page does on its finish event has been done.
  h.frame = () => new Promise(done => {
    const probe = () => {
      const p = animate.call(document.documentElement, [], { duration: 1 });
      h.probes.add(p);
      return p.finished;
    };
    probe().then(probe).then(() => done());
  });
}"""
_LET_GO = """() => {
  const h = window.__held;
  if (!h) return;
  for (const t of h.types) removeEventListener(t, h.now);
  Object.defineProperty(Animation.prototype, 'playbackRate', h.rate);
  Element.prototype.animate = h.animate;
  for (const [a, r] of h.rates) h.rate.set.call(a, r);
  window.__held = undefined;
}"""


def hold(page: Any) -> None:
    """From now on, every animation on *page* stands still until `move_on` moves it on."""
    page.evaluate(_HOLD)


def move_on(page: Any, ms: float, *, clock: bool = False) -> None:
    """Every held animation runs *ms* on. With *clock*, the page's paused clock runs as far first,
    firing its timers, and an animation one of them starts is held before it is drawn."""
    if clock:
        page.evaluate("ms => setTimeout(() => window.__held.on(ms), ms)", ms)
        page.clock.run_for(ms)
    else:
        page.evaluate("ms => window.__held.on(ms)", ms)
    page.evaluate(
        "async () => { const h = window.__held; if (h.ended) { h.ended = 0; await h.frame(); } h.now(); }"
    )


def let_go(page: Any) -> None:
    """The animations held run on in real time, from where they stand."""
    page.evaluate(_LET_GO)


def film(
    page: Any,
    measure: str,
    *,
    until: str = "() => true",
    at_least_ms: float = 0,
    every_ms: float = 16,
    clock: bool = False,
    quiet: str | None = None,
    limit_ms: float = 5000,
) -> list[Any]:
    """What the page function *measure* answers now and after each *every_ms* the held animations
    run on (see `move_on`), until *at_least_ms* have run and the page function *until* holds. With
    *quiet*, a page function, each step waits in real time for it before the reading: an answer
    from the network, say, takes no time on the page's own. A motion that never ends past
    *limit_ms* is an error."""
    seen = [page.evaluate(measure)]
    ran = 0.0
    while ran < at_least_ms or not page.evaluate(until):
        if ran >= limit_ms:
            raise AssertionError(f"the motion never ended in {limit_ms:.0f} ms")
        move_on(page, every_ms, clock=clock)
        ran += every_ms
        if quiet:
            page.wait_for_function(quiet)
        seen.append(page.evaluate(measure))
    return seen


# Hides all of the page but the element *k* names, its ancestors and what it holds.
_ONLY = """k => {
  for (let n = document.querySelector(k); n && n !== document.body; n = n.parentElement) {
    for (const s of n.parentElement.children) if (s !== n) s.style.visibility = 'hidden';
  }
}"""


def frames_dir(fallback: Path) -> Path:
    """Where frames go: ``$WATCH_FRAMES_DIR`` if set, else *fallback* (a test's tmp path)."""
    out = Path(os.environ.get(FRAMES_ENV) or fallback)
    out.mkdir(parents=True, exist_ok=True)
    return out


def new_context(
    browser: Any,
    url: str,
    *,
    viewport: str = "1280",
    token: str | None = None,
    reduced: bool = False,
    video: Path | None = None,
    clock: bool = True,
    scripts: bool = True,
    scale: int = 3,
    zone: str | None = None,
) -> Any:
    """A browser context at *viewport*, signed in with the session *token* when given, its
    pages' scripts run unless *scripts* is off.

    *reduced* asks for ``prefers-reduced-motion: reduce``. *clock* sets the page's clock to the
    app's (Sat 12 Dec 2026, running on), so dates drawn in the browser agree with the server.
    *zone* is the browser's time zone, this machine's when not given.
    """
    width, height = VIEWPORTS[viewport]
    options: dict[str, Any] = {
        "viewport": {"width": width, "height": height},
        "reduced_motion": "reduce" if reduced else "no-preference",
        "java_script_enabled": scripts,
    }
    if viewport == "390":
        options.update(device_scale_factor=scale, is_mobile=True, has_touch=True)
    if video is not None:
        options.update(
            record_video_dir=str(video), record_video_size={"width": width, "height": height}
        )
    if zone is not None:
        options["timezone_id"] = zone
    context = browser.new_context(**options)
    if clock:
        context.clock.install(time=datetime.fromisoformat(lib.NOW))
    if token:
        context.add_cookies([{"name": "session_token", "value": token, "url": url}])
    return context


def close(page: Any) -> None:
    """Close *page*'s context. A request a route of the page or the context is still answering is
    let go first: its handler would otherwise fail on the closed context, in the next test.

    The context is taken off the network first: Playwright sends on to the server the request of
    a handler let go that then fails, and any request the page makes once its routes are gone, so
    a request a route stubbed would reach the real app."""
    with contextlib.suppress(PlaywrightError):  # a context already closed has nothing to cut off
        page.context.set_offline(True)
    page.unroute_all(behavior="ignoreErrors")
    page.context.unroute_all(behavior="ignoreErrors")
    page.context.close()


def settle(page: Any, timeout_ms: int = 30000) -> None:
    """Wait until the page has loaded and every animation with an end has ended and been applied,
    so the first frame of an action shows the page at rest and computed styles read its end, and
    what the page does when an animation ends has been done."""
    page.wait_for_load_state("networkidle")
    deadline = time.monotonic() + timeout_ms / 1000
    page.wait_for_function(_AT_REST, timeout=timeout_ms)
    while not page.evaluate(_ENDS_HEARD):
        left_ms = (deadline - time.monotonic()) * 1000
        assert left_ms > 0, "the page kept starting animations as each one ended"
        page.wait_for_function(_AT_REST, timeout=left_ms)


def wait_for_keyboard(question: Any) -> None:
    """Wait until the question just opened has put the keyboard on its Cancel. It does so a moment
    after it shows, and a key sent to another button before then can land on Cancel."""
    expect(question.get_by_role("button", name="Cancel")).to_be_focused()


def shows_through(page: Any, keep: str, box: dict[str, float]) -> float:
    """The share of the pixels in *box* that change when all of the page but *keep* is hidden:
    about 0 where what *keep* draws there covers the page. The rest of the page stays hidden."""
    shots = [Image.open(io.BytesIO(page.screenshot(clip=box))).convert("L")]
    page.evaluate(_ONLY, keep)
    page.evaluate(_TWO_FRAMES)
    shots.append(Image.open(io.BytesIO(page.screenshot(clip=box))).convert("L"))
    changed = ImageChops.difference(*shots).point(lambda v: 255 if v > 2 else 0)
    return changed.histogram()[255] / (changed.width * changed.height)


@dataclass
class Frames:
    """The pictures taken; the end of the longest animation seen (ms), about 0 when every
    change is instant; and the CSS properties animated for longer than 1 ms. Under reduced
    motion none of them may be ``MOVING``."""

    paths: list[Path] = field(default_factory=list)
    longest_ms: float = 0.0
    properties: set[str] = field(default_factory=set)


def frame_name(page: Any, name: str, state: str, viewport: str, reduced: bool, n: int) -> str:
    browser = page.context.browser.browser_type.name
    return f"{name}-{state}-{browser}{'-reduced' if reduced else ''}-{viewport}-frame{n:02d}.png"


def step_frames(
    page: Any,
    action: Callable[[], object],
    out: Path,
    *,
    name: str,
    state: str,
    viewport: str,
    reduced: bool = False,
    frames: int = 8,
    span_ms: float | None = None,
) -> Frames:
    """Do *action*, then picture *frames* + 1 evenly spaced moments of the motion it starts,
    from its start to *span_ms* (default: the end of the longest animation it started).

    Frame 00 is the moment of the action. The animations are let go afterwards.
    """
    page.evaluate("() => { window.__watchSeen = undefined; }")
    action()
    page.evaluate(_TWO_FRAMES)
    longest, props = page.evaluate(_SEEK, 0)
    span = span_ms if span_ms is not None else longest
    taken = Frames(longest_ms=longest, properties=set(props))
    for n in range(frames + 1):
        longest, props = page.evaluate(_SEEK, span * n / frames)
        taken.longest_ms = max(taken.longest_ms, longest)
        taken.properties.update(props)
        path = out / frame_name(page, name, state, viewport, reduced, n)
        page.screenshot(path=path)
        taken.paths.append(path)
    page.evaluate(_RELEASE)
    return taken


def timed_frames(
    page: Any,
    action: Callable[[], object],
    out: Path,
    *,
    name: str,
    state: str,
    viewport: str,
    reduced: bool = False,
    every_ms: int = 100,
    frames: int = 10,
) -> Frames:
    """Do *action*, then picture the page every *every_ms* as it runs, *frames* + 1 times.

    A picture takes time itself, so the spacing is at least *every_ms*, not exactly it.
    """
    action()
    taken = Frames()
    for n in range(frames + 1):
        path = out / frame_name(page, name, state, viewport, reduced, n)
        page.screenshot(path=path)
        taken.paths.append(path)
        page.wait_for_timeout(every_ms)
    return taken


def tv_context(browser: Any, app: Any, *, who: str = "amy", reduced: bool = False) -> Any:
    """A context whose /tv is a TV *who* paired and chose themselves on, at the TV's size."""
    context = new_context(browser, app.url, viewport="tv", reduced=reduced)
    # One network for the TV and whoever pairs it.
    context.set_extra_http_headers(AT_HOME)
    api = context.request
    asked = api.post(f"{app.url}/api/tv/device/code", data={}, headers={"X-TV-Token": "new"})
    token = asked.json()["token"]
    pair_tv(
        api,
        app.url,
        asked.json()["code"],
        {"Cookie": f"session_token={app.token(who)}", "Origin": app.url},
        lambda: polled_number(api, app.url, token),
    )
    me = api.get(f"{app.url}/api/tv/device/me", headers={"X-TV-Token": token}).json()
    chosen = api.post(
        f"{app.url}/api/tv/device/viewer",
        data={"user_id": me["people"][0]["id"]},
        headers={"X-TV-Token": token},
    )
    assert chosen.status == 200, chosen.text()
    context.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(token)})")
    return context
