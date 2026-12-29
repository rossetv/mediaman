"""People and TVs in the panel, in a real browser against the stand-in app: somebody's page and
what switching off asking does to them, signing somebody out, and pairing a new TV."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.server import AT_HOME, polled_number
from tests.e2e.watch import capture, states_household
from tests.e2e.watch.app import WatchApp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.usefixtures("watch_state"),
    pytest.mark.parametrize("watch_state", ["household"], indirect=True),
]


@pytest.fixture
def opened(browser: Any, watch_state: WatchApp) -> Iterator[Any]:
    """Gives a page: signed in as the person named, or as nobody."""
    pages: list[Any] = []
    errors: list[str] = []

    def open_as(who: str | None, viewport: str = "1280") -> Any:
        token = watch_state.token(who) if who else None
        context = capture.new_context(
            browser, watch_state.url, viewport=viewport, token=token, reduced=True
        )
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        pages.append(page)
        return page

    yield open_as
    for page in pages:
        capture.close(page)
    assert errors == []


def _view(page: Any, place: str) -> Any:
    return page.locator(f'#you .you-view[data-view="{place}"]')


def _run(app: WatchApp, sql: str) -> None:
    with closing(sqlite3.connect(app.data / "mediaman.db", timeout=20)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(sql)


def test_switching_off_asking_on_somebody_s_page_stops_them_asking_and_keeps_what_is_coming(
    opened: Any, watch_state: WatchApp
) -> None:
    amy, bob = opened("amy"), opened("bob")
    amy.goto(f"{watch_state.url}/?you=settings/users")
    _view(amy, "settings/users").get_by_role("link", name=re.compile("^bob")).click()
    person = _view(amy, "settings/users/*")
    expect(person.get_by_role("heading", name="Watched lately")).to_be_visible()
    expect(person.get_by_role("listitem").first).to_be_visible()
    waiting = person.get_by_role("link", name=re.compile(states_household.HELD))
    expect(waiting).to_contain_text(re.compile("space|room|limit", re.IGNORECASE))

    person.get_by_role("button", name="Change", exact=True).click()
    dialog = amy.get_by_role("dialog", name="Change the address")
    expect(dialog).to_be_visible()
    amy.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(person).to_be_visible()

    try:
        asking = person.get_by_role("switch", name="Ask for titles")
        asking.click()
        expect(amy.get_by_text("bob can’t ask for titles")).to_be_visible()
        expect(asking).to_have_attribute("aria-checked", "false")

        # What the search's Get sends, from bob's own browser.
        refused = bob.request.post(
            f"{watch_state.url}/api/search/download",
            data={"media_type": "movie", "tmdb_id": 5999, "title": "Monsoon Hotel"},
            headers={"Origin": watch_state.url},
        )
        assert (refused.status, refused.json()["reason"]) == (403, "asking_off")
        bob.goto(f"{watch_state.url}/?you=downloads")
        expect(_view(bob, "downloads").get_by_text(states_household.HELD).first).to_be_visible()
    finally:
        # The next state keeps bob as he is.
        _run(watch_state, "UPDATE admin_users SET may_ask = 1 WHERE username = 'bob'")


def test_somebody_signed_out_is_asked_to_sign_in_and_their_password_still_works(
    opened: Any, watch_state: WatchApp
) -> None:
    # sam is made anew by each state, so signing them out takes nobody else's session.
    sam, amy = opened(None), opened("amy")
    password = states_household._PASSWORD

    def sign_in() -> None:
        sam.fill("#username", "sam")
        sam.fill("#password", password)
        sam.click("button[type=submit]")
        sam.wait_for_url(lambda url: "/login" not in url)

    sam.goto(f"{watch_state.url}/login")
    sign_in()
    people = watch_state.get_json("/api/users", who="amy")["users"]
    sam_id = next(u["id"] for u in people if u["username"] == "sam")

    amy.goto(f"{watch_state.url}/?you=settings/users/{sam_id}")
    _view(amy, "settings/users/*").get_by_role("button", name="Sign out").click()
    amy.locator(".ui-confirm-overlay").get_by_role("button", name="Sign out").click()
    done = amy.get_by_text("sam is signed out")
    confirm = amy.locator(".reauth-sheet input")
    done.or_(confirm).first.wait_for()
    if confirm.is_visible():
        confirm.fill(watch_state.people["amy"]["password"])
        confirm.press("Enter")
    expect(done).to_be_visible()

    sam.goto(f"{watch_state.url}/?you=profile")
    sam.wait_for_url(re.compile("/login"))
    sign_in()


def test_a_tv_is_paired_from_the_tvs_page_and_given_a_name(
    opened: Any, watch_state: WatchApp
) -> None:
    amy, tv = opened("amy"), opened(None, "tv")
    for page in (amy, tv):
        # One network for the TV and whoever pairs it.
        page.context.set_extra_http_headers(AT_HOME)
    api = tv.context.request
    asked = api.post(
        f"{watch_state.url}/api/tv/device/code", data={}, headers={"X-TV-Token": "new"}
    ).json()

    try:
        amy.goto(f"{watch_state.url}/?you=tvs")
        wall = _view(amy, "tvs")
        wall.get_by_role("button", name="Pair", exact=True).click()
        dialog = amy.get_by_role("dialog", name="Pair a TV")
        dialog.get_by_role("textbox", name="Digit 1 of 6").click()
        amy.keyboard.type(re.sub(r"\D", "", asked["code"]))
        dialog.get_by_role("button", name="Next").click()
        expect(dialog.get_by_role("textbox", name="Digit 1 of 2")).to_be_focused()
        amy.keyboard.type(polled_number(api, watch_state.url, asked["token"]))
        dialog.get_by_role("button", name="Pair", exact=True).click()

        amy.get_by_role("button", name="Name it").click()
        naming = amy.get_by_role("dialog", name="Name the TV")
        naming.get_by_role("textbox", name="Name").fill("Study")
        naming.get_by_role("button", name="Save").click()
        expect(wall.get_by_role("button", name="Study, rename or unpair")).to_be_visible()
    finally:
        # The next state takes out only the TVs it made itself.
        _run(watch_state, "DELETE FROM tvs WHERE token_hash NOT LIKE 'e2e-%'")
