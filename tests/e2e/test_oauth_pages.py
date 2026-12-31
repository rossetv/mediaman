"""The pages where a person lets Claude in, in real browsers, at a phone's and a laptop's width:
the consent page (Allow and Deny hand the person back to Claude's own address) and Profile's list
of connected apps.

Claude's callback is this app's own address by its number, a second origin as Claude's is, so
nothing leaves the machine. The app is in its
``sign_in_passkeys`` state: amy, an admin with passkeys, and bob, a viewer. Set
``OAUTH_SHOTS_DIR`` to also save a picture of each state there (Chromium only).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import sqlite3
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from playwright.sync_api import expect

from mediaman.domain.auth.oauth import store
from tests.e2e.watch import capture, library
from tests.e2e.watch.app import WatchApp, running
from tests.e2e.watch.states_sign_in import PASSWORDS, RP_ID, passkey

pytestmark = pytest.mark.e2e

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
SHOTS = os.environ.get("OAUTH_SHOTS_DIR")

# What the pages hold when both of Claude's apps are connected.
IPHONE = {"name": "Claude on iPhone", "created": "2026-12-08", "used": "2026-12-12"}
WEB = {"name": "Claude on the web", "created": "2026-12-02", "used": "2026-12-03"}


# --- the app, its people and the clock the app keeps -----------------------------------------


def _db(app: WatchApp) -> sqlite3.Connection:
    conn = sqlite3.connect(app.data / "mediaman.db", timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[WatchApp]:
    with running(tmp_path_factory.mktemp("oauth"), "sign_in_passkeys") as started:
        yield started
        assert started.escaped() == []


def _set_base_url(app: WatchApp, value: str) -> None:
    conn = _db(app)
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('base_url', ?, 0, datetime('now'))"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (value,),
        )
    conn.close()


@pytest.fixture(autouse=True)
def _clean(app: WatchApp, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with no client, code or connection; what this process writes is dated by
    the app's own clock, which runs from a fixed day."""
    monkeypatch.setattr(store, "now_utc", lambda: datetime.fromisoformat(library.NOW))
    app.state("sign_in_passkeys")
    conn = _db(app)
    with conn:
        for table in ("mcp_connections", "oauth_codes", "oauth_clients"):
            conn.execute(f"DELETE FROM {table}")
    conn.close()


@pytest.fixture(params=["390", "1280"])
def width(request: pytest.FixtureRequest) -> str:
    return request.param


def _callback(app: WatchApp) -> str:
    """Where Claude waits for the person: another origin than the app's, answered by the app."""
    return f"{app.url}/callback"


def _client(app: WatchApp, redirect_uri: str = CALLBACK) -> str:
    conn = _db(app)
    try:
        return store.register_client(
            conn, {"redirect_uris": [redirect_uri], "client_name": "Claude"}
        )
    finally:
        conn.close()


def _connect(app: WatchApp, who: str, shown: dict[str, str]) -> str:
    """A connection of *who* as the code exchange makes it, dated as *shown* says; its public id."""
    conn = _db(app)
    try:
        user_id = conn.execute("SELECT id FROM admin_users WHERE username = ?", (who,)).fetchone()[
            0
        ]
        client_id = _client(app)
        store.open_window(conn, user_id)
        code = store.issue_code(
            conn,
            client_id=client_id,
            user_id=user_id,
            display_name=shown["name"],
            redirect_uri=CALLBACK,
            code_challenge=CHALLENGE,
        )
        store.exchange_code(
            conn,
            code=code,
            client_id=client_id,
            redirect_uri=CALLBACK,
            code_verifier=VERIFIER,
        )
        with conn:
            conn.execute(
                "UPDATE mcp_connections SET created_at = ?, last_used_at = ? WHERE client_id = ?",
                (
                    f"{shown['created']}T09:00:00+00:00",
                    f"{shown['used']}T09:00:00+00:00",
                    client_id,
                ),
            )
        row = conn.execute(
            "SELECT public_id FROM mcp_connections WHERE client_id = ?", (client_id,)
        ).fetchone()
        return str(row["public_id"])
    finally:
        conn.close()


def _open_window(app: WatchApp, who: str) -> None:
    """*who* has just pressed Connect Claude in Profile."""
    conn = _db(app)
    try:
        user_id = conn.execute("SELECT id FROM admin_users WHERE username = ?", (who,)).fetchone()
        store.open_window(conn, user_id[0])
    finally:
        conn.close()


def _connections_of(app: WatchApp, who: str) -> list[str]:
    conn = _db(app)
    try:
        return [
            r["display_name"]
            for r in conn.execute(
                "SELECT display_name FROM mcp_connections WHERE user_id ="
                " (SELECT id FROM admin_users WHERE username = ?) ORDER BY id",
                (who,),
            )
        ]
    finally:
        conn.close()


# --- the browser -----------------------------------------------------------------------------


