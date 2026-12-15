"""The web player, in Chromium and WebKit, playing a film through hls.js from the stand-in for
Plex that the TV tests serve."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest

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
        page.add_init_script(test_tv._frozen_at_start(seeking))
        page.goto(f"{mediaman.url}/watch/play/{test_tv.FILM}")
        # Signed in, so the player and not the sign-in page.
        assert urlsplit(page.url).path == f"/watch/play/{test_tv.FILM}", page.url
        # Where the browser starts nothing unasked with its sound on, Play is pressed.
        page.wait_for_function(PLAYS_OR_WAITS)
        if page.is_visible(".player-start"):
            page.click(".player-start")
        page.wait_for_function(
            "() => window.Hls && document.querySelector('.player-video')?.currentTime > 1",
            timeout=20000,
        )
        assert errors == []
    finally:
        context.close()
