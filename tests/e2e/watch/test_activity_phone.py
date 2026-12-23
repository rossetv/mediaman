"""The Activity tab and the weekly email card on a phone, Chromium and WebKit: what has to fit
inside the panel, and what a finger has to reach."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _phone(browser: Any, app: WatchApp, width: int, **more: Any) -> Any:
    # With motion the live graphs slide on without end, so the page is never at rest.
    context = browser.new_context(
        viewport={"width": width, "height": 740},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
        **more,
    )
    context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    return context.new_page()


def _activity(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.url}/storage/activity")
    page.wait_for_selector("#space-activity .act-m")
    capture.settle(page)
    # What has only just come takes no press yet.
    page.wait_for_timeout(450)


def _with(page: Any, **over: object) -> None:
    """The app's own answers with *over* laid over them."""

    def answer(route: Any) -> None:
        got = route.fetch()
        route.fulfill(response=got, body=json.dumps(got.json() | over))

    page.context.route("**/api/activity", answer)


def _entry(n: int, title: str) -> dict[str, object]:
    return {
        "id": f"disk:{n}",
        "kind": "disk",
        "title": title,
        "why": "It waits for 24 GB",
        "count": 1,
        "names": [],
        "button": {"label": "Make room", "act": "go"},
        "to": "/storage",
    }


def test_long_names_and_an_open_measure_stay_inside_the_panel(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _phone(browser, watch_state, 320)
    _with(page, needs=[_entry(n, "Making room for " + "Very" * 30) for n in range(7)])
    _activity(page, watch_state)
    page.click(".act-more")
    page.click("[data-measure='cpu']")
    page.wait_for_selector(".act-m.is-open .act-line[d^='M']", state="attached")

    assert page.locator("#space-activity").evaluate("(e) => e.scrollWidth - e.clientWidth") == 0
    page.context.close()


def test_every_press_in_activity_is_a_fingers_size(browser: Any, watch_state: WatchApp) -> None:
    page = _phone(browser, watch_state, 390)
    _with(page, needs=[_entry(n, f"Disk {n} is full") for n in range(7)])
    _activity(page, watch_state)
    page.click("[data-measure='cpu']")
    page.wait_for_selector(".act-m.is-open [data-period]")
    capture.settle(page)

    presses = page.locator(".act-row__b .btn, .act-more, .act-m__top, .act-m.is-open [data-period]")
    assert presses.count() == 5 + 1 + 3 + 5
    for n in range(presses.count()):
        press = presses.nth(n)
        # In the middle, clear of the pane's edges, which cut what hangs over them.
        press.evaluate("(e) => e.scrollIntoView({ block: 'center', behavior: 'instant' })")
        # What answers a finger 21px above and below its middle is still the button.
        assert (
            press.evaluate(
                """(e) => { const r = e.getBoundingClientRect(), y = r.top + r.height / 2;
              return [-21, 0, 21].map((d) => { const at = document.elementFromPoint(r.left + r.width / 2, y + d);
                return e.contains(at) || (at && at.className); }); }"""
            )
            == [True] * 3
        ), press.inner_text()
    page.context.close()


def test_back_from_where_a_line_led_the_focus_is_on_that_line_again(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _phone(browser, watch_state, 390)
    key = {**_entry(0, "An indexer refuses your key"), "to": "settings/downloading"}
    way = {**_entry(1, "Downloading 2 titles"), "to": "downloads", "button": None}
    _with(page, needs=[key], now=[way])
    _activity(page, watch_state)
    for press, over in ((".act-row .btn", "#you.is-open"), ("a.act-row__in", ".dlp.is-open")):
        page.click(press)
        page.wait_for_selector(over)
        page.wait_for_selector(".space.is-open", state="detached")
        # One closed as it opened would be a double press, not a person's Back.
        page.wait_for_timeout(450)
        page.go_back()
        page.wait_for_selector(".space.is-open")
        page.wait_for_function("(q) => document.activeElement.matches(q)", arg=press)
        assert page.url.endswith("/storage/activity")
        page.wait_for_timeout(450)
    page.context.close()


def test_the_chosen_period_can_be_read_in_the_systems_own_colours(
    browser: Any, watch_state: WatchApp
) -> None:
    if browser.browser_type.name != "chromium":
        pytest.skip("only Chromium can be given them")
    page = _phone(browser, watch_state, 390, forced_colors="active")
    _activity(page, watch_state)
    page.click("[data-measure='cpu']")
    look = """(e) => { const s = getComputedStyle(e); return [s.color, s.backgroundColor]; }"""
    chosen = page.locator(".act-m.is-open [aria-checked='true']").evaluate(look)
    other = page.locator(".act-m.is-open [aria-checked='false']").first.evaluate(look)
    assert chosen[0] != chosen[1]
    assert chosen[1] != other[1]
    page.context.close()


def test_a_measure_reads_the_moment_under_a_finger_and_now_again_once_it_lifts(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _phone(browser, watch_state, 390)
    _activity(page, watch_state)
    page.click("[data-measure='net']")
    page.click(".act-m.is-open [data-period='1h']")
    graph = page.locator(".act-m.is-open .act-graph")
    page.wait_for_selector(".act-m.is-open .act-graph:not(.is-wait)")
    capture.settle(page)
    line = page.locator("[data-measure='net'] small")
    now = line.inner_text()

    box = graph.bounding_box()
    at = {"clientX": box["x"] + box["width"] / 3, "clientY": box["y"] + 60, "pointerType": "touch"}
    graph.dispatch_event("pointerdown", at)
    assert " · " in line.inner_text() and " · " not in now
    graph.dispatch_event("pointerup", at)
    assert " · " not in line.inner_text()
    page.context.close()


def test_the_tabs_leave_the_close_button_clear(browser: Any, watch_state: WatchApp) -> None:
    page = _phone(browser, watch_state, 360)
    _activity(page, watch_state)

    tab = page.locator("#space-tab-activity").bounding_box()
    close = page.locator(".space__close").bounding_box()
    assert tab["x"] + tab["width"] <= close["x"]
    page.context.close()


def test_the_way_to_set_up_the_weekly_email_is_a_fingers_size(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _phone(browser, watch_state, 360)
    page.goto(f"{watch_state.url}/settings/overview")
    link = page.locator("#ov-scan-when a")
    link.scroll_into_view_if_needed()
    capture.settle(page)

    box = link.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    page.context.close()
