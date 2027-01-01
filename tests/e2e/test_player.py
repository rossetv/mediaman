"""The web player, in Chromium and WebKit, playing a film through hls.js from the stand-in for
Plex that the TV tests serve."""

from __future__ import annotations

import json
import re
import sqlite3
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


# The player with no film in it, for what lies over one. A film would end after its three seconds
# and leave the player. And where the player is left as its film starts to load, WebKit on Linux
# now and then waits for the next page for good, though the server has answered.
NO_FILM = """(() => {
  const P = HTMLMediaElement.prototype;
  P.play = () => new Promise(() => {});
  // With a managed source, as Safari has, hls.js would give the film by a <source> instead.
  self.ManagedMediaSource = undefined;
  Object.defineProperty(P, 'src', { configurable: true, get: () => '', set() {} });
})()"""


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


@pytest.mark.usefixtures("plays_films")
@pytest.mark.parametrize("way", ["still", "seeking", "hung"])
def test_a_film_frozen_as_it_starts_in_the_web_player_is_stepped_on_and_plays(
    browser, mediaman, way
):
    context = browser.new_context(viewport=VIEWPORT)
    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(VIDEO_LOG)
        page.add_init_script(test_tv._frozen_at_start(way))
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


# Where amy left the film off: past a second in, so a step from its very start is told apart.
LEFT_OFF_S = 2.0

# The film's one segment ends a second after its place, and the player then leaves for the film's
# page: so the video's log, as it first plays past its place, is kept in sessionStorage, which
# outlives the page, where a poll of the video could find the next page instead.
PLAYED_ON = """(() => {
  const keep = (e) => {
    const v = e.target;
    if (!(v instanceof HTMLMediaElement) || sessionStorage.playedOn) return;
    if (v.currentTime > PAST) sessionStorage.playedOn = JSON.stringify(__videoLog);
  };
  addEventListener('timeupdate', keep, true);
  addEventListener('ended', keep, true);
})()""".replace("PAST", str(LEFT_OFF_S + 0.3))


@pytest.mark.usefixtures("plays_films")
def test_a_film_resumed_in_the_web_player_is_not_stepped_on_before_hls_js_seeks_to_its_place(
    browser, mediaman
):
    conn = sqlite3.connect(mediaman.data / "mediaman.db")
    with conn:
        conn.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
            " duration_s, updated_at) VALUES ('amy', ?, ?, ?, 6000, '2026-12-12T10:00:00+00:00')",
            (test_tv.FILM, test_tv.FILM, LEFT_OFF_S),
        )
    conn.close()
    context = browser.new_context(viewport=VIEWPORT)
    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(VIDEO_LOG)
        page.add_init_script(test_tv._frozen_at_start("late"))
        page.add_init_script(PLAYED_ON)
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}?resume=1")
        page.wait_for_function(PLAYS_OR_WAITS)
        if page.is_visible(".player-start"):
            page.click(".player-start")
        try:
            page.wait_for_function("() => sessionStorage.playedOn", timeout=20000)
        except PlaywrightTimeoutError:
            raise AssertionError(
                f"the film never played on from its place:\n{page.evaluate(VIDEO_STATE)}"
            ) from None
        log = json.loads(page.evaluate("() => sessionStorage.playedOn"))
        # hls.js may seek over the gap at the film's very start; nothing else may move it from
        # its place. (Chromium names no page script for a seek the page makes from a timer.)
        steps = [
            line
            for line in log
            if (seek := re.search(r"seek to ([\d.]+) by (\S+)", line))
            and "/vendor/hls/" not in seek[2]
            and abs(float(seek[1]) - LEFT_OFF_S) >= 1
        ]
        assert steps == [], "\n".join(log)
        assert errors == []
    finally:
        context.close()


def test_c_opens_audio_and_subtitles_and_pressed_again_closes_it(browser, mediaman):
    context = browser.new_context(viewport=VIEWPORT)
    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        page.add_init_script(NO_FILM)
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        page.locator("[data-av-btn]:visible").first.wait_for()

        page.keyboard.press("c")
        page.wait_for_selector(".player-av:not(.is-leaving)")
        page.keyboard.press("c")
        page.wait_for_selector(".player-av", state="detached")

        # The keyboard goes back to the button the chooser hangs from.
        assert page.evaluate("() => document.activeElement.hasAttribute('data-av-btn')")

        # Held down on an open one, its repeats do not open again what it has just shut.
        page.keyboard.press("c")
        page.wait_for_selector(".player-av:not(.is-leaving)")
        page.keyboard.down("c")
        page.keyboard.down("c")
        page.keyboard.up("c")
        page.wait_for_selector(".player-av", state="detached", timeout=5000)
    finally:
        context.close()


