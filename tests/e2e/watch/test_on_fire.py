"""The one banner, in real browsers over the real app: an admin sees what mediaman cannot get over
alone, a viewer never does, and it goes by itself once it is mended."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _plex(app: WatchApp, *, silent: bool) -> None:
    """Plex has said nothing for hours, at an address where nothing answers, or is back."""
    url = "http://remote.plex.test:32400" if silent else "http://plex.test:32400"
    with closing(sqlite3.connect(app.data / "mediaman.db", timeout=20)) as conn, conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'plex_url'", (url,))
        conn.execute("DELETE FROM engine_meta WHERE key = 'silent_since'")
        if silent:
            since = json.dumps({"plex": "2026-12-01T08:00:00+00:00"})
            conn.execute("INSERT INTO engine_meta VALUES ('silent_since', ?)", (since,))


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_an_admin_alone_sees_what_mediaman_cannot_get_over_and_it_goes_once_mended(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    _plex(watch_state, silent=True)
    contexts = {
        who: capture.new_context(
            browser, watch_state.url, viewport=viewport, token=watch_state.token(who)
        )
        for who in ("amy", "bob")
    }
    try:
        admin, viewer = (contexts[who].new_page() for who in ("amy", "bob"))
        admin.goto(f"{watch_state.url}/")
        banner = admin.locator(".on-fire")
        banner.wait_for(timeout=30000)
        assert "Plex has not answered" in banner.inner_text()
        assert admin.locator(".on-fire a").get_attribute("href") == ("/settings/integrations/plex")

        with viewer.expect_response("**/api/downloads/strip"):
            viewer.goto(f"{watch_state.url}/")
        viewer.wait_for_timeout(300)
        assert viewer.locator(".on-fire").count() == 0

        _plex(watch_state, silent=False)
        # As a title pressed for has the page ask again now, not when its turn comes.
        admin.wait_for_timeout(4000)
        admin.evaluate("document.dispatchEvent(new CustomEvent('mediaman:poll:now'))")
        banner.wait_for(state="detached", timeout=60000)
    finally:
        _plex(watch_state, silent=False)
        for context in contexts.values():
            context.close()
