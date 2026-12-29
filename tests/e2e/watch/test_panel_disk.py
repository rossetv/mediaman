"""Disk space and Downloads in the panel, in a real browser against the stand-in app: looking at
what a bigger reserve would evict, NZBGet stopping and coming back, and switching eviction on."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_SIZE = re.compile(r"would go, (about )?[\d.]+\s[GT]B")


@pytest.fixture
def page(browser: Any, watch_state: WatchApp) -> Iterator[Any]:
    context = capture.new_context(
        browser, watch_state.url, token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    capture.close(page)
    assert errors == []


def _view(page: Any, place: str) -> Any:
    return page.locator(f'#you .you-view[data-view="{place}"]')


def _would_go(app: WatchApp, values: dict[str, Any]) -> dict[str, Any]:
    status, body = app.post("/api/dashboard/would-go", {"values": values}, who="amy")
    assert status == 200, body
    answer: dict[str, Any] = json.loads(body)
    assert answer["known"] and answer["count"], answer  # or there is nothing to ask about
    return answer


def _evicted(app: WatchApp) -> Any:
    return app.get_json("/api/dashboard/evicted", who="amy")


def _saved(app: WatchApp, key: str) -> str:
    return str(app.get_json("/api/settings", who="amy").get(key))


def _saves(page: Any) -> list[str]:
    sent: list[str] = []
    page.on("request", lambda r: r.method == "PUT" and sent.append(r.url))
    return sent


@pytest.mark.parametrize("watch_state", ["household"], indirect=True)
def test_more_room_says_what_would_go_and_going_back_saves_nothing(
    page: Any, watch_state: WatchApp
) -> None:
    answer = _would_go(watch_state, {"keep_free_gb": 400})
    before = _evicted(watch_state)
    saves = _saves(page)
    page.goto(f"{watch_state.url}/")
    capture.settle(page)

    page.locator(".space-meter").click()
    field = page.get_by_label("Keep free on each disk, in GB")
    expect(field).to_have_value("100")
    field.fill("400")

    said = page.locator('#you [data-dk="would"]')
    expect(said).to_contain_text(answer["titles"][0]["title"])
    expect(said).to_contain_text(_SIZE)

    page.locator("#you [data-you-back]").click()

    expect(_view(page, "settings")).to_be_visible()
    assert saves == []
    assert _saved(watch_state, "keep_free_gb") == "100"
    assert _evicted(watch_state) == before


@pytest.mark.parametrize("watch_state", ["household_nzbget"], indirect=True)
def test_while_nzbget_is_silent_the_tiles_say_so_and_downloads_go_on_once_it_answers(
    page: Any, watch_state: WatchApp
) -> None:
    silent = "NZBGet isn’t answering"
    page.goto(f"{watch_state.url}/?you=settings")
    tiles = _view(page, "settings")
    expect(tiles.locator('a[data-tile="connections"]')).to_contain_text(silent)
    expect(tiles.locator('a[data-tile="downloads"]')).to_contain_text(silent)

    tiles.locator('a[data-tile="downloads"]').click()
    downloads = _view(page, "downloads")
    running = downloads.locator(".sh", has_text="The Hollow Archive")
    expect(running).to_contain_text("On hold")
    downloads.get_by_role("link", name="Open NZBGet").click()
    expect(_view(page, "downloads/nzbget")).to_be_visible()

    watch_state.step()
    page.locator("#you [data-you-back]").click()

    expect(running).not_to_contain_text("On hold", timeout=20_000)
    expect(downloads.get_by_role("link", name="Open NZBGet")).to_have_count(0)


def _switch(page: Any) -> Any:
    return page.get_by_role("switch", name="Automatic eviction")


def _question(page: Any) -> Any:
    return page.locator(".ui-confirm-overlay:not(.is-leaving)")


def _press(page: Any, button: Any) -> None:
    expect(button).to_be_visible()
    # A press on what has only just been drawn is dropped (core/dom.js).
    page.clock.run_for(500)
    button.click()


def _say_no(page: Any) -> None:
    _press(page, _question(page).get_by_role("button", name="Cancel"))
    expect(_question(page)).to_have_count(0)


@pytest.mark.parametrize("watch_state", ["household_near"], indirect=True)
@pytest.mark.parametrize("preview", ["answers", "fails"])
def test_switching_eviction_on_asks_first_and_a_no_leaves_it_off(
    page: Any, watch_state: WatchApp, preview: str
) -> None:
    answer = _would_go(watch_state, {"eviction_mode": "on"})
    before = _evicted(watch_state)
    saves = _saves(page)
    if preview == "fails":
        page.route("**/api/dashboard/would-go", lambda route: route.fulfill(status=500))
    page.goto(f"{watch_state.url}/?you=storage")
    expect(_switch(page)).not_to_be_checked()

    _switch(page).click()

    if preview == "fails":
        expect(_question(page)).to_contain_text("can’t tell what would go")
    else:
        expect(_question(page)).to_contain_text(answer["titles"][0]["title"])
        expect(_question(page)).to_contain_text(_SIZE)
    _say_no(page)
    expect(_switch(page)).not_to_be_checked()
    assert saves == []
    assert _saved(watch_state, "eviction_mode") == "off"
    assert _evicted(watch_state) == before


@pytest.mark.parametrize("watch_state", ["household_near"], indirect=True)
def test_an_undo_that_would_switch_eviction_back_on_asks_first(
    page: Any, watch_state: WatchApp
) -> None:
    before = _evicted(watch_state)
    page.goto(f"{watch_state.url}/?you=storage")
    _switch(page).click()
    _press(page, _question(page).get_by_role("button", name="Save and evict"))
    # The state's evening is long after the sign-in, so the save wants the password.
    password = page.locator(".reauth-sheet input")
    password.fill(watch_state.people["amy"]["password"])
    password.press("Enter")
    expect(page.get_by_text("Automatic eviction is on")).to_be_visible()
    _press(page, _switch(page))
    expect(page.get_by_text("Automatic eviction is off")).to_be_visible()

    # The newest message's Undo is the one that names the key for it.
    _press(page, page.get_by_role("button", name=re.compile(r"^Undo \(")))

    expect(_question(page)).to_contain_text("Undo and evict")
    _say_no(page)
    expect(_switch(page)).not_to_be_checked()
    assert _saved(watch_state, "eviction_mode") == "off"
    assert _evicted(watch_state) == before
