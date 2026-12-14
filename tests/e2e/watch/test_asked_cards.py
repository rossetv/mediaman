"""The row of what the person asked for, in real browsers: a title not out yet says when it comes
in full, on the narrowest cards the row draws."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

# Each test starts in the usual state, whatever the one before it left.
pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# This year's date with the longest month name, and a date in a later year.
_DATES = ("2026-09-28", "2027-09-28")


def _coming(route: Any) -> None:
    """The person's asked-for list, with titles not out yet put in."""
    answer = route.fetch()
    data = answer.json()
    for n, date in enumerate(_DATES):
        tmdb_id = 9900 + n
        data["items"].append(
            {
                "key": f"movie:{tmdb_id}",
                "ref": f"tmdb-movie-{tmdb_id}",
                "kind": "movie",
                "tmdb_id": tmdb_id,
                "title": f"Northern Light {n}",
                "year": 2027,
                "poster_url": None,
                "state": "coming",
                "release_date": date,
                "started": False,
                "arrived_at": None,
                "subtitle": None,
            }
        )
    route.fulfill(response=answer, body=json.dumps(data))


# Each side of the 600px break: the cards are narrowest there, with a mouse.
@pytest.mark.parametrize("width", [599, 600])
def test_asked_coming_line_is_whole_on_the_narrowest_cards(
    browser: Any, watch_app: WatchApp, width: int
) -> None:
    context = browser.new_context(viewport={"width": width, "height": 900})
    try:
        context.clock.install(time=datetime.fromisoformat(lib.NOW))
        context.add_cookies(
            [{"name": "session_token", "value": watch_app.token("bob"), "url": watch_app.url}]
        )
        context.route("**/api/watch/asked", _coming)
        page = context.new_page()
        page.goto(f"{watch_app.url}/")
        lines = page.locator('[data-asked-state="coming"] .asked-state__text')
        lines.nth(len(_DATES) - 1).wait_for()
        sizes = lines.evaluate_all(
            "els => els.map(e => [e.textContent, e.scrollWidth, e.clientWidth])"
        )
        assert len(sizes) == len(_DATES)
        for text, needed, shown in sizes:
            assert text.startswith("Coming ")
            assert needed <= shown, f"{text!r} is cut off: {needed}px in {shown}px"
    finally:
        context.close()
