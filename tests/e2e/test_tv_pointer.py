"""A pointer lying mid-screen on /tv, as the browser of a TV with a pointer mode leaves it: hidden
until it really moves, over a film as anywhere else."""

from __future__ import annotations

import json

import pytest

from tests.e2e.conftest import VIEWPORT
from tests.e2e.test_tv import FILM, NO_HLS_OF_ITS_OWN, _Mediaman, _paired

pytestmark = pytest.mark.e2e

MID = (960, 540)
UNDER = f"getComputedStyle(document.elementFromPoint({MID[0]}, {MID[1]})).cursor"
# Each screen the page shows from here on, with every cursor what lay mid-screen had there.
WATCH = f"""(() => {{
  const seen = window.__seen = {{}};
  setInterval(() => {{
    if (!window.MMTV || !document.elementFromPoint({MID[0]}, {MID[1]})) return;
    const at = seen[MMTV.mode() || 'boot'] = seen[MMTV.mode() || 'boot'] || [], is = {UNDER};
    if (at.indexOf(is) < 0) at.push(is);
  }}, 30);
}})()"""
PLAYS = "() => document.getElementById('v').currentTime > 1 && MMTV.mode() === 'play'"


@pytest.fixture
def film(tmp_path):
    """The stand-in server, with a film that plays on for three minutes."""
    held = _Mediaman(
        tmp_path, {"E2E_FILM_SEGMENTS": "60", "MEDIAMAN_FORCE_SECURE_COOKIES": "false"}
    )
    held.start()
    try:
        yield held
    finally:
        held.stop()


class _Tv:
    """A TV on Home with its pointer mid-screen, no key pressed yet. *told* is laid over the play
    each poll is answered with: the library's one film stands for an episode, and for the next."""

    def __init__(self, page, screen) -> None:
        self.page, self.screen, self.told = page, screen, {}

    def poll(self, route) -> None:
        if not self.told:
            route.continue_()
            return
        answer = route.fetch()
        body = answer.json()
        if body.get("play"):
            body["play"].update(self.told)
        route.fulfill(response=answer, json=body)

    def start(self) -> None:
        asked = self.screen.post("play", {"rating_key": FILM, "position_s": 0, "confirm": False})
        assert asked.status == 200, asked.text()

    def shows(self, *modes: str) -> None:
        """Waits for one of these screens, its cursor read."""
        self.page.wait_for_function(
            "(modes) => modes.indexOf(MMTV.mode()) >= 0 && MMTV.mode() in window.__seen",
            arg=list(modes),
            timeout=60000,
        )

    def showed(self) -> dict[str, list[str]]:
        """Every cursor under the pointer on each screen since the page loaded."""
        return self.page.evaluate("window.__seen")


@pytest.fixture
def tv(browser, film):
    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    held = _Tv(page, _paired(context.request, film))
    page.route("**/api/tv/device/poll", held.poll)
    page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(held.screen.token)})")
    page.add_init_script(NO_HLS_OF_ITS_OWN)
    page.add_init_script(WATCH)
    page.goto(f"{film.url}/tv")
    page.wait_for_selector(".tva.on .tvc.is-f")
    # The browser's first word of the pointer: where it lies as the page loads.
    page.mouse.move(*MID)
    yield held
    context.close()


@pytest.mark.usefixtures("plays_films")
def test_a_pointer_nobody_moves_never_shows_however_a_film_comes_to_play(tv):
    page = tv.page
    # The film is held on its loading screen until the cursor there has been read.
    playlist: list = []
    page.route("**/index.m3u8*", playlist.append)
    # Sent by a phone, with no key pressed on the TV since its page loaded.
    tv.start()
    tv.shows("load")
    page.unroute("**/index.m3u8*")
    for route in playlist:
        route.continue_()
    page.wait_for_function(PLAYS, timeout=30000)
    # What a browser sends as something new comes under a pointer at rest: a move to where it is.
    page.mouse.move(*MID)
    page.wait_for_selector("#ov.hide", state="attached", timeout=15000)
    page.keyboard.press("Enter")
    page.wait_for_selector("#ov:not(.hide)")
    page.keyboard.press("Enter")
    tv.shows("pause")
    page.mouse.move(*MID)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    page.wait_for_selector(".tk .tk-o")
    # Its rows ask for a cursor of their own.
    assert page.evaluate("getComputedStyle(document.querySelector('.tk-o')).cursor") == "none"
    page.keyboard.press("Escape")
    # The stream runs dry further on, then comes again.
    dry: list = []
    page.route("**/*.ts*", dry.append)
    page.evaluate("document.getElementById('v').currentTime = 150")
    page.keyboard.press("MediaPlayPause")
    tv.shows("buf")
    page.unroute("**/*.ts*")
    for route in dry:
        route.continue_()
    tv.shows("play")
    # An episode ends, and the next begins by itself.
    tv.told = {"season": 1, "episode": 1, "state": "upnext", "upnext_in_s": 9}
    tv.shows("next")
    tv.told = {"season": 1, "episode": 2, "play_id": "the-next", "paused": False}
    page.wait_for_function(PLAYS, timeout=30000)
    tv.told = {}
    seen = tv.showed()
    assert {"idle", "load", "play", "pause", "buf", "next"} <= set(seen)
    assert {mode: cursors for mode, cursors in seen.items() if cursors != ["none"]} == {}

    # The page loaded anew, as after a restart, goes on with the film by itself.
    page.reload()
    tv.shows("play", "pause")
    assert {mode: cursors for mode, cursors in tv.showed().items() if cursors != ["none"]} == {}


@pytest.mark.usefixtures("plays_films")
def test_a_pointer_that_moves_shows_over_a_film_and_goes_again_once_still(tv):
    page = tv.page
    tv.start()
    page.wait_for_function(PLAYS, timeout=30000)
    page.mouse.move(MID[0] + 60, MID[1])
    assert page.evaluate(UNDER) != "none"
    page.wait_for_function(f"() => {UNDER} === 'none'", timeout=10000)
    assert page.evaluate("MMTV.mode()") == "play"


def test_a_pointer_shows_on_a_film_that_cannot_start_only_once_it_moves(tv):
    page = tv.page
    page.route("**/index.m3u8*", lambda route: route.fulfill(status=404, body="no"))
    tv.start()
    tv.shows("err")
    assert tv.showed()["err"] == ["none"]
    page.mouse.move(MID[0] + 60, MID[1])
    assert page.evaluate(UNDER) != "none"