def test_a_double_tap_on_a_copy_does_not_get_it_and_a_tap_on_get_this_copy_does(browser, mediaman):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    copy = {"languages": ["pl", "en"], "quality": "4K", "size_bytes": 4_000_000_000, "loses": []}
    asked = []

    def answer(route):
        if route.request.method == "POST":
            asked.append(json.loads(route.request.post_data))
            said = {"copies": []}
        elif "/audio?" in route.request.url:
            said = {"found": [copy], "have": {}}
        else:
            polish = {"code": "pl", "name": "Polish", "native": "Polski"}
            said = {"languages": [polish], "recent": ["pl"], "have": {}, "copies": []}
        route.fulfill(json={"ok": True, **said})

    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        page.clock.install()
        page.add_init_script(NO_FILM)
        page.route("**/api/watch/languages/**", answer)
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        page.locator("[data-av-btn]:visible").first.tap()
        page.locator("[data-lp-get]").tap()
        page.locator('.lp-opt[data-code="pl"]').first.tap()
        page.locator(".lp-ver").tap()
        yes = page.get_by_role("button", name="Get this copy")
        page.wait_for_timeout(500)  # the view slides in
        box = yes.bounding_box()
        where = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.locator(".lp-back").last.tap()
        page.wait_for_selector(".lp-view.is-out", state="detached")
        # Once the list is back, the copy lies where the button will come.
        at = "([x, y]) => !!document.elementFromPoint(x, y).closest('.lp-ver')"
        page.wait_for_function(at, arg=where)

        # From here the page's time passes only as it is moved on, however slow the machine.
        page.clock.pause_at(page.evaluate("() => Date.now() / 1000 + 1"))
        page.touchscreen.tap(*where)
        yes.wait_for()
        page.clock.run_for(300)
        page.touchscreen.tap(*where)
        page.clock.run_for(300)
        assert asked == []
        assert yes.is_visible()

        page.touchscreen.tap(*where)
        page.wait_for_selector(".lp-confirm-view", state="detached")
        assert len(asked) == 1
    finally:
        context.close()


def test_get_this_copy_stands_still_as_a_long_list_of_copies_gives_way_to_it(browser, mediaman):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    copies = [
        {"languages": ["pl"], "quality": quality, "size_bytes": 4_000_000_000, "loses": []}
        for quality in ("4K", "HD 1080p", "HD 720p", "SD")
    ]

    def answer(route):
        polish = {"code": "pl", "name": "Polish", "native": "Polski"}
        found = {"found": copies, "have": {}}
        langs = {"languages": [polish], "recent": ["pl"], "have": {}, "copies": []}
        route.fulfill(json={"ok": True, **(found if "/audio?" in route.request.url else langs)})

    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        page.add_init_script(NO_FILM)
        page.route("**/api/watch/languages/**", answer)
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        page.locator("[data-av-btn]:visible").first.tap()
        page.locator("[data-lp-get]").tap()
        page.locator('.lp-opt[data-code="pl"]').first.tap()
        page.locator(".lp-ver").nth(3).wait_for()
        page.wait_for_selector(".lp-view.is-out", state="detached")

        foot = "[...document.querySelectorAll('.lp-confirm-view .lp-act')].pop().getBoundingClientRect().bottom"
        # Read in the press itself, before a frame is drawn, and once the glass has shrunk to it.
        first, pinned = page.evaluate(
            f"""() => {{
              document.querySelector('.lp-ver').click();
              return [{foot}, !!document.querySelector('.lp-pin-foot')];
            }}"""
        )
        assert pinned
        page.wait_for_selector(".lp-pin-foot", state="detached")
        assert first == pytest.approx(page.evaluate(f"() => {foot}"), abs=1)
    finally:
        context.close()


def test_a_phone_held_sideways_gives_a_long_quality_menu_the_room_down_to_its_button(
    browser, mediaman
):
    ten = [{"id": "original", "kind": "original", "label": "Original (2160p)", "detail": "62 Mbps"}]
    ten += [
        {"id": f"q{n}", "kind": "convert", "label": "1080p", "detail": f"{n} Mbps", "height": 1080}
        for n in range(9, 0, -1)
    ]

    def of_a_4k_film(route):
        answer = route.fetch()
        route.fulfill(response=answer, json={**answer.json(), "qualities": ten})

    context = browser.new_context(viewport={"width": 844, "height": 390})
    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        page.add_init_script(NO_FILM)
        page.route("**/api/watch/stream", of_a_4k_film)
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        page.click("[data-quality-btn]")
        # All ten rows, and the menu at rest.
        page.wait_for_function(
            "() => document.querySelectorAll('[data-quality-menu] [data-quality]').length === 10 &&"
            " document.querySelector('[data-quality-menu]').getAnimations().length === 0"
        )

        gap, whole = page.evaluate(
            """() => {
              const box = (s) => document.querySelector(s).getBoundingClientRect();
              const menu = box('[data-quality-menu]'), list = box('[data-quality-menu] .player-menu-list');
              const rows = [...document.querySelectorAll('[data-quality-menu] [data-quality]')];
              return [box('[data-quality-btn]').top - menu.bottom, rows.filter((row) => {
                const at = row.getBoundingClientRect();
                return at.top >= list.top - 1 && at.bottom <= list.bottom + 1;
              }).length];
            }"""
        )
        assert 0 <= gap <= 12 and whole >= 5, (gap, whole)
    finally:
        context.close()


