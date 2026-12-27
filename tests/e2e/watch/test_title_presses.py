"""The presses of a title's page on the real app: a film is asked for, cancelled at the press, asked
for again by Undo and landed, with no Get between; another copy of it is got by one press; and a
show nobody has asked for shows its episodes."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

FILM = "The Lantern Keepers"
# Every word the title's one button says, as it says it.
_LISTEN = """() => {
  window.saidByButton = [];
  const note = () => {
    const b = document.querySelector('.ttl-go');
    const said = b && !b.hidden ? b.textContent : '';
    if (said && said !== window.saidByButton.at(-1)) window.saidByButton.push(said);
  };
  note();
  new MutationObserver(note).observe(document.body, {
    subtree: true, childList: true, characterData: true, attributes: true,
  });
}"""


@pytest.fixture
def who() -> str:
    """An admin, where a test does not say."""
    return "amy"


@pytest.fixture(params=["390", "1280"])
def page(browser: Any, watch_app: WatchApp, who: str, request: Any) -> Iterator[Any]:
    context = capture.new_context(
        browser, watch_app.url, viewport=request.param, token=watch_app.token(who), clock=False
    )
    page = context.new_page()
    page.route("**/api/watch/tracks/*", lambda route: route.fulfill(json={"remembered": False}))
    page.at = f"{who}-{browser.browser_type.name}-{request.param}"
    yield page
    capture.close(page)


def _button(page: Any, said: str) -> None:
    page.wait_for_function(
        "said => new RegExp(said).test((document.querySelector('.ttl-go') || {}).textContent)",
        arg=said,
        timeout=40_000,
    )


def _shot(page: Any, frames: Path, name: str) -> None:
    page.wait_for_timeout(500)
    page.screenshot(path=str(frames / f"{name}-{page.at}.png"))


@pytest.mark.parametrize(("who", "press"), [("amy", "stop"), ("bob", "forget")])
def test_a_film_is_cancelled_at_the_press_and_lands_with_no_get_between(
    page: Any, watch_app: WatchApp, frames: Path, press: str
) -> None:
    page.goto(f"{watch_app.url}/movie/the-lantern-keepers-2019-tmdb6001")
    _button(page, "^Get it back$")
    _shot(page, frames, "film-1-get")
    page.click(".ttl-go")
    cancel = page.locator(".ttl-cancel")
    cancel.wait_for()
    _shot(page, frames, "film-2-asked")
    watch_app.download(FILM, "downloading", 40)
    _button(page, "40%")
    _shot(page, frames, "film-3-downloading")

    with page.expect_response(
        re.compile(rf"/api/downloads/movie-6001/{press}$"), timeout=3000
    ) as sent:
        cancel.click()
    assert sent.value.status == 200
    _button(page, "^Get it back$")
    _shot(page, frames, "film-4-cancelled")
    page.get_by_role("button", name="Undo").click()
    cancel.wait_for()

    page.evaluate(_LISTEN)
    watch_app.download(FILM, "downloading", 90)
    _button(page, "90%")
    watch_app.download(FILM, "ready")
    _button(page, "^(Play|Resume)")
    said = page.evaluate("() => window.saidByButton")
    assert not [s for s in said if s.startswith("Get it") or s == "Up next"], said
    assert not cancel.is_visible()
    _shot(page, frames, "film-5-here")


def test_a_cancel_of_what_has_just_arrived_says_so(
    page: Any, watch_app: WatchApp, frames: Path
) -> None:
    page.goto(f"{watch_app.url}/movie/the-lantern-keepers-2019-tmdb6001")
    _button(page, "^Get it back$")
    page.wait_for_timeout(450)  # the page drops a tap on a button that has only just appeared
    page.click(".ttl-go")
    page.locator(".ttl-cancel").wait_for()

    def lands_first(route: Any) -> None:
        watch_app.download(FILM, "ready")
        route.continue_()

    page.route("**/api/downloads/*/stop", lands_first)
    page.click(".ttl-cancel")
    page.get_by_text(f"{FILM} is already here").wait_for()
    _shot(page, frames, "film-6-too-late")
    _button(page, "^(Play|Resume)")


def test_one_press_gets_another_copy(page: Any, watch_app: WatchApp, frames: Path) -> None:
    page.goto(f"{watch_app.url}/")
    asked = []
    swap: dict[str, Any] = {"step": None, "reason": None, "tried": False}

    def answer(route: Any) -> None:
        if route.request.method == "POST":
            asked.append(route.request.url)
            swap.update(step="looking", tried=True)
        route.fulfill(json={"ok": True, **swap})

    page.route("**/api/watch/another-copy/*", answer)
    page.goto(f"{watch_app.url}/show/little-hours-3015")
    page.locator(".sl .watch-eprow .ep-more").first.click()
    _shot(page, frames, "copy-1-more")
    page.get_by_text("Something’s wrong").click()
    page.get_by_text("Looking for another copy").first.wait_for()
    assert len(asked) == 1
    _shot(page, frames, "copy-2-looking")
    swap.update(step="done", reason="The new copy is in.")
    page.get_by_role("link", name="Play", exact=True).last.wait_for(timeout=10_000)
    _shot(page, frames, "copy-3-in")


@pytest.mark.parametrize("who", ["amy", "bob"])
def test_a_show_nobody_asked_for_shows_its_episodes_and_a_season_is_got_and_cancelled(
    page: Any, watch_app: WatchApp, frames: Path, who: str
) -> None:
    page.goto(f"{watch_app.url}/show/low-tide-radio-tmdb{_low_tide()}")
    season = page.locator(".tl-seasons")
    season.locator(".ep-miss").first.wait_for()
    _shot(page, frames, "show-1-episodes")
    season.locator(".sl-strip button").click()
    # A viewer cancels their whole request, by the title's one button.
    cancel = season.locator(".sl-strip button") if who == "amy" else page.locator(".ttl-cancel")
    cancel.filter(has_text="Cancel").wait_for(timeout=20_000)
    # Its episodes say it too.
    season.get_by_text("Looking for it").first.wait_for()
    assert not season.get_by_text("Not fetched").count()
    _shot(page, frames, "show-2-coming")
    cancel.filter(has_text="Cancel").click()
    season.get_by_role("button", name="Get", exact=False).first.wait_for(timeout=20_000)
    _shot(page, frames, "show-3-cancelled")

    route = "/wanted" if who == "amy" else "/api/search/download"
    with page.expect_response(lambda r: r.request.method == "POST" and route in r.url) as again:
        page.get_by_role("button", name="Undo").click()
    assert again.value.status == 200, again.value.text()
    cancel.filter(has_text="Cancel").wait_for(timeout=20_000)


def test_a_season_cancelled_part_way_says_what_had_arrived(
    page: Any, watch_app: WatchApp, frames: Path
) -> None:
    page.goto(f"{watch_app.url}/show/low-tide-radio-tmdb{_low_tide()}")
    season = page.locator(".tl-seasons")
    season.locator(".sl-strip button").click()
    cancel = season.get_by_role("button", name="Cancel")
    cancel.wait_for(timeout=20_000)

    pressed: list[str] = []

    def note_press(route: Any) -> None:
        pressed.append(route.request.url)
        route.continue_()

    def two_are_here(route: Any) -> None:
        # The page asks by itself too. Told before the press that two had arrived, it would
        # have nothing left to count as arrived.
        if not pressed:
            route.continue_()
            return
        # The stand-in engine lands a season whole: two of its episodes are said to be in.
        answer = route.fetch()
        said = answer.json()
        first = next(s for s in said.get("now", said)["seasons"] if s["number"] == 1)
        first.update(have=2, status="partly_held")
        route.fulfill(response=answer, json=said)

    page.route(re.compile(r"/api/watch/title/tmdb-tv-\d+(/now)?$"), two_are_here)
    page.route("**/api/watch/manage/*/wanted", note_press)
    cancel.click()
    page.get_by_text("Season 1: 2 arrived, the rest is cancelled").wait_for()
    # On a phone the facts stand on a line of their own.
    season.locator(":is(.sh__facts, .sa-line):visible").get_by_text(re.compile("^2 of ")).wait_for()
    season.locator(".sl-strip button", has_text="Get").wait_for()
    assert not season.get_by_role("button", name="Cancel").count()
    _shot(page, frames, "show-4-part-way")


def _low_tide() -> int:
    from tests.e2e.watch import states

    tvdb = states.title_ids("Low Tide Radio · Season 1")[1]
    assert tvdb is not None
    return states.show_tmdb(tvdb)


def test_an_admin_s_page_asks_nothing_and_offers_nothing_to_tune(
    page: Any, watch_app: WatchApp, frames: Path
) -> None:
    page.goto(f"{watch_app.url}/show/little-hours-3015")
    page.wait_for_selector(".sl .watch-eprow")
    _shot(page, frames, "page-show")

    text = page.locator("#ttl").inner_text()

    assert not [w for w in ("Needs you", "Refused", "Look for it", "Keep looking") if w in text]
