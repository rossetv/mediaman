"""A double tap on a phone, in real browsers: its second tap does not press the button that has come
under the finger since the first, and a tap meant for that button still does."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


both_motions = pytest.mark.parametrize("still", [False, True], ids=["moving", "still"])


def _phone(browser: Any, watch_state: WatchApp, still: bool = False) -> Any:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), reduced=still
    )
    return context.new_page()


def _middle(locator: Any) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _hold_clock(page: Any) -> None:
    """From here the page's time passes only as the test moves it on, however slow the machine."""
    page.clock.pause_at(page.evaluate("() => Date.now() / 1000 + 1"))


def _devices(page: Any, watch_state: WatchApp, answered: Any) -> Any:
    """Opens the devices signed in on *page*, three of which can be signed out; *answered* is given
    each sign-out's route. Answers the middle of the first one's button."""
    when = "2026-12-12T09:00:00Z"
    devices = [
        {
            "public_id": f"device-{n}",
            "current": n == 0,
            "device_label": f"Browser {n} on macOS",
            "created_at": when,
            "last_used_at": when,
            "expires_at": "2027-12-12T09:00:00Z",
        }
        for n in range(4)
    ]

    def answer(route: Any) -> None:
        if route.request.method == "DELETE":
            answered(route)
        else:
            route.fulfill(json={"sessions": devices})

    page.route("**/api/users/sessions**", answer)
    page.goto(f"{watch_state.url}/")
    capture.settle(page)
    page.click(".profile-btn")
    page.locator('.you-view.is-on [data-you-go="profile/devices"]').wait_for()
    page.wait_for_timeout(450)  # a person's next press, not the second of a double tap
    page.locator('.you-view.is-on [data-you-go="profile/devices"]').click()
    _left(page, 3)
    # The list may be read afresh as its view opens, and drawn again.
    page.wait_for_load_state("networkidle")
    capture.settle(page)
    page.evaluate(
        "() => document.querySelector('#account-sessions').scrollIntoView({block: 'center'})"
    )
    capture.settle(page)
    return _middle(page.locator("#account-sessions button").first)


def _left(page: Any, count: int) -> None:
    page.wait_for_function(
        "n => document.querySelectorAll('#account-sessions button').length === n", arg=count
    )


@both_motions
def test_a_double_tap_on_sign_out_signs_out_one_device_and_not_the_next(
    browser: Any, watch_state: WatchApp, still: bool
) -> None:
    page = _phone(browser, watch_state, still)
    signed_out: list[str] = []

    def answer(route: Any) -> None:
        signed_out.append(route.request.url.rsplit("/", 1)[1])
        route.fulfill(json={"ok": True})

    try:
        where = _devices(page, watch_state, answer)
        _hold_clock(page)
        page.touchscreen.tap(*where)
        # The next row comes to where the first stood.
        _left(page, 2)
        assert _middle(page.locator("#account-sessions button").first) == pytest.approx(
            where, abs=2
        )
        page.clock.run_for(290)
        page.touchscreen.tap(*where)
        page.clock.run_for(450)
        assert signed_out == ["device-1"]

        page.touchscreen.tap(*where)
        _left(page, 1)
        assert signed_out == ["device-1", "device-2"]
    finally:
        capture.close(page)


@both_motions
def test_a_tap_just_after_a_late_answer_takes_no_row_it_brought_and_the_next_one_does(
    browser: Any, watch_state: WatchApp, still: bool
) -> None:
    page = _phone(browser, watch_state, still)
    waiting: list[Any] = []
    signed_out: list[str] = []
    try:
        where = _devices(page, watch_state, waiting.append)
        page.on(
            "request",
            lambda r: signed_out.append(r.url.rsplit("/", 1)[1]) if r.method == "DELETE" else None,
        )
        _hold_clock(page)
        for left in (2, 1, 0):
            page.touchscreen.tap(*where)
            page.wait_for_function(
                "() => document.querySelector('#account-sessions [aria-disabled]')"
            )
            page.clock.run_for(1000)
            waiting.pop().fulfill(json={"ok": True})
            _left(page, left)
            page.clock.run_for(250)
            page.touchscreen.tap(*where)
            page.clock.run_for(60)
            assert len(signed_out) == 3 - left
    finally:
        capture.close(page)


@both_motions
def test_a_double_tap_on_devices_signs_out_nobody(
    browser: Any, watch_state: WatchApp, still: bool
) -> None:
    page = _phone(browser, watch_state, still)
    others: list[Any] = []
    try:
        _devices(page, watch_state, lambda route: None)
        page.route(
            "**/api/users/sessions/revoke-others",
            lambda route: (others.append(route), route.fulfill(json={"ok": True})),
        )
        button = page.locator("#account-revoke-others")
        page.locator("[data-you-back]").tap()
        row = page.locator('.you-view.is-on [data-you-go="profile/devices"]')
        row.wait_for()
        capture.settle(page)

        _hold_clock(page)
        row.tap()
        page.wait_for_selector('.you-view.is-on[data-view="profile/devices"]')
        button.evaluate("b => b.scrollIntoView({block: 'center'})")
        page.wait_for_function(
            "b => !b.closest('.you-view').getAnimations().length", arg=button.element_handle()
        )
        where = _middle(button)
        page.clock.run_for(200)
        page.touchscreen.tap(*where)
        page.clock.run_for(450)
        assert others == []
        with page.expect_request("**/api/users/sessions/revoke-others"):
            page.touchscreen.tap(*where)
    finally:
        capture.close(page)


