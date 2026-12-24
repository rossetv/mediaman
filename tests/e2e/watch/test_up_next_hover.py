"""An Up next card rested on with the mouse, in Chromium and WebKit: its hover card plays the title
itself, muted, from the saved place, through mediaman's own light stream, which ends with it."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.e2e.watch import capture, states
from tests.e2e.watch.app import WatchApp

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.parametrize("watch_state", ["home_next"], indirect=True),
]

# amy is 40% through this 6000-second film.
FILM = "Midnight at the Orchard"
PLACE_S = 2400
# The show whose second episode is up next, not yet started.
SHOW = "Signal Fires"
# Well short of the time after which the server ends an unread stream by itself.
STOPPED_WITHIN_S = 8.0

_VIDEO = ".pv video.pv__frame"
_PLAYING = ".pv.is-playing"
_TIME = f"() => document.querySelector('{_VIDEO}').currentTime"
# Long enough for a finger held, or for a hover's start to have been asked for.
_NOTHING_MS = 1000


@pytest.fixture
def home(browser: Any, watch_state: WatchApp) -> Iterator[Callable[..., Any]]:
    """amy's home; each page's script errors are asked for when the test is over."""
    opened: list[Any] = []
    errors: list[str] = []

    def open_home(viewport: str = "1280", reduced: bool = False) -> Any:
        context = capture.new_context(
            browser,
            watch_state.url,
            viewport=viewport,
            token=watch_state.token("amy"),
            reduced=reduced,
            clock=False,
        )
        page = context.new_page()
        opened.append(page)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        return page

    yield open_home
    for page in opened:
        capture.close(page)
    assert errors == []


def _card(page: Any, title: str) -> Any:
    return page.locator(f'.watch-lead__go[data-title="{title}"]')


def _rest_on(page: Any, title: str) -> None:
    """Bring the mouse to *title*'s card and leave it there."""
    box = _card(page, title).locator(".watch-lead__pic").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    # A first move only tells the page where the mouse is; it is the next that has moved.
    page.mouse.move(x, y - 4)
    page.mouse.move(x, y, steps=4)


def _leave(page: Any) -> None:
    page.mouse.move(2, 200, steps=4)


def _playing(page: Any, title: str) -> None:
    """Rest on *title*'s card until its hover card stands grown and plays."""
    _rest_on(page, title)
    page.wait_for_selector(f".pv.is-settled.is-playing:has(.pv__title:text-is('{title}'))")


def _moves_on(page: Any) -> float:
    """Where the hover's video is, once it is seen to have moved on from there."""
    at = page.evaluate(_TIME)
    page.wait_for_function(f"(at) => ({_TIME})() > at + 0.3", arg=at)
    return at


def _open_streams(app: WatchApp) -> list[str]:
    return [h["key"] for h in app.hovers() if not h["stopped"]]


def _until_all_stopped(page: Any, app: WatchApp) -> None:
    end = time.monotonic() + STOPPED_WITHIN_S
    while left := _open_streams(app):
        assert time.monotonic() < end, f"still streaming: {left}"
        page.wait_for_timeout(50)


