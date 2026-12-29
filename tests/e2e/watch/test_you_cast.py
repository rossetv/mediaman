"""The panel, where passwords and keys are typed, and Google's Cast script: a real browser's history
across the page loaded anew, against a stand-in for the script at Google's address."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_panel_moves import _go, _home, _on, _page, _shut
from tests.helpers.factories import insert_settings

pytestmark = pytest.mark.e2e

# What makes Chromecast offered, where the headless browser lacks it.
_CHROME = """
window.chrome = window.chrome || {};
if (!navigator.presentation) Object.defineProperty(navigator, 'presentation', { value: {} });
"""
# Google's script, as much of it as a page asks for that finds no TV.
_STAND_IN = """
window.castStandIn = true;
const context = {
  addEventListener() {}, removeEventListener() {}, setOptions() {},
  getCastState: () => 'NOT_CONNECTED', getCurrentSession: () => null,
};
window.cast = { framework: {
  CastContext: { getInstance: () => context },
  CastContextEventType: { CAST_STATE_CHANGED: 'cast', SESSION_STATE_CHANGED: 'session' },
  CastState: { NO_DEVICES_AVAILABLE: 'none' },
} };
window.chrome.cast = {
  AutoJoinPolicy: { ORIGIN_SCOPED: 'origin' }, media: { DEFAULT_MEDIA_RECEIVER_APP_ID: 'x' },
};
window.__onGCastApiAvailable(true);
"""
# A title this browser plays on a TV: what has the home page ask for the script as it opens.
_PLAYS_ON_A_TV = """() => localStorage.setItem('mediaman.watch.cast', JSON.stringify({
  account: document.body.dataset.castAccount, session: 's', stream: 'st', key: '1', place: 0,
  until: Date.now() + 3600000, at: Date.now() }))"""
_HOLDS = """() => ({
  tags: document.querySelectorAll('script[src*="gstatic"]').length,
  standIn: 'castStandIn' in window, cast: 'cast' in window })"""
_NOTHING = {"tags": 0, "standIn": False, "cast": False}


@contextlib.contextmanager
def _chromecast_on(app: WatchApp) -> Iterator[None]:
    conn = sqlite3.connect(app.data / "mediaman.db", timeout=30)
    try:
        insert_settings(conn, google_cast_enabled="true")
        yield
    finally:
        conn.execute("DELETE FROM settings WHERE key = 'google_cast_enabled'")
        conn.commit()
        conn.close()


def test_settings_opens_in_a_page_without_google_s_cast_script_which_comes_back_once_it_shuts(
    browser: Any, watch_state: WatchApp
) -> None:
    if browser.browser_type.name != "chromium":
        pytest.skip("Google Cast is offered by Chrome's engine alone")
    with _chromecast_on(watch_state), _page(browser, watch_state) as page:
        page.add_init_script(_CHROME)
        page.route(
            "https://www.gstatic.com/**",
            lambda route: route.fulfill(content_type="text/javascript", body=_STAND_IN),
        )
        _home(page, watch_state)
        page.evaluate(_PLAYS_ON_A_TV)
        page.reload()
        page.wait_for_function("() => window.castStandIn")

        _go(page, "settings")
        _on(page, "settings", "Settings", None)
        page.wait_for_load_state("networkidle")
        assert page.evaluate(_HOLDS) == _NOTHING

        # One Back shuts it, and the script comes in that same page.
        page.evaluate("() => { window.samePage = true; }")
        page.go_back()
        _shut(page)
        page.wait_for_function("() => window.castStandIn && window.samePage")

        # Forward to it, on a page the script is now on.
        page.go_forward()
        _on(page, "settings", "Settings", None)
        page.wait_for_load_state("networkidle")
        assert page.evaluate(_HOLDS) == _NOTHING
        page.go_back()
        _shut(page)
        page.wait_for_function("() => window.castStandIn")
