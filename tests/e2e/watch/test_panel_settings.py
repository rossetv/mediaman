"""The panel's ways of saving, in a real browser against the stand-in app: a change saved at once
and undone, an address that waits for its Save and for the person to say it is them, and a key the
service turns down."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.usefixtures("watch_state"),
    pytest.mark.parametrize("watch_state", ["household"], indirect=True),
]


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


def _saved(app: WatchApp, key: str) -> Any:
    return app.get_json("/api/settings", who="amy").get(key)


def test_a_day_of_the_weekly_email_is_saved_at_once_and_undo_brings_the_old_one_back(
    page: Any, watch_state: WatchApp
) -> None:
    before = _saved(watch_state, "scan_day") or "mon"
    new, name = ("fri", "Friday") if before != "fri" else ("thu", "Thursday")
    page.goto(f"{watch_state.url}/?you=settings/email")
    day = page.get_by_label("Weekly email day")
    expect(day).to_have_value(before)

    day.click()
    page.get_by_role("menuitemradio", name=name).click()

    expect(page.get_by_text(f"Weekly email goes on {name}")).to_be_visible()
    assert _saved(watch_state, "scan_day") == new
    page.get_by_role("button", name=re.compile("^Undo")).click()
    expect(page.get_by_text("Undone.")).to_be_visible()
    expect(day).to_have_value(before)
    assert (_saved(watch_state, "scan_day") or "mon") == before


def test_a_new_plex_address_is_kept_only_once_save_is_pressed_and_confirmed(
    page: Any, watch_state: WatchApp
) -> None:
    before = _saved(watch_state, "plex_url")
    new = f"{before}/"
    page.goto(f"{watch_state.url}/?you=settings/connections/plex")
    field = page.get_by_role("textbox", name="Plex address")
    expect(field).to_have_value(before)

    field.fill(new)
    page.locator("#you [data-you-back]").click()
    expect(_view(page, "settings")).to_be_visible()
    assert _saved(watch_state, "plex_url") == before

    _view(page, "settings").locator('a[data-tile="connections"]').click()
    field.fill(new)
    # What was said at sign-in holds for a while only.
    watch_state.later(minutes=6)
    page.get_by_role("button", name="Save Plex address").click()
    password = page.locator(".reauth-sheet input")
    password.fill(watch_state.people["amy"]["password"])
    assert _saved(watch_state, "plex_url") == before
    password.press("Enter")

    expect(page.get_by_text("Plex address saved")).to_be_visible()
    assert _saved(watch_state, "plex_url") == new


def test_a_refused_indexer_key_keeps_the_dialog_and_the_old_key(
    page: Any, watch_state: WatchApp
) -> None:
    read = watch_state.get_json("/api/engine/downloading", who="amy")
    indexer = next(i for i in read["indexers"] if i["name"] == "Harbour Index")
    sent: list[Any] = []

    def refuse(route: Any) -> None:
        if route.request.method != "PUT":
            route.fallback()
            return
        sent.append(route.request.post_data_json)
        # The server's own answer to a key the indexer turns down; the stand-in takes any.
        route.fulfill(
            status=422,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": False,
                    "error": "not_working",
                    "field": "key",
                    "message": "indexer.test refuses your key, so nothing was changed.",
                }
            ),
        )

    page.route(re.compile(r"/api/engine/indexers/\d+$"), refuse)
    page.goto(f"{watch_state.url}/?you=downloads/indexer-{indexer['id']}")
    page.get_by_role("button", name="Replace the saved API key").click()
    dialog = page.get_by_role("dialog", name="New API key")
    dialog.get_by_label("API key", exact=True).fill("made-up-key")
    dialog.get_by_role("button", name="Check and save").click()

    expect(dialog).to_contain_text("Harbour Index refused this key.")
    expect(dialog).to_contain_text("Nothing is saved.")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    assert sent == [{"api_key": "made-up-key"}]
    # The key from before is the one asked with, and it answers.
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_role("button", name="Checked")).to_be_visible()
