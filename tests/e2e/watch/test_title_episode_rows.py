"""A title's page on a narrow and a wide screen: an episode's More stands clear of its text, and
under it, and follows a turn of the phone; Back steps out of what is over the page, a view at a
time, before it leaves it, and the Trailer button holds its words."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("watch_state")]

_LONG = "The harbour keeps its own hours and nobody on the night shift will say why. " * 8
# Cut off beside a phone's picture, whole across a phone turned on its side.
_MIDDLING = "The harbour keeps its own hours, and nobody on the night shift will say why."
_WIDTHS = (1440, 820, 390, 360)
# Each pair of boxes, one of More and one of the row's words, that share any room.
_OVERLAPS = """() => [...document.querySelectorAll('.sl .watch-eprow')].flatMap((row) => {
  const more = row.querySelector('.ttl-more');
  if (!more || !more.getClientRects().length) return [];
  const b = more.getBoundingClientRect();
  return [...row.querySelectorAll('.watch-ep__title, .watch-ep__fact, .watch-ep__about')]
    .filter((text) => {
      const t = text.getBoundingClientRect();
      return Math.min(b.right, t.right) - Math.max(b.left, t.left) > 0.5
        && Math.min(b.bottom, t.bottom) - Math.max(b.top, t.top) > 0.5;
    })
    .map((text) => `${more.getAttribute('aria-label')} over ${text.className}`);
})"""
_OFFERED = """() => [...document.querySelectorAll('.sl .watch-eprow')].slice(0, 2)
  .map((row) => !!row.querySelector('.ttl-more').getClientRects().length)"""
# How far right of its text each More stands.
_ASIDE = """() => [...document.querySelectorAll('.sl .watch-eprow')].flatMap((row) => {
  const more = row.querySelector('.ttl-more');
  if (!more || !more.getClientRects().length) return [];
  const about = row.querySelector('.watch-ep__about').getBoundingClientRect();
  return [Math.round(more.getBoundingClientRect().left - about.left)];
})"""
_MIDDLING_OFFERED = """() => !!document.querySelectorAll('.sl .watch-eprow')[2]
  .querySelector('.ttl-more').getClientRects().length"""


def _assisted(route: Any) -> None:
    """The AI to ask, so the title also offers titles like it: the most its buttons have to share."""
    answer = route.fetch()
    route.fulfill(response=answer, json={**answer.json(), "available": True})


def _patched(route: Any) -> None:
    """A trailer, one long description and one short, in the title and in its season's words."""
    answer = route.fetch()
    said = answer.json()
    said["trailer_key"] = "abcdefghijk"
    said["episodes"][0]["summary"] = _LONG
    said["episodes"][1]["summary"] = "Short."
    said["episodes"][2]["summary"] = _MIDDLING
    route.fulfill(response=answer, json=said)


def _drawn(page: Any) -> None:
    """Waits for three frames, as a description is measured in the frames after its width changes.
    Headless WebKit on Linux draws hardly any unless a picture is asked for."""
    page.evaluate(
        "() => { window.frames3 = 0; const tick = () => { if (++window.frames3 < 3) "
        "requestAnimationFrame(tick); }; requestAnimationFrame(tick); }"
    )
    for _ in range(30):
        if page.evaluate("() => window.frames3") == 3:
            return
        page.screenshot()
    raise AssertionError("no frames drawn")


def _sized(page: Any, width: int, height: int) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_timeout(700)
    _drawn(page)


