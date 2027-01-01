"""Signing in with passkeys and codes, confirming it is you and connecting a Claude, gone
through as a person goes through them, in Chromium and WebKit.

Each browser has a virtual authenticator, empty or holding one of the state's passkeys. The
offer a browser makes in the username field is switched off: the virtual one takes it up by
itself as the sign-in page opens.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from playwright.sync_api import expect

from mediaman.domain.auth.second_step import totp_code
from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp, running
from tests.e2e.watch.states_sign_in import AMY_CODES, PASSWORDS, RP_ID, passkey

pytestmark = pytest.mark.e2e

_NO_OFFER = """if (window.PublicKeyCredential)
  PublicKeyCredential.isConditionalMediationAvailable = () => Promise.resolve(false);"""
# The device's sheet, asked for with no press: refused at once the first time only.
_REFUSE_ONCE = """() => {
  const real = navigator.credentials.get.bind(navigator.credentials);
  let once = true;
  navigator.credentials.get = (options) => {
    if (!once) return real(options);
    once = false;
    return Promise.reject(new DOMException('refused', 'NotAllowedError'));
  };
}"""


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[WatchApp]:
    with running(tmp_path_factory.mktemp("passkeys"), "sign_in_passkeys") as started:
        yield started
        assert started.escaped() == []


@pytest.fixture
def opened(browser: Any, app: WatchApp) -> Iterator[Callable[..., Any]]:
    """A new browser on the app, signed out: a page of it, its authenticator holding *keys*."""
    pages: list[Any] = []
    errors: list[str] = []

    def open_page(*keys: str, state: str | None = None) -> Any:
        if state:
            app.state(state)
        context = capture.new_context(browser, app.site, reduced=True)
        context.credentials.install()
        for name in keys:
            context.credentials.create(RP_ID, **passkey(name))
        context.add_init_script(_NO_OFFER)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        pages.append(page)
        return page

    yield open_page
    for page in pages:
        capture.close(page)
    assert errors == []


def _password(page: Any, app: WatchApp, who: str) -> None:
    page.goto(f"{app.site}/login")
    page.get_by_label("Username").fill(who)
    page.get_by_label("Password", exact=True).fill(PASSWORDS[who])
    page.get_by_role("button", name="Sign in", exact=True).click()


def _by_passkey(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.site}/login")
    page.get_by_role("button", name="Sign in with a passkey").click()
    _home(page, app)


def _home(page: Any, app: WatchApp) -> None:
    page.wait_for_url(f"{app.site}/")
    page.locator(".profile-btn").wait_for()


def _heading(page: Any, name: str) -> None:
    page.get_by_role("heading", name=name).wait_for()


def _sign_out(page: Any) -> None:
    page.locator(".profile-btn").click()
    page.get_by_role("button", name="Sign out", exact=True).click()
    asked = page.get_by_role("alertdialog").or_(page.get_by_role("dialog", name="Sign out?"))
    asked.get_by_role("button", name="Sign out", exact=True).click()
    page.wait_for_url(re.compile(r"/login"))


def _make_passkey(page: Any) -> None:
    page.get_by_role("button", name="Make a passkey").click()


def _codes_shown(page: Any) -> list[str]:
    """The eight codes of the list on show, once they have landed."""
    page.wait_for_function(
        "() => [...document.querySelectorAll('.pk-codes li')].filter("
        "li => li.offsetParent && /^\\S{4}-\\S{4}$/.test(li.textContent)).length === 8"
    )
    return [li.inner_text() for li in page.locator(".pk-codes li:visible").all()]


def _save_codes(page: Any) -> list[str]:
    _heading(page, "Save your recovery codes")
    codes = _codes_shown(page)
    page.get_by_label("I’ve saved them somewhere safe").check()
    page.get_by_role("button", name="Continue").click()
    return codes


def _recovery(page: Any, code: str) -> None:
    page.get_by_role("button", name="Use a recovery code").click()
    page.get_by_label("Recovery code").fill(code)
    page.get_by_role("button", name="Sign in", exact=True).click()


def _count(app: WatchApp, sql: str) -> int:
    conn = sqlite3.connect(app.data / "mediaman.db", timeout=30)
    try:
        return int(conn.execute(sql).fetchone()[0])
    finally:
        conn.close()


def _touches(page: Any) -> list[str]:
    """Each passkey answer the page sends to confirm it is its owner, as it goes."""
    sent: list[str] = []
    page.on(
        "request",
        lambda r: r.url.endswith("/api/auth/touch") and sent.append(r.url),
    )
    return sent


# --- an admin's passkey ----------------------------------------------------------------------


def test_an_admin_makes_a_passkey_and_saves_codes_and_a_password_alone_then_stops_short(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_first")
    _password(page, app, "amy")
    _heading(page, "Make your passkey")
    _make_passkey(page)
    _save_codes(page)
    _heading(page, "Add a second passkey")
    page.get_by_role("button", name="Not now, open mediaman").click()
    _home(page, app)

    _sign_out(page)
    _password(page, app, "amy")
    page.get_by_text("Admins sign in with a passkey, not a password alone.").wait_for()
    page.goto(f"{app.site}/")
    page.wait_for_url(re.compile(r"/login"))
    _by_passkey(page, app)


def test_the_codes_stay_in_view_on_a_phone_once_the_passkey_is_made(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_first")
    page.set_viewport_size({"width": 390, "height": 844})
    _password(page, app, "amy")
    _make_passkey(page)
    _codes_shown(page)

    # The glow is wider than the page, so anything that scrolls to show something could move it.
    moved = page.locator(".login-page").evaluate(
        "el => { el.scrollLeft = 100; return el.scrollLeft }"
    )
    assert moved == 0
    assert page.locator(".login-card").bounding_box()["x"] >= 0


def test_an_admin_who_stops_halfway_gets_no_further_than_the_passkey_page(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_first")
    _password(page, app, "amy")
    _heading(page, "Make your passkey")

    page.goto(f"{app.site}/?all=library")
    _heading(page, "Make your passkey")
    assert urlsplit(page.url).path == "/make-passkey"

    page.get_by_role("link", name="Sign out").click()
    page.wait_for_url(re.compile(r"/login"))
    page.goto(f"{app.site}/")
    page.wait_for_url(re.compile(r"/login"))


def test_an_admin_who_left_before_saving_the_codes_is_shown_the_same_ones_again(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_first")
    _password(page, app, "amy")
    _make_passkey(page)
    _heading(page, "Save your recovery codes")
    first = _codes_shown(page)
    page.reload()
    assert _codes_shown(page) == first
    page.get_by_role("link", name="Sign out").click()
    page.wait_for_url(re.compile(r"/login"))

    _password(page, app, "amy")
    page.get_by_role("button", name="Sign in with a passkey").click()
    assert _save_codes(page) == first
    _heading(page, "Add a second passkey")
    page.get_by_role("button", name="Not now, open mediaman").click()
    _home(page, app)


def test_an_admin_without_their_passkeys_gets_in_with_a_recovery_code_that_works_once(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_passkeys")
    _password(page, app, "amy")
    _recovery(page, AMY_CODES[0])
    _heading(page, "Make a new passkey")
    _make_passkey(page)
    _home(page, app)
    page.get_by_role("button", name="Open Security").wait_for()

    _sign_out(page)
    _password(page, app, "amy")
    _recovery(page, AMY_CODES[0])
    page.get_by_text("That code isn’t right, or it has been used.").wait_for()


def test_a_viewer_made_an_admin_while_signed_in_signs_in_again_and_makes_a_passkey(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    bob = opened(state="sign_in_passkeys")
    _password(bob, app, "bob")
    _home(bob, app)

    amy = opened("iPhone")
    _by_passkey(amy, app)
    _bobs_page(amy, app)
    amy.get_by_label("Role of bob").select_option("admin")
    with amy.expect_response(lambda r: r.url.endswith("/role")) as changed:
        amy.get_by_role("button", name="Make admin").click()
    assert changed.value.status == 200

    bob.reload()
    bob.wait_for_url(re.compile(r"/login"))
    _password(bob, app, "bob")
    _heading(bob, "Make your passkey")


# --- confirm it's you ------------------------------------------------------------------------


def _bobs_page(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.site}/?you=settings/users")
    page.locator("#you .you-view.is-on a", has_text="bob").click()


def _ask_to_delete_bob(page: Any, app: WatchApp) -> None:
    _bobs_page(page, app)
    page.get_by_role("button", name="Remove bob").click()
    page.get_by_role("button", name="Remove", exact=True).click()


def _change_a_setting(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.site}/?you=settings/users")
    box = page.get_by_label("Keep me signed in")
    # Drawn before the saved value has come. Both browsers share one app, and picking the value
    # already saved leaves nothing to save.
    page.wait_for_load_state("networkidle")
    with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith("/api/settings") and r.ok
    ):
        box.select_option("anywhere" if box.input_value() == "same_network" else "same_network")


def test_an_admin_touches_once_to_delete_a_person_and_is_not_asked_again_that_day(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened("iPhone", state="sign_in_passkeys")
    _by_passkey(page, app)
    app.later(25 * 60)
    touches = _touches(page)

    _ask_to_delete_bob(page, app)
    page.get_by_text("bob is removed").wait_for()
    assert len(touches) == 1

    _change_a_setting(page, app)
    assert len(touches) == 1

    app.later(25 * 60)
    with page.expect_response(lambda r: r.url.endswith("/api/auth/touch") and r.ok):
        _change_a_setting(page, app)
    assert len(touches) == 2


def test_a_touch_the_browser_wants_a_press_for_leaves_the_question_up_for_one(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened("iPhone", state="sign_in_passkeys")
    _by_passkey(page, app)
    app.later(25 * 60)
    _bobs_page(page, app)
    page.get_by_role("button", name="Remove bob").click()
    page.evaluate(_REFUSE_ONCE)
    page.get_by_role("button", name="Remove", exact=True).click()

    dialog = page.get_by_role("dialog", name="Confirm it’s you")
    dialog.wait_for()
    assert "Not confirmed" not in dialog.inner_text()
    dialog.get_by_role("button", name="Use passkey").click()
    page.get_by_text("bob is removed").wait_for()


def test_minutes_after_a_touch_an_account_or_the_web_address_asks_again_and_goes_on(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened("iPhone", state="sign_in_passkeys")
    _by_passkey(page, app)
    app.later(6)
    touches = _touches(page)

    _change_a_setting(page, app)
    assert touches == []

    _ask_to_delete_bob(page, app)
    page.get_by_text("bob is removed").wait_for()
    assert len(touches) == 1

    app.later(6)
    page.goto(f"{app.site}/?you=settings/connections")
    address = page.get_by_label("Web address", exact=True)
    # What is typed before the saved address has come would be written over by it.
    page.wait_for_load_state("networkidle")
    address.fill(f"{app.site}/")
    with page.expect_response(
        lambda r: r.request.method == "PUT" and r.url.endswith("/api/settings") and r.ok
    ):
        address.press("Enter")
    assert len(touches) == 2

    app.later(6)
    page.goto(f"{app.site}/?you=profile/security")
    page.get_by_role("button", name="Remove: Mac").click()
    page.get_by_role("button", name="Remove", exact=True).click()
    page.get_by_text("Removed the passkey on Mac.").wait_for()
    assert len(touches) == 3


def test_a_second_passkey_asked_for_minutes_later_is_confirmed_on_the_same_page(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_first")
    _password(page, app, "amy")
    _make_passkey(page)
    _save_codes(page)
    _heading(page, "Add a second passkey")
    app.later(6)
    touches = _touches(page)

    # The sheet for the new one follows only once the server has been told it is them.
    with page.expect_response(lambda r: r.url.endswith("/api/account/passkeys/options") and r.ok):
        page.get_by_role("button", name="Add another passkey").click()
    assert len(touches) == 1


@pytest.mark.usefixtures("plays_films")
def test_playing_a_film_asks_an_admin_for_nothing(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened("iPhone", state="sign_in_passkeys")
    _by_passkey(page, app)
    app.later(25 * 60)
    asked: list[str] = []
    page.on("request", lambda r: "/api/auth/" in r.url and asked.append(r.url))

    page.goto(f"{app.site}/")
    page.get_by_role("link", name=re.compile(r"^(Play|Resume)")).first.click()
    page.wait_for_url(re.compile(r"/watch/play/"))
    page.wait_for_function(
        "() => { const v = document.querySelector('.player-video');"
        " return !!v && (!v.paused || !document.querySelector('.player-start').hidden); }"
    )
    assert asked == []
    assert page.get_by_role("dialog", name="Confirm it’s you").count() == 0


# --- connecting a Claude ---------------------------------------------------------------------


def _authorise_address(claude: Any, app: WatchApp) -> tuple[str, str, str]:
    """Claude registers and builds the address it sends a person to: it, the client's id and the
    verifier of the code it will ask to redeem."""
    callback = f"{app.url}/callback"  # another origin, as Claude's is
    registered = claude.post(
        f"{app.site}/oauth/register",
        data={"redirect_uris": [callback], "client_name": "Claude"},
    )
    assert registered.ok, registered.text()
    client_id = registered.json()["client_id"]
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": callback,
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "state": "e2e",
        }
    )
    return f"{app.site}/oauth/authorize?{query}", client_id, verifier


def test_a_claude_started_in_profile_is_allowed_once_with_the_passkey_and_an_email_follows(
    opened: Callable[..., Any], app: WatchApp, browser: Any
) -> None:
    page = opened("iPhone", state="sign_in_passkeys")
    _by_passkey(page, app)
    claudes = "SELECT COUNT(*) FROM mcp_connections"
    before = _count(app, claudes)
    mail = app.data / "mail.jsonl"
    mail.unlink(missing_ok=True)

    page.locator(".profile-btn").click()
    page.get_by_role("button", name=re.compile("Connect (another )?Claude")).click()
    page.get_by_text("Ready for your Claude").wait_for()
    assert page.locator("#claude-address").inner_text() == f"{app.site}/mcp"

    # Claude's own calls carry nobody's cookie.
    claude = browser.new_context()
    try:
        address, client_id, verifier = _authorise_address(claude.request, app)
        page.goto(address)
        page.get_by_text("Claude will act as amy").wait_for()
        page.get_by_role("button", name="Allow with passkey").click()
        page.wait_for_url(re.compile(r"/callback\?"))
        answer = parse_qs(urlsplit(page.url).query)
        redeemed = claude.request.post(
            f"{app.site}/oauth/token",
            form={
                "grant_type": "authorization_code",
                "code": answer["code"][0],
                "client_id": client_id,
                "redirect_uri": f"{app.url}/callback",
                "code_verifier": verifier,
            },
        )
        assert redeemed.ok, redeemed.text()
        assert _count(app, claudes) == before + 1

        second, _, _ = _authorise_address(claude.request, app)
        page.goto(second)
        _heading(page, "Stopped. Nothing was connected.")
        assert _count(app, claudes) == before + 1
    finally:
        claude.close()

    # The mail goes from a thread of its own.
    page.wait_for_timeout(100)
    for _ in range(100):
        if mail.exists() and "Claude was connected" in mail.read_text():
            break
        page.wait_for_timeout(100)
    sent = [json.loads(line) for line in mail.read_text().splitlines()]
    assert [m["to"] for m in sent if "Claude was connected" in m["subject"]] == ["amy@example.com"]


def test_a_link_somebody_sends_connects_no_claude(
    opened: Callable[..., Any], app: WatchApp, browser: Any
) -> None:
    page = opened(state="sign_in_passkeys")
    _password(page, app, "bob")
    _home(page, app)
    before = _count(app, "SELECT COUNT(*) FROM mcp_connections")
    claude = browser.new_context()
    try:
        address, _, _ = _authorise_address(claude.request, app)
    finally:
        claude.close()

    page.goto(address)

    _heading(page, "Stopped. Nothing was connected.")
    link = page.get_by_role("link", name="Profile → Connect Claude")
    link.wait_for()
    assert page.get_by_role("button", name=re.compile("Allow")).count() == 0
    assert _count(app, "SELECT COUNT(*) FROM mcp_connections") == before

    # A phone's height, at which the row is below the fold.
    page.set_viewport_size({"width": 390, "height": 600})
    link.click()
    expect(page.locator("#account-row-claude")).to_be_in_viewport()


# --- a viewer's two-step ---------------------------------------------------------------------


def _six_digits(app: WatchApp, key: str) -> str:
    return totp_code(base64.b32decode(key), int(app.later().timestamp()) // 30)


def test_a_viewer_turns_on_two_step_and_a_code_or_a_recovery_code_once_follows_the_password(
    opened: Callable[..., Any], app: WatchApp
) -> None:
    page = opened(state="sign_in_passkeys")
    _password(page, app, "bob")
    _home(page, app)

    page.locator(".profile-btn").click()
    page.get_by_role("button", name="Security").click()
    app.later(6)  # past the minutes a password just typed counts for
    page.get_by_role("switch", name="Authenticator app").click()
    dialog = page.get_by_role("dialog", name="Confirm it’s you")
    dialog.get_by_label("Your password").fill(PASSWORDS["bob"])
    dialog.get_by_role("button", name="Confirm").click()
    shown = page.locator("#sec-key")
    expect(shown).not_to_be_empty()
    key = shown.inner_text().replace(" ", "")
    page.get_by_label("The six digits").fill(_six_digits(app, key))
    codes = _codes_shown(page)
    page.get_by_role("button", name="I’ve saved them").click()
    page.get_by_text("On. Asks for a code after your password.").wait_for()

    page.goto(f"{app.site}/")
    _sign_out(page)
    # The code that turned it on does not work again, so the next one is waited for.
    app.later(1)
    _password(page, app, "bob")
    page.get_by_text("Six digits from your authenticator app").wait_for()
    page.get_by_label("The six digits").fill(_six_digits(app, key))
    _home(page, app)

    _sign_out(page)
    _password(page, app, "bob")
    _recovery(page, codes[0])
    _home(page, app)

    _sign_out(page)
    _password(page, app, "bob")
    _recovery(page, codes[0])
    page.get_by_text("That code isn’t right, or it has been used.").wait_for()
