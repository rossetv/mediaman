"""Profile › What you like, in real browsers: each style made more or less of with a press and
cleared with another, the styles offered to try and those chosen before, a lane that cannot be
steered saying so, and the line at the foot of the view: a message answered with what it changed,
and what it says when no answers are left, the AI is off or a message could not be sent.

The server's styles and chat are stood in for by routes, with made-up styles and titles; the lanes
and offers are those of the stand-in's own portrait, by their keys."""

from __future__ import annotations

import copy
import io
import json
from typing import Any

import pytest
from PIL import Image
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'


def _anchors(*titles: str) -> list[dict[str, Any]]:
    return [{"title": t, "poster": f"/api/poster/taste-{i}"} for i, t in enumerate(titles)]


STYLES: list[dict[str, Any]] = [
    {
        "key": "slow-burn-coastal-drama",
        "name": "Slow-burn coastal drama",
        "source": "lane",
        "choice": 0,
        "anchors": _anchors("Salt Harbour", "Low Tide Letters"),
    },
    {
        "key": "gentle-period-comedy",
        "name": "Gentle period comedy",
        "source": "lane",
        "choice": 0,
        "anchors": _anchors("Parasol Season", "Mrs Ashby Regrets"),
    },
    {
        "key": "clever-heists",
        "name": "Clever heists",
        "source": "lane",
        "choice": 1,
        "anchors": _anchors("The Vault at Nine"),
    },
    {
        "key": "lantern-lit-mysteries",
        "name": "Lantern-lit mysteries",
        "source": "offer",
        "choice": 0,
        "anchors": _anchors("Echoes of Aldermoor"),
    },
    {
        "key": "night-crossings",
        "name": "Night crossings",
        "source": "offer",
        "choice": 0,
        "anchors": _anchors("Quarter Past Midnight"),
    },
    {
        "key": "loud-action",
        "name": "Loud action films",
        "source": "chosen",
        "choice": -1,
        "anchors": [],
    },
]
HISTORY = [
    {"role": "person", "text": "I liked the sea ones best.", "at": "2026-12-11T20:00:00+00:00"},
    {
        "role": "mediaman",
        "text": "Noted: more stories by the water.",
        "at": "2026-12-11T20:00:02+00:00",
    },
]
_COUNT = """() => { window.__changed = 0;
  document.addEventListener('mm:taste-changed', () => { window.__changed += 1; }); }"""


def _poster(i: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (60, 90), ((70 + 50 * i) % 256, 90, 140)).save(out, "PNG")
    return out.getvalue()


class _Server:
    """The taste endpoints a page asks: styles and chat answered from here, writes kept to read."""

    def __init__(
        self,
        page: Any,
        *,
        left: int = 5,
        history: list[dict[str, Any]] | None = None,
        chat: str | None = None,
        hold: bool = False,
        styles: list[dict[str, Any]] | None = None,
    ) -> None:
        self.styles = copy.deepcopy(STYLES if styles is None else styles)
        self.left = left
        self.history = HISTORY if history is None else history
        self.chat = chat  # None, or "off" for a chat that cannot be had at all
        self.hold = hold
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.posts: list[dict[str, Any]] = []
        self.held: list[Any] = []
        page.route("**/api/account/taste/styles", self._styles)
        page.route("**/api/account/taste/styles/*", self._put)
        page.route("**/api/account/taste/chat", self._chat)
        page.route("**/api/poster/taste-*", self._poster)
        page.add_init_script(script=f"({_COUNT})()")

    def _styles(self, route: Any) -> None:
        route.fulfill(json={"styles": self.styles, "portrait_at": None, "thin": False})

    def _put(self, route: Any) -> None:
        key = route.request.url.rsplit("/", 1)[1]
        body = json.loads(route.request.post_data or "{}")
        self.puts.append((key, body))
        route.fulfill(json={"key": key, "choice": body.get("choice")})

    def _chat(self, route: Any) -> None:
        if route.request.method == "GET":
            available = self.chat != "off"
            route.fulfill(
                json={"messages": self.history, "left": self.left, "available": available}
            )
            return
        self.posts.append(json.loads(route.request.post_data or "{}"))
        if self.hold:
            self.held.append(route)
        else:
            self.answer(route)

    def answer(self, route: Any, body: dict[str, Any] | None = None) -> None:
        route.fulfill(
            json=body
            or {
                "status": "done",
                "reply": "Got it.",
                "note": "Less horror, please.",
                "choices": [],
                "left": self.left,
                "updating": False,
                "held": None,
            }
        )

    def _poster(self, route: Any) -> None:
        route.fulfill(
            body=_poster(int(route.request.url.rsplit("-", 1)[1])), content_type="image/png"
        )


