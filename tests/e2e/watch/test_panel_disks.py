"""Several disks in the panel, in a real browser against the stand-in app: adding one, the
questions about one that is away, stopping the use of one, and one disk as before. Each press is
answered by the real routes, over the states' own folders."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.states_disks import NEW_DISK, PLEX_ALIAS

pytestmark = pytest.mark.e2e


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


# Pressed by key throughout: a click on what has only just been drawn is thrown away, as meant.
def _panel(page: Any) -> Any:
    return page.locator("#you")


def _disks(app: WatchApp) -> dict[str, str]:
    """Each listed disk's state, by its name."""
    answer = app.get_json("/api/disks", who="amy")
    return {disk["name"]: disk["state"] for disk in answer["disks"]}


def _pick(page: Any, watch_state: WatchApp) -> None:
    page.goto(f"{watch_state.url}/?you=storage/add")
    _panel(page).locator("button.gl-row", has_text=NEW_DISK).press("Enter")


@pytest.mark.parametrize("watch_state", ["disks_add"], indirect=True)
def test_a_disk_is_added_to_ready_and_listed(page: Any, watch_state: WatchApp) -> None:
    _pick(page, watch_state)
    _panel(page).get_by_role("button", name="Add this disk").press("Enter")

    expect(_panel(page)).to_contain_text(f"{NEW_DISK} is ready", timeout=30_000)
    assert _disks(watch_state)[NEW_DISK] == "ok"


def _finish_adding(page: Any) -> None:
    _panel(page).get_by_role("button", name="Add this disk").press("Enter")
    _panel(page).get_by_role("button", name="Done").press("Enter", timeout=30_000)
    expect(_panel(page).locator(".dk-disk", has_text=NEW_DISK)).to_be_visible()


@pytest.mark.parametrize("watch_state", ["disks_add"], indirect=True)
def test_done_leaves_the_finished_page_out_of_the_way_back(
    page: Any, watch_state: WatchApp
) -> None:
    back = _panel(page).locator("[data-you-back]")
    page.goto(f"{watch_state.url}/?you=storage")
    _panel(page).get_by_role("link", name="Add a disk").press("Enter")
    _panel(page).locator("button.gl-row", has_text=NEW_DISK).press("Enter")
    _finish_adding(page)

    expect(back).to_have_text("Settings")
    back.press("Enter")
    expect(page).to_have_url(f"{watch_state.url}/settings")


@pytest.mark.parametrize("watch_state", ["disks_add"], indirect=True)
def test_done_reached_by_address_leads_back_to_settings(page: Any, watch_state: WatchApp) -> None:
    _pick(page, watch_state)
    page.goto(f"{watch_state.url}/?you=storage/add/what")
    _finish_adding(page)

    expect(_panel(page).locator("[data-you-back]")).to_have_text("Settings")


@pytest.mark.parametrize("watch_state", ["disks_add"], indirect=True)
def test_done_in_a_pane_opened_at_add_a_disk_leads_back_to_settings(
    page: Any, watch_state: WatchApp
) -> None:
    _pick(page, watch_state)
    _finish_adding(page)

    expect(_panel(page).locator("[data-you-back]")).to_have_text("Settings")


@pytest.mark.parametrize("watch_state", ["disks_add_plex_fails"], indirect=True)
def test_where_plex_cannot_find_it_a_typed_path_sets_the_disk_up(
    page: Any, watch_state: WatchApp
) -> None:
    _pick(page, watch_state)
    _panel(page).get_by_role("button", name="Add this disk").press("Enter")
    expect(_panel(page)).to_contain_text(f"Plex can’t find {NEW_DISK}", timeout=30_000)

    _panel(page).get_by_label("Where Plex sees it").fill(PLEX_ALIAS)
    _panel(page).get_by_role("button", name="Try again").press("Enter")
    expect(_panel(page)).to_contain_text(f"{NEW_DISK} is ready", timeout=30_000)
    assert _disks(watch_state)[NEW_DISK] == "ok"


@pytest.mark.parametrize("watch_state", ["disks_add_no_leave"], indirect=True)
def test_without_leave_to_delete_there_the_disk_cannot_be_added(
    page: Any, watch_state: WatchApp
) -> None:
    _pick(page, watch_state)

    expect(_panel(page)).to_contain_text(f"mediaman may not delete on {NEW_DISK}")
    expect(_panel(page)).to_contain_text(f"/{NEW_DISK}/films")
    expect(_panel(page).get_by_role("button", name="Add this disk")).to_have_count(0)


