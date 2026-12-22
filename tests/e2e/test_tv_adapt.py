"""A TV playing Automatic steps its quality down when it stalls, and never shows a word of it."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from tests.e2e.conftest import VIEWPORT
from tests.e2e.test_tv import FILM, NO_HLS_OF_ITS_OWN, _Mediaman, _paired
from tests.e2e.watch.capture import VIEWPORTS

pytestmark = pytest.mark.e2e

# Where the pictures of the states go, for a look beside the approved ones; never part of the repository.
SHOTS = os.environ.get("E2E_ADAPT_SHOTS")
LADDER = ["best", "1080p-5000", "medium", "720p-2000", "low"]
# What a change of quality would say if the TV said anything.
QUALITY_WORDS = re.compile(r"quality|mbps|1080|720|480|slow|lower|connection|step", re.I)
# Text a person can see: not what an element of zero opacity, or none at all, holds.
SEEN_TEXT = """() => {
  const out = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const text = n.textContent.trim();
    if (!text) continue;
    let shown = true;
    for (let e = n.parentElement; e && shown; e = e.parentElement) {
      const s = getComputedStyle(e);
      shown = s.display !== 'none' && s.visibility !== 'hidden' && Number(s.opacity) > 0.05;
    }
    if (shown) out.push(text);
  }
  return out;
}"""

STALL = """(() => {
  const own = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime');
  const paused = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'paused');
  const {play, pause} = HTMLMediaElement.prototype;
  let held = null, off = false, video = null;
  Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', {
    configurable: true,
    get() { return held === null ? own.get.call(this) : held; },
    set(t) { if (held === null) own.set.call(this, t); },
  });
  // Nothing is held past the playhead: a stall is the connection's.
  const buffer = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'buffered');
  Object.defineProperty(HTMLMediaElement.prototype, 'buffered', {
    configurable: true,
    get() {
      if (held === null) return buffer.get.call(this);
      return { length: 1, start: () => 0, end: () => held + 0.5 };
    },
  });
  Object.defineProperty(HTMLMediaElement.prototype, 'paused', {
    configurable: true,
    get() { return held === null && paused.get.call(this); },
  });
  addEventListener('timeupdate', (e) => {
    if (held !== null) { e.stopImmediatePropagation(); return; }
    if (!off && own.get.call(e.target) >= 1.4) {
      held = own.get.call(e.target); video = e.target; pause.call(video);
    }
  }, true);
  for (const name of ['pause']) addEventListener(name, (e) => {
    if (held !== null) e.stopImmediatePropagation();
  }, true);
  window.__stall = { release() { off = true; if (held !== null) { held = null; play.call(video); } },
                     held() { return held !== null; } };
})()"""


@pytest.fixture
def film(tmp_path):
    """The stand-in server, with a film that plays on for three minutes."""
    # Plain http: WebKit on Linux keeps no Secure cookie from it, so the phone's session cookie is plain.
    held = _Mediaman(
        tmp_path, {"E2E_FILM_SEGMENTS": "60", "MEDIAMAN_FORCE_SECURE_COOKIES": "false"}
    )
    held.start()
    try:
        yield held
    finally:
        held.stop()


class _Adapting:
    """A TV playing the film in one browser page, and the person who is watching it."""

    def __init__(self, browser, playwright, mediaman: _Mediaman, *, stalling: bool) -> None:
        self.mediaman, self.browser = mediaman, browser
        self.context = browser.new_context(viewport=VIEWPORT)
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.console: list[str] = []
        self.page.on("console", lambda m: self.console.append(f"{m.type}: {m.text}"))
        import logging

        self.page.on("console", lambda m: logging.getLogger("trace").warning("tv says %s", m.text))
        self.page.add_init_script(
            """(() => {
              const draw = CanvasRenderingContext2D.prototype.drawImage;
              CanvasRenderingContext2D.prototype.drawImage = function (...a) {
                console.log('drawImage start ' + (a[0] && a[0].tagName));
                try { return draw.apply(this, a); } finally { console.log('drawImage end'); }
              };
              const load = HTMLMediaElement.prototype.load;
              HTMLMediaElement.prototype.load = function () { console.log('media load'); return load.call(this); };
              addEventListener('emptied', () => console.log('media emptied'), true);
              addEventListener('waiting', () => console.log('media waiting'), true);
              addEventListener('playing', () => console.log('media playing'), true);
              addEventListener('loadstart', () => console.log('media loadstart'), true);
              addEventListener('seeking', (e) => console.log('media seeking ' + e.target.currentTime), true);
              addEventListener('seeked', (e) => console.log('media seeked ' + e.target.currentTime), true);
              addEventListener('stalled', () => console.log('media stalled'), true);
              addEventListener('canplay', () => console.log('media canplay'), true);
              addEventListener('error', (e) => e.target && e.target.tagName === 'VIDEO' && console.log('media error ' + (e.target.error && e.target.error.code)), true);
              const ct = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime');
              Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', {
                configurable: true, get() { return ct.get.call(this); },
                set(t) { console.log('set currentTime ' + t + ' from ' + ct.get.call(this)); ct.set.call(this, t); },
              });
              const append = SourceBuffer.prototype.appendBuffer;
              let n = 0;
              SourceBuffer.prototype.appendBuffer = function (b) { n += 1; if (n < 12) console.log('append ' + n); return append.call(this, b); };
              setInterval(() => {
                const v = document.getElementById('v');
                const r = v && v.buffered, out = [];
                for (let i = 0; r && i < r.length; i++) out.push(r.start(i).toFixed(2) + '-' + r.end(i).toFixed(2));
                console.log('tick t=' + (v && v.currentTime.toFixed(3)) + ' seeking=' + (v && v.seeking) + ' ready=' + (v && v.readyState) + ' buf=' + out.join(','));
              }, 2000);
            })()"""
        )
        self.steps: list = []
        self.page.on(
            "request", lambda r: r.url.endswith("/api/tv/device/step") and self.steps.append(r)
        )
        self.polls: list[dict] = []
        self.page.on(
            "request",
            lambda r: r.url.endswith("/api/tv/device/poll") and self.polls.append(r.post_data_json),
        )
        self.screen = _paired(self.context.request, mediaman)
        self.page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(self.screen.token)})")
        self.page.add_init_script(NO_HLS_OF_ITS_OWN)
        if stalling:
            self.page.add_init_script(STALL)
        self.amy = {
            "Cookie": f"{mediaman.session_cookie}={json.loads((mediaman.data / 'people.json').read_text())['amy']}"
        }
        self.api = playwright.request.new_context()
        self.page.goto(f"{mediaman.url}/tv")
        self.page.wait_for_selector(".tva.on .tvc.is-f")

    def play(self, quality: str) -> None:
        asked = self.screen.post(
            "play", {"rating_key": FILM, "position_s": 0, "confirm": False, "quality": quality}
        )
        assert asked.status == 200, asked.text()

    def playing(self) -> dict:
        """What the person's phone is told the TV plays."""
        told = self.api.get(f"{self.mediaman.url}/api/tvs", headers=self.amy).json()
        return told["tvs"][0]["play"]

    def shows_play_again(self, was: str) -> None:
        """Waits until the TV itself reports a play other than *was*, playing."""
        self.page.wait_for_function(
            "() => document.getElementById('v').currentTime > 1", timeout=30000
        )
        deadline = time.monotonic() + 30
        while not any(
            (p.get("report") or {}).get("play_id") not in (None, was)
            and (p["report"].get("state") == "playing")
            for p in self.polls[-3:]
        ):
            assert time.monotonic() < deadline, "the TV did not start the new play\n" + self.story()
            self.page.wait_for_timeout(300)

    def story(self) -> str:
        """What the TV last said and showed, and what the server logged: why a wait ran out."""
        reports = [p.get("report") for p in self.polls[-8:]]
        video = self.page.evaluate(
            """() => { const v = document.getElementById('v');
              return v && {t: v.currentTime, paused: v.paused, ready: v.readyState,
                           net: v.networkState, error: v.error && v.error.code, src: v.currentSrc}; }"""
        )
        log = (self.mediaman.data / "server.log").read_text().splitlines()
        said = [line for line in log if re.search(r"tv\.|ERROR|WARNING|Traceback", line)]
        return "\n".join(
            [
                f"reports: {reports}",
                f"video: {video}",
                f"console: {self.console[-15:]}",
                *said[-30:],
            ]
        )

    def shot(self, page, name: str) -> None:
        if SHOTS:
            page.screenshot(path=str(Path(SHOTS) / f"build-{name}.png"))

    def close(self) -> None:
        self.context.close()
        self.api.dispose()


