"""The AI's answer and What you like together, against the stand-in's own server with nothing
stood in for in the browser: a question answered in rows, the check-in opened from it, a style
made more and another less of, a word with mediaman that changes a style, and the bar that offers
new picks once it is closed."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture, states
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_DIALOG = "dialog.ck"
_QUESTION = "quiet films to watch tonight that I would love"


def _shown(page: Any) -> Any:
    """The check-in open on how mediaman sees the person."""
    dialog = page.locator(_DIALOG)
    expect(dialog.locator(".ck-step.is-overview")).to_be_visible(timeout=8000)
    return dialog


def _answer(page: Any, title: str, want: str) -> None:
    """From the overview, the style *title* answered *want*, and back on the overview once seen."""
    dialog = page.locator(_DIALOG)
    dialog.locator(".ck-tile", has_text=title).click()
    expect(dialog.locator("#ck-title")).to_have_text(title)
    dialog.get_by_role("radio", name=want).click()
    expect(dialog.get_by_role("radio", name=want)).to_have_attribute("aria-checked", "true")
    expect(dialog.locator("#ck-title")).not_to_have_text(title, timeout=3000)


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

        page.get_by_role("button", name="What you like").first.click()
        dialog = _shown(page)
        dialog.get_by_role("button", name="Refresh taste").click()
        expect(dialog.locator("#ck-title")).to_have_text("Slow-burn coastal drama")
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        dialog.get_by_role("radio", name="Less").click()
        expect(dialog.locator("#ck-title")).to_have_text("Clever heists", timeout=3000)

        for _ in range(8):
            if dialog.locator("#ck-title").inner_text() == "Anything else mediaman should know?":
                break
            dialog.locator("[data-ck-next]").click()
        box = dialog.get_by_role("textbox", name="Tell mediaman about your taste")
        box.fill("More Clever heists, please.")
        box.press("Enter")
        expect(dialog.locator(".ck-said")).to_contain_text("I will keep that in mind")
        dialog.get_by_role("button", name="Finish").click()
        # What was said is in the note, and the portrait is made again from it.
        expect(dialog.locator("[data-ck-upd]")).to_contain_text("rewritten", timeout=20000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)

        # The server kept all three past the new portrait, by the styles' keys.
        portrait = watch_state.get_json("/api/account/taste/portrait", who="amy")
        assert portrait["portrait"]["summary"] == states.NEW_PORTRAIT["summary"]
        chosen = {
            s["key"]: s["choice"]
            for s in portrait["portrait"]["lanes"] + portrait["portrait"]["offers"]
        }
        assert chosen["slow-burn-coastal-drama"] == 1
        assert chosen["gentle-period-comedy"] == -1
        # Each change said whose page it was sent from, as search knows it.
        account = page.evaluate("() => window.MMWatch.ask.state().account")
        changes = [r for r in writes if "/styles/" in r.url or r.url.endswith("/chat")]
        assert account and len(changes) == 3
        # Nothing else is written but the marks that the new portrait was seen.
        others = {
            (r.method, r.url.split("/api/account/taste")[1]) for r in writes if r not in changes
        }
        assert others == {("PUT", "/seen")}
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
        page.get_by_role("button", name="What you like").first.click()
        _shown(page)
        _answer(page, "Clever heists", "Less")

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
        dialog = _shown(page)
        dialog.locator('[data-go="say"]').click()
        box = dialog.get_by_role("textbox", name="Tell mediaman about your taste")
        box.fill("More Clever heists, please.")
        box.press("Enter")
        expect(dialog.locator(".ck-said")).to_contain_text("I will keep that in mind")
        # The portrait is being made from the note now, and the next test starts afresh.
        watch_state.state("taste")
        made = page.wait_for_function(
            """() => {
                const last = window.__taste;
                window.__taste = null;
                fetch('/api/account/taste/portrait').then(r => r.json()).then(t => (window.__taste = t));
                return last && !last.updating ? last : false;
            }""",
            polling=250,
            timeout=15000,
        ).json_value()
        assert made["portrait"]["summary"] != states.NEW_PORTRAIT["summary"]
        assert "Slow-burn coastal drama" in [lane["name"] for lane in made["portrait"]["lanes"]]
    finally:
        capture.close(page)
