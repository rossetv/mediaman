"""Back with a question open takes the question away, as Cancel does, and nothing under it."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from mediaman.domain.auth.session_store import create_session
from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_QUESTION = ".ui-confirm-overlay:not(.is-leaving)"
_PANE = '.you-view[data-view="profile"].is-on'


def _ask_to_sign_out(page: Any) -> None:
    page.click("#account-logout button")
    page.wait_for_selector(_QUESTION)


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_back_closes_the_sign_out_question_and_leaves_the_profile_open(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        home = page.url
        page.click(".profile-btn")
        page.wait_for_selector(_PANE)
        profile = page.url

        _ask_to_sign_out(page)
        page.go_back()
        page.wait_for_selector(".ui-confirm-overlay", state="detached")
        assert page.url == profile
        assert page.locator(_PANE).is_visible()

        # Cancel leaves no entry behind: one Back closes the profile, as before the question.
        _ask_to_sign_out(page)
        page.locator(_QUESTION).get_by_role("button", name="Cancel").click()
        page.wait_for_selector(".ui-confirm-overlay", state="detached")
        page.go_back()
        page.wait_for_url(home)
        page.wait_for_selector(_PANE, state="hidden")
    finally:
        context.close()


def test_a_yes_to_a_question_still_leads_on(browser: Any, watch_state: WatchApp) -> None:
    # A session of its own: signing out ends it, and the others' are the rest of the tests'.
    conn = sqlite3.connect(watch_state.data / "mediaman.db")
    conn.row_factory = sqlite3.Row
    with conn:
        token = create_session(conn, "bob")
    conn.close()
    context = capture.new_context(browser, watch_state.url, viewport="1280", token=token)
    try:
        page = context.new_page()
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.click(".profile-btn")
        page.wait_for_selector(_PANE)

        _ask_to_sign_out(page)
        page.locator(_QUESTION).get_by_role("button", name="Sign out").click()

        page.wait_for_url("**/login**")
    finally:
        context.close()
