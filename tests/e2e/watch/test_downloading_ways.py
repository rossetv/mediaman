"""The ways to Settings, Downloading in real browsers: old links, a mail's link for someone
signed out, a session that ends on the page, Overview's row, tiles and setup list; the two save
bars when Connections has edits of its own; and more indexers than the list shows at once.
"""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import quote, unquote, urlsplit

import pytest
from playwright.sync_api import expect

from mediaman.domain.mail.indexer_expiry import _settings_page
from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp, running
from tests.e2e.watch.downloading_scenes import stand_in
from tests.e2e.watch.test_downloading_views import (
    _SIDEWAYS,
    _SMALL,
    HOME,
    SIZES,
    VIEW,
    _opened,
    _shown,
    _title,
)

pytestmark = pytest.mark.e2e

PANE = "[data-downloading]"


@pytest.fixture(scope="module")
def own_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[WatchApp]:
    """An app of these tests' own: the sign-ins other tests have refused count against the
    shared one's limit, and these sign in for real."""
    with running(tmp_path_factory.mktemp("ways")) as app:
        yield app
        assert app.escaped() == []


def _arrived(page) -> None:
    _shown(page, HOME)
    assert unquote(page.url).endswith(HOME)
    expect(page.locator(f"{PANE} [data-now] .dlg-now__t")).to_be_visible()


def _sign_in(page, app: WatchApp) -> None:
    page.fill("#username", "amy")
    page.fill("#password", app.people["amy"]["password"])
    page.click("button[type=submit]")


def test_an_old_link_leads_to_downloading(browser, watch_state: WatchApp) -> None:
    with _opened(browser, watch_state, "laptop", HOME, None) as (page, _):
        for old in ("indexers", "clients", "engine"):
            for link in (f"/settings/{old}", f"/?you=settings/{old}", f"/settings#setg-{old}"):
                page.goto(f"{watch_state.url}{link}")
                _arrived(page)


@pytest.mark.parametrize(
    ("link", "view", "title"),
    [
        (_settings_page("/indexer-1"), f"{HOME}/indexer-1", "Example Indexer"),
        (_settings_page("/indexer-2"), f"{HOME}/indexer-2", "Northwind NZB"),
        # One mail about several leads to them all.
        (_settings_page(), HOME, None),
        # As mails already sent have it.
        ("/login?next=" + quote("/?you=settings/indexers", safe=""), HOME, None),
    ],
)
def test_a_mails_link_leads_through_sign_in_to_its_indexer(
    browser, own_app: WatchApp, link: str, view: str, title: str | None
) -> None:
    context = browser.new_context(viewport={"width": 402, "height": 874}, reduced_motion="reduce")
    page = context.new_page()
    try:
        writes = stand_in(page, "usual")
        page.goto(f"{own_app.url}{link}")
        _sign_in(page, own_app)
        page.wait_for_url(lambda url: urlsplit(url).path != "/login")
        _shown(page, view)
        assert unquote(page.url).endswith(view)
        if title:
            assert _title(page) == title
        # A link only opens the page.
        assert writes == []
    finally:
        capture.close(page)


def test_a_session_that_ended_leads_to_sign_in_and_back(browser, own_app: WatchApp) -> None:
    view = f"{HOME}/nzbget"
    with _opened(browser, own_app, "laptop", view, None) as (page, _):

        def ended(route) -> None:
            # As the press is sent: the page asks by itself too, and an ask of its own without a
            # session leads to sign-in before there is a press.
            page.context.clear_cookies()
            sent = {k: v for k, v in route.request.headers.items() if k != "cookie"}
            route.fulfill(response=route.fetch(headers=sent))

        page.route("**/api/engine/downloading/check", ended)
        # Heard as it is asked for: the page takes "out" off its address once it is there.
        with page.expect_request("**/login?out=expired**"):
            page.click(f'{VIEW} [data-own] [data-act="check:nzbget"]')
        # Not the address: another read refused meanwhile leads there too, and cuts the first short.
        page.wait_for_selector(".login-page--signin #password")
        _sign_in(page, own_app)
        page.wait_for_url(lambda url: urlsplit(url).path != "/login")
        _shown(page, view)
        assert unquote(page.url).endswith(view)