def test_a_phone_held_sideways_shows_every_quality_at_once(browser, mediaman):
    # The tallest menu four qualities make: a line under the Original, and the note below them all.
    def plays_as_stored(route):
        answer = route.fetch()
        said = answer.json()
        rows = [
            {**row, "height": 1080} if row["kind"] == "original" else row
            for row in said["qualities"]
        ]
        route.fulfill(response=answer, json={**said, "qualities": rows, "original_why": None})

    context = browser.new_context(viewport={"width": 844, "height": 390})
    try:
        amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
        context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
        page = context.new_page()
        page.add_init_script(NO_FILM)
        page.route("**/api/watch/stream", plays_as_stored)
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        page.click("[data-quality-btn]")
        page.wait_for_selector("[data-quality-menu] .player-menu-sub")

        rows, hidden = page.evaluate(
            """() => {
              const menu = document.querySelector('[data-quality-menu]');
              const list = menu.querySelector('.player-menu-list');
              return [list.querySelectorAll('[data-quality]').length,
                Math.max(menu.scrollHeight - menu.clientHeight, list.scrollHeight - list.clientHeight)];
            }"""
        )
        assert rows == 4 and hidden <= 1, (rows, hidden)
    finally:
        context.close()


def _open_player_from_home(browser, mediaman, width):
    viewport = {"width": width, "height": 844 if width < 700 else 800}
    context = browser.new_context(viewport=viewport)
    amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
    context.add_cookies([{"name": PLAIN_SESSION_COOKIE, "value": amy, "url": mediaman.url}])
    page = context.new_page()
    page.add_init_script(NO_FILM)
    page.goto(f"{mediaman.url}/")
    page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
    page.locator("[data-av-btn]:visible").first.wait_for()
    return context, page


# What opens each thing over the film, what shows it is open, and what is left once it has closed.
_OVER_THE_FILM = {
    "audio and subtitles": (
        "[data-av-btn]:visible",
        ".player-av:not(.is-leaving)",
        ".player-av:not(.is-leaving)",
    ),
    "quality": (
        "[data-quality-btn]:visible",
        "[data-quality-btn][aria-expanded=true]",
        "[data-quality-btn][aria-expanded=true]",
    ),
    "keys": (None, "[data-keys]:not([hidden])", "[data-keys]:not([hidden]):not(.is-leaving)"),
}


def _open_over(page, what):
    button, shown, _ = _OVER_THE_FILM[what]
    if button:
        page.locator(button).first.click()
    else:
        page.keyboard.press("?")
    page.wait_for_selector(shown)


def _closed(page, what):
    """Gone from the page, and its entry gone from the history."""
    page.wait_for_function("() => !(history.state && history.state.mmBack)")
    page.wait_for_function(
        "s => !document.querySelector(s)", arg=_OVER_THE_FILM[what][2].replace(":visible", "")
    )


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("what", _OVER_THE_FILM)
def test_back_closes_what_lies_over_the_film_and_only_that(browser, mediaman, what, width):
    context, page = _open_player_from_home(browser, mediaman, width)
    try:
        player = page.url
        # A toast on screen is held hidden and shown again as things open over the film.
        page.evaluate("window.UIFeedback.toast('Saved', { duration: 60000 })")

        _open_over(page, what)
        page.evaluate("history.back()")
        _closed(page, what)
        assert page.url == player

        # Closed another way, it leaves no entry behind: one Back leaves the player.
        _open_over(page, what)
        page.keyboard.press("Escape")
        _closed(page, what)
        page.go_back()
        page.wait_for_url(f"{mediaman.url}/")
    finally:
        context.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_back_pressed_twice_closes_what_is_over_the_film_and_then_leaves_it(
    browser, mediaman, width
):
    context, page = _open_player_from_home(browser, mediaman, width)
    try:
        _open_over(page, "audio and subtitles")
        page.evaluate("history.back()")
        _closed(page, "audio and subtitles")
        page.evaluate("history.back()")
        page.wait_for_url(f"{mediaman.url}/")
    finally:
        context.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_the_back_arrow_leaves_the_player_at_one_press_with_a_menu_open(browser, mediaman, width):
    context, page = _open_player_from_home(browser, mediaman, width)
    try:
        player = page.url
        films_page = page.locator("a.player-back").evaluate("a => a.href")
        page.goto(films_page)
        # Led there by the film's page, the arrow steps back through the history.
        page.evaluate("url => window.location.assign(url)", player)
        page.locator("[data-av-btn]:visible").first.wait_for()

        _open_over(page, "quality")
        page.locator("a.player-back").click()
        page.wait_for_url(films_page)
        # One player's entry was left behind, not two: Back from here is the player before it.
        page.go_back()
        page.wait_for_url(player)
        page.go_back()
        page.wait_for_url(f"{mediaman.url}/")
    finally:
        context.close()
