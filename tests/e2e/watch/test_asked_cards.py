"""The row of what the person asked for, in real browsers: a title not out yet is a card of the row
that says when it comes out, whole, at the widths where its cards are narrowest."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

# Each test starts in the usual state, whatever the one before it left.
pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

# Titles not out yet: one this year, one in a later year.
_DATES = ("2026-12-28", "2027-09-28")


def _coming(route: Any) -> None:
    """The person's asked-for list, with titles not out yet put first."""
    answer = route.fetch()
    data = answer.json()
    data["items"][:0] = [
        {
            "key": f"movie-{9900 + n}",
            "ref": f"tmdb-movie-{9900 + n}",
            "kind": "movie",
            "tmdb_id": 9900 + n,
            "title": f"Northern Light {n}",
            "year": 2027,
            "poster_url": None,
            "state": "coming",
            "release_date": date,
            "started": False,
            "arrived_at": None,
            "subtitle": None,
        }
        for n, date in enumerate(_DATES)
    ]
    route.fulfill(response=answer, body=json.dumps(data))


# Each side of the 600px break: the cards are narrowest there, with a mouse.
@pytest.mark.parametrize("width", [599, 600])
def test_asked_coming_title_is_a_card_that_says_its_day_whole(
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
        lines = page.locator('.asked-row [data-asked-state="coming"] .asked-state__text')
        lines.nth(1).wait_for()
        said = lines.all_inner_texts()
        assert [text.replace("\xa0", " ") for text in said[:2]] == ["Out 28 Dec", "Out 28 Sep 2027"]
        assert lines.evaluate_all("all => all.every((e) => e.scrollWidth <= e.clientWidth)")
    finally:
        context.close()
