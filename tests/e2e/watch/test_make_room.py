"""Make room on a phone, in real browsers: a double tap never answers the question it asked."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.library import GB

pytestmark = pytest.mark.e2e

_LIST = json.loads(
    (Path(__file__).parents[2] / "unit/web/js/downloads_fixtures.json").read_text(encoding="utf-8")
)["admin"]
# The one row that waits for room, so that the sheet is as low as it gets.
_STUCK = {**_LIST, "items": [i for i in _LIST["items"] if i["key"] == "movie-502"]}
MAKE = '[data-k="movie-502"] [data-act="make"]'
ROOM = '[data-k="movie-502"] [data-act="room"]'


def _plan(plan: str, *titles: str) -> dict[str, Any]:
    return {
        "ok": True, "plan": plan, "disk": "Films", "need": 8 * GB, "frees": 3 * GB * len(titles),
        "stops": [],
        "titles": [
            {"id": str(n), "title": title, "season": None, "bytes": 3 * GB, "poster_url": "",
             "watched_at": None, "copy": "found"}
            for n, title in enumerate(titles)
        ],
    }  # fmt: skip


class _Phone:
    """The panel open on a phone. *sent* are the presses that reached the server."""

    def __init__(self, browser: Any, app: WatchApp, width: int) -> None:
        self.context = browser.new_context(
            viewport={"width": width, "height": 844}, device_scale_factor=2, is_mobile=True,
            has_touch=True,
        )  # fmt: skip
        self.context.add_cookies(
            [{"name": "session_token", "value": app.token("amy"), "url": app.url}]
        )
        self.sent: list[str] = []
        self.plan = _plan("a", "Windward", "Sundial", "Marrow")
        #: The question is asked for and not answered yet, where a test holds it back.
        self.asked: list[Any] = []
        self.holds = False
        self.changed = _plan("b", "Tallow Hill")
        self.page = self.context.new_page()
        self.page.route(re.compile(r"/api/downloads$"), lambda route: route.fulfill(json=_STUCK))
        self.page.route(re.compile(r"/api/downloads/movie-502/room$"), self._room)
        self.page.goto(f"{app.url}/")
        capture.settle(self.page)
        self.page.click(".dl-chip")
        self.page.wait_for_selector(f".dlp.is-open {ROOM}")
        capture.settle(self.page)
        self.page.wait_for_timeout(450)  # a person's next press, not the second of a double tap

    def _room(self, route: Any) -> None:
        if route.request.method == "GET":
            if self.holds:
                self.asked.append(route)
            else:
                route.fulfill(json=self.plan)
            return
        self.sent.append(route.request.post_data_json["plan"])
        body = {"ok": False, "error": "changed", "message": "It changed.", "room": self.changed}
        route.fulfill(status=409, json=body)

    def middle(self, selector: str) -> tuple[float, float]:
        box = self.page.locator(selector).bounding_box()
        assert box is not None
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def box(self, selector: str) -> dict[str, float]:
        found = self.page.locator(selector).bounding_box()
        assert found is not None
        return found

    def at(self, x: float, y: float) -> str:
        """What a tap there would press."""
        found: str = self.page.evaluate(
            "([x, y]) => { const b = document.elementFromPoint(x, y)?.closest('[data-act]');"
            " return b ? b.dataset.act : ''; }",
            [x, y],
        )
        return found


@pytest.mark.parametrize("width", [360, 390])
def test_a_double_tap_on_make_room_deletes_nothing(
    browser: Any, watch_state: WatchApp, width: int
) -> None:
    phone = _Phone(browser, watch_state, width)
    try:
        spot = phone.middle(ROOM)
        phone.page.touchscreen.tap(*spot)
        phone.page.wait_for_selector(MAKE)
        phone.page.touchscreen.tap(*spot)
        # The button that deletes is not where the finger is, and takes no press yet either.
        assert phone.at(*spot) != "make"
        phone.page.touchscreen.tap(*phone.middle(MAKE))
        assert phone.page.locator(MAKE).inner_text() == "Delete 3 films"
        assert phone.sent == []
        # A press that is meant is taken.
        phone.page.wait_for_timeout(700)
        phone.page.touchscreen.tap(*phone.middle(MAKE))
        phone.page.wait_for_function(
            f"() => document.querySelector('{MAKE}').textContent === 'Delete 1 film'"
        )
        assert phone.sent == ["a"]
        # Another list has come under the finger that is still tapping.
        phone.page.touchscreen.tap(*phone.middle(MAKE))
        phone.page.wait_for_timeout(100)
        assert phone.sent == ["a"]
    finally:
        phone.context.close()


def test_enter_on_make_room_brings_the_keyboard_to_the_question(
    browser: Any, watch_state: WatchApp
) -> None:
    phone = _Phone(browser, watch_state, 390)
    try:
        page = phone.page
        page.focus(ROOM)
        page.keyboard.press("Enter")
        page.wait_for_selector(MAKE)
        page.keyboard.press("Enter")
        focus = "() => document.activeElement.className"
        assert page.evaluate(focus) == "dlp-ask"
        assert page.locator(".dlp-ask [role=alert]").count() == 1
        page.keyboard.press("Tab")
        assert page.evaluate("() => document.activeElement.dataset.act") == "room-no"
        assert phone.sent == []
    finally:
        phone.context.close()


_SHORT = _plan("a", "Marrow")
_LONG = {
    **_plan("a", *(f"A Rather Long Name of a Show {n}" for n in range(12))),
    "stops": ["The Understudy"],
}
for _title in _LONG["titles"]:
    _title["season"] = 1


@pytest.mark.parametrize("width", [320, 360, 390, 600, 820, 1440])
@pytest.mark.parametrize("question", ["short", "long"])
def test_delete_is_nowhere_that_make_room_was(
    browser: Any, watch_state: WatchApp, width: int, question: str
) -> None:
    phone = _Phone(browser, watch_state, width)
    try:
        page = phone.page
        phone.plan = _SHORT if question == "short" else _LONG
        phone.holds = True
        was = phone.box(ROOM)
        page.touchscreen.tap(*phone.middle(ROOM))
        page.wait_for_selector(f'{ROOM}[aria-busy="true"]')
        busy = phone.box(ROOM)
        phone.asked.pop().fulfill(json=phone.plan)
        phone.holds = False
        page.wait_for_selector(MAKE)
        capture.settle(page)
        # Beside it, not only above or below: the row may move up or down by any amount.
        right = max(was["x"] + was["width"], busy["x"] + busy["width"])
        delete = phone.box(MAKE)
        assert delete["x"] >= right + 4
        assert delete["x"] + delete["width"] <= width

        left, top = was["x"], was["y"]
        far, low = left + was["width"], top + was["height"]
        spots = [(left + 1, top + 1), (far - 1, top + 1), (left + 1, low - 1), (far - 1, low - 1)]
        for spot in [*spots, ((left + far) / 2, (top + low) / 2)]:
            if not page.locator(MAKE).count():
                page.wait_for_timeout(450)
                page.touchscreen.tap(*phone.middle(ROOM))
                page.wait_for_selector(MAKE)
            page.wait_for_timeout(700)
            assert phone.at(*spot) != "make"
            page.touchscreen.tap(*spot)
            page.wait_for_timeout(50)
            assert phone.sent == [], spot
    finally:
        phone.context.close()
