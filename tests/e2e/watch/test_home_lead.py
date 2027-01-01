"""The home's lead, in Chromium and WebKit: the title chosen for the person now, with why it
leads; Up next at its foot, whose titles take the lead when pressed and open when pressed again;
the rows in their order under it; and none of an admin's things for a viewer."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_LEAD = """() => {
  const lead = document.querySelector('.watch-lead');
  return {
    title: lead.querySelector(':scope > .watch-banner__body .watch-banner__title').textContent,
    why: lead.querySelector(':scope > .watch-banner__body .watch-lead__why').textContent.trim(),
    dock: [...lead.querySelectorAll('.watch-lead__go')].map((a) => a.querySelector('b').textContent),
    current: [...lead.querySelectorAll('.watch-lead__go')].findIndex((a) => a.getAttribute('aria-current') === 'true'),
  };
}"""

# Where each part of the home stands down the page, by its first mark; -1 for one not there.
_ORDER = """() => {
  const at = (sel) => { const n = document.querySelector(sel); return n ? n.getBoundingClientRect().top + scrollY : -1; };
  return {
    lead: at('.watch-lead'),
    asked: at('.asked-row'),
    next: at('#watch-next'),
    recent: at('[data-row-id="recent"]'),
  };
}"""


def _home(browser: Any, app: WatchApp, who: str, viewport: str = "1280") -> Any:
    # In the made-up library's zone: the lead says when by the browser's day.
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token(who), zone="UTC"
    )
    page = context.new_page()
    page.goto(f"{app.url}/")
    page.wait_for_selector("#watch-next-grid .watch-card")
    capture.settle(page)
    return page


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_what_was_watched_today_leads_with_up_next_at_its_foot(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _home(browser, watch_state, "amy")
    try:
        lead = page.evaluate(_LEAD)

        assert lead["title"] == "Midnight at the Orchard"
        assert lead["why"] == "Continue watching · you watched it today"
        # A film only opened, and a show left for weeks, are not in it.
        assert lead["dock"] == [
            "Midnight at the Orchard",
            "The Blue Hour",
            "Lowlands",
            "Orchard Hours",
        ]
        assert lead["current"] == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_the_lead_says_when_by_the_viewer_s_own_day_from_the_start(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), zone="UTC"
    )
    # A day on from the server's, as for a viewer whose midnight has passed.
    context.clock.set_system_time(datetime.fromisoformat(lib.NOW) + timedelta(days=1))
    page = context.new_page()
    try:
        # Without the page's deferred scripts: it must not wait for them and then change.
        held = "**/static/bundle/*.js*"
        page.route(held, lambda route: route.abort())
        page.goto(f"{watch_state.url}/")
        assert page.evaluate(_LEAD)["why"] == "Continue watching · you watched it yesterday"

        # A title put in the lead later says it the same way.
        page.unroute(held)
        page.reload()
        page.wait_for_selector("#watch-next-grid .watch-card")
        capture.settle(page)
        page.locator(".watch-lead__show").nth(1).focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelector('.watch-lead > .watch-banner__body .watch-banner__title').textContent === 'The Blue Hour'"
        )
        # Two days ago by the server's day, which the page came with.
        assert page.evaluate(_LEAD)["why"] == "Continue watching · last watched 3 days ago"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_the_lead_says_when_anew_on_a_page_left_over_midnight_or_come_back_to(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _home(browser, watch_state, "amy")
    try:
        for days, event, said in (
            (1, "document.dispatchEvent(new Event('visibilitychange'))", "yesterday"),
            (
                2,
                "dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))",
                "2 days ago",
            ),
        ):
            page.context.clock.set_system_time(
                datetime.fromisoformat(lib.NOW) + timedelta(days=days)
            )
            page.evaluate(event)
            assert page.evaluate(_LEAD)["why"] == f"Continue watching · you watched it {said}"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_a_title_at_the_foot_takes_the_lead_when_tapped_and_tapped_again_opens(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _home(browser, watch_state, "amy", "390")
    try:
        at = page.url
        page.locator(".watch-lead__go").nth(2).tap()
        page.wait_for_function(
            "() => document.querySelector('.watch-lead > .watch-banner__body .watch-banner__title').textContent === 'Lowlands'"
        )
        lead = page.evaluate(_LEAD)

        assert lead["current"] == 2 and page.url == at
        assert page.locator(".ttl:visible").count() == 0
        names = page.locator(".watch-lead__go").evaluate_all(
            "(all) => all.map((a) => a.getAttribute('aria-label'))"
        )
        assert [n.rsplit(", ", 1)[1] for n in names[1:3]] == ["show it in the lead", "in the lead"]
        assert not any(n.startswith("Resume ") for n in names)

        page.locator(".watch-lead__go").nth(2).tap()
        page.wait_for_selector(".ttl", state="visible")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("press", ["click", "enter"])
@pytest.mark.parametrize("card", [0, 2], ids=["in-the-lead", "another"])
def test_a_click_or_enter_on_an_up_next_card_plays_it(
    browser: Any, watch_state: WatchApp, press: str, card: int
) -> None:
    page = _home(browser, watch_state, "amy")
    try:
        link = page.locator(".watch-lead__go").nth(card)
        play = link.get_attribute("data-play")
        assert play and play.startswith("/watch/play/")

        if press == "click":
            link.click()
        else:
            link.press("Enter")

        page.wait_for_url(watch_state.url + play, wait_until="commit")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_the_keyboard_puts_an_up_next_title_in_the_lead_from_beside_its_card(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _home(browser, watch_state, "amy")
    try:
        at = page.url
        show = page.locator(".watch-lead__show").nth(2)
        assert show.bounding_box()["width"] <= 1
        page.locator(".watch-lead__go").nth(2).focus()
        # The row's buttons are under its arrow keys, not Tab.
        page.keyboard.press("ArrowDown")

        assert show.evaluate("(b) => b === document.activeElement")
        assert show.bounding_box()["width"] > 20
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelector('.watch-lead > .watch-banner__body .watch-banner__title').textContent === 'Lowlands'"
        )

        assert page.evaluate(_LEAD)["current"] == 2 and page.url == at
        assert show.get_attribute("aria-label") == "Lowlands, in the lead"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_a_film_that_was_deleted_leaves_the_lead_and_its_foot_at_once(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _home(browser, watch_state, "amy")
    try:
        ref = page.locator(".watch-lead__go").first.get_attribute("data-title-ref")
        page.evaluate(
            """(id) => document.dispatchEvent(new CustomEvent('mm:watch-admin',
              { detail: { phase: 'done', action: 'delete', id } }))""",
            ref.removeprefix("movie-"),
        )
        lead = page.evaluate(_LEAD)

        assert lead["title"] == "The Blue Hour"
        assert lead["dock"] == ["The Blue Hour", "Lowlands", "Orchard Hours"]
        assert lead["current"] == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
def test_the_rows_come_in_their_order_under_the_lead(browser: Any, watch_state: WatchApp) -> None:
    page = _home(browser, watch_state, "amy")
    try:
        page.wait_for_selector(".asked-row")
        order = page.evaluate(_ORDER)

        places = [order[k] for k in ("lead", "asked", "recent", "next")]
        assert -1 not in places and places == sorted(places), order
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["home"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_viewer_s_home_has_no_storage_meter_and_no_keep(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _home(browser, watch_state, "bob", viewport)
    try:
        assert page.locator(".space-meter").count() == 0
        assert page.locator("#watch-keep-menu").count() == 0
        assert not page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
    finally:
        capture.close(page)