def test_a_rest_on_a_card_plays_the_film_muted_from_its_place_and_leaving_stops_it(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home()
    _playing(page, FILM)

    at = _moves_on(page)
    assert PLACE_S <= at < PLACE_S + 60
    assert page.evaluate(f"() => document.querySelector('{_VIDEO}').muted")
    film = states.keys()[FILM]
    assert watch_state.hovers() == [{"key": film, "offset": PLACE_S, "stopped": False}]

    _leave(page)

    page.wait_for_selector(".pv", state="detached")
    _until_all_stopped(page, watch_state)


def test_an_episode_not_started_plays_from_its_start(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home()
    _playing(page, SHOW)

    assert _moves_on(page) < 60
    second = states.keys()[f"{SHOW} · Season 1"] + "02"
    assert watch_state.hovers() == [{"key": second, "offset": 0, "stopped": False}]


def test_the_sound_button_turns_the_sound_on_and_off_again(home: Callable[..., Any]) -> None:
    page = home()
    _playing(page, FILM)
    muted = f"() => document.querySelector('{_VIDEO}').muted"
    assert page.evaluate(muted)

    page.get_by_role("button", name="Turn sound on", include_hidden=True).click()

    assert page.evaluate(muted) is False
    page.get_by_role("button", name="Turn sound off", include_hidden=True).click()
    assert page.evaluate(muted) is True


def test_a_mouse_sweeping_the_row_leaves_only_the_last_card_streaming_then_none(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home()
    titles = page.locator(".watch-lead__go").evaluate_all(
        "(links) => links.map((a) => a.dataset.title)"
    )
    first, last = titles[0], titles[-1]
    _playing(page, first)
    [one] = _open_streams(watch_state)

    # From one hover card straight to another, far enough along not to lie under it.
    _playing(page, last)

    other = watch_state.hovers()[-1]["key"]
    assert [h["key"] for h in watch_state.hovers()] == [one, other] and one != other
    end = time.monotonic() + STOPPED_WITHIN_S
    while _open_streams(watch_state) != [other]:
        assert time.monotonic() < end, watch_state.hovers()
        page.wait_for_timeout(50)

    _leave(page)
    page.wait_for_selector(".pv", state="detached")
    for title in (*titles, *reversed(titles)):
        _rest_on(page, title)
    _leave(page)

    page.wait_for_selector(".pv", state="detached")
    _until_all_stopped(page, watch_state)


def test_a_scroll_down_over_the_hover_card_opens_the_title_and_stops_the_stream(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home()
    _playing(page, FILM)
    box = page.locator(".pv__shell").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 40, steps=4)
    # A scroll opens it only once it has stood open long enough to have been seen.
    page.wait_for_timeout(300)

    for _ in range(8):
        page.mouse.wheel(0, 100)
        page.wait_for_timeout(16)

    page.wait_for_selector(".ttl", state="visible")
    assert page.locator(".ttl").get_by_text(FILM).first.is_visible()
    _until_all_stopped(page, watch_state)


@pytest.mark.parametrize("part", [".pv__picture", ".pv__title"], ids=["picture", "words"])
def test_a_click_on_the_hover_card_plays_the_title_in_full(
    home: Callable[..., Any], watch_state: WatchApp, part: str
) -> None:
    page = home()
    play = _card(page, FILM).get_attribute("data-play")
    assert re.fullmatch(r"/watch/play/\d+(\?.*)?", play)
    _playing(page, FILM)

    page.locator(f".pv {part}").click()

    page.wait_for_url(watch_state.url + play, wait_until="commit")
    _until_all_stopped(page, watch_state)


def test_a_click_leaves_the_video_on_its_frame_while_the_player_is_on_its_way(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home()
    _playing(page, FILM)
    _moves_on(page)
    # Held back on the window, after the page's own listeners have seen a click that leaves it.
    # A route answering for the player loses the stop request now and then in WebKit.
    page.evaluate("() => addEventListener('click', (e) => e.preventDefault())")

    page.locator(".pv .pv__picture").click()
    _until_all_stopped(page, watch_state)

    assert page.locator(f"{_PLAYING} video.pv__frame").count() == 1
    assert page.evaluate(f"() => document.querySelector('{_VIDEO}').paused")
    assert page.evaluate(f"() => document.querySelector('{_VIDEO}').videoWidth") > 0


def test_a_server_that_refuses_the_stream_leaves_the_still_picture_and_no_error(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    watch_state.refuse_streams()
    page = home()

    with page.expect_response(lambda r: r.url.endswith("/api/watch/hover")) as asked:
        _rest_on(page, FILM)

    assert asked.value.status >= 500
    asked.value.finished()
    page.wait_for_selector(".pv.is-settled")
    page.wait_for_selector(".pv__picture img.is-loaded")
    page.evaluate(capture._TWO_FRAMES)
    assert page.locator(_VIDEO).count() == 0 and page.locator(_PLAYING).count() == 0
    assert page.locator(".ui-toast").count() == 0


def test_with_reduced_motion_the_stream_waits_for_its_button(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home(reduced=True)
    asked: list[str] = []
    page.on("request", lambda r: "/api/watch/hover" in r.url and asked.append(r.url))
    _rest_on(page, FILM)
    page.wait_for_selector(".pv.is-settled")
    page.wait_for_timeout(_NOTHING_MS)
    assert asked == [] and page.locator(_VIDEO).count() == 0

    page.get_by_role("button", name="Play preview", include_hidden=True).click()

    page.wait_for_selector(_PLAYING)
    assert PLACE_S <= _moves_on(page) < PLACE_S + 60


# A finger come down on *link*'s picture and not lifted.
_HOLD = """(link) => {
  const picture = link.querySelector('.watch-lead__pic, .watch-card__poster');
  const r = picture.getBoundingClientRect();
  picture.dispatchEvent(new PointerEvent('pointerdown', {
    bubbles: true, isPrimary: true, pointerType: 'touch', pointerId: 7,
    clientX: r.left + r.width / 2, clientY: r.top + r.height / 2,
  }));
}"""


def test_a_finger_taps_a_card_into_the_banner_and_holds_one_for_its_hover_card(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home("390")
    asked: list[str] = []
    page.on("request", lambda r: "/api/watch/hover" in r.url and asked.append(r.url))
    second = page.locator(".watch-lead__go").nth(1)
    second.scroll_into_view_if_needed()
    capture.settle(page)
    title = second.get_attribute("data-title")
    second.tap()
    page.wait_for_function(
        "(title) => document.querySelector('.watch-lead > .watch-banner__body"
        " .watch-banner__title').textContent === title",
        arg=title,
    )
    page.wait_for_timeout(_NOTHING_MS)
    assert page.locator(".pv").count() == 0 and asked == []

    card = _card(page, FILM)
    play = card.get_attribute("data-play")
    card.scroll_into_view_if_needed()
    capture.settle(page)
    # A row that has just scrolled takes no finger held.
    page.wait_for_timeout(300)
    card.evaluate(_HOLD)
    page.wait_for_selector(".pv--finger.is-settled.is-playing")
    card.dispatch_event("pointerup", {"pointerType": "touch", "pointerId": 7})

    assert PLACE_S <= _moves_on(page) < PLACE_S + 60
    assert page.evaluate(f"() => document.querySelector('{_VIDEO}').muted")
    page.locator(".pv .pv__picture").tap()
    page.wait_for_url(watch_state.url + play, wait_until="commit")
    _until_all_stopped(page, watch_state)


def test_a_finger_held_on_a_card_mostly_off_the_side_opens_its_hover_card_on_screen(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home("390")
    page.set_viewport_size({"width": 402, "height": 874})
    capture.settle(page)
    card = page.locator(".watch-lead__go").nth(1)
    shown = card.evaluate(
        "(a) => { const r = a.querySelector('.watch-lead__pic').getBoundingClientRect();"
        " return (Math.min(r.right, innerWidth) - Math.max(r.left, 0)) / r.width; }"
    )
    assert 0 < shown < 0.5
    banner = page.locator(".watch-lead > .watch-banner__body .watch-banner__title")
    named = banner.text_content()

    card.evaluate(_HOLD)
    page.wait_for_selector(".pv--finger.is-settled.is-playing")
    card.dispatch_event("pointerup", {"pointerType": "touch", "pointerId": 7})

    box = page.locator(".pv__shell").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 402
    assert box["y"] >= 0 and box["y"] + box["height"] <= 874
    assert banner.text_content() == named


def test_dismiss_in_the_hover_card_takes_the_card_out_of_the_row_for_good(
    home: Callable[..., Any], watch_state: WatchApp
) -> None:
    page = home()
    _playing(page, FILM)

    page.locator(".pv [data-preview-more]").click()
    with page.expect_response(lambda r: r.request.method == "POST" and "dismiss" in r.url):
        page.get_by_role("menuitem", name="Dismiss").click()

    _card(page, FILM).wait_for(state="detached")
    _until_all_stopped(page, watch_state)
    page.reload()
    page.wait_for_selector(".watch-lead__go")
    assert _card(page, FILM).count() == 0
