"""Who goes first in real browsers: a row dragged by finger and by mouse, the same by keyboard,
and every number of indexers on a narrow phone with nothing to scroll sideways.

The indexers are made up and answered to the browser in place of the app.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.downloading_scenes import read, send_with_pane

pytestmark = pytest.mark.e2e

# Name: (width, height, held in the hand)
SIZES = {"360": (360, 740, True), "390": (390, 844, True), "laptop": (1280, 800, False)}
NAMES = ["Harbor", "Beacon", "Copper", "Lantern", "Meadow", "Quarry", "Ridge", "Sable", "Tundra"]
LONG = (
    "The Extraordinarily Long Winded Indexer of the Northern Isles and Surrounding Waters,"
    " Members Only"
)
VIEW = ".stx__body--view:not(.is-ahead)"


def _rows(priorities: list[int], names: list[str] | None = None) -> list[dict[str, Any]]:
    one = read("usual")["indexers"][1]
    given = names or [*NAMES, LONG]
    return [
        {**one, "id": n, "name": given[n - 1], "priority": priority}
        for n, priority in enumerate(priorities, 1)
    ]


@contextmanager
def _opened(
    browser: Any,
    app: WatchApp,
    size: str,
    rows: list[dict[str, Any]],
    place: str = "settings/downloading/order",
    reduced: bool = False,
) -> Iterator[tuple[Any, list[list[list[str]]]]]:
    """The page at *place*, and the orders it saved, each as the places' names."""
    width, height, held = SIZES[size]
    context = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=held,
        is_mobile=held,
        reduced_motion="reduce" if reduced else "no-preference",
    )
    context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    context.set_default_timeout(8000)
    context.clock.install()
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    body = {**read("usual"), "indexers": rows}
    saved: list[list[list[str]]] = []

    def answer(route: Any) -> None:
        if route.request.method == "PUT":
            levels = route.request.post_data_json["levels"]
            for number, level in enumerate(levels, 1):
                for row in rows:
                    if row["id"] in level:
                        row["priority"] = number if len(levels) > 1 else 25
            names = {row["id"]: row["name"] for row in rows}
            saved.append([sorted(names[i] for i in level) for level in levels])
            route.fulfill(json={"ok": True, "levels": levels})
            return
        route.fulfill(json=body)

    page.route("**/api/engine/downloading**", answer)
    page.route("**/api/engine/indexers/order", answer)
    send_with_pane(page, None)
    try:
        page.goto(f"{app.url}/?you={place}")
        drawn = f"{VIEW} .dlgo-row" if place.endswith("order") else "[data-group] [data-you-go]"
        page.wait_for_selector(drawn)
        capture.settle(page)
        yield page, saved
        assert errors == []
    finally:
        capture.close(page)


def _places(page: Any) -> list[list[str]]:
    return page.eval_on_selector_all(
        f"{VIEW} [data-card]",
        "cards => cards.map(c => [...c.querySelectorAll('.dlgo-n')].map(n => n.textContent))",
    )


def _row(page: Any, name: str) -> Any:
    return page.locator(f"{VIEW} .dlgo-row", has_text=name)