@pytest.fixture
def open_as(browser: Any, app: WatchApp) -> Iterator[Any]:
    """A page for a person, signed in, that reaches only this machine. Its context closes with
    the test."""
    contexts: list[Any] = []

    def open_page(who: str, width: str) -> Any:
        context = capture.new_context(
            browser, app.site, viewport=width, token=app.token(who), reduced=True
        )
        contexts.append(context)
        if who == "amy":
            context.credentials.install()
            context.credentials.create(RP_ID, **passkey("iPhone"))
        context.route(re.compile(r"^(?!http://(127\.0\.0\.1|localhost):)"), lambda r: r.abort())
        page = context.new_page()
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        return page

    yield open_page
    for context in contexts:
        context.close()


def _sideways(page: Any, width: str) -> bool:
    return bool(page.evaluate("() => document.documentElement.scrollWidth") > int(width))


def _tab(page: Any) -> str:
    """The key that moves on to the next control: Safari on a Mac skips buttons with plain Tab."""
    on_mac_safari = sys.platform == "darwin" and page.context.browser.browser_type.name == "webkit"
    return "Alt+Tab" if on_mac_safari else "Tab"


def _shot(page: Any, name: str, width: str) -> None:
    if not SHOTS or page.context.browser.browser_type.name != "chromium":
        return
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(Path(SHOTS) / f"{name}-{width}.png"))


def _begin(page: Any, app: WatchApp, state: str = "st 1&x") -> str:
    """Claude sends the person to the app, as it does for a new connection; Claude's client id."""
    client_id = _client(app, _callback(app))
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": _callback(app),
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    page.goto(f"{app.site}/oauth/authorize?{query}")
    page.wait_for_url(re.compile(r"/oauth/consent\?req="))
    page.locator("form.oauth-actions").wait_for()
    return client_id


def _back_at_claude(page: Any) -> dict[str, list[str]]:
    page.wait_for_url(re.compile(r"/callback\?"))
    return parse_qs(urlsplit(page.url).query)


# --- consent ---------------------------------------------------------------------------------


def test_an_admin_sees_what_claude_can_do_and_allow_hands_back_a_code_that_connects(
    open_as: Any, app: WatchApp, width: str, browser: Any
) -> None:
    _open_window(app, "amy")
    page = open_as("amy", width)
    client_id = _begin(page, app)
    body = page.locator(".login-body")
    assert "Claude will act as amy" in body.inner_text()
    assert "Admin" in body.inner_text()
    assert body.locator(".oauth-ask li:not(.no)", has_text="Delete or cancel").count() == 1
    assert not _sideways(page, width)
    _shot(page, "approve-admin", width)

    # Allow and Deny are reached with the keyboard alone, in that order, and Enter allows.
    for _ in range(15):
        page.keyboard.press(_tab(page))
        if page.evaluate("() => document.activeElement.id") == "allow-passkey":
            break
    else:
        pytest.fail("Tab never reached Allow")
    page.keyboard.press(_tab(page))
    assert page.evaluate("() => document.activeElement.value") == "deny"
    page.keyboard.press("Shift+" + _tab(page))
    page.keyboard.press("Enter")

    query = _back_at_claude(page)
    assert query.get("state") == ["st 1&x"] and "error" not in query, page.url
    # Claude's own call carries nobody's cookie.
    claude = browser.new_context()
    try:
        redeemed = claude.request.post(
            f"{app.site}/oauth/token",
            form={
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "client_id": client_id,
                "redirect_uri": _callback(app),
                "code_verifier": VERIFIER,
            },
        )
        assert redeemed.status == 200 and redeemed.json()["access_token"]
    finally:
        claude.close()
    assert _connections_of(app, "amy") == ["App on this computer (Claude)"]
    assert page.errors == []


def test_a_viewer_is_told_they_can_never_delete_and_allow_connects_them(
    open_as: Any, app: WatchApp, width: str
) -> None:
    _open_window(app, "bob")
    page = open_as("bob", width)
    _begin(page, app)
    body = page.locator(".login-body")
    text = body.inner_text()
    assert "Claude will act as bob" in text and "Viewer" in text
    assert "Can’t delete or cancel — Viewers never can" in text
    assert "Delete or cancel only after" not in text
    assert not _sideways(page, width)
    _shot(page, "approve-viewer", width)

    page.get_by_label("Your password").fill(PASSWORDS["bob"])
    page.get_by_role("button", name="Allow", exact=True).click()
    query = _back_at_claude(page)
    assert query["code"] and query["state"] == ["st 1&x"]
    assert page.errors == []


def test_deny_sends_the_person_back_with_access_denied_and_no_code(
    open_as: Any, app: WatchApp, width: str
) -> None:
    _open_window(app, "amy")
    page = open_as("amy", width)
    _begin(page, app)
    page.click("button[value=deny]")
    query = _back_at_claude(page)
    assert query == {"error": ["access_denied"], "state": ["st 1&x"]}
    assert _connections_of(app, "amy") == []
    assert page.errors == []