@pytest.mark.parametrize("watch_state", ["disks_asked"], indirect=True)
def test_coming_back_ends_the_question_and_the_disk_is_waited_for(
    page: Any, watch_state: WatchApp
) -> None:
    # A phone, where the card is far below the question.
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{watch_state.url}/?you=storage")
    _panel(page).get_by_role("button", name="Coming back").press("Enter")

    expect(_panel(page)).to_contain_text("You said it is coming back, so mediaman waits.")
    expect(_panel(page)).not_to_contain_text("Is Passport coming back?")
    # The keyboard goes on from the disk that was answered for.
    card = _panel(page).locator("a.dk-disk", has_text="Passport")
    expect(card).to_be_focused()
    expect(card).to_be_in_viewport(ratio=0.9)


@pytest.mark.parametrize("watch_state", ["disks_asked"], indirect=True)
def test_gone_for_good_is_asked_twice_and_for_the_password(
    page: Any, watch_state: WatchApp
) -> None:
    page.goto(f"{watch_state.url}/?you=storage")
    _panel(page).get_by_role("button", name="Gone for good").press("Enter")
    question = page.get_by_role("alertdialog", name="Is Passport gone for good?")
    expect(question).to_contain_text("2 kept titles are downloaded again by themselves.")
    assert _disks(watch_state)["Passport"] == "away"
    capture.wait_for_keyboard(question)
    question.get_by_role("button", name="Gone for good").press("Enter")

    reauth = page.locator(".reauth-sheet")
    reauth.locator("input[type=password]").fill(watch_state.people["amy"]["password"])
    reauth.get_by_role("button", name="Confirm").press("Enter")

    cards = _panel(page).locator(".dk-disk")
    expect(cards.filter(has_text="Passport")).to_have_count(0)
    expect(cards).to_have_count(3)
    assert _disks(watch_state)["Passport"] == "gone"


@pytest.mark.parametrize("watch_state", ["disks_full"], indirect=True)
def test_stopping_a_disk_with_too_little_room_elsewhere_can_be_cancelled(
    page: Any, watch_state: WatchApp
) -> None:
    page.goto(f"{watch_state.url}/?you=storage")
    _panel(page).locator("a.dk-disk", has_text="Media").press("Enter")
    stop = _panel(page).get_by_role("button", name="Stop using it")
    stop.press("Enter")
    question = page.get_by_role("alertdialog", name="The other disks have too little room")
    expect(question).to_contain_text("mediaman would evict about")
    question.get_by_role("button", name="Cancel").press("Enter")

    expect(question).to_have_count(0)
    expect(stop).to_be_visible()
    assert _disks(watch_state)["Media"] == "ok"


@pytest.mark.parametrize("watch_state", ["disks_restart"], indirect=True)
def test_a_disk_only_plex_can_read_asks_for_a_restart_and_nothing_else(
    page: Any, watch_state: WatchApp
) -> None:
    page.goto(f"{watch_state.url}/?you=storage")

    expect(_panel(page)).to_contain_text("Passport is back, but mediaman can’t see it yet")
    expect(_panel(page)).to_contain_text("Restart mediaman")
    expect(_panel(page)).not_to_contain_text("coming back?")
    expect(_panel(page).get_by_role("button", name="Gone for good")).to_have_count(0)


@pytest.mark.parametrize("watch_state", ["disks_one"], indirect=True)
def test_one_disk_reads_as_before_and_offers_to_add_another(
    page: Any, watch_state: WatchApp
) -> None:
    page.goto(f"{watch_state.url}/?you=storage")

    expect(_panel(page)).to_contain_text("goes only when a disk needs room")
    expect(_panel(page).get_by_role("link", name="Add a disk")).to_be_visible()
    expect(_panel(page).locator("a.dk-disk")).to_have_count(0)


@pytest.mark.parametrize("watch_state", ["disks_add_plex_fails"], indirect=True)
def test_a_disk_that_cannot_be_set_up_is_given_up_and_offered_again(
    page: Any, watch_state: WatchApp
) -> None:
    _pick(page, watch_state)
    _panel(page).get_by_role("button", name="Add this disk").press("Enter")
    expect(_panel(page)).to_contain_text(f"Plex can’t find {NEW_DISK}", timeout=30_000)

    _panel(page).get_by_role("button", name="Don’t add it").press("Enter")
    expect(page.get_by_text(f"{NEW_DISK} was not added")).to_be_visible(timeout=30_000)
    page.goto(f"{watch_state.url}/?you=storage/add")
    expect(_panel(page).locator("button.gl-row", has_text=NEW_DISK)).to_contain_text("free of")


# Longer than any screen is wide, with nowhere to break but at the folders.
_LONG_LINE = "MEDIAMAN_DELETE_ROOTS: " + ":".join(
    f"/disks/{name}/{kind}"
    for name in ("Media", "Archive", "Passport")
    for kind in ("films", "tv", "anime")
)


