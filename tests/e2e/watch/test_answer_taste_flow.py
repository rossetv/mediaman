"""The AI's answer and What you like together, against the stand-in's own server with nothing
stood in for in the browser: a question answered in rows, What you like opened from it, a style
made more and another less of, a word with mediaman that changes a style, and the bar that offers
new picks once it is closed."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture, states
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'
_QUESTION = "quiet films to watch tonight that I would love"


def _style(page: Any, name: str) -> Any:
    """A style's More and Less by its name: a lane of the portrait, or one listed below it."""
    return page.locator(_VIEW).get_by_role("group", name=name, exact=True)


def _saved(page: Any, key: str) -> None:
    """Wait until a press on the style *key* is said to be saved."""
    expect(page.locator(f'{_VIEW} [data-said="{key}"]').first).to_contain_text("Saved.")


def _shown(page: Any) -> None:
    """What you like open, with its styles and the line to tell mediaman ready."""
    page.wait_for_selector(f"{_VIEW}.is-on #tp-lanes")
    page.wait_for_selector("#taste-dock:not([hidden])")


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_an_answer_leads_to_what_you_like_and_a_change_there_offers_new_picks(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    writes: list[Any] = []
    page.on(
        "request",
        lambda r: (
            writes.append(r)
            if "/api/account/taste/" in r.url and r.method in ("PUT", "POST")
            else None
        ),
    )
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.fill("#watch-search", _QUESTION)
        page.press("#watch-search", "Enter")
        page.wait_for_selector(".ask .ask__line:has-text('titles')")
        ask = page.locator(".ask")
        ask.locator(".ask__hero .rec-spot").wait_for()
        assert ask.locator(".ask__style .watch-row__title").all_inner_texts() == [
            "Quiet character dramas",
            "Slow-burn mystery series",
            "Anime worth the binge",
            "Something new: coastal crime stories",
        ]
        assert ask.locator(".ask__style.is-fresh").count() == 1
        assert ask.locator(".refine .chip[data-kind]").all_inner_texts() == [
            "Movies",
            "TV",
            "Anime",
        ]
        assert ask.locator(".ask__tries .chip").all_inner_texts() == [
            "slow dramas set by the sea",
            "quiet mysteries with a twist",
        ]

        page.get_by_role("button", name="What you like").click()
        _shown(page)
        more = _style(page, "Slow-burn coastal drama").get_by_role("button", name="More")
        more.click()
        _saved(page, "slow-burn-coastal-drama")
        less = _style(page, "Gentle period comedy").get_by_role("button", name="Less")
        less.click()
        _saved(page, "gentle-period-comedy")

        page.fill("#taste-tell-in", "More Clever heists, please.")
        page.press("#taste-tell-in", "Enter")
        page.locator("#taste-said-log").get_by_text("I will keep that in mind").wait_for()
        heists = _style(page, "Clever heists").get_by_role("button", name="More")
        assert heists.get_attribute("aria-pressed") == "true"
        # What was said is in the note, and the portrait is made again from it.
        expect(page.locator(f"{_VIEW} .tp-lead")).to_have_text(
            states.NEW_PORTRAIT["summary"], timeout=15000
        )
        # Reloaded, the server kept all three past the new portrait, by the styles' keys: the two
        # lanes it kept as lanes, the one it dropped under You also told mediaman.
        page.reload()
        _shown(page)
        page.wait_for_selector('#tp-told-list [data-style="clever-heists"]')
        for row, key, choice in (
            (".tp-lane", "slow-burn-coastal-drama", "1"),
            (".tp-lane", "gentle-period-comedy", "-1"),
            ("#tp-told-list .tp-toldi", "clever-heists", "1"),
        ):
            assert (
                page.locator(f'{_VIEW} {row}[data-style="{key}"]').get_attribute("data-choice")
                == choice
            )
        # Each change said whose page it was sent from, as search knows it.
        account = page.evaluate("() => window.MMWatch.ask.state().account")
        changes = [r for r in writes if "/styles/" in r.url or r.url.endswith("/chat")]
        assert account and len(changes) == 3
        # Nothing else is written but the one mark that the new portrait was seen.
        others = [
            (r.method, r.url.split("/api/account/taste")[1]) for r in writes if r not in changes
        ]
        assert others == [("PUT", "/seen")]
        assert {r.header_value("X-Assist-Account") for r in writes} == {account}
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_closing_what_you_like_after_a_change_offers_update_picks_which_asks_once(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    asks: list[Any] = []
    page.on(
        "request",
        lambda r: asks.append(r) if r.url.endswith("/api/search/assist/ask") else None,
    )
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.fill("#watch-search", _QUESTION)
        page.press("#watch-search", "Enter")
        page.wait_for_selector(".ask .ask__line:has-text('titles')")
        page.get_by_role("button", name="What you like").click()
        _shown(page)
        _style(page, "Clever heists").get_by_role("button", name="Less").click()
        _saved(page, "clever-heists")

        page.keyboard.press("Escape")
        bar = page.locator(".ask .ask__news")
        bar.wait_for()
        assert "What you like changed" in bar.inner_text()
        assert len(asks) == 1, "nothing is asked by itself"
        bar.get_by_role("button", name="Update picks").click()
        bar.wait_for(state="hidden")
        page.wait_for_selector(".ask .ask__line:has-text('titles')")
        assert len(asks) == 2
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_an_answer_with_titles_does_not_say_no_title_has_the_words(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/")
        capture.settle(page)
        page.fill("#watch-search", _QUESTION)
        page.press("#watch-search", "Enter")
        page.wait_for_selector(".ask .ask__line:has-text('titles')")
        page.locator(".ask__hero .rec-spot").wait_for()
        capture.settle(page)
        said = page.locator(".results-none", has_text="No title has these words")
        assert not any(n.is_visible() for n in said.all()), (
            "an empty note under an answer full of titles"
        )
    finally:
        capture.close(page)


def _ask(page: Any, url: str) -> None:
    page.goto(f"{url}/")
    capture.settle(page)
    page.fill("#watch-search", _QUESTION)
    page.press("#watch-search", "Enter")
    page.wait_for_selector(".ask .ask__line:has-text('titles')")


def _lanes_top(page: Any) -> float:
    """How far the styles sit below the top of the view, which scrolls."""
    return float(
        page.locator(_VIEW).evaluate(
            "v => document.querySelector('#tp-lanes').getBoundingClientRect().top"
            " - v.getBoundingClientRect().top"
        )
    )


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_what_you_like_opened_from_an_answer_lands_at_the_lanes_and_from_profile_at_the_top(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        _ask(page, watch_state.url)
        page.get_by_role("button", name="What you like").click()
        page.wait_for_selector(f"{_VIEW}.is-on")
        view = page.locator(_VIEW)
        # Once what is below has come in, and at once with less motion: the summary above is
        # scrolled past.
        page.wait_for_function(
            "s => document.querySelector(s).scrollTop > 0", arg=_VIEW, timeout=5000
        )
        assert view.evaluate("v => v.scrollTop") > 0
        assert 0 <= _lanes_top(page) < 40

        page.keyboard.press("Escape")
        page.locator("#you").wait_for(state="hidden")
        page.click(".profile-btn")
        page.click('.you-view[data-view="profile"] [data-you-go="profile/taste"]')
        page.wait_for_selector(f"{_VIEW}.is-on")
        assert view.evaluate("v => v.scrollTop") == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_portrait_still_being_made_when_the_state_is_reset_does_not_overwrite_it(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("amy"), reduced=True
    )
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        page.wait_for_selector("#taste-dock:not([hidden])")
        page.fill("#taste-tell-in", "More Clever heists, please.")
        page.press("#taste-tell-in", "Enter")
        page.locator("#taste-said-log").get_by_text("I will keep that in mind").wait_for()
        # The portrait is being made from the note now, and the next test starts afresh.
        watch_state.state("taste")
        made = page.wait_for_function(
            """() => {
                const last = window.__taste;
                window.__taste = null;
                fetch('/api/account/taste').then(r => r.text()).then(t => (window.__taste = t));
                return last && !last.includes('data-updating') ? last : false;
            }""",
            polling=250,
            timeout=15000,
        ).json_value()
        assert states.NEW_PORTRAIT["summary"] not in made
        assert "Slow-burn coastal drama" in made
    finally:
        capture.close(page)
