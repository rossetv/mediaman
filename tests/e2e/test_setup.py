"""First-time setup in Chromium and WebKit, against the stand-in app (tests/e2e/watch): an
install with no account is set up from the code in its log to the app, the refusal screens
show, an unfinished setup resumes where it stopped, and Sign in with Plex finds a server or says
why it could not. plex.tv, Radarr, Sonarr and NZBGet are the stand-in's fakes."""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest

from mediaman.web.cookies import PLAIN_SESSION_COOKIE
from tests.e2e.watch import states
from tests.e2e.watch.app import WatchApp, running

pytestmark = pytest.mark.e2e

CODE = f"{states.SETUP_CODE[:4]}-{states.SETUP_CODE[4:]}"
PASSWORD = "Quiet-Engines-at-dawn-2026"
PLEX_TOKEN = "plex-tv-e2e"
STEP = "form.su-step:not([hidden])"


def _open(browser, tmp_path, state: str) -> Iterator[tuple[WatchApp, object]]:
    with running(tmp_path, state) as app:
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        # Plex's own page opens in a new tab; this machine does not reach it.
        context.route(re.compile(r"^(?!http://127\.0\.0\.1)"), lambda route: route.abort())
        page = context.new_page()
        yield app, page
        context.close()
        assert app.escaped() == []


@pytest.fixture
def fresh(browser, tmp_path) -> Iterator[tuple[WatchApp, object]]:
    yield from _open(browser, tmp_path, "fresh")


def _step(page) -> str:
    return page.locator(STEP).get_attribute("data-step")


def _at(page, step: str) -> None:
    page.wait_for_selector(f'{STEP}[data-step="{step}"]')


def _create_account(page, app: WatchApp) -> None:
    page.goto(f"{app.url}/setup")
    page.fill("#su-code", CODE)
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "account")
    page.fill("#su-user", "amy")
    page.fill("#su-pass", PASSWORD)
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "plex")


def test_a_fresh_install_is_set_up_from_the_code_to_the_app(fresh) -> None:
    app, page = fresh
    # Nobody can sign in yet: the sign-in page sends the visitor to setup.
    page.goto(f"{app.url}/login")
    assert urlsplit(page.url).path == "/setup"

    _create_account(page, app)

    page.click("#plex-manual-toggle")
    page.fill("#plex_url", "http://plex.test:32400")
    page.fill("#plex_token", "plex-e2e")
    page.click('[data-svc="plex"] .su-check-btn')
    page.wait_for_selector('[data-svc="plex"] .su-res:not(:empty)')
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "libraries")
    page.wait_for_selector("#lib-pills button")
    page.click("#lib-pills button")
    page.click(f'{STEP} button[type="submit"]:not([disabled])')
    _at(page, "apps")

    page.click('[data-app="radarr"] .intg-fold')
    page.fill("#radarr_url", "http://radarr.test:7878")
    page.fill("#radarr_api_key", "radarr-e2e")
    page.click('[data-svc="radarr"] .su-check-btn')
    page.wait_for_selector('[data-svc="radarr"] .su-res:not(:empty)')
    assert page.locator('[data-svc="radarr"] .su-res').inner_text().strip() != ""
    page.click(f"{STEP} [data-skip]")
    _at(page, "email")
    page.click(f"{STEP} [data-skip]")
    _at(page, "address")
    page.click(f"{STEP} [data-skip]")
    _at(page, "done")

    # What was typed and kept is saved; the app that was checked and skipped is not.
    saved = page.request.get(f"{app.url}/api/settings").json()
    assert saved["plex_url"] == "http://plex.test:32400"
    assert not saved.get("radarr_url")
    with page.expect_navigation(url=f"{app.url}/"):
        page.click(f'{STEP} button[type="submit"]')
    assert urlsplit(page.url).path == "/"
    assert page.request.get(f"{app.url}/api/setup/state").json()["progress"]["finished"] is True


def test_a_too_short_username_is_tied_to_its_line_only_while_the_line_shows(fresh) -> None:
    app, page = fresh
    page.goto(f"{app.url}/setup")
    page.fill("#su-code", CODE)
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "account")
    page.fill("#su-user", "ab")
    page.click(f'{STEP} button[type="submit"]')
    user = page.locator("#su-user")
    assert user.get_attribute("aria-invalid") == "true"
    assert user.get_attribute("aria-describedby") == "acct-msg"
    assert page.locator("#acct-msg").get_attribute("role") == "alert"
    page.fill("#su-user", "abc")
    assert user.get_attribute("aria-invalid") is None
    assert user.get_attribute("aria-describedby") is None