@both_motions
def test_try_another_copy_is_not_pressed_on_the_title_that_took_the_place_of_the_first(
    browser: Any, watch_state: WatchApp, still: bool
) -> None:
    page = _phone(browser, watch_state, still)

    def stuck(key: str, title: str) -> dict[str, Any]:
        return {
            "key": key, "group": "needs", "state": "needs_attention", "kind": "film",
            "title": title, "href": "/", "poster_url": "", "percent": None, "minutes": None,
            "season": None, "episode": None, "ready": 0, "of": 0, "play": None, "mine": False,
            "can": ["another", "stop"], "stuck": "other", "why": "It is password protected",
            "who": [],
        }  # fmt: skip

    items = [stuck("movie-501", "Salt Lamp"), stuck("movie-502", "Copper Lane")]
    asked: list[str] = []

    def said(route: Any) -> None:
        route.fulfill(
            json={"ok": True, "admin": True, "outage": "", "stops": [], "rate": 0, "items": items}
        )

    def another(route: Any) -> None:
        key = route.request.url.split("/")[-2]
        asked.append(key)
        item = next(i for i in items if i["key"] == key)
        item.update(group="way", state="searching", can=["stop"], stuck=None, why=None)
        said(route)

    try:
        page.route("**/api/downloads", said)
        page.route("**/api/downloads/*/another", another)
        page.goto(f"{watch_state.url}/?dl=1")
        first = page.locator("[data-k='movie-501'] [data-act='another']")
        first.wait_for()
        capture.settle(page)
        where = _middle(first)

        _hold_clock(page)
        page.touchscreen.tap(*where)
        next_one = page.locator("[data-k='movie-502'] [data-act='another']")
        page.locator("[data-k='movie-501'] [data-act='another']").wait_for(state="detached")
        # What slides is drawn in its place at once, and only looks to be on its way.
        page.wait_for_function(
            "() => !document.querySelector('.dlp__list').getAnimations({subtree: true})"
            ".some((a) => a.playState === 'running' && isFinite(a.effect.getComputedTiming().endTime))"
        )
        where = _middle(next_one)
        # The slide has just come to its end, or there was none; its end is as the first frame
        # sees it, the page's clock having stood while it slid.
        page.clock.run_for(250)
        page.touchscreen.tap(*where)
        page.clock.run_for(450)
        assert asked == ["movie-501"]

        with page.expect_request("**/api/downloads/movie-502/another"):
            page.touchscreen.tap(*where)
    finally:
        capture.close(page)


def test_enter_held_on_sign_out_signs_out_one_device(browser: Any, watch_state: WatchApp) -> None:
    page = _phone(browser, watch_state)
    signed_out: list[str] = []

    def answer(route: Any) -> None:
        signed_out.append(route.request.url.rsplit("/", 1)[1])
        route.fulfill(json={"ok": True})

    try:
        _devices(page, watch_state, answer)
        page.locator("#account-sessions button").last.focus()
        page.keyboard.down("Enter")
        _left(page, 2)
        # The focus is on the row above, which never moved, and the key still repeats.
        page.wait_for_function("() => document.activeElement.closest('#account-sessions button')")
        for _ in range(12):
            page.keyboard.down("Enter")
            page.wait_for_timeout(40)
        assert signed_out == ["device-3"]

        page.keyboard.up("Enter")
        page.keyboard.press("Enter")
        _left(page, 1)
        assert signed_out == ["device-3", "device-2"]
    finally:
        capture.close(page)


@pytest.mark.parametrize("gap", [407, 461])
def test_a_slow_double_click_does_not_answer_the_question_it_asked(
    browser: Any, watch_state: WatchApp, gap: int
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy")
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.evaluate(
            """() => {
              const ask = document.createElement('button');
              ask.id = 'ask';
              ask.textContent = 'Delete';
              ask.style.cssText = 'position: fixed; top: 200px; left: 200px; z-index: 9';
              ask.onclick = () => UIFeedback.confirm({ title: 'Delete it?' }).then((yes) => { window.said = yes; });
              document.body.append(ask);
            }"""
        )
        _hold_clock(page)
        page.mouse.move(*_middle(page.locator("#ask")))
        page.mouse.down()
        page.mouse.up()
        yes = page.locator(".ui-confirm-actions button").last
        page.mouse.move(*_middle(yes))
        page.clock.run_for(gap)
        page.mouse.down(click_count=2)
        page.mouse.up(click_count=2)
        page.clock.run_for(100)
        assert page.evaluate("() => window.said") is None

        page.mouse.down()
        page.mouse.up()
        page.wait_for_function("() => window.said === true")
    finally:
        capture.close(page)


@pytest.mark.parametrize("gap", [450, 600])
def test_a_row_of_downloads_opens_soon_after_another_was_unfolded(
    browser: Any, watch_state: WatchApp, gap: int
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy")
    )
    page = context.new_page()
    items = [
        {
            "key": f"movie-{n}", "group": "way", "state": "searching", "kind": "film",
            "title": f"Film {n}", "href": "/", "poster_url": "", "percent": None, "minutes": None,
            "season": None, "episode": None, "ready": 0, "of": 0, "play": None, "mine": False,
            "can": ["stop"], "stuck": None, "why": None, "who": [],
        }
        for n in range(3)
    ]  # fmt: skip
    try:
        page.route(
            "**/api/downloads",
            lambda route: route.fulfill(
                json={"admin": True, "outage": "", "stops": [], "rate": 0, "items": items}
            ),
        )
        page.goto(f"{watch_state.url}/?dl=1")
        rows = page.locator(".dlp-row__main")
        rows.nth(2).wait_for()
        capture.settle(page)
        _hold_clock(page)
        page.mouse.click(*_middle(rows.first))
        page.clock.run_for(gap)
        page.wait_for_function("() => document.querySelector('.dlp-row.is-open')")
        page.mouse.click(*_middle(rows.nth(1)))
        assert rows.nth(1).get_attribute("aria-expanded") == "true"
    finally:
        capture.close(page)