class _Hand:
    """A finger on a row's grip, or the mouse on the row."""

    def __init__(self, page: Any, name: str, size: str) -> None:
        self.page, self.touch = page, SIZES[size][2]
        row = _row(page, name)
        box = (row.locator(".dlgo-grip") if self.touch else row.locator(".dlgo-n")).bounding_box()
        self.x, self.y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        middle = row.bounding_box()
        # The page's clock stands still while the row is held: how long it rests is the test's.
        page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 1)
        self.off = self.y - (middle["y"] + middle["height"] / 2)
        self.session = None
        if self.touch and page.context.browser.browser_type.name == "chromium":
            # A real touch, which the grip's touch-action has to keep from scrolling the page.
            self.session = page.context.new_cdp_session(page)
        self._send("pointerdown", self.y)

    def _send(self, kind: str, y: float) -> None:
        if not self.touch:
            if kind == "pointerdown":
                self.page.mouse.move(self.x, y)
                self.page.mouse.down()
            elif kind == "pointermove":
                self.page.mouse.move(self.x, y, steps=8)
            else:
                self.page.mouse.up()
        elif self.session:
            what = {
                "pointerdown": "touchStart",
                "pointermove": "touchMove",
                "pointerup": "touchEnd",
            }
            points = [] if kind == "pointerup" else [{"x": self.x, "y": y}]
            self.session.send(
                "Input.dispatchTouchEvent", {"type": what[kind], "touchPoints": points}
            )
        else:
            # WebKit can't be given a finger that moves: its events are made as one would.
            self.page.evaluate(
                """([kind, x, y]) => {
                  if (kind === 'pointerdown') window.__held = document.elementFromPoint(x, y);
                  window.__held.isConnected || (window.__held = document.body);
                  window.__held.dispatchEvent(new PointerEvent(kind, {bubbles: true, cancelable: true,
                    composed: true, pointerType: 'touch', pointerId: 9, isPrimary: true,
                    clientX: x, clientY: y}));
                }""",
                [kind, self.x, y],
            )

    def over(self, selector: str, has_text: str | None = None, dy: float = 0) -> None:
        """Bring the row's middle to the middle of what *selector* names."""
        box = self.page.locator(f"{VIEW} {selector}", has_text=has_text).first.bounding_box()
        self.to(box["y"] + box["height"] / 2 + dy)

    def to(self, y: float) -> None:
        self._send("pointermove", y + self.off)

    def rest(self) -> None:
        """Hold it where it is for longer than joining takes."""
        self.page.clock.run_for(600)

    def says(self, words: str) -> None:
        expect(self.page.locator(f"{VIEW} .is-lifted .dlgo-s")).to_have_text(words)

    def let_go(self) -> None:
        self._send("pointerup", self.y)
        self.page.clock.resume()
        capture.settle(self.page)


def _no_sideways(page: Any) -> None:
    assert page.evaluate(
        """() => [...document.querySelectorAll('.setg-pg .stx__body, html')]
          .every(el => el.scrollWidth <= el.clientWidth)"""
    )