def _open(
    browser: Any, app: WatchApp, viewport: str, *, reduced: bool = True, **server: Any
) -> tuple[Any, _Server]:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=reduced
    )
    page = context.new_page()
    stub = _Server(page, **server)
    page.goto(f"{app.url}/profile/taste")
    page.wait_for_selector(f"{_VIEW}.is-on")
    if server.get("chat") == "off":
        page.wait_for_selector("#taste-note-form:not([hidden])")
    else:
        page.wait_for_selector("#taste-dock:not([hidden])")
    return page, stub


def _style(page: Any, key: str) -> Any:
    """A style on the page by its key: a lane, an offer, or one chosen before."""
    return page.locator(f'{_VIEW} [data-style="{key}"]')


def _round_trip(page: Any) -> None:
    """Back from the routes once more, so a request the page made before has reached them."""
    page.evaluate("() => fetch('/api/account/taste/styles').then(r => r.json())")


def _changed(page: Any) -> int:
    return int(page.evaluate("() => window.__changed"))


def _tell(page: Any, text: str) -> None:
    page.fill("#taste-tell-in", text)
    page.press("#taste-tell-in", "Enter")


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_style_is_more_or_less_at_a_press_and_cleared_by_another(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, stub = _open(browser, watch_state, viewport)
    try:
        lane = _style(page, "gentle-period-comedy")
        more = lane.get_by_role("button", name="More")
        less = lane.get_by_role("button", name="Less")
        assert more.get_attribute("aria-pressed") == "false"
        expect(_style(page, "clever-heists").get_by_role("button", name="More")).to_have_attribute(
            "aria-pressed", "true"
        )

        more.click()
        assert more.get_attribute("aria-pressed") == "true"
        assert less.get_attribute("aria-pressed") == "false"
        expect(lane.locator(".tp-steer__said")).to_contain_text("Saved")
        page.wait_for_function("() => window.__changed === 1")
        assert stub.puts[-1] == ("gentle-period-comedy", {"choice": 1})

        more.click()
        page.wait_for_function("() => window.__changed === 2")
        assert more.get_attribute("aria-pressed") == "false"
        assert stub.puts[-1] == ("gentle-period-comedy", {"choice": 0})

        less.click()
        page.wait_for_function("() => window.__changed === 3")
        assert less.get_attribute("aria-pressed") == "true"
        assert more.get_attribute("aria-pressed") == "false"
        assert lane.get_attribute("data-choice") == "-1"
        assert stub.puts[-1][1]["choice"] == -1
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_each_lane_is_listed_once_with_its_words_posters_and_more_and_less(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, _ = _open(browser, watch_state, viewport)
    try:
        view = page.locator(_VIEW)
        assert view.locator(".tp-lanes > .tp-lane").count() == 3
        for key in ("slow-burn-coastal-drama", "gentle-period-comedy", "clever-heists"):
            lane = _style(page, key)
            assert lane.count() == 1
            name = lane.locator(".tp-lane__name").text_content() or ""
            expect(view.get_by_role("heading", name=name, exact=True)).to_have_count(1)
            expect(lane.get_by_role("group", name=name)).to_be_visible(timeout=2000)
            assert lane.locator(".tp-lane__posters .tp-pp").count() >= 1
            expect(lane.locator(".tp-lane__loves")).to_be_visible(timeout=2000)
            assert lane.locator(".tp-lane__fixed").is_hidden()
        # Its More and Less keep clear of its words: beside them where there is room, under them
        # on a phone, and never over the posters.
        heists = _style(page, "clever-heists")
        steer = heists.locator(".tp-steer").bounding_box()
        words = heists.locator(".tp-lane__loves").bounding_box()
        posters = heists.locator(".tp-lane__posters").bounding_box()
        assert steer["y"] >= words["y"] + words["height"]
        apart = (
            steer["x"] + steer["width"] <= posters["x"]
            or steer["y"] >= posters["y"] + posters["height"]
        )
        assert apart
        # Tab order: a lane's More, then its Less, then the next lane's.
        order = view.locator(".tp-lanes [data-steer]").evaluate_all(
            "bs => bs.map(b => b.dataset.steer + ':' + b.dataset.want)"
        )
        assert order == [
            "slow-burn-coastal-drama:1",
            "slow-burn-coastal-drama:-1",
            "gentle-period-comedy:1",
            "gentle-period-comedy:-1",
            "clever-heists:1",
            "clever-heists:-1",
        ]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_press_the_server_refuses_is_put_back_and_said_so(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(browser, watch_state, "1280")
    try:
        page.route(
            "**/api/account/taste/styles/*",
            lambda route: route.fulfill(status=500, json={"ok": False, "error": "oops"}),
        )
        lane = _style(page, "slow-burn-coastal-drama")
        more = lane.get_by_role("button", name="More")
        more.click()
        page.locator(".ui-toast--error").first.wait_for()
        assert more.get_attribute("aria-pressed") == "false"
        assert lane.get_attribute("data-choice") == "0"
        expect(lane.locator(".tp-steer__said")).to_have_text("Not saved.")
        assert _changed(page) == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_lane_without_a_style_of_its_own_says_why_it_has_no_more_or_less(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(
        browser, watch_state, "1280", styles=[s for s in STYLES if s["key"] != "clever-heists"]
    )
    try:
        heists = _style(page, "clever-heists")
        expect(heists.locator(".tp-steer")).to_be_hidden(timeout=2000)
        fixed = heists.locator(".tp-lane__fixed")
        expect(fixed).to_be_visible()
        fixed.get_by_role("button", name="Tell mediaman instead").click()
        expect(page.locator("#taste-dock.is-open")).to_be_visible()
        assert page.input_value("#taste-tell-in").startswith("About Clever heists")
        assert _style(page, "gentle-period-comedy").locator("[data-steer]").count() == 2
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_offers_can_be_tried_and_a_style_chosen_before_is_listed_with_its_choice(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, stub = _open(browser, watch_state, viewport)
    try:
        view = page.locator(_VIEW)
        offer = _style(page, "night-crossings")
        offer.scroll_into_view_if_needed()
        expect(offer).to_be_visible()
        assert "Quarter Past Midnight" in offer.locator(".tp-offer__titles").inner_text()
        offer.get_by_role("button", name="I’d try it").click()
        page.wait_for_function("() => window.__changed === 1")
        assert stub.puts[-1] == ("night-crossings", {"choice": 1})
        expect(offer.locator(".tp-steer__said")).to_contain_text("Saved")

        told = view.locator("#tp-told")
        expect(told.get_by_role("heading", name="You also told mediaman")).to_be_visible()
        loud = _style(page, "loud-action")
        assert told.locator(".tp-toldi").count() == 1
        assert "You told mediaman" in loud.inner_text()
        expect(loud.get_by_role("button", name="Less")).to_have_attribute("aria-pressed", "true")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_message_sent_with_enter_is_answered_with_what_it_changed(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, stub = _open(browser, watch_state, viewport, reduced=False, hold=True)
    try:
        log = page.locator("#taste-said-log")
        line = page.locator("#taste-tell-line")
        page.click("#taste-tell-in")
        expect(page.locator("#taste-dock.is-open")).to_be_visible()
        expect(log.locator(".tp-said__you").first).to_contain_text("I liked the sea ones best.")
        expect(line).to_have_text("5 answers left today, shared with AI search")

        _tell(page, "Fewer period comedies, please.")
        answering = log.locator(".tp-said__mm.is-answering")
        expect(answering).to_be_visible()
        assert page.evaluate(
            "() => document.querySelector('.tp-said__dots > i').getAnimations().length"
        )
        assert stub.posts == [{"message": "Fewer period comedies, please."}]
        assert page.input_value("#taste-tell-in") == ""
        assert page.locator("#taste-tell-go").get_attribute("aria-disabled") == "true"
        assert _changed(page) == 0

        stub.answer(
            stub.held.pop(),
            {
                "status": "done",
                "reply": "Fewer period comedies from now on.",
                "note": "Fewer period comedies.",
                "choices": [
                    {"key": "gentle-period-comedy", "name": "Gentle period comedy", "choice": -1}
                ],
                "left": 4,
                "updating": True,
                "held": None,
            },
        )
        log.get_by_text("Fewer period comedies from now on.").wait_for()
        assert answering.count() == 0
        chips = log.locator(".tp-said__x").last.locator(".tp-got")
        expect(chips.first).to_contain_text("Less")
        expect(chips.first).to_contain_text("Gentle period comedy")
        expect(chips.last).to_have_text("Kept in your words")
        less = _style(page, "gentle-period-comedy").get_by_role("button", name="Less")
        assert less.get_attribute("aria-pressed") == "true"
        expect(line).to_have_text("4 answers left today, shared with AI search")
        expect(page.locator("#tp-note")).to_have_text("Fewer period comedies.")
        assert _changed(page) == 1
        assert page.evaluate("() => document.activeElement.id") == "taste-tell-in"
        # The rewrite it started is said under the banner.
        expect(page.locator('#tp-status[data-state="updating"]')).to_contain_text("Rewriting")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
def test_the_line_s_close_button_shuts_it_and_gives_the_keyboard_to_the_banner_s_tell(
    browser: Any, watch_state: WatchApp, by: str
) -> None:
    page, _stub = _open(browser, watch_state, "1280")
    try:
        dock = page.locator("#taste-dock")
        page.click("#taste-tell-in")
        expect(dock).to_have_class("tp-dock is-open")
        close = dock.get_by_role("button", name="Close the conversation")
        expect(close).to_be_visible()
        if by == "mouse":
            close.click()
        else:
            # Back past the examples to the close button, as a keyboard reaches it.
            for _ in range(8):
                page.keyboard.press("Shift+Tab")
                if page.evaluate("() => document.activeElement.classList.contains('tp-dock__x')"):
                    break
            expect(close).to_be_focused()
            page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        expect(dock).to_have_class("tp-dock")
        expect(page.locator(f"{_VIEW} .tp-hero [data-tell]")).to_be_focused()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_message_whose_rewrite_is_put_off_says_why_and_when_the_next_can_run(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        _tell(page, "More heists.")
        stub.answer(
            stub.held.pop(),
            {
                "status": "done",
                "reply": "More heists it is.",
                "note": "More heists.",
                "choices": [],
                "left": 4,
                "updating": False,
                "held": {"reason": "wait", "next_at": "2026-12-12T15:20:00+00:00"},
            },
        )
        status = page.locator('#tp-status[data-state="refused"]')
        expect(status).to_contain_text("at most once an hour")
        expect(status).to_contain_text(
            page.evaluate(
                "() => new Date('2026-12-12T15:20:00+00:00')"
                ".toLocaleTimeString('en-GB', {hour: '2-digit', minute: '2-digit'})"
            )
        )
        status.get_by_role("button", name="Dismiss").click()
        expect(page.locator("#tp-status")).to_have_count(0)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("status", ["limit", "off"])
def test_no_answers_left_keeps_the_words_and_ai_off_leaves_the_note(
    browser: Any, watch_state: WatchApp, status: str
) -> None:
    page, stub = _open(browser, watch_state, "390", hold=True)
    try:
        _tell(page, "More heists.")
        shut = {"status": "limit", "left": 0} if status == "limit" else {"status": "off"}
        stub.answer(stub.held.pop(), shut)
        if status == "limit":
            line = page.locator("#taste-tell-line")
            expect(line).to_contain_text("No AI answers left today")
            assert page.locator("#taste-tell-go").get_attribute("aria-disabled") == "true"
            assert page.input_value("#taste-tell-in") == "More heists."
            page.press("#taste-tell-in", "Enter")
            _round_trip(page)
            assert len(stub.posts) == 1
            assert page.locator("#taste-said-log .tp-said__x").count() == 1  # the one from before
        else:
            expect(page.locator("#taste-dock")).to_be_hidden()
            expect(page.locator("#taste-note-form")).to_be_visible()
            expect(page.locator("#tp-words-off")).to_be_visible()
        assert _changed(page) == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_none_left_today_the_line_opens_shut(browser: Any, watch_state: WatchApp) -> None:
    page, stub = _open(browser, watch_state, "1280", left=0, history=[])
    try:
        page.click("#taste-tell-in")
        expect(page.locator("#taste-tell-line")).to_contain_text("No AI answers left today")
        expect(page.locator("#taste-said-log .tp-said__none")).to_be_visible()
        page.fill("#taste-tell-in", "More heists.")
        assert page.locator("#taste-tell-go").get_attribute("aria-disabled") == "true"
        page.locator("#taste-tell-go").click(force=True)
        _round_trip(page)
        assert stub.posts == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_less_motion_mediaman_answering_shows_and_stands_still(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "390", reduced=True, hold=True)
    try:
        _tell(page, "More heists.")
        answering = page.locator(".tp-said__mm.is-answering")
        expect(answering).to_contain_text("mediaman is reading that")
        assert (
            page.evaluate(
                "() => [...document.querySelectorAll('.tp-said__mm.is-answering, .tp-said__mm.is-answering *')]"
                ".reduce((n, e) => n + e.getAnimations().length, 0)"
            )
            == 0
        )
        stub.answer(stub.held.pop())
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_less_motion_the_view_and_the_line_show_whole_at_once(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(browser, watch_state, "1280", reduced=True)
    try:
        # Shown again, nothing inside the view or the open line is left hidden for a frame.
        running = page.evaluate(
            """() => {
              const view = document.querySelector('.you-view[data-view="profile/taste"]');
              const dock = document.querySelector('#taste-dock');
              const sheet = dock.querySelector('.tp-dock__sheet');
              view.classList.remove('is-on');
              getComputedStyle(view).visibility;
              view.classList.add('is-on');
              dock.classList.add('is-open');
              getComputedStyle(sheet).visibility;
              return view.getAnimations({ subtree: true }).map(a => a.transitionProperty || a.animationName);
            }"""
        )
        assert "visibility" not in running
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_ai_off_the_note_has_its_own_form_ready_to_save(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", chat="off")
    try:
        expect(page.locator("#tp-words-off")).to_contain_text("The AI is off")
        expect(page.locator("#taste-dock")).to_be_hidden()
        save = page.locator("#taste-note-save")
        # Never disabled, so it keeps the focus when pressed; it says it has nothing to save.
        assert not save.evaluate("b => b.disabled")
        assert save.get_attribute("aria-disabled") == "true"
        page.fill("#taste-note", "Less horror, please. More sea.")
        assert save.get_attribute("aria-disabled") == "false"
        # Tell mediaman takes the person to the note instead.
        page.locator(".tp-hero [data-tell]").click()
        expect(page.locator("#taste-note")).to_be_focused()
        assert stub.posts == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_message_sent_while_a_search_is_answered_keeps_its_words_and_says_why(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        _tell(page, "More heists.")
        page.locator(".tp-said__mm.is-answering").wait_for()
        stub.held.pop().fulfill(status=409, json={"ok": False, "error": "running", "run_id": 3})
        expect(page.locator("#taste-tell-line")).to_contain_text("search is still being answered")
        assert page.input_value("#taste-tell-in") == "More heists."
        assert page.locator(".tp-said__mm.is-answering").count() == 0
        assert page.locator("#taste-tell-go").get_attribute("aria-disabled") == "false"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_failed_send_puts_its_words_back_ahead_of_what_was_typed_meanwhile(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        _tell(page, "hello")
        page.locator(".tp-said__mm.is-answering").wait_for()
        page.locator("#taste-tell-in").press_sequentially("second")
        assert page.locator("#taste-tell-go").get_attribute("aria-disabled") == "true"
        page.press("#taste-tell-in", "Enter")
        assert len(stub.posts) == 1
        stub.held.pop().fulfill(status=429, json={"ok": False, "error": "chatting"})
        page.wait_for_function("() => !document.querySelector('.tp-said__mm.is-answering')")
        assert page.input_value("#taste-tell-in") == "hello\nsecond"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_failed_send_never_puts_back_more_than_the_box_may_hold(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        failed = "a" * 450
        _tell(page, failed)
        page.locator(".tp-said__mm.is-answering").wait_for()
        page.evaluate("() => { document.querySelector('#taste-tell-in').value = 'b'.repeat(100); }")
        stub.held.pop().fulfill(status=502, json={"ok": False, "error": "no_answer", "left": 4})
        page.wait_for_function("() => !document.querySelector('.tp-said__mm.is-answering')")
        value = page.input_value("#taste-tell-in")
        assert len(value) == 500
        assert value.startswith(failed + "\n")
        expect(page.locator("#taste-tell-line")).to_contain_text("didn’t reach mediaman")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_write_refused_as_another_accounts_reloads_the_page_without_search_loaded(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(browser, watch_state, "1280")
    try:
        page.route(
            "**/api/account/taste/styles/*",
            lambda route: route.fulfill(status=409, json={"ok": False, "error": "other_account"}),
        )
        page.evaluate("() => { delete window.MMWatch.ask; window.__kept = true; }")
        with page.expect_navigation():
            _style(page, "gentle-period-comedy").get_by_role("button", name="More").click()
        assert page.evaluate("() => window.__kept") is None
    finally:
        capture.close(page)
