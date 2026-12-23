"""The add-your-email prompt in a real browser, Chromium and WebKit: bob, a viewer with no email on
a server that can send mail, is asked once a session. Not now and Escape put it off until he signs
in again; Save keeps the emails he chose and mails the address a link, asking for his password if
the server wants it, and closes with a toast; the address is his once the link is confirmed."""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _watch(browser: Any, app: WatchApp, viewport: str, reduced: bool = False) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("bob"), reduced=reduced
    )
    page = context.new_page()
    page.errors = []  # type: ignore[attr-defined]
    page.on("pageerror", lambda e: page.errors.append(str(e)))  # type: ignore[attr-defined]
    page.goto(f"{app.url}/")
    page.wait_for_selector("#email-prompt:not([hidden])")
    return page


def _focus_inside(page: Any) -> bool:
    return bool(page.evaluate("() => !!document.activeElement.closest('#email-prompt')"))


@pytest.mark.parametrize("watch_state", ["no_mail"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_prompt_takes_the_focus_keeps_it_and_escape_puts_it_off(browser, watch_state, viewport):
    page = _watch(browser, watch_state, viewport)
    page.wait_for_function("() => document.activeElement.id === 'ep-email'")
    for _ in range(7):
        page.keyboard.press("Tab")
        assert _focus_inside(page)

    with page.expect_response("**/api/users/me/email-prompt") as answered:
        page.keyboard.press("Escape")

    assert answered.value.status == 200
    page.wait_for_selector("#email-prompt", state="hidden")
    page.reload()
    page.wait_for_load_state("networkidle")
    assert page.locator("#email-prompt").count() == 0
    assert page.errors == []  # type: ignore[attr-defined]


@pytest.mark.parametrize("watch_state", ["no_mail"], indirect=True)
def test_an_address_that_is_not_one_is_refused_in_place(browser, watch_state):
    page = _watch(browser, watch_state, "1280")
    page.fill("#ep-email", "bob@")
    page.click("#ep-save")

    assert page.locator("#ep-email").get_attribute("aria-invalid") == "true"
    assert page.locator("#email-prompt").is_visible()


@pytest.mark.parametrize("watch_state", ["no_mail"], indirect=True)
@pytest.mark.parametrize("reduced", [False, True])
def test_save_stores_the_address_and_the_emails_chosen(browser, watch_state, reduced):
    page = _watch(browser, watch_state, "1280", reduced=reduced)
    page.fill("#ep-email", "bob@example.test")
    page.click('[data-choice="weekly"]')
    page.click("#ep-save")
    # A session that is not fresh is asked for the password first.
    password = page.locator(".reauth-sheet input[type=password]")
    page.wait_for_selector(".reauth-sheet, .ui-toast")
    if password.count():
        password.fill(watch_state.people["bob"]["password"])
        page.click(".reauth-sheet .btn--primary")

    page.wait_for_selector(".ui-toast:has-text('bob@example.test')")
    page.wait_for_selector("#email-prompt", state="hidden")
    chosen = {"ok": True, "weekly": False, "ready": True, "updates": True, "mail_ready": True}
    assert watch_state.get_json("/api/users/me/notifications", who="bob") == {
        **chosen,
        "email": None,
        "mail": "none",
    }
    assert page.errors == []  # type: ignore[attr-defined]

    mails = (watch_state.data / "mail.jsonl").read_text().splitlines()
    mail = json.loads([m for m in mails if json.loads(m)["to"] == "bob@example.test"][-1])
    link = re.search(r'href="([^"]*/email/confirm\?token=[^"]+)"', mail["html"])
    assert link
    page.goto(unescape(link.group(1)))
    page.click("button[type=submit]")
    page.wait_for_selector("h1:has-text('Your address is changed')")
    assert watch_state.get_json("/api/users/me/notifications", who="bob") == {
        **chosen,
        "email": "bob@example.test",
        "mail": "on",
    }