@pytest.mark.parametrize("size", list(SIZES))
def test_a_row_dragged_swaps_joins_and_splits(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    with _opened(browser, watch_state, size, _rows([1, 2, 3, 4, 5])) as (page, saved):
        # Let go on a neighbour without resting there: the two change places and stay apart.
        hand = _Hand(page, "Harbor", size)
        hand.over("[data-card]", "Beacon")
        hand.says("Goes 2nd")
        # The finger moves the row and nothing else: on a phone the sheet stays where it is.
        assert page.evaluate("() => document.querySelector('.you__panel').style.transform") == ""
        hand.let_go()
        assert _places(page) == [["Beacon"], ["Harbor"], ["Copper"], ["Lantern"], ["Meadow"]]

        # Rested on it, the row takes turns with it.
        hand = _Hand(page, "Copper", size)
        hand.over("[data-card]", "Harbor")
        hand.rest()
        hand.says("Takes turns with Harbor")
        hand.let_go()
        assert _places(page) == [["Beacon"], ["Copper", "Harbor"], ["Lantern"], ["Meadow"]]

        # Dragged out between two, it has a place of its own again.
        hand = _Hand(page, "Harbor", size)
        hand.over(".dlgo-cap", "4th")
        hand.says("Goes 4th")
        hand.let_go()
        assert _places(page) == [["Beacon"], ["Copper"], ["Lantern"], ["Harbor"], ["Meadow"]]

        hand = _Hand(page, "Lantern", size)
        hand.to(0)
        hand.says("Goes 1st")
        expect(page.locator(f"{VIEW} .is-lifted")).to_be_in_viewport()
        hand.let_go()
        assert _places(page)[0] == ["Lantern"]
        assert saved[-1] == _places(page)
        assert len(saved) == 4
        _no_sideways(page)


@pytest.mark.parametrize("size", ["390", "laptop"])
def test_all_level_shows_where_a_row_can_go_and_escape_puts_it_back(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    with _opened(browser, watch_state, size, _rows([25, 25, 25])) as (page, saved):
        hand = _Hand(page, "Copper", size)
        hand.over("[data-place='first']")
        hand.says("Goes 1st")
        page.keyboard.press("Escape")
        hand.let_go()
        assert _places(page) == [["Beacon", "Copper", "Harbor"]]
        assert saved == []

        hand = _Hand(page, "Copper", size)
        hand.over("[data-place='last']")
        hand.let_go()
        assert _places(page) == [["Beacon", "Harbor"], ["Copper"]]
        page.get_by_role("button", name="Undo").click()
        expect(page.locator(f"{VIEW} [data-card]")).to_have_count(1)


def test_a_row_held_far_below_stays_with_the_list(browser: Any, watch_state: WatchApp) -> None:
    with _opened(browser, watch_state, "360", _rows(list(range(1, 11)))) as (page, _):
        hand = _Hand(page, "Harbor", "360")
        hand.to(3000)
        hand.says("Goes 10th")
        # The page scrolls to the list's end while the row is held there.
        page.clock.run_for(2000)
        expect(page.locator(f"{VIEW} .is-lifted")).to_be_in_viewport()
        hand.let_go()
        assert _places(page)[-1] == ["Harbor"]


def test_the_keyboard_alone_makes_every_move(browser: Any, watch_state: WatchApp) -> None:
    with _opened(browser, watch_state, "laptop", _rows([1, 2, 3])) as (page, saved):
        row = page.get_by_role("button", name=re.compile("^Copper, 3rd, on its own"))
        row.focus()
        page.keyboard.press("Enter")
        first = page.get_by_role("button", name="Go first")
        first.focus()
        page.keyboard.press("Enter")
        assert _places(page) == [["Copper"], ["Harbor"], ["Beacon"]]
        down = page.get_by_role("button", name="Down: take turns with Harbor")
        down.focus()
        page.keyboard.press("Enter")
        assert _places(page) == [["Copper", "Harbor"], ["Beacon"]]
        expect(page.locator(f"{VIEW} :focus")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("button", name=re.compile("^Copper, 1st"))).to_be_focused()
        undo = page.get_by_role("button", name="Undo")
        undo.focus()
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
        assert _places(page) == [["Harbor"], ["Beacon"], ["Copper"]]
        expect(undo).to_be_hidden()
        order = [["Harbor"], ["Beacon"], ["Copper"]]
        deadline = time.monotonic() + 30
        while saved[-1:] != [order] and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert saved[-1] == order


@pytest.mark.parametrize("size", ["360", "laptop"])
@pytest.mark.parametrize(
    "priorities",
    [[25], [25, 25], [1, 2], [25] * 5, [1, 2, 3, 4, 5], [25] * 10, list(range(1, 11))],
    ids=["one", "two-level", "two", "five-level", "five", "ten-level", "ten"],
)
def test_any_number_of_indexers_fits(
    browser: Any, watch_state: WatchApp, priorities: list[int], size: str
) -> None:
    # Long names among them: the last of ten is very long, and one of the others is here too.
    names = [LONG, *NAMES] if len(priorities) < 10 else [*NAMES, LONG]
    rows = _rows(priorities, names)
    home = "settings/downloading"
    with _opened(browser, watch_state, size, rows, home, reduced=True) as (page, _):
        lead = page.get_by_role("button", name=re.compile("^Who goes first"))
        _no_sideways(page)
        if len(priorities) == 1:
            expect(lead).to_have_count(0)
            return
        lead.click()
        page.wait_for_selector(f"{VIEW} .dlgo-row")
        capture.settle(page)
        _no_sideways(page)
        expect(page.locator(f"{VIEW} .dlgo-row")).to_have_count(len(priorities))
        small = page.eval_on_selector_all(
            f"{VIEW} .dlgo button:not([hidden]), {VIEW} .dlgo-grip",
            "all => all.filter(e => e.checkVisibility()).map(e => e.getBoundingClientRect())"
            ".filter(r => r.height < 44 || r.width < 44).length",
        )
        assert small == 0 or size == "laptop"
