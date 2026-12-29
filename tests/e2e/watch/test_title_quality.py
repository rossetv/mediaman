"""A quality of its own for one title, in real browsers: chosen on Libraries, kept for that title
alone, told on its page, and gone once it gets what its library gets again; and the way there from
the title's page and back to it."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.usefixtures("watch_state"),
    pytest.mark.parametrize("watch_state", ["files_titles"], indirect=True),
]

#: The view of Libraries that a title's quality, and the search for one, stand in.
VIEW = '#you .you-view[data-view="settings/libraries/*"]'
FILM = ("movie-1021", "Copper Lane")
SHOW = ("show-3014", "Brightwater")
#: The quality the view of a title stands at.
PICKED = f"{VIEW} [role='radiogroup'][aria-label='Quality'] [aria-checked='true']"


def _pick(page: Any, quality: str, said: str = "") -> None:
    """Press *quality* in the view of a title, and wait until it is *said* to be saved."""
    group = page.locator(VIEW).get_by_role("radiogroup", name="Quality")
    group.get_by_role("radio", name=quality).click()
    expect(page.get_by_text(said or f"Quality is {quality}.")).to_be_visible()


def _row(page: Any, name: str) -> Any:
    """A title's row on Libraries and in its search: its name, its library and what it gets."""
    return page.locator("#you").get_by_role("button", name=re.compile(f"^{name}"))


def _title_page(page: Any, app: WatchApp, path: str) -> Any:
    """The quality a title's page tells an admin."""
    page.goto(app.url + path)
    return page.locator(".adm-card [data-k='quality'] .yo-row__value")


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("Copper Lane", "/movie/copper-lane-2021-1021"),
        ("Brightwater", "/show/brightwater-3014"),
    ],
    ids=["film", "show"],
)
def test_a_title_keeps_a_quality_of_its_own_until_it_gets_its_library_s_again(
    browser: Any, watch_state: WatchApp, name: str, path: str
) -> None:
    def stored() -> dict[str, Any]:
        return watch_state.get_json("/api/engine/quality-files", who="amy")

    before = stored()
    assert name not in [t["name"] for t in before["own"]]
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy")
    )
    page = context.new_page()
    choose = page.locator('#you [data-you-go="settings/libraries/choose"]')
    try:
        page.goto(f"{watch_state.url}/?you=settings/libraries")
        choose.click()
        page.get_by_role("textbox", name="Search your titles").fill(name)
        expect(_row(page, name)).to_contain_text("Full HD")
        _row(page, name).click()
        page.get_by_role("menuitemradio", name=re.compile("^4K")).click()
        expect(page.get_by_text(f"{name} is looked for in 4K.")).to_be_visible()

        after = stored()
        own = [t for t in after["own"] if t not in before["own"]]
        assert [t["name"] for t in own] == [name]
        assert len(after["own"]) == len(before["own"]) + 1
        assert after["libraries"] == before["libraries"]
        made = next(p for p in after["profiles"] if p["id"] == own[0]["profile_id"])
        assert made["max_quality"] == "Bluray-2160p"
        assert [p for p in after["profiles"] if p != made] == before["profiles"]

        # Libraries lists it among the titles with a quality of their own.
        page.goto(f"{watch_state.url}/?you=settings/libraries")
        expect(_row(page, name)).to_contain_text("4K")
        expect(_title_page(page, watch_state, path)).to_have_text("4K, its own")

        page.goto(f"{watch_state.url}/?you=settings/libraries/title-{own[0]['ref'][5:]}")
        page.locator(VIEW).get_by_role("button", name=re.compile("^Same as ")).click()
        expect(page.get_by_text(re.compile(f"^{name} gets the same as .* now"))).to_be_visible()
        assert stored()["own"] == before["own"]
        page.goto(f"{watch_state.url}/?you=settings/libraries")
        expect(choose).to_be_visible()
        expect(_row(page, name)).to_have_count(0)
        expect(_title_page(page, watch_state, path)).to_have_text("Full HD")
    finally:
        capture.close(page)


@pytest.fixture(params=["390", "1280"])
def page(request: Any, browser: Any, watch_state: WatchApp) -> Iterator[Any]:
    context = capture.new_context(
        browser,
        watch_state.url,
        viewport=request.param,
        token=watch_state.token("amy"),
        clock=False,
    )
    page = context.new_page()
    yield page
    capture.close(page)


def _open(page: Any, app: WatchApp, ref: str) -> None:
    """The title over Watch, as a press on its card opens it."""
    page.goto(f"{app.url}/")
    page.wait_for_function("() => window.MMWatch && MMWatch.detail")
    page.evaluate("(ref) => MMWatch.detail.open(ref, {})", ref)
    page.wait_for_selector(
        ".adm-side [data-k='manage']:visible, .adm-side [data-k='quality']:visible"
    )


def _press_row(page: Any) -> None:
    """The Quality row, in the card beside the text or, on a phone, in its sheet."""
    if page.locator(".adm-one").is_visible():
        page.locator(".adm-one").click()
        page.wait_for_selector("#title-sheet")
        page.locator("#title-sheet [data-k='quality']").click()
    else:
        page.locator(".adm-card [data-k='quality']").click()


