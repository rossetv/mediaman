"""The web player, in Chromium and WebKit, playing a film through hls.js from the stand-in for
Plex that the TV tests serve."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e import test_tv
from tests.e2e.conftest import VIEWPORT

pytestmark = pytest.mark.e2e


@pytest.fixture
def mediaman(tmp_path):
    # Plain http: WebKit on Linux keeps no Secure cookie from it, so the session cookie is plain.
    held = test_tv._Mediaman(tmp_path, {"MEDIAMAN_FORCE_SECURE_COOKIES": "false"})
    held.start()
    try:
        yield held
    finally:
        held.stop()


# The web player plays, or waits for a press of Play where the browser would not start it.
PLAYS_OR_WAITS = """() => !document.querySelector('.player-video').paused ||
  !document.querySelector('.player-start').hidden"""


# What the video did, kept for a failure to show: its events, every play(), pause() and seek
# with who made it, and what it reads, with what it really holds where the freeze hides it. Put
# in before the frozen-start fake, so the fake's own calls go through it too.
VIDEO_LOG = """(() => {
  const P = HTMLMediaElement.prototype, T0 = Date.now(), log = window.__videoLog = [];
  const own = (n) => Object.getOwnPropertyDescriptor(P, n);
  const time = own('currentTime'), paused = own('paused').get, seeking = own('seeking').get;
  const add = (s) => { log.push((Date.now() - T0) + 'ms ' + s); if (log.length > 60) log.shift(); };
  const by = () => (new Error().stack.match(/\\/(?:vendor\\/hls|js)\\/[\\w./-]+:\\d+/) || ['test'])[0];
  window.__videoState = (v) => {
    const b = v.buffered, held = [];
    for (let i = 0; i < b.length; i++) held.push(b.start(i).toFixed(2) + '-' + b.end(i).toFixed(2));
    return 'at ' + v.currentTime.toFixed(3) + ' (really ' + time.get.call(v).toFixed(3) + ')' +
      ' paused ' + v.paused + ' (really ' + paused.call(v) + ')' +
      ' seeking ' + v.seeking + ' (really ' + seeking.call(v) + ')' +
      ' readyState ' + v.readyState + ' ended ' + v.ended + ' buffered [' + held.join(' ') + ']' +
      ' Play button ' + (document.querySelector('.player-start')?.hidden === false ? 'shown' : 'hidden');
  };
  for (const name of ['play', 'playing', 'pause', 'seeking', 'seeked', 'waiting', 'ended', 'emptied', 'error'])
    addEventListener(name, (e) => { if (e.target instanceof HTMLMediaElement) add(name + ': ' + __videoState(e.target)); }, true);
  const {play, pause} = P;
  P.play = function () { add('play() by ' + by()); return play.call(this); };
  P.pause = function () { add('pause() by ' + by()); return pause.call(this); };
  Object.defineProperty(P, 'currentTime', {
    configurable: true,
    get() { return time.get.call(this); },
    set(t) { add('seek to ' + t.toFixed(3) + ' by ' + by()); time.set.call(this, t); },
  });
})()"""

VIDEO_STATE = """() => { const v = document.querySelector('.player-video');
  return (v ? 'now ' + __videoState(v) : 'no video') + '\\n' + __videoLog.join('\\n'); }"""


@pytest.mark.parametrize("seeking", [False, True], ids=["still", "seeking"])
def test_a_film_frozen_as_it_starts_in_the_web_player_is_stepped_on_and_plays(
    browser, mediaman, seeking
):
    context = browser.new_context(viewport=VIEWPORT)
    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(VIDEO_LOG)
        page.add_init_script(test_tv._frozen_at_start(seeking))
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        # Signed in, so the player and not the sign-in page.
        assert urlsplit(page.url).path == f"/watch/play/{test_tv.FILM}", page.url
        # Where the browser starts nothing unasked with its sound on, Play is pressed.
        page.wait_for_function(PLAYS_OR_WAITS)
        if page.is_visible(".player-start"):
            page.click(".player-start")
        try:
            page.wait_for_function(
                "() => window.Hls && document.querySelector('.player-video')?.currentTime > 1",
                timeout=20000,
            )
        except PlaywrightTimeoutError:
            raise AssertionError(
                f"the film never played past 1s:\n{page.evaluate(VIDEO_STATE)}"
            ) from None
        assert errors == []
    finally:
        context.close()