def test_a_link_that_has_expired_says_so_and_goes_nowhere(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("amy", width)
    answer = page.goto(f"{app.site}/oauth/consent?req=not-a-live-request")
    assert answer.status == 410
    assert "This link has expired" in page.locator("h1").inner_text()
    assert page.locator("form").count() == 0
    assert not _sideways(page, width)
    _shot(page, "expired", width)


def test_a_signed_out_visitor_is_sent_to_sign_in_before_consent(
    browser: Any, app: WatchApp, width: str
) -> None:
    context = capture.new_context(browser, app.site, viewport=width)
    try:
        page = context.new_page()
        page.goto(f"{app.site}/oauth/consent?req=whatever")
        assert urlsplit(page.url).path == "/login"
    finally:
        context.close()


# --- Profile: connected apps -----------------------------------------------------------------


def _open_profile(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.site}/")
    capture.settle(page)
    page.click(".profile-btn")
    page.locator('.you-view[data-view="profile"].is-on').wait_for(state="visible")


def _revoke_buttons(page: Any) -> Any:
    rows = page.locator("#account-apps-list")
    return rows.get_by_role("button", name=re.compile("^Revoke: "))


def _say_yes_to_revoking(page: Any, name: str) -> None:
    question = page.get_by_role("dialog", name=f"Revoke {name}?")
    capture.wait_for_keyboard(question)
    question.get_by_role("button", name="Revoke", exact=True).press("Enter")


def _connected_rows(page: Any) -> Any:
    """The connections' rows, without the one that connects a Claude."""
    return page.locator("#account-apps-list .yo-row:not([data-claude-row])")


def test_two_connected_apps_are_listed_and_each_is_revoked_with_only_the_connect_row_left(
    open_as: Any, app: WatchApp, width: str
) -> None:
    _connect(app, "amy", WEB)
    _connect(app, "amy", IPHONE)
    # bob's own are the only ones bob sees; amy's must not show him, nor his her.
    _connect(app, "bob", {**WEB, "name": "Claude on bob's laptop"})
    page = open_as("amy", width)
    _open_profile(page, app)
    section = page.locator("#account-apps")
    section.wait_for(state="visible")
    rows = _connected_rows(page)
    rows.nth(1).wait_for()
    assert rows.count() == 2
    names = [r.locator(".yo-row__label").inner_text().replace("\xa0", " ") for r in rows.all()]
    assert names[0].startswith("Claude on iPhone") and "Last used today" in names[0]
    assert names[1].startswith("Claude on the web") and "Connected 2 Dec" in names[1]
    assert "bob's laptop" not in section.inner_text()
    assert not _sideways(page, width)
    section.scroll_into_view_if_needed()
    _shot(page, "apps-two", width)

    # The Revoke buttons are reached by Tab, and each is named for its app.
    for _ in range(120):
        page.keyboard.press(_tab(page))
        if page.evaluate("() => document.activeElement.getAttribute('aria-label')") == (
            "Revoke: Claude on iPhone"
        ):
            break
    else:
        pytest.fail("Tab never reached the Revoke button of Claude on iPhone")
    page.keyboard.press("Enter")
    # Asked first: nothing is cut off until the answer.
    expect(page.get_by_role("dialog", name="Revoke Claude on iPhone?")).to_be_visible()
    assert len(_connections_of(app, "amy")) == 2
    _say_yes_to_revoking(page, "Claude on iPhone")
    expect(rows).to_have_count(1)
    assert _connections_of(app, "amy") == ["Claude on the web"]
    assert _connections_of(app, "bob") == ["Claude on bob's laptop"]

    # The row has only just come up there: a person's next press is later.
    page.wait_for_timeout(450)
    _revoke_buttons(page).first.click()
    _say_yes_to_revoking(page, "Claude on the web")
    expect(rows).to_have_count(0)
    assert page.locator("#account-row-claude").is_visible()
    assert _connections_of(app, "amy") == []
    assert not _sideways(page, width)
    section.scroll_into_view_if_needed()
    _shot(page, "apps-empty", width)
    assert page.errors == []


def test_a_person_with_no_connection_is_offered_to_connect_one(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("bob", width)
    _open_profile(page, app)
    page.locator("#account-row-claude").wait_for(state="visible")
    assert _revoke_buttons(page).count() == 0


def test_without_an_https_address_profile_says_one_is_needed_in_place_of_connecting(
    open_as: Any, app: WatchApp, width: str
) -> None:
    _set_base_url(app, "http://mm.example.test")
    page = open_as("amy", width)
    _open_profile(page, app)
    apps = page.locator("#account-apps")
    expect(apps).to_contain_text("mediaman needs a web address first.")
    assert page.locator("#account-row-claude").count() == 0
