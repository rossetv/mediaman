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


def _news_server(app: WatchApp, *, down: bool) -> None:
    """NZBGet's news account has run out, or is well again, as the engine keeps it."""
    with closing(sqlite3.connect(app.data / "mediaman.db", timeout=20)) as conn, conn:
        if down:
            kept = json.dumps({"down": "2026-12-12T08:00:00+00:00", "dead": []})
            conn.execute("INSERT INTO engine_meta VALUES ('news_server', ?)", (kept,))
        else:
            conn.execute("DELETE FROM engine_meta WHERE key = 'news_server'")


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_an_admin_alone_sees_what_mediaman_cannot_get_over_and_it_goes_once_mended(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    _news_server(watch_state, down=True)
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
        assert "news server" in banner.inner_text()
        assert admin.locator(".on-fire a").get_attribute("href") == "/settings/downloading/nzbget"

        with viewer.expect_response("**/api/downloads/strip"):
            viewer.goto(f"{watch_state.url}/")
        viewer.wait_for_timeout(300)
        assert viewer.locator(".on-fire").count() == 0

        _news_server(watch_state, down=False)
        # As a title pressed for has the page ask again now, not when its turn comes.
        admin.wait_for_timeout(4000)
        admin.evaluate("document.dispatchEvent(new CustomEvent('mediaman:poll:now'))")
        banner.wait_for(state="detached", timeout=60000)
    finally:
        for context in contexts.values():
            context.close()
