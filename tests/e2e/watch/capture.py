"""Frames of a screen's motion, in real browsers, for a person or a test to look at.

Two ways to take them:

- ``step_frames``: deterministic. After the action, every CSS animation and transition is
  paused and moved to evenly spaced moments of its run, a picture at each. Animations that
  start later (after a timer, say) are caught at the step they appear and run from there.
- ``timed_frames``: real time, a picture every few milliseconds, for motion driven by script.

Video is a context option (``new_context(..., video=dir)``). Frames are named
``<page>-<state>-<browser>[-reduced]-<width>-frameNN.png`` under ``frames_dir()``.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageChops

from tests.e2e.watch import library as lib

# For a test that judges single animation frames in real time.
steady_frames = pytest.mark.skipif(
    bool(os.environ.get("CI")),
    reason="a shared runner draws frames too unevenly to judge them one by one",
)

# Name: (width, height). The TV is a desktop-sized screen seen from the sofa.
VIEWPORTS = {
    "390": (390, 844),
    "768": (768, 1024),
    "1280": (1280, 900),
    "1920": (1920, 1080),
    "tv": (1920, 1080),
}
BROWSERS = ("chromium", "webkit")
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
  const end = a.effect.getKeyframes().at(-1)[key];
  return end === undefined || getComputedStyle(target, pseudoElement).getPropertyValue(prop) === end;
})"""
_TWO_FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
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
) -> Any:
    """A browser context at *viewport*, signed in with the session *token* when given.

    *reduced* asks for ``prefers-reduced-motion: reduce``. *clock* sets the page's clock to the
    app's (Sat 12 Dec 2026, running on), so dates drawn in the browser agree with the server.
    """
    width, height = VIEWPORTS[viewport]
    options: dict[str, Any] = {
        "viewport": {"width": width, "height": height},
        "reduced_motion": "reduce" if reduced else "no-preference",
    }
    if viewport == "390":
        options.update(device_scale_factor=3, is_mobile=True, has_touch=True)
    if video is not None:
        options.update(
            record_video_dir=str(video), record_video_size={"width": width, "height": height}
        )
    context = browser.new_context(**options)
    if clock:
        context.clock.install(time=datetime.fromisoformat(lib.NOW))
    if token:
        context.add_cookies([{"name": "session_token", "value": token, "url": url}])
    return context


def settle(page: Any, timeout_ms: int = 10000) -> None:
    """Wait until the page has loaded and every animation with an end has ended and been applied,
    so the first frame of an action shows the page at rest and computed styles read its end."""
    page.wait_for_load_state("networkidle")
    page.wait_for_function(_AT_REST, timeout=timeout_ms)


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
    api = context.request
    asked = api.post(f"{app.url}/api/tv/device/code", data={}, headers={"X-TV-Token": "new"})
    token = asked.json()["token"]
    paired = api.post(
        f"{app.url}/api/tvs/pair",
        data={"code": asked.json()["code"]},
        headers={"Cookie": f"session_token={app.token(who)}", "Origin": app.url},
    )
    assert paired.status == 200, paired.text()
    me = api.get(f"{app.url}/api/tv/device/me", headers={"X-TV-Token": token}).json()
    chosen = api.post(
        f"{app.url}/api/tv/device/viewer",
        data={"user_id": me["people"][0]["id"]},
        headers={"X-TV-Token": token},
    )
    assert chosen.status == 200, chosen.text()
    context.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(token)})")
    return context