@pytest.fixture
def adapting(browser, playwright, film):
    made: list[_Adapting] = []

    def make(*, stalling: bool = False) -> _Adapting:
        made.append(_Adapting(browser, playwright, film, stalling=stalling))
        return made[-1]

    yield make
    for tv in made:
        tv.close()
        assert tv.errors == []


def _stepped_down_by_a_stall(tv: _Adapting) -> str:
    """Waits for the TV, held still, to ask for a lower step, then lets it go on: the step it asked for."""
    with tv.page.expect_request(
        lambda r: r.url.endswith("/api/tv/device/step"), timeout=60000
    ) as asked:
        pass
    said = asked.value.post_data_json
    assert said["what"] == "down" and LADDER.index(said["to"]) > 0
    tv.page.evaluate("() => window.__stall.release()")
    return said["to"]


def test_an_automatic_play_that_stalls_asks_for_a_lower_step_and_plays_on_there(adapting):
    tv = adapting(stalling=True)
    tv.play("auto")
    was = tv.playing()
    assert was["adapt"]["step"] == "best"
    to = _stepped_down_by_a_stall(tv)
    tv.shows_play_again(was["play_id"])
    play = tv.playing()
    # The stream the TV is given next is at that step, and the film goes on from where it froze.
    assert play["adapt"]["step"] == to and play["quality"] == "auto"
    assert play["play_id"] != was["play_id"]
    assert len(tv.steps) == 1