@pytest.mark.parametrize("size", ["upright", "laptop"])
def test_overviews_row_leads_to_downloading(browser, watch_state: WatchApp, size: str) -> None:
    context = browser.new_context(
        viewport=dict(zip(("width", "height"), SIZES[size][:2], strict=True)),
        reduced_motion="reduce",
    )
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    page = context.new_page()

    def connected(route) -> None:
        state = route.fetch().json()
        # The stand-in's Plex lists no folders, which would be said over the rows.
        state["plex"]["state"] = "ok"
        route.fulfill(json=state)

    try:
        stand_in(page, "renames")
        page.route("**/api/setup/state", connected)
        page.goto(f"{watch_state.url}/?you=settings/overview")
        row = page.locator('#ov-status [data-run="downloading"]')
        expect(row).to_contain_text("NZBGet")
        capture.settle(page)
        assert page.evaluate(_SIDEWAYS) == []
        row.click()
        _arrived(page)
        page.unroute_all(behavior="ignoreErrors")
    finally:
        capture.close(page)


@pytest.mark.parametrize("size", ["upright", "laptop"])
def test_connections_edits_keep_their_bar_while_downloading_has_its_own(
    browser, watch_state: WatchApp, size: str
) -> None:
    generals = "#setg-savebar"
    own = "#setg-downloading-bar"

    def go(page, section: str) -> None:
        if size == "upright":
            page.click("[data-you-back]")
        page.click(f'.stx-link[data-sec="{section}"]')
        capture.settle(page)

    with _opened(browser, watch_state, size, HOME, "usual") as (page, writes):
        go(page, "connections")
        page.fill("#base_url", "http://mediaman.example")
        expect(page.locator(generals)).to_be_visible()

        go(page, "downloading")
        expect(page.locator(generals)).to_be_hidden()
        expect(page.locator(own)).to_be_hidden()
        page.click(f'{PANE} [data-you-go="{HOME}/indexer-1"]')
        _shown(page, f"{HOME}/indexer-1")
        page.locator(f"{VIEW} [data-f=name]").fill("Renamed")
        expect(page.locator(own)).to_be_visible()
        expect(page.locator(generals)).to_be_hidden()

        # A step back throws away Downloading's edits only.
        # A phone goes back by the pane's own button, a laptop by the view's.
        page.click("[data-you-back]" if size == "upright" else f"{VIEW} [data-view-up]")
        asked = page.get_by_role("dialog", name="Discard your changes?")
        expect(asked).to_be_visible()
        # The box takes no answer in its first moments, so a double tap cannot answer it.
        page.wait_for_timeout(450)
        asked.get_by_role("button", name="Discard").click()
        page.wait_for_selector(VIEW, state="detached")
        assert writes == []

        go(page, "connections")
        expect(page.locator(generals)).to_be_visible()
        expect(page.locator("#base_url")).to_have_value("http://mediaman.example")


@pytest.mark.parametrize("size", list(SIZES))
def test_show_all_brings_the_rest_of_twelve_indexers(
    browser, watch_state: WatchApp, size: str
) -> None:
    rows = f'{PANE} [data-group="find"] [data-you-go^="{HOME}/indexer-"]:not(.dlg-add)'
    more = f'{PANE} [data-act="more-idx"]'
    with _opened(browser, watch_state, size, HOME, "twelve") as (page, _):
        names = page.locator(f"{rows} .dlg-row__n")
        expect(names).to_have_count(6)
        # Those that need someone are never the ones folded away.
        assert names.all_inner_texts()[:2] == ["Indexer 11", "Indexer 12"]
        expect(page.locator(more)).to_contain_text("Show all 12")
        page.focus(more)
        page.keyboard.press("Enter")
        expect(names).to_have_count(12)
        expect(page.locator(more)).to_have_count(0)
        expect(page.locator(rows).nth(6)).to_be_focused()
        capture.settle(page)
        assert page.evaluate(_SIDEWAYS) == []
        if SIZES[size][2]:
            assert page.evaluate(_SMALL, f'{PANE} [data-group="find"]') == []
