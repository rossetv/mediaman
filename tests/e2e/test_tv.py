"""/tv driven by its remote in Chromium and WebKit: pairing, who is watching, Home, a title and
Search, with the work each costs counted against a budget."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.e2e

# The on-screen keyboard's letters, line by line, as Search draws them.
KEYS = ["abcdef", "ghijkl", "mnopqr", "stuvwx", "yz1234", "567890"]
POLL = "/api/tv/device/poll"
# Budgets, counted without the TV's poll, which comes on a timer. Today first Home asks 28 times
# (the page, its CSS and JS, Home's rows, 24 pictures) and brings 447 KB besides the pictures;
# a press asks at most 2 (a card's picture and the backdrop of the card it rests on).
FIRST_HOME_REQUESTS = 32
FIRST_HOME_BYTES_BUT_PICTURES = 500_000
PRESS_REQUESTS = 4
# The widths the server sizes posters and backdrops to: a picture is never wider than the
# narrowest of these that covers it as drawn.
WIDTHS = (100, 200, 300, 360, 600, 1280, 1920)


def _home(tv) -> None:
    tv.page.goto(f"{tv.server.url}/tv")
    tv.page.wait_for_selector(".tva.on .tvc.is-f", timeout=20000)
    tv.focus_shown()
    tv.settle()


def _row(tv) -> str:
    return tv.page.evaluate(
        "() => TV.focus.current().closest('.tvr').querySelector('.tvr-h').textContent"
    )


def _bytes(requests) -> int:
    return sum(r.sizes()["responseBodySize"] for r in requests if r.response() is not None)


def test_a_tv_pairs_by_its_code_asks_who_is_watching_and_opens_their_home(unpaired, server):
    tv = unpaired
    context = tv.page.context
    tv.page.goto(f"{server.url}/tv")
    code = tv.page.locator("text=/^\\d{3} \\d{3}$/").first.inner_text()
    tv.pair("amy", re.sub(r"\D", "", code))
    tv.page.wait_for_selector("text=Connected to amy")
    tv.page.keyboard.press("Enter")
    tv.page.wait_for_selector(".tva.on .tvc.is-f")
    tv.focus_shown()

    # Bob joins from his phone, as Pair another person has him do.
    token = tv.page.evaluate("localStorage.getItem('mm-tv')")
    asked = context.request.post(
        f"{server.url}/api/tv/device/code", data={}, headers={"X-TV-Token": token}
    ).json()
    tv.pair("bob", asked["code"])
    joined = context.request.post(
        f"{server.url}/api/tv/device/poll", data={}, headers={"X-TV-Token": asked["token"]}
    )
    assert joined.json()["state"] == "joined"

    # Switched on again later: the screens it had open are not brought back.
    tv.page.close()
    page = context.new_page()
    page.add_init_script("localStorage.removeItem('mm-tv-route')")
    tv.watch(page)
    page.goto(f"{server.url}/tv")
    page.wait_for_selector(".tvp-who [data-f]")
    tv.focus_shown()
    faces = page.locator(".tvp-who [data-f]").all_inner_texts()
    assert any("amy" in f for f in faces) and any("bob" in f for f in faces)
    while "bob" not in tv.focused():
        tv.press("ArrowRight")
    tv.press("Enter")
    page.wait_for_selector(".tva.on .tvc.is-f")
    tv.focus_shown()
    heads = page.locator(".tvr-h").all_inner_texts()
    assert {"Recently added", "Movies", "TV"} <= set(heads)
    # Home asked for before the first person is chosen is told no one is, and the TV then
    # picks them: that is the one answer that may fail.
    assert {(status, urlsplit(url).path) for status, url in tv.failed} <= {
        (409, "/api/tv/device/app/home")
    }


def test_first_home_is_drawn_with_few_requests_and_bytes(tv):
    _home(tv)
    asked = [r for r in tv.requests if not r.url.endswith(POLL)]
    pictures = [r for r in asked if r.resource_type == "image"]
    rest = [r for r in asked if r.resource_type != "image"]
    assert len(asked) <= FIRST_HOME_REQUESTS
    assert _bytes(rest) <= FIRST_HOME_BYTES_BUT_PICTURES
    assert tv.failed == [] and pictures


def test_no_picture_is_wider_than_the_size_drawn(tv):
    _home(tv)
    pictures = tv.page.evaluate(
        """() => [...document.images].filter(i => i.complete && i.naturalWidth).map(i => ({
            src: i.src, natural: i.naturalWidth, drawn: i.getBoundingClientRect().width}))"""
    )
    too_big = [
        p
        for p in pictures
        # A drawing (SVG) is sharp at any size, whatever width it says it has.
        if not urlsplit(p["src"]).path.endswith(".svg")
        and p["natural"] > next((w for w in WIDTHS if w >= p["drawn"]), WIDTHS[-1])
    ]
    assert pictures and too_big == []


def test_the_dpad_moves_across_rows_into_a_title_and_back(tv):
    _home(tv)
    first_row = _row(tv)
    counts = []
    for key in ["ArrowRight", "ArrowRight", "ArrowRight", "ArrowDown", "ArrowDown", "ArrowLeft"]:
        before = len(tv.requests)
        tv.press(key)
        tv.settle(400)
        counts.append(len([r for r in tv.requests[before:] if not r.url.endswith(POLL)]))
    assert max(counts) <= PRESS_REQUESTS, counts
    assert _row(tv) != first_row
    card = tv.page.evaluate("() => TV.focus.current().mmCard.title")

    tv.press("Enter")
    tv.page.wait_for_selector(f"h1.tvt-name:text-is({card!r})")
    tv.focus_shown()
    tv.press("Escape")
    tv.page.wait_for_function(f"() => TV.focus.current().textContent.includes({card!r})")
    tv.focus_shown()
    assert tv.failed == []


def test_search_types_with_the_onscreen_keyboard_and_finds_the_library(tv):
    _home(tv)
    tv.press("ArrowUp")
    while tv.focused() != "Search":
        tv.press("ArrowRight")
    tv.press("Enter")
    tv.page.wait_for_selector(".tv-k")
    tv.page.keyboard.press("ArrowDown")
    tv.page.wait_for_function("() => TV.focus.current().classList.contains('tv-k')")
    for letter in "show":
        line, column = next(
            (n, keys.index(letter)) for n, keys in enumerate(KEYS) if letter in keys
        )
        at = tv.focused().lower()
        at_line, at_column = next((n, keys.index(at)) for n, keys in enumerate(KEYS) if at in keys)
        for _ in range(abs(line - at_line)):
            tv.press("ArrowDown" if line > at_line else "ArrowUp")
        for _ in range(abs(column - at_column)):
            tv.press("ArrowRight" if column > at_column else "ArrowLeft")
        assert tv.focused().lower() == letter
        tv.press("Enter")
    assert tv.page.locator("input").first.input_value() == "show"
    found = ".tv-sr:has(.tv-sr-h:text-is('In your library')) .tv-sc-t"
    tv.page.wait_for_selector(found)
    titles = tv.page.locator(found).all_inner_texts()
    assert titles and all(re.fullmatch(r"Show \d+", t) for t in titles), titles
    assert tv.failed == []