def test_a_hand_picked_quality_that_stalls_never_asks_for_a_step(adapting):
    tv = adapting(stalling=True)
    tv.play("medium")
    assert tv.playing()["adapt"] is None
    tv.page.wait_for_function("() => window.__stall.held()", timeout=30000)
    # Long enough that an automatic play, held the same way, has stepped down.
    tv.page.wait_for_timeout(14000)
    assert tv.steps == []
    assert tv.playing()["quality"] == "medium"


def test_the_tv_says_nothing_of_a_quality_it_stepped_down_to(adapting):
    tv = adapting(stalling=True)
    tv.play("auto")
    was = tv.playing()["play_id"]
    _stepped_down_by_a_stall(tv)
    tv.shows_play_again(was)
    # Whatever the controls show as it goes on, none of it is about quality; once they are put
    # away, nothing is on the screen at all.
    assert [t for t in tv.page.evaluate(SEEN_TEXT) if QUALITY_WORDS.search(t)] == []
    tv.page.wait_for_function(f"() => ({SEEN_TEXT})().length === 0", timeout=30000)


# What a stall's own page may say through the restart it brings: that page is the stall's, not the step's.
STALL_WORDS = {"Waiting for the network"}


def test_the_tv_shows_no_card_controls_or_words_all_through_a_steps_restart(adapting):
    tv = adapting(stalling=True)
    tv.play("auto")
    was = tv.playing()["play_id"]
    with tv.page.expect_request(
        lambda r: r.url.endswith("/api/tv/device/step"), timeout=60000
    ) as asked:
        pass
    # From the request till the new play plays and a while after, what a person could read, every 100 ms.
    tv.page.evaluate(
        f"""() => {{
          const seen = window.__seen = [];
          window.__sampler = setInterval(() => seen.push(({SEEN_TEXT})()), 100);
        }}"""
    )
    assert asked.value.post_data_json["what"] == "down"
    tv.page.evaluate("() => window.__stall.release()")
    tv.shows_play_again(was)
    tv.page.wait_for_timeout(4500)
    seen = tv.page.evaluate("() => { clearInterval(window.__sampler); return window.__seen; }")
    assert len(seen) > 40
    # Each change of what was on the screen, with the sample it came at.
    changes = [(i, t) for i, t in enumerate(seen) if i == 0 or t != seen[i - 1]]
    said = {text for texts in seen for text in texts}
    assert said <= STALL_WORDS, changes