@pytest.fixture
def page(browser: Any, watch_app: WatchApp) -> Iterator[Any]:
    context = capture.new_context(
        browser, watch_app.url, viewport="390", token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    page.route("**/api/search/assist", _assisted)
    page.route("**/api/watch/title/*", _patched)
    page.route("**/api/watch/title/*/season/*", _patched)
    page.route("**/api/watch/tracks/*", lambda route: route.fulfill(json={"remembered": False}))
    page.route(
        "**/api/watch/languages/**",
        lambda route: route.fulfill(json={"languages": [], "copies": []}),
    )
    page.goto(f"{watch_app.url}/")
    page.goto(f"{watch_app.url}/show/little-hours-3015")
    page.wait_for_selector(".sl .watch-eprow .ep-more")
    page.wait_for_timeout(700)
    _drawn(page)
    yield page
    capture.close(page)


def test_more_never_stands_over_an_episodes_text(page: Any) -> None:
    for width in _WIDTHS:
        _sized(page, width, 900)
        assert page.evaluate(_OFFERED) == [True, False], width
        assert page.evaluate(_OVERLAPS) == [], f"folded at {width}"
        more = page.locator(".sl .watch-eprow .ttl-more").first
        more.click()
        page.wait_for_timeout(700)
        assert page.evaluate(_OVERLAPS) == [], f"opened at {width}"
        more.click()
        page.wait_for_timeout(700)


@pytest.mark.parametrize("width", [1280, 844, 390, 340])
def test_more_stands_under_its_own_text(page: Any, width: int) -> None:
    _sized(page, width, 800)
    aside = page.evaluate(_ASIDE)

    assert aside and set(aside) == {0}


def test_a_turned_phone_offers_more_for_what_is_now_cut_off(page: Any) -> None:
    offered = [page.evaluate(_MIDDLING_OFFERED)]
    for size in ((844, 390), (390, 844)):
        _sized(page, *size)
        offered.append(page.evaluate(_MIDDLING_OFFERED))

    assert offered == [True, False, True]


def test_an_opened_description_stays_whole_through_a_turn(page: Any) -> None:
    page.locator(".sl .watch-eprow .ttl-more").first.click()
    page.wait_for_timeout(700)
    _sized(page, 360, 844)
    hidden = page.eval_on_selector(".sl .watch-ep__about", "(t) => t.scrollHeight - t.clientHeight")

    assert hidden <= 1


def _menu(page: Any) -> None:
    page.locator(".sl .watch-eprow .ep-more").first.click()
    page.wait_for_selector("#title-sheet")


def _back(page: Any) -> None:
    page.evaluate("() => history.back()")
    page.wait_for_timeout(500)


def _on_the_title(page: Any) -> bool:
    return "/show/little-hours" in page.url and page.locator(".watch-eprow").first.is_visible()


def test_back_closes_an_episodes_menu_and_stays_on_the_title(
    page: Any, watch_app: WatchApp
) -> None:
    _menu(page)
    _back(page)
    assert page.locator("#title-sheet").count() == 0
    assert _on_the_title(page)

    # A question over the menu goes first, alone.
    _menu(page)
    page.evaluate("() => { window.UIFeedback.confirm({ title: 'Sure?' }); }")
    page.wait_for_selector(".ui-confirm-overlay")
    _back(page)
    assert page.locator(".ui-confirm-overlay").count() == 0
    assert page.locator("#title-sheet").count() == 1
    _back(page)
    assert page.locator("#title-sheet").count() == 0


@pytest.mark.parametrize("way", ["escape", "outside", "choice"])
def test_a_menu_closed_on_the_page_leaves_no_step_behind(
    page: Any, watch_app: WatchApp, way: str
) -> None:
    _menu(page)
    if way == "escape":
        page.keyboard.press("Escape")
    elif way == "outside":
        page.wait_for_timeout(450)  # a person's next press
        page.mouse.click(10, 10)
    else:
        page.locator('#title-sheet [data-k="lang"]').click()
        page.locator(".lp-x").click()
        page.wait_for_selector(".lp-x", state="detached")
    page.wait_for_selector("#title-sheet", state="detached")
    page.wait_for_timeout(500)

    _back(page)
    page.wait_for_url(f"{watch_app.url}/")


def _shown(page: Any) -> str | None:
    """The name of the menu's view on show, or None with no menu."""
    if not page.locator("#title-sheet").count():
        return None
    return str(page.locator("#title-sheet .tl-sheet__name").inner_text())


def _step_back(page: Any, way: str) -> None:
    if way == "back":
        _back(page)
        return
    if way == "escape":
        page.keyboard.press("Escape")
    else:
        page.locator("#title-sheet .play-on__back").click()
    page.wait_for_timeout(500)


@pytest.mark.parametrize("way", ["back", "escape", "arrow"])
def test_a_step_out_of_a_view_returns_to_the_menu(page: Any, watch_app: WatchApp, way: str) -> None:
    _menu(page)
    menu = _shown(page)
    page.locator('#title-sheet [data-k="file"]').click()
    page.wait_for_timeout(500)
    assert _shown(page) != menu

    _step_back(page, way)
    assert _shown(page) == menu
    _back(page)
    assert _shown(page) is None
    assert _on_the_title(page)

    _back(page)
    page.wait_for_url(f"{watch_app.url}/")


@pytest.mark.parametrize("way", ["back", "escape"])
def test_a_step_out_of_the_languages_goes_a_view_at_a_time(
    page: Any, watch_app: WatchApp, way: str
) -> None:
    _menu(page)
    menu = _shown(page)
    page.locator('#title-sheet [data-k="lang"]').click()
    page.locator(".lp-other").click()
    page.wait_for_selector(".lp-back")

    _step_back(page, way)
    page.wait_for_selector(".lp-back", state="detached")
    assert page.locator(".lp-x").is_visible()
    _step_back(page, way)
    page.wait_for_selector(".lp-x", state="detached")
    assert _shown(page) == menu

    _back(page)
    assert _shown(page) is None
    _back(page)
    page.wait_for_url(f"{watch_app.url}/")


def test_forward_brings_back_no_menu_and_back_still_closes_the_next(
    page: Any, watch_app: WatchApp
) -> None:
    _menu(page)
    page.locator('#title-sheet [data-k="file"]').click()
    _back(page)
    _back(page)
    page.evaluate("() => history.forward()")
    page.wait_for_timeout(500)
    assert _shown(page) is None
    assert _on_the_title(page)

    _menu(page)
    _back(page)
    assert _shown(page) is None
    assert _on_the_title(page)


# Says, of each entry added to the history from now on, what was going on as it was.
_NOTE_PUSHES = """() => {
  window.pushed = [];
  const push = history.pushState.bind(history);
  history.pushState = (...args) => {
    window.pushed.push(window.event ? window.event.type : 'no event');
    push(...args);
  };
}"""


def test_each_view_gets_its_entry_from_the_press_that_opens_it(page: Any) -> None:
    """Chromium's Back button passes over an entry added with no press, so none is added as a
    Back is taken; history.back() would not show it."""
    page.evaluate(_NOTE_PUSHES)
    start = page.evaluate("() => history.length")
    seen = []

    def note() -> None:
        page.wait_for_timeout(500)
        seen.append(page.evaluate("(n) => [history.length - n, [...window.pushed]]", start))

    _menu(page)
    note()
    page.locator('#title-sheet [data-k="file"]').click()
    note()
    _back(page)
    note()
    _back(page)
    note()

    two = [2, ["click", "click"]]
    assert seen == [[1, ["click"]], two, two, two]


@pytest.mark.parametrize("way", ["button", "outside", "swipe", "languages"])
def test_closing_from_a_deeper_view_takes_back_every_entry(
    page: Any, watch_app: WatchApp, way: str
) -> None:
    _menu(page)
    if way == "languages":
        page.locator('#title-sheet [data-k="lang"]').click()
        page.locator(".lp-other").click()
        page.wait_for_selector(".lp-back")
        page.locator(".lp-x").last.click()  # the view going out still has its own
        page.wait_for_selector(".lp-x", state="detached")
    else:
        page.locator('#title-sheet [data-k="file"]').click()
        page.wait_for_timeout(500)
        if way == "button":
            page.locator('#title-sheet [aria-label="Close"]').click()
        elif way == "outside":
            page.mouse.click(10, 10)
        else:
            head = page.locator("#title-sheet .tl-sheet__name").bounding_box()
            page.mouse.move(head["x"] + 5, head["y"] + 5)
            page.mouse.down()
            page.mouse.move(head["x"] + 5, head["y"] + 250, steps=5)
            page.mouse.up()
        page.wait_for_selector("#title-sheet", state="detached")
    page.wait_for_timeout(500)
    assert _on_the_title(page)

    _back(page)
    page.wait_for_url(f"{watch_app.url}/")


def test_the_menu_is_off_a_phones_screen_before_it_is_taken_away(page: Any) -> None:
    _sized(page, 390, 844)
    _menu(page)
    page.wait_for_timeout(500)
    page.evaluate(
        """() => {
          const remove = Element.prototype.remove;
          Element.prototype.remove = function () {
            // Taken away again once it is gone, it has no place left to read.
            if (this.isConnected && this.matches('.tl-over')) window.leftAt = this.firstChild.getBoundingClientRect().top;
            remove.call(this);
          };
          // The last resort for a slide that never says it ended, which a busy machine would meet
          // halfway through one that does. A shorter timer still cuts it off.
          const later = window.setTimeout;
          window.setTimeout = (fn, ms, ...rest) => later(fn, ms === 400 ? 20000 : ms, ...rest);
        }"""
    )

    page.locator('#title-sheet [aria-label="Close"]').click()

    page.wait_for_function("() => window.leftAt !== undefined")
    assert page.evaluate("() => innerHeight - window.leftAt") < 2


@pytest.mark.parametrize("width", [360, 390])
def test_the_trailer_button_holds_its_words(page: Any, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    page.wait_for_timeout(400)
    spill = page.eval_on_selector(".ttl__trailer", "(b) => b.scrollWidth - b.clientWidth")

    assert spill <= 0


# The first episode on show under the bar, and the part of the season it is in.
_PLACE = """() => {
  const rows = [...document.querySelectorAll('.sl .watch-eprow')];
  const row = rows.find((li) => li.getBoundingClientRect().bottom > innerHeight / 3);
  const part = document.querySelector('.ep-range [aria-pressed="true"]');
  return [part && part.textContent, row && row.querySelector('.watch-ep__title').textContent];
}"""


def test_back_from_another_title_finds_a_huge_season_where_it_was_left(
    browser: Any, watch_app: WatchApp
) -> None:
    def swollen(route: Any) -> None:
        answer = route.fetch()
        said = answer.json()
        if said.get("episodes"):
            one = said["episodes"][0]
            said["episodes"] = [
                {**one, "number": n, "title": f"Episode {n}", "key": f"{one['key']}{n:05d}"}
                for n in range(1, 1001)
            ]
        route.fulfill(response=answer, json=said)

    context = capture.new_context(
        browser, watch_app.url, viewport="1280", token=watch_app.token("amy"), clock=False
    )
    page = context.new_page()
    try:
        page.route("**/api/watch/title/show-*", swollen)
        page.route("**/api/watch/title/show-*/season/*", swollen)
        page.goto(f"{watch_app.url}/show/little-hours-3015")
        page.locator(".ep-range .fpill", has_text="376 to 400").click()
        row = page.locator(".sl .watch-eprow", has_text="Episode 392")
        row.evaluate("li => li.scrollIntoView({block: 'center'})")
        capture.settle(page)
        left = page.evaluate(_PLACE)
        assert left[0] == "376 to 400"

        title = page.locator("#ttl-title").inner_text()
        page.evaluate("() => window.MMWatch.detail.open('movie-1021')")
        page.wait_for_function(
            "t => document.querySelector('#ttl-title').textContent !== t", arg=title
        )
        capture.settle(page)
        page.go_back()
        page.wait_for_function(
            "t => document.querySelector('#ttl-title').textContent === t", arg=title
        )
        page.wait_for_selector(".sl .ep-range")
        capture.settle(page)
        assert page.evaluate(_PLACE) == left
    finally:
        capture.close(page)
