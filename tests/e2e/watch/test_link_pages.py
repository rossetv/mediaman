"""The page a mail's stop link opens, in Chromium and WebKit, signed out as a person who reads mail
is: the press is made in place, can be taken back, and is never said to have failed or worked
without mediaman's word for it."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

BOB = "bob@example.test"


@pytest.fixture
def app(watch_app: WatchApp) -> Iterator[WatchApp]:
    """The stand-in app, where bob has an address and gets every mail."""
    watch_app.state("usual")
    _set(watch_app, BOB)
    yield watch_app
    _set(watch_app, None)


def _set(app: WatchApp, email: str | None) -> None:
    conn = sqlite3.connect(app.data / "mediaman.db", timeout=30)
    with conn:
        conn.execute(
            "UPDATE admin_users SET email = ?, notify_ready = 1, notify_updates = 1,"
            " notify_weekly = 1 WHERE username = 'bob'",
            (email,),
        )
    conn.close()


def _choices(app: WatchApp) -> tuple[bool, bool, bool]:
    held = app.get_json("/api/users/me/notifications", who="bob")
    return held["weekly"], held["ready"], held["updates"]


def _pause(page: Any) -> None:
    page.wait_for_timeout(450)  # a person's next press, not the second of a double tap


def _open(browser: Any, app: WatchApp, what: str = "weekly", *, scripts: bool = True) -> Any:
    context = capture.new_context(browser, app.url, viewport="390", scripts=scripts)
    page = context.new_page()
    page.goto(app.stop_link(BOB, what))
    page.wait_for_selector(".link-page")
    return page


def _heading(page: Any, words: str) -> None:
    page.wait_for_selector(f".link-page__title:has-text('{words}')")


def test_opening_the_link_stops_nothing_a_press_does_and_the_next_turns_it_on(browser, app):
    page = _open(browser, app)
    _heading(page, "Stop the weekly mail?")
    assert _choices(app) == (True, True, True)
    opened = page.url

    page.click(".link-page button")
    _heading(page, "The weekly mail is off")
    assert _choices(app) == (False, True, True)
    assert page.url == opened  # the page stays, so the press can be taken back on it

    _pause(page)
    page.click("text=Turn it back on")
    _heading(page, "The weekly mail is on")
    assert _choices(app) == (True, True, True)
    assert page.locator(".link-page button").count() == 0


def test_a_tap_that_lands_as_the_answer_comes_turns_nothing_back_on(browser, app):
    page = _open(browser, app)
    page.clock.pause_at(page.evaluate("() => Date.now() + 1000"))  # the answer and the tap at once
    page.click(".link-page button")
    _heading(page, "The weekly mail is off")

    page.click("text=Turn it back on")
    page.clock.run_for(1000)

    page.wait_for_load_state("networkidle")
    assert page.locator("text=Turn it back on").is_visible()
    assert _choices(app)[0] is False


def test_a_link_opened_again_says_the_mail_is_off_and_turns_nothing_on(browser, app):
    page = _open(browser, app)
    page.click(".link-page button")
    _heading(page, "The weekly mail is off")

    page.reload()

    _heading(page, "The weekly mail is already off")
    assert page.locator(".link-page button").count() == 0
    assert page.locator("a:has-text('Open notifications')").is_visible()


def test_the_keyboard_keeps_its_place_through_the_press(browser, app):
    page = _open(browser, app, "asked")
    page.locator(".link-page button").focus()
    page.keyboard.press("Enter")

    _heading(page, "Mails about what you ask for are off")
    assert page.evaluate("() => document.activeElement.classList.contains('share-pill')")
    assert _choices(app) == (True, False, False)


def test_a_press_that_never_arrived_says_nothing_changed_and_offers_it_again(browser, app):
    page = _open(browser, app)
    page.route(
        "**/unsubscribe", lambda r: r.abort() if r.request.method == "POST" else r.continue_()
    )

    page.click(".link-page button")
    page.wait_for_selector("text=Nothing has changed.")
    assert _choices(app)[0] is True

    page.unroute("**/unsubscribe")
    _pause(page)
    page.click("text=Try again")
    _heading(page, "The weekly mail is off")


def test_a_press_whose_answer_was_lost_says_what_mediaman_then_holds(browser, app):
    page = _open(browser, app)

    def lose(route: Any) -> None:
        route.fetch()
        route.abort()

    page.route("**/unsubscribe", lose)

    page.click(".link-page button")

    _heading(page, "The weekly mail is already off")
    assert _choices(app)[0] is False


def test_when_mediaman_is_away_the_page_claims_neither(browser, app):
    page = _open(browser, app)
    page.route("**/unsubscribe*", lambda r: r.abort())

    page.click(".link-page button")

    page.wait_for_selector("text=mediaman didn’t answer.")
    assert page.locator("text=Nothing has changed").count() == 0
    assert page.locator(".link-page button:has-text('Try again')").is_visible()


def test_with_no_script_the_form_does_it(browser, app):
    page = _open(browser, app, scripts=False)

    page.click(".link-page button")

    _heading(page, "The weekly mail is off")
    assert _choices(app)[0] is False