def _stepped_to_1080p_5000(tv: _Adapting) -> None:
    """An Automatic play that has stepped down once, as a stall would have it do."""
    tv.play("auto")
    tv.page.wait_for_function("() => document.getElementById('v').currentTime > 1", timeout=30000)
    was = tv.playing()["play_id"]
    stepped = tv.screen.post(
        "step", {"play_id": was, "what": "down", "to": "1080p-5000", "kbps": None}
    )
    assert stepped.status == 200, stepped.text()
    deadline = time.monotonic() + 30
    while tv.playing()["play_id"] == was or tv.playing()["adapt"]["step"] != "1080p-5000":
        assert time.monotonic() < deadline, "the play was not started at the lower step"
        tv.page.wait_for_timeout(300)
    tv.shows_play_again(was)


def test_the_tv_quality_panel_says_which_step_automatic_plays_now(adapting):
    tv = adapting()
    _stepped_to_1080p_5000(tv)
    tv.page.get_by_text("Audio & subtitles").click()
    tv.page.wait_for_function(
        "() => { const e = document.querySelector('.tk'); return !!e && getComputedStyle(e).opacity === '1'; }"
    )
    now = tv.page.locator(".tk-now")
    assert now.all_inner_texts() == ["Playing 1080p \u00b7 5 Mbps now"]
    # It sits under Automatic, the row that is ticked.
    assert tv.page.locator(".tk-o:has(.tk-now) .tk-n").inner_text().startswith("Automatic")
    tv.page.wait_for_timeout(500)
    tv.shot(tv.page, "panel-automatic-stepped")
    tv.page.keyboard.press("Escape")
    tv.page.wait_for_function(f"() => ({SEEN_TEXT})().length === 0", timeout=30000)
    tv.shot(tv.page, "tv-no-message")


@pytest.fixture
def phone(browser, film, adapting):
    tv = adapting()
    _stepped_to_1080p_5000(tv)
    width, height = VIEWPORTS["390"]
    context = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
    )
    token = tv.amy["Cookie"].split("=", 1)[1]
    context.add_cookies([{"name": film.session_cookie, "value": token, "url": film.url}])
    page = context.new_page()
    said: list[str] = []
    page.on("console", lambda m: said.append(f"{m.type}: {m.text}"))
    page.goto(film.url + "/")
    try:
        page.wait_for_selector("#tv-mini:not([hidden])")
    except PlaywrightTimeoutError:
        told = page.evaluate("() => fetch('/api/tvs').then((r) => r.text())")
        pytest.fail(f"the phone shows no TV\nit is told: {told}\nits console: {said}\n{tv.story()}")
    page.locator("#tv-mini [data-open]").click()
    page.wait_for_selector("#tv-remote:not([hidden])")
    yield tv, page
    context.close()


def test_the_phone_remote_pill_names_automatic_and_the_resolution_it_plays_now(phone):
    tv, page = phone
    pill = page.locator("[data-quality-name]")
    page.wait_for_function(
        "() => document.querySelector('[data-quality-name]').textContent.includes('1080p')"
    )
    assert pill.inner_text() == "Auto \u00b7 1080p"
    tv.shot(page, "remote-pill-stepped")


def test_the_phone_remote_quality_menu_says_which_step_automatic_plays_now(phone):
    tv, page = phone
    page.wait_for_function(
        "() => document.querySelector('[data-quality-name]').textContent.includes('1080p')"
    )
    page.locator('[data-menu="quality"]').click()
    now = page.locator(".player-menu-side.is-now")
    now.wait_for()
    assert now.all_inner_texts() == ["Playing 1080p \u00b7 5 Mbps now"]
    tv.shot(page, "remote-menu-stepped")


@pytest.fixture(autouse=True)
def _trace(monkeypatch, request):
    """Temporary: logs each Playwright call of these tests as it starts and ends."""
    import functools
    import logging

    from playwright.sync_api import APIRequestContext, Browser, BrowserContext, Locator, Page

    log = logging.getLogger("trace")
    log.warning("start %s", request.node.name)
    for cls in (Page, Browser, BrowserContext, Locator, APIRequestContext):
        for name, fn in list(vars(cls).items()):
            if name.startswith("_") or not callable(fn) or name == "on":
                continue

            def wrap(fn=fn, label=f"{cls.__name__}.{name}"):
                @functools.wraps(fn)
                def traced(*args, **kwargs):
                    log.warning("-> %s", label)
                    out = fn(*args, **kwargs)
                    log.warning("<- %s", label)
                    return out

                return traced

            monkeypatch.setattr(cls, name, wrap())
    yield
    log.warning("end %s", request.node.name)
