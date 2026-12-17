"""The row of what the person asked for, in real browsers: a title not out yet is no card of the row,
and is counted whole in the row's line of what is on its way, at the widths where its cards are
narrowest."""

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


# Where the count of what is on its way ends, and where the line's words are cut off.
_COUNT = """() => {
  const count = document.querySelector('.asked-row .asked-way__count');
  const shown = count.closest('.asked-way').getBoundingClientRect();
  const words = count.parentNode.getBoundingClientRect();
  return { said: count.textContent, ends: count.getBoundingClientRect().right,
    cut: Math.min(shown.right, words.right) };
}"""


# Each side of the 600px break: the cards are narrowest there, with a mouse.
@pytest.mark.parametrize("width", [599, 600])
def test_asked_coming_title_is_counted_whole_on_the_way_line_and_is_no_card(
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
        way = page.locator(".asked-row .asked-way")
        way.wait_for()
        assert page.locator('[data-asked-state="coming"]').count() == 0
        count = page.evaluate(_COUNT)
        number = int(count["said"].split()[0])
        assert number >= len(_DATES), count
        assert count["said"] == f"{number} on their way"
        assert count["ends"] <= count["cut"] + 0.5, f"{count['said']!r} is cut off"
    finally:
        context.close()
