"""The pages where a person lets Claude in, in real browsers, at a phone's and a laptop's width:
the consent page (Allow and Deny hand the person back to Claude's own address), the password
check that lets Claude delete more, and Profile's list of connected apps.

Claude's callback is this app's own address by the name localhost, a second origin as Claude's is,
so nothing leaves the machine. Set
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
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from tests.e2e.watch import capture, library
from tests.e2e.watch.app import WatchApp, running

pytestmark = pytest.mark.e2e

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
HTTPS_BASE = "https://mm.example.test"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
PASSWORD = "Maple-Harbour-lights-2026"
PEOPLE = {"sam": "admin", "jo": "viewer"}
TEMPLATES = Path(__file__).parents[2] / "src" / "mediaman" / "web" / "templates"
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
    """The stand-in app with sam, an admin, and jo, a viewer, and the Claude connection on."""
    with running(tmp_path_factory.mktemp("oauth")) as started:
        conn = _db(started)
        for name, role in PEOPLE.items():
            create_user(conn, name, PASSWORD, enforce_policy=False, role=role)
            started.people[name] = {"role": role, "password": PASSWORD}
            started.people[name]["token"] = create_session(conn, name)
        conn.commit()
        conn.close()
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
def _clean(app: WatchApp, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test starts with the feature on and no client, code or connection; what this process
    writes is dated by the app's own clock, which runs from a fixed day."""
    monkeypatch.setattr(store, "now_utc", lambda: datetime.fromisoformat(library.NOW))
    _set_base_url(app, HTTPS_BASE)
    yield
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
    return f"http://localhost:{urlsplit(app.url).port}/callback"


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

    def open_page(who: str, width: str, *, user_agent: str | None = None) -> Any:
        context = capture.new_context(
            browser, app.url, viewport=width, token=app.people[who]["token"], reduced=True
        )
        contexts.append(context)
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
    page.goto(f"{app.url}/oauth/authorize?{query}")
    page.wait_for_url(re.compile(r"/oauth/consent\?req="))
    page.locator("form.oauth-actions").wait_for()
    return client_id


def _back_at_claude(page: Any) -> dict[str, list[str]]:
    page.wait_for_url(re.compile(r"/callback\?"))
    return parse_qs(urlsplit(page.url).query)


# --- consent ---------------------------------------------------------------------------------


