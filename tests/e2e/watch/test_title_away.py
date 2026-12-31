"""A title whose disk is away, as a viewer has it: it is got again at a press, and stands as any
download does from then on."""

from __future__ import annotations

import functools
import json
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.server import AT_HOME, pair_tv, polled_number
from tests.e2e.watch import capture, states
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.states_disks import AWAY_FILM, AWAY_SHOW

pytestmark = pytest.mark.e2e


@pytest.fixture
def page(browser: Any, watch_app: WatchApp) -> Iterator[Any]:
    watch_app.state("title_away")
    context = capture.new_context(browser, watch_app.url, token=watch_app.token("bob"))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    capture.close(page)
    assert errors == []


def _show_path() -> str:
    number = next(j for j, s in enumerate(lib.SHOWS) if s.title == AWAY_SHOW)
    return f"/show/a-{states.show_key(number)}"


@pytest.mark.parametrize(
    ("title", "moving", "button"),
    [
        (AWAY_FILM, AWAY_FILM, "Get it again"),
        (AWAY_SHOW, f"{AWAY_SHOW} · Season 1", "Get Season 1 again"),
    ],
    ids=["a film", "a season"],
)
def test_a_viewer_gets_again_what_cannot_be_played_and_is_offered_no_play_meanwhile(
    page: Any, watch_app: WatchApp, title: str, moving: str, button: str
) -> None:
    path = f"/movie/a-{states.keys()[title]}" if title == AWAY_FILM else _show_path()
    page.goto(watch_app.url + path)
    title_page = page.get_by_role("dialog")
    expect(title_page).to_contain_text("This can’t be played right now.")
    expect(title_page.get_by_role("button", name="Play", exact=True)).to_have_count(0)

    press = title_page.locator(".ttl-go")
    expect(press).to_have_text(button)
    # A key's press: a click on what has only just been drawn is thrown away, as meant.
    press.press("Enter")
    expect(title_page.locator(".ttl-go.is-get")).to_have_count(0)
    watch_app.download(moving, "downloading", 40)

    expect(title_page).to_contain_text("% ·")
    expect(title_page.get_by_role("button", name="Cancel")).to_be_visible()
    expect(title_page.locator(".ttl-go.is-play")).to_have_count(0)


def _tv_of(http: Any, app: WatchApp, name: str) -> str:
    """The token of a TV that *name* paired and is chosen on."""
    device = f"{app.url}/api/tv/device"
    asked = http.post(f"{device}/code", data={}, headers={**AT_HOME, "X-TV-Token": "new"}).json()
    token = str(asked["token"])
    cookie = f"session_token={app.token(name)}"
    headers = {**AT_HOME, "Cookie": cookie, "Origin": app.url}
    number = functools.partial(polled_number, http, app.url, token)
    pair_tv(http, app.url, asked["code"], headers, number)
    me = http.get(f"{device}/me", headers={"X-TV-Token": token}).json()
    body = {"user_id": me["people"][0]["id"]}
    assert http.post(f"{device}/viewer", data=body, headers={"X-TV-Token": token}).ok
    return token


def test_a_viewer_gets_again_from_the_tv_a_film_that_cannot_be_played(
    browser: Any, watch_app: WatchApp
) -> None:
    watch_app.state("title_away")
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    token = _tv_of(context.request, watch_app, "bob")
    context.clear_cookies()
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(token)})")
    page.goto(f"{watch_app.url}/tv")

    # The film left halfway leads Home, with the focus on it.
    expect(page.locator(".tva .is-f")).to_contain_text(AWAY_FILM)
    page.keyboard.press("Enter")
    button = page.locator(".tvt-main.is-f")
    expect(button).to_have_text("Get it again")
    # An OK this soon after the screen came is taken for the press that opened it.
    page.wait_for_timeout(500)
    page.keyboard.press("Enter")

    expect(page.locator(".tvt-main.is-way")).to_be_visible()
    watch_app.download(AWAY_FILM, "downloading", 40)
    expect(page.locator(".tvt-main")).to_contain_text("% ·")
    capture.close(page)
    assert errors == []