def _with_a_long_line(route: Any) -> None:
    """The server's own answer, with leave to delete missing and a long line that gives it."""
    response = route.fetch()
    answer = response.json()
    if "/api/setup/state" in route.request.url:
        answer["delete"] = {"state": "none", "line": _LONG_LINE}
    else:
        for disk in answer["disks"]:
            if disk.get("no_leave"):
                disk["delete_line"] = _LONG_LINE
    route.fulfill(response=response, json=answer)


@pytest.mark.parametrize("width", ["390", "1280"])
@pytest.mark.parametrize(
    ("watch_state", "place"),
    [
        ("disks_one", "show how"),
        ("disks_four", "show how"),
        ("disks_one", "setup"),
        ("disks_add_no_leave", "adding"),
    ],
    indirect=["watch_state"],
)
def test_a_long_line_to_copy_stays_on_the_screen(
    browser: Any, watch_state: WatchApp, place: str, width: str
) -> None:
    context = capture.new_context(
        browser,
        watch_state.url,
        token=watch_state.token("amy"),
        reduced=True,
        viewport=width,
        scale=1,
    )
    page = context.new_page()
    page.route("**/api/setup/state*", _with_a_long_line)
    page.route("**/api/disks/candidates", _with_a_long_line)
    if place == "adding":
        _pick(page, watch_state)
        line = _panel(page).locator(".dk-how")
    elif place == "setup":
        page.goto(f"{watch_state.url}/?you=settings/setup")
        _panel(page).locator('[aria-controls="fs-row-delete"]').press("Enter")
        line = _panel(page).locator("#fs-row-delete .fs-copy")
    else:
        page.goto(f"{watch_state.url}/?you=storage")
        _panel(page).get_by_role("button", name="More").press("Enter")
        _panel(page).get_by_role("button", name="Show how").press("Enter")
        line = _panel(page).locator("#dk-how")

    expect(line).to_be_visible()
    expect(line).to_contain_text("MEDIAMAN_DELETE_ROOTS")
    box = line.bounding_box()
    assert box["x"] + box["width"] <= int(width)
    capture.close(page)


@pytest.mark.parametrize("width", [320, 390])
@pytest.mark.parametrize("watch_state", ["disks_asked"], indirect=True)
def test_both_answers_stay_within_the_question_on_a_narrow_screen(
    page: Any, watch_state: WatchApp, width: int
) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{watch_state.url}/?you=storage")
    note = _panel(page).locator(".st-note", has_text="coming back")
    expect(note).to_be_visible()

    around = note.bounding_box()
    first, last = [button.bounding_box() for button in note.locator(".gl-btn").all()]
    right = around["x"] + around["width"] - last["x"] - last["width"]
    assert first["x"] - around["x"] >= 16 and right >= 16


@pytest.mark.parametrize("watch_state", ["disks_empty", "disks_left"], indirect=True)
def test_the_stand_in_disks_have_no_more_to_give_than_they_hold(watch_state: WatchApp) -> None:
    stats = watch_state.get_json("/api/dashboard/stats", who="amy")

    for disk in stats["storage"]["disks"]:
        assert disk["available_bytes"] <= disk["total_bytes"]


@pytest.mark.parametrize("watch_state", ["disks_asked"], indirect=True)
def test_a_tap_on_coming_back_leaves_the_page_where_it_was(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser,
        watch_state.url,
        token=watch_state.token("amy"),
        reduced=True,
        viewport="390",
        scale=1,
    )
    page = context.new_page()
    page.goto(f"{watch_state.url}/?you=storage")
    button = _panel(page).get_by_role("button", name="Coming back")
    expect(_panel(page).locator("a.dk-disk", has_text="Passport")).to_have_count(1)
    button.tap()

    expect(_panel(page)).to_contain_text("You said it is coming back, so mediaman waits.")
    expect(_panel(page)).not_to_contain_text("Is Passport coming back?")
    scrolled = (
        "you => [...you.querySelectorAll('*')].reduce((most, n) => Math.max(most, n.scrollTop), 0)"
    )
    assert _panel(page).evaluate(scrolled) == 0
    capture.close(page)


@pytest.mark.parametrize("watch_state", ["disks_asked"], indirect=True)
def test_after_coming_back_on_its_page_a_second_press_does_nothing(
    page: Any, watch_state: WatchApp
) -> None:
    page.goto(f"{watch_state.url}/?you=storage")
    _panel(page).locator("a.dk-disk", has_text="Passport").press("Enter")
    _panel(page).get_by_role("button", name="Coming back").press("Enter")

    said = _panel(page).locator('[data-dk="disk"]').get_by_text("so mediaman waits")
    expect(said).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("alertdialog")).to_have_count(0)