def test_an_admin_sees_what_claude_can_do_and_allow_hands_back_a_code_that_connects(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("sam", width)
    client_id = _begin(page, app)
    body = page.locator(".login-body")
    assert "Signed in as sam · Admin" in body.inner_text()
    assert body.locator(".oauth-ask li:not(.no)", has_text="Delete or cancel").count() == 1
    assert not _sideways(page, width)
    _shot(page, "approve-admin", width)

    # Allow and Deny are reached with the keyboard alone, in that order, and Enter allows.
    for _ in range(15):
        page.keyboard.press(_tab(page))
        if page.evaluate("() => document.activeElement.textContent.trim()") == "Allow":
            break
    else:
        pytest.fail("Tab never reached Allow")
    page.keyboard.press(_tab(page))
    assert page.evaluate("() => document.activeElement.textContent.trim()") == "Deny"
    page.keyboard.press("Shift+" + _tab(page))
    page.keyboard.press("Enter")

    query = _back_at_claude(page)
    assert query.get("state") == ["st 1&x"] and "error" not in query, page.url
    redeemed = page.context.request.post(
        f"{app.url}/oauth/token",
        form={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "client_id": client_id,
            "redirect_uri": _callback(app),
            "code_verifier": VERIFIER,
        },
    )
    assert redeemed.status == 200 and redeemed.json()["access_token"]
    assert _connections_of(app, "sam") == ["Claude on the web"]
    assert page.errors == []


def test_a_viewer_is_told_they_can_never_delete_and_allow_connects_them(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("jo", width)
    _begin(page, app)
    body = page.locator(".login-body")
    text = body.inner_text()
    assert "Signed in as jo · Viewer" in text
    assert "Can't delete or cancel — Viewers never can" in text
    assert "Delete or cancel only after" not in text
    assert not _sideways(page, width)
    _shot(page, "approve-viewer", width)

    page.click("button[value=allow]")
    query = _back_at_claude(page)
    assert query["code"] and query["state"] == ["st 1&x"]
    assert page.errors == []


def test_deny_sends_the_person_back_with_access_denied_and_no_code(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("sam", width)
    _begin(page, app)
    page.click("button[value=deny]")
    query = _back_at_claude(page)
    assert query == {"error": ["access_denied"], "state": ["st 1&x"]}
    assert _connections_of(app, "sam") == []
    assert page.errors == []


def test_a_link_that_has_expired_says_so_and_goes_nowhere(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("sam", width)
    answer = page.goto(f"{app.url}/oauth/consent?req=not-a-live-request")
    assert answer.status == 410
    assert "This link has expired" in page.locator("h1").inner_text()
    assert page.locator("form").count() == 0
    assert not _sideways(page, width)
    _shot(page, "expired", width)


def test_a_signed_out_visitor_is_sent_to_sign_in_before_consent(
    browser: Any, app: WatchApp, width: str
) -> None:
    context = capture.new_context(browser, app.url, viewport=width)
    try:
        page = context.new_page()
        page.goto(f"{app.url}/oauth/consent?req=whatever")
        assert urlsplit(page.url).path == "/login"
    finally:
        context.close()


# --- the states with no page of Claude's to go back to -----------------------------------------


def _preview(page: Any, app: WatchApp, state: str) -> None:
    """The page for *state* as the app's own template draws it, with the app's styles."""
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/oauth/done",
            "headers": [],
            "query_string": b"",
            "app": SimpleNamespace(state=SimpleNamespace()),
        }
    )
    templates = Jinja2Templates(directory=str(TEMPLATES))
    html = bytes(templates.TemplateResponse(request, "oauth_done.html", {"state": state}).body)
    page.context.route(
        f"{app.url}/__preview/{state}",
        lambda route: route.fulfill(status=200, content_type="text/html", body=html),
    )
    page.goto(f"{app.url}/__preview/{state}")
    page.wait_for_load_state("networkidle")


@pytest.mark.parametrize(
    ("state", "heading", "link"),
    [("connected", "Claude is connected", True), ("denied", "Nothing was shared", False)],
)
def test_the_connected_and_denied_pages_draw_whole_with_no_sideways_scroll(
    open_as: Any, app: WatchApp, width: str, state: str, heading: str, link: bool
) -> None:
    page = open_as("sam", width)
    _preview(page, app, state)
    assert page.locator("h1").inner_text().strip() == heading
    assert (page.get_by_role("link", name="See connected apps").count() == 1) is link
    assert not _sideways(page, width)
    _shot(page, state, width)
    assert page.errors == []


# --- reauth ----------------------------------------------------------------------------------


def _reauth(open_as: Any, app: WatchApp, width: str) -> tuple[Any, str]:
    public_id = _connect(app, "sam", WEB)
    page = open_as("sam", width)
    page.goto(f"{app.url}/oauth/reauth?{urlencode({'c': public_id})}")
    return page, public_id


def _reauth_until(app: WatchApp, public_id: str) -> str | None:
    conn = _db(app)
    try:
        row = conn.execute(
            "SELECT reauth_until FROM mcp_connections WHERE public_id = ?", (public_id,)
        ).fetchone()
        return None if row is None else row["reauth_until"]
    finally:
        conn.close()


def test_a_wrong_password_is_refused_and_claude_gets_no_more_time(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page, public_id = _reauth(open_as, app, width)
    assert not _sideways(page, width)
    _shot(page, "reauth", width)
    page.fill("#password", "not-the-password")
    page.keyboard.press("Enter")
    refused = page.locator("#reauth-refused")
    refused.wait_for()
    assert "incorrect" in refused.inner_text()
    assert page.locator("#password").get_attribute("aria-invalid") == "true"
    assert _reauth_until(app, public_id) is None
    assert not _sideways(page, width)
    _shot(page, "reauth-error", width)


def test_the_right_password_grants_more_time_and_shows_the_done_state(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page, public_id = _reauth(open_as, app, width)
    page.fill("#password", PASSWORD)
    page.click("button[type=submit]")
    page.get_by_text("Claude can carry on.").wait_for()
    assert _reauth_until(app, public_id) is not None
    assert page.locator("form").count() == 0
    assert not _sideways(page, width)
    _shot(page, "reauthed", width)


def test_another_persons_connection_has_no_reauth_page(
    open_as: Any, app: WatchApp, width: str
) -> None:
    public_id = _connect(app, "sam", WEB)
    page = open_as("jo", width)
    assert page.goto(f"{app.url}/oauth/reauth?{urlencode({'c': public_id})}").status == 404


# --- Profile: connected apps -----------------------------------------------------------------


def _open_profile(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".profile-btn")
    page.locator('.you-view[data-view="profile"].is-on').wait_for(state="visible")


def _revoke_buttons(page: Any) -> Any:
    return page.locator("#account-apps-list .btn--danger")


def test_two_connected_apps_are_listed_and_each_is_revoked_with_the_list_ending_empty(
    open_as: Any, app: WatchApp, width: str
) -> None:
    _connect(app, "sam", WEB)
    _connect(app, "sam", IPHONE)
    # jo's own are the only ones jo sees; sam's must not show.
    _connect(app, "jo", {**WEB, "name": "Claude on jo's laptop"})
    page = open_as("sam", width)
    _open_profile(page, app)
    section = page.locator("#account-apps")
    section.wait_for(state="visible")
    rows = page.locator("#account-apps-list .yo-row")
    assert rows.count() == 2
    names = [r.locator(".yo-row__label").inner_text().replace("\xa0", " ") for r in rows.all()]
    assert names[0].startswith("Claude on the web") and "Connected 2 Dec" in names[0]
    assert names[1].startswith("Claude on iPhone") and "Last used today" in names[1]
    assert "jo's laptop" not in section.inner_text()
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
    page.wait_for_function(
        "() => document.querySelectorAll('#account-apps-list .yo-row').length === 1"
    )
    assert _connections_of(app, "sam") == ["Claude on the web"]
    assert _connections_of(app, "jo") == ["Claude on jo's laptop"]

    _revoke_buttons(page).first.click()
    empty = page.locator(".yo-apps__empty")
    empty.wait_for(state="visible")
    assert "Nothing connected" in empty.inner_text()
    assert _connections_of(app, "sam") == []
    assert not _sideways(page, width)
    section.scroll_into_view_if_needed()
    _shot(page, "apps-empty", width)
    assert page.errors == []


def test_a_person_with_no_connection_sees_the_empty_note(
    open_as: Any, app: WatchApp, width: str
) -> None:
    page = open_as("jo", width)
    _open_profile(page, app)
    page.locator(".yo-apps__empty").wait_for(state="visible")
    assert _revoke_buttons(page).count() == 0


def test_connected_apps_stay_hidden_when_the_address_is_not_https(
    open_as: Any, app: WatchApp, width: str
) -> None:
    _connect(app, "sam", WEB)
    _set_base_url(app, "http://mm.example.test")
    page = open_as("sam", width)
    with page.expect_response(lambda r: r.url.endswith("/api/account/connections")) as asked:
        _open_profile(page, app)
    assert asked.value.status == 404
    capture.settle(page)
    assert page.locator("#account-apps").is_hidden()
    assert page.locator("#account-apps").count() == 1