def test_a_wrong_code_keeps_the_welcome_step_and_the_right_one_goes_on(fresh) -> None:
    app, page = fresh
    page.goto(f"{app.url}/setup")
    page.fill("#su-code", "AAAA-AAAA")
    page.click(f'{STEP} button[type="submit"]')
    page.wait_for_selector("#su-code-hint.is-bad")
    assert _step(page) == "welcome"
    page.fill("#su-code", CODE.lower())
    page.click(f'{STEP} button[type="submit"]')
    _at(page, "account")


@pytest.mark.parametrize(
    ("state", "title"),
    [("fresh_closed", "Setup has closed"), ("fresh_spent", "That code no longer works")],
)
def test_a_closed_or_spent_setup_says_so_and_takes_no_code(browser, tmp_path, state, title) -> None:
    with running(tmp_path, state) as app:
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{app.url}/setup")
        _at(page, "stop")
        assert page.locator("#su-stop-title").inner_text() == title
        assert page.locator("#su-code").is_hidden()
        assert page.locator("#su-copy").is_visible()
        # The right code is refused too, so nothing past the screen can be reached.
        answer = page.request.post(
            f"{app.url}/api/setup/code",
            data={"code": states.SETUP_CODE},
            headers={"Origin": app.url},
        )
        assert answer.status in (403, 409)
        context.close()


def test_reached_through_a_proxy_the_home_address_is_a_pattern_with_nothing_to_copy(fresh) -> None:
    app, page = fresh

    def away(route) -> None:
        state = route.fetch().json()
        route.fulfill(json={**state, "refused": "away"})

    page.route("**/api/setup/state", away)
    page.goto(f"{app.url}/setup")
    _at(page, "stop")
    pattern = page.locator("#su-stop-code-text").inner_text()
    assert pattern.startswith("http://<") and pattern.endswith(">")
    assert page.locator("#su-copy").is_hidden()


def test_sign_in_with_plex_finds_the_server_and_saves_it_without_the_token(fresh) -> None:
    app, page = fresh
    _create_account(page, app)
    page.click("#plex-signin")
    page.wait_for_selector("#plex-found:not([hidden])", timeout=20000)
    assert "Plex" in page.locator("#plex-found-name").inner_text()
    assert page.locator(f"{STEP} button[type=submit]").is_enabled()
    saved = page.request.get(f"{app.url}/api/settings").json()
    assert saved["plex_url"] == "http://plex.test:32400"
    # The token plex.tv gave stays on the server.
    assert PLEX_TOKEN not in page.content()
    assert PLEX_TOKEN not in page.request.get(f"{app.url}/api/settings").text()


def test_sign_in_with_plex_keeps_focus_on_the_step_it_is_at(fresh) -> None:
    app, page = fresh
    _create_account(page, app)
    page.click("#plex-signin")
    page.wait_for_function("document.activeElement && document.activeElement.id === 'plex-wait'")
    page.wait_for_selector("#plex-found:not([hidden])", timeout=20000)
    assert page.evaluate("document.activeElement.matches('form.su-step .su-next')")
    assert page.evaluate("document.activeElement.closest('form').dataset.step") == "plex"


def test_sign_in_with_plex_says_so_when_the_account_has_no_server(fresh) -> None:
    app, page = fresh
    app.plex_tv("no_server")
    _create_account(page, app)
    page.click("#plex-signin")
    page.wait_for_selector("#plex-fail:not([hidden])", timeout=20000)
    assert "no server of its own" in page.locator("#plex-fail").inner_text()
    assert page.locator("#plex-found").is_hidden()
    assert page.locator(f"{STEP} button[type=submit]").is_disabled()
    assert not page.request.get(f"{app.url}/api/settings").json().get("plex_url")


def test_an_unfinished_setup_resumes_at_the_first_step_not_done_or_skipped(browser, tmp_path):
    with running(tmp_path, "setup_partial") as app:
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies(
            [
                {
                    "name": PLAIN_SESSION_COOKIE,
                    "value": app.token("amy"),
                    "url": app.url,
                    "httpOnly": True,
                    "sameSite": "Lax",
                }
            ]
        )
        page = context.new_page()
        page.goto(f"{app.url}/setup")
        _at(page, "address")
        progress = app.get_json("/api/setup/state", who="amy")["progress"]
        done = [p["name"] for p in progress["steps"] if p["state"] == "done"]
        assert done == ["account", "plex", "libraries"]
        assert progress["next"] == "address"
        page.goto(f"{app.url}/settings/overview")
        page.wait_for_selector('[data-setup-count]:has-text("3 of 6 done")')
        # The open steps' badge sits beside Overview's line without cutting it short.
        line = page.locator('.stx-link[data-sec="overview"] .stx-link__sub')
        page.wait_for_selector('.stx-link[data-sec="overview"] .stx-badge')
        assert line.evaluate("e => e.scrollWidth <= e.clientWidth")
        context.close()