def _back_on_the_page(page: Any, says: str) -> None:
    page.wait_for_selector("#you", state="hidden")
    page.wait_for_selector("#title-sheet", state="detached")
    page.wait_for_selector(
        f".adm-side :is(.adm-one, .adm-card [data-k='quality']):visible:has-text('{says}')"
    )
    # Neither the page nor the profile button behind it: the control that led away has the focus.
    page.wait_for_function(
        "() => ['manage', 'quality'].includes(document.activeElement.getAttribute('data-k'))"
    )


@pytest.mark.parametrize(("ref", "name"), [FILM, SHOW])
def test_the_row_opens_the_title_in_settings_and_back_shows_what_it_gets_now(
    page: Any, watch_state: WatchApp, ref: str, name: str
) -> None:
    _open(page, watch_state, ref)
    at = page.url
    page.wait_for_selector(".adm-side:has-text('Full HD')")
    # Once its picture has settled how high it stands.
    capture.settle(page)
    page.evaluate("() => { document.getElementById('ttl').scrollTop = 150; }")
    # Where it was scrolled to as the row was pressed.
    page.evaluate(
        "() => addEventListener('click', (e) => { if (e.target.closest('[data-k=quality]'))"
        " window.stood = document.getElementById('ttl').scrollTop; }, true)"
    )

    _press_row(page)
    page.wait_for_selector(f"{PICKED}:has-text('Full HD')")
    wide = page.viewport_size["width"] > 999
    assert page.locator(".you__back-label").inner_text() == (name if wide else "Back")
    assert page.evaluate("() => !!document.activeElement.closest('#you')")
    _pick(page, "4K")

    page.go_back()
    _back_on_the_page(page, "4K, its own")
    assert page.url == at
    # There again, but for the little it moves as it is read anew while it comes in.
    assert page.evaluate("() => window.stood") > 100
    assert page.evaluate(
        "() => Math.abs(document.getElementById('ttl').scrollTop - window.stood) < 60"
    )
    # One step more and the title is closed: nothing was left between.
    page.go_back()
    page.wait_for_selector("#ttl", state="hidden")


def test_the_panes_own_back_leads_to_the_title_after_a_reload_too(
    page: Any, watch_state: WatchApp
) -> None:
    _open(page, watch_state, FILM[0])
    at = page.url
    _press_row(page)
    page.wait_for_selector(PICKED)
    page.locator("[data-you-back]").click()
    _back_on_the_page(page, "Full HD")

    _press_row(page)
    page.wait_for_selector(PICKED)
    page.reload()
    page.wait_for_selector(PICKED)
    page.wait_for_selector(f"#you h2:visible:text-is('{FILM[1]}')")
    page.locator("[data-you-back]").click()
    page.wait_for_selector("#you", state="hidden")
    page.wait_for_selector("#ttl-title:has-text('Copper Lane')")
    assert page.url == at


def test_a_page_loaded_again_with_its_sheet_open_is_left_and_come_back_to_in_one_press_each(
    page: Any, watch_state: WatchApp
) -> None:
    _open(page, watch_state, FILM[0])
    at = page.url
    one = page.locator(".adm-one")
    (one if one.is_visible() else page.locator(".adm-card [data-k='keep']")).click()
    page.wait_for_selector("#title-sheet")
    page.reload()
    page.wait_for_selector(
        ".adm-side :is(.adm-one, [data-k='quality']):visible:has-text('Full HD')"
    )
    page.wait_for_function("() => !history.state.mmSheet")

    # On a phone the row is in a sheet again, opened over the title loaded with one.
    _press_row(page)
    page.wait_for_selector(PICKED)
    _pick(page, "4K")
    page.go_back()
    _back_on_the_page(page, "4K, its own")
    assert page.url == at
    page.go_back()
    page.wait_for_selector("#ttl", state="hidden")


def test_a_library_with_no_rules_is_no_dead_end(page: Any, watch_state: WatchApp) -> None:
    with contextlib.closing(sqlite3.connect(watch_state.data / "mediaman.db", timeout=20)) as conn:
        conn.execute("UPDATE engine_library_settings SET profile_id = NULL")
        conn.commit()
    _open(page, watch_state, FILM[0])
    _press_row(page)
    page.wait_for_selector(f"{VIEW} :text('Not set yet, so nothing is downloaded')")
    # The choice the page starts at is a choice too.
    _pick(page, "Full HD", f"{FILM[1]} is looked for in Full HD.")
    page.go_back()
    _back_on_the_page(page, "Full HD, its own")


def test_a_viewer_has_no_row_and_the_server_refuses_them(
    browser: Any, watch_state: WatchApp
) -> None:
    facts = watch_state.get_json(f"/api/watch/admin/title/{FILM[0]}", who="amy")
    place = facts["engine"]["quality_page"]
    title = place.rpartition("title-")[2]
    assert watch_state.get(f"/api/watch/admin/title/{FILM[0]}", who="bob")[0] == 403
    assert watch_state.get(f"/api/engine/quality-files/titles/tmdb-{title}", who="bob")[0] == 403
    change = {"profile_id": None}
    assert watch_state.post(f"/api/watch/manage/{FILM[0]}/profile", change, who="bob")[0] == 403

    context = capture.new_context(
        browser, watch_state.url, token=watch_state.token("bob"), clock=False
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/movie/copper-lane-2021-1021")
        page.wait_for_selector("#ttl .ttl-go")
        capture.settle(page)
        assert page.locator(".adm-side, [data-k='quality']").count() == 0
        page.goto(f"{watch_state.url}/?you={place}")
        page.wait_for_selector("#watch-browse")
        assert page.locator("#you").is_hidden()
    finally:
        capture.close(page)
