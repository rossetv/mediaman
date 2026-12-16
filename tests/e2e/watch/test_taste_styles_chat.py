"""Profile › What you like, in real browsers: a lane of the portrait made more or less of with a
press and cleared with another, each lane listed once with its own minus and plus, the styles
beyond the person's own folded away, and a word with mediaman that it
answers, that changes the styles, and that says so when no answers are left or the AI is off.

The server's styles and chat are stood in for by routes, with made-up styles and titles; the lanes
are those of the stand-in's own portrait, by their keys."""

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
        "anchors": _anchors("Salt Harbour", "Low Tide Letters", "The Lamp Keepers"),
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
        "anchors": _anchors("The Vault at Nine", "Glass Key", "Paper Ledger"),
    },
    {
        "key": "orbit-survival",
        "name": "Survival in orbit",
        "source": "offer",
        "choice": 0,
        "anchors": _anchors("Tessera Station", "Long Orbit"),
    },
    {
        "key": "village-mysteries",
        "name": "Village mysteries",
        "source": "offer",
        "choice": 0,
        "anchors": _anchors("Hollow Lane", "The Mill Pond"),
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
            if self.chat == "off":
                route.fulfill(json={"messages": [], "left": self.left, "available": False})
            else:
                route.fulfill(json={"messages": self.history, "left": self.left})
            return
        self.posts.append(json.loads(route.request.post_data or "{}"))
        if self.hold:
            self.held.append(route)
        else:
            self.answer(route)

    def answer(self, route: Any, body: dict[str, Any] | None = None) -> None:
        route.fulfill(
            json=body or {"reply": "Got it.", "note": "", "choices": [], "left": self.left}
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
    page.wait_for_selector(f"{_VIEW}.is-on #taste-styles:not([hidden])")
    page.wait_for_selector("#taste-chat:not([hidden])")
    return page, stub


def _row(page: Any, name: str) -> Any:
    """A style's row by its name: a lane of the portrait, or one listed below it."""
    return (
        page.locator(_VIEW)
        .locator(".tp-lane[data-key], .tp-style")
        .filter(has=page.locator(".tp-lane__name, .tp-style__name", has_text=name))
    )


def _round_trip(page: Any) -> None:
    """Back from the routes once more, so a request the page made before has reached them."""
    page.evaluate("() => fetch('/api/account/taste/styles').then(r => r.json())")


def _changed(page: Any) -> int:
    return int(page.evaluate("() => window.__changed"))


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_style_is_more_or_less_at_a_press_and_cleared_by_another(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, stub = _open(browser, watch_state, viewport)
    try:
        row = _row(page, "Gentle period comedy")
        more = row.get_by_role("button", name="More of this")
        less = row.get_by_role("button", name="Less of this")
        assert more.get_attribute("aria-pressed") == "false"
        assert (
            _row(page, "Clever heists")
            .get_by_role("button", name="More of this")
            .get_attribute("aria-pressed")
            == "true"
        )

        more.click()
        assert more.get_attribute("aria-pressed") == "true"
        assert less.get_attribute("aria-pressed") == "false"
        page.locator('.tp-lane.is-saved[data-key="gentle-period-comedy"]').wait_for()
        page.wait_for_function("() => window.__changed === 1")
        key, body = stub.puts[-1]
        assert key == "gentle-period-comedy"
        assert body == {"choice": 1}

        more.click()
        page.wait_for_function("() => window.__changed === 2")
        assert more.get_attribute("aria-pressed") == "false"
        assert stub.puts[-1] == ("gentle-period-comedy", {**body, "choice": 0})

        less.click()
        page.wait_for_function("() => window.__changed === 3")
        assert less.get_attribute("aria-pressed") == "true"
        assert more.get_attribute("aria-pressed") == "false"
        assert stub.puts[-1][1]["choice"] == -1
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_each_lane_is_listed_once_with_its_words_posters_and_minus_and_plus(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, _ = _open(browser, watch_state, viewport)
    try:
        view = page.locator(_VIEW)
        assert view.locator("#taste-portrait .tp-lanes > .tp-lane").count() == 3
        for name in ("Slow-burn coastal drama", "Gentle period comedy", "Clever heists"):
            # Once on the page, and that once is the lane under What you watch most.
            assert view.get_by_text(name, exact=True).count() == 1
            row = _row(page, name)
            assert row.evaluate("li => li.matches('.tp-lanes > .tp-lane.has-say')")
            # Drawn while the view slides in, a lane may take a frame to show.
            expect(row.get_by_role("group", name=name)).to_be_visible(timeout=2000)
            assert row.locator(".tp-style__pic img").count() >= 2
            expect(row.locator(".tp-lane__loves")).to_be_visible(timeout=2000)
        # Below them only the styles beyond the lanes, folded away: none of the lanes again.
        assert view.locator("#taste-styles-list > li").count() == 0
        expect(view.locator("#taste-styles-list")).to_be_hidden(timeout=2000)
        expect(view.locator("#taste-styles-more-toggle")).to_be_visible(timeout=2000)
        # The words and the share keep clear of the minus and plus: on the name's line where
        # there is room, under the words on a phone.
        heists = _row(page, "Clever heists")
        say = heists.locator(".tp-style__say").bounding_box()
        for part in (".tp-lane__name", ".tp-lane__share", ".tp-lane__loves", ".tp-lane__anchors"):
            box = heists.locator(part).bounding_box()
            apart = (
                box["x"] + box["width"] + 8 <= say["x"]
                or box["y"] + box["height"] <= say["y"]
                or say["y"] + say["height"] <= box["y"]
            )
            assert apart, part
        if viewport == "390":
            words = heists.locator(".tp-lane__anchors").bounding_box()
            assert say["y"] >= words["y"] + words["height"]
        else:
            name = heists.locator(".tp-lane__name").bounding_box()
            assert say["y"] < name["y"] + name["height"] and say["y"] + say["height"] > name["y"]
        # Tab order: a lane's minus, then its plus, then the next lane's.
        order = view.locator("#taste-portrait .tp-style__btn").evaluate_all(
            "bs => bs.map(b => b.closest('[data-key]').dataset.key + ':' + b.dataset.choice)"
        )
        assert order == [
            "slow-burn-coastal-drama:-1",
            "slow-burn-coastal-drama:1",
            "gentle-period-comedy:-1",
            "gentle-period-comedy:1",
            "clever-heists:-1",
            "clever-heists:1",
        ]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_press_on_a_lane_the_server_refuses_is_put_back(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(browser, watch_state, "1280")
    try:
        page.route(
            "**/api/account/taste/styles/*",
            lambda route: route.fulfill(status=500, json={"ok": False, "error": "oops"}),
        )
        more = _row(page, "Slow-burn coastal drama").get_by_role("button", name="More of this")
        more.click()
        page.locator(".ui-toast--error").first.wait_for()
        assert more.get_attribute("aria-pressed") == "false"
        assert _row(page, "Slow-burn coastal drama").get_attribute("data-said") == ""
        assert _changed(page) == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_lane_without_a_style_of_its_own_stays_a_card_of_words(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(
        browser, watch_state, "1280", styles=[s for s in STYLES if s["key"] != "clever-heists"]
    )
    try:
        heists = page.locator(f'{_VIEW} .tp-lane[data-key="clever-heists"]')
        expect(heists.get_by_text("Clever heists")).to_be_visible(timeout=2000)
        assert heists.locator(".tp-style__say, .tp-style__pics").count() == 0
        assert "has-say" not in (heists.get_attribute("class") or "")
        assert _row(page, "Gentle period comedy").locator(".tp-style__btn").count() == 2
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_more_styles_folds_out_the_offers_and_you_asked_for_lists_the_rest(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = _open(browser, watch_state, "1280")
    try:
        view = page.locator(_VIEW)
        expect(_row(page, "Slow-burn coastal drama")).to_be_visible(timeout=2000)
        expect(_row(page, "Survival in orbit")).not_to_be_visible(timeout=2000)
        view.get_by_text("More styles").click()
        _row(page, "Survival in orbit").wait_for()
        expect(_row(page, "Village mysteries")).to_be_visible(timeout=2000)
        assert "Tessera Station, Long Orbit" in _row(page, "Survival in orbit").inner_text()

        asked = view.locator("#taste-styles-asked")
        expect(asked.get_by_role("heading", name="You asked for")).to_be_visible(timeout=2000)
        loud = _row(page, "Loud action films")
        assert asked.locator(".tp-style").count() == 1
        expect(loud).to_be_visible(timeout=2000)
        assert (
            loud.get_by_role("button", name="Less of this").get_attribute("aria-pressed") == "true"
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_message_sent_with_enter_is_answered_and_its_changes_show_in_the_styles(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page, stub = _open(browser, watch_state, viewport, reduced=False, hold=True)
    try:
        log = page.locator("#taste-chat-log")
        assert log.locator(".tp-msg--me").first.inner_text().endswith("I liked the sea ones best.")
        assert log.locator(".tp-msg--mm .tp-chat__mark").count() == 1
        assert page.locator("#taste-chat-state").inner_text() == "5 left today"

        page.fill("#taste-chat-inp", "Fewer period comedies, please.")
        page.press("#taste-chat-inp", "Enter")
        page.wait_for_function("() => document.querySelector('.tp-msg--typing')")
        mine = log.locator(".tp-msg--me").last
        assert mine.inner_text().endswith("Fewer period comedies, please.")
        box, field = mine.bounding_box(), log.bounding_box()
        assert box["x"] + box["width"] > field["x"] + field["width"] - 20  # it sits right
        dots = page.locator(".tp-msg--typing .tp-dots > i").first
        expect(dots).to_be_visible(timeout=2000)
        assert (
            page.evaluate("() => document.querySelector('.tp-dots > i').getAnimations().length") > 0
        )
        assert stub.posts == [{"message": "Fewer period comedies, please."}]
        assert page.input_value("#taste-chat-inp") == ""
        assert _changed(page) == 0

        stub.answer(
            stub.held.pop(),
            {
                "reply": "Fewer period comedies from now on.",
                "note": "Fewer period comedies.",
                "choices": [
                    {"key": "gentle-period-comedy", "name": "Gentle period comedy", "choice": -1}
                ],
                "left": 4,
            },
        )
        log.get_by_text("Fewer period comedies from now on.").wait_for()
        assert page.locator(".tp-msg--typing").count() == 0
        theirs = log.locator(".tp-msg--mm").last
        assert theirs.locator(".tp-chat__mark").count() == 1
        assert theirs.bounding_box()["x"] < field["x"] + 30  # it sits left
        less = _row(page, "Gentle period comedy").get_by_role("button", name="Less of this")
        assert less.get_attribute("aria-pressed") == "true"
        assert page.locator("#taste-chat-state").inner_text() == "4 left today"
        assert _changed(page) == 1
        assert page.evaluate("() => document.activeElement.id") == "taste-chat-inp"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("status", ["limit", "off"])
def test_no_answers_left_shuts_the_chat_with_the_words_kept_and_ai_off_leaves_the_note(
    browser: Any, watch_state: WatchApp, status: str
) -> None:
    page, stub = _open(browser, watch_state, "390", hold=True)
    try:
        page.fill("#taste-chat-inp", "More heists.")
        page.locator("#taste-chat-send").click()
        shut = {"status": "limit", "left": 0} if status == "limit" else {"status": "off"}
        stub.answer(stub.held.pop(), shut)
        state = page.locator("#taste-chat-state")
        state.get_by_text(
            "No AI answers left today" if status == "limit" else "AI is off"
        ).wait_for()
        assert page.locator("#taste-chat-send").get_attribute("aria-disabled") == "true"
        page.press("#taste-chat-inp", "Enter")
        _round_trip(page)
        assert len(stub.posts) == 1
        assert _changed(page) == 0
        if status == "limit":
            expect(page.locator("#taste-chat-inp")).to_be_visible(timeout=2000)
            assert page.input_value("#taste-chat-inp") == "More heists."
            assert page.locator("#taste-chat-log .tp-msg--me").count() == 1  # the one from before
            expect(page.locator("#taste-note-form")).not_to_be_visible(timeout=2000)
        else:
            expect(page.locator(".tp-chat__card")).not_to_be_visible(timeout=2000)
            expect(page.locator("#taste-note-form")).to_be_visible(timeout=2000)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_none_left_today_the_chat_opens_shut(browser: Any, watch_state: WatchApp) -> None:
    page, stub = _open(browser, watch_state, "1280", left=0, history=[])
    try:
        assert "No AI answers left today" in page.locator("#taste-chat-state").inner_text()
        expect(page.locator("#taste-chat-log .is-intro")).to_be_visible(timeout=2000)
        assert page.locator("#taste-chat-inp").get_attribute("aria-disabled") == "true"
        assert not page.locator("#taste-chat-inp").is_editable()
        page.locator("#taste-chat-send").click(force=True)
        _round_trip(page)
        assert stub.posts == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_less_motion_mediaman_writing_shows_and_stands_still(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "390", reduced=True, hold=True)
    try:
        page.fill("#taste-chat-inp", "More heists.")
        page.press("#taste-chat-inp", "Enter")
        dots = page.locator(".tp-msg--typing .tp-dots > i")
        dots.first.wait_for()
        assert dots.count() == 3
        for i in range(3):
            expect(dots.nth(i)).to_be_visible(timeout=2000)
        assert (
            page.evaluate(
                "() => [...document.querySelectorAll('.tp-msg--typing *')]"
                ".reduce((n, e) => n + e.getAnimations().length, 0)"
            )
            == 0
        )
        stub.answer(stub.held.pop())
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_ai_off_the_chat_opens_shut_and_the_note_has_its_own_form(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", chat="off")
    try:
        assert "AI is off" in page.locator("#taste-chat-state").inner_text()
        expect(page.locator("#taste-note-form")).to_be_visible(timeout=2000)
        expect(page.locator(".tp-chat__card")).not_to_be_visible(timeout=2000)
        assert stub.posts == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_message_sent_while_a_search_is_answered_keeps_its_words_and_says_why(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        page.fill("#taste-chat-inp", "More heists.")
        page.press("#taste-chat-inp", "Enter")
        page.wait_for_function("() => document.querySelector('.tp-msg--typing')")
        stub.held.pop().fulfill(status=409, json={"ok": False, "error": "running", "run_id": 3})
        page.locator("#taste-chat-state").get_by_text("search is still being answered").wait_for()
        assert page.input_value("#taste-chat-inp") == "More heists."
        assert page.locator(".tp-msg--typing").count() == 0
        assert page.locator("#taste-chat-send").get_attribute("aria-disabled") == "false"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_failed_send_puts_its_words_back_ahead_of_what_was_typed_meanwhile(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        page.fill("#taste-chat-inp", "hello")
        page.press("#taste-chat-inp", "Enter")
        page.wait_for_function("() => document.querySelector('.tp-msg--typing')")
        page.fill("#taste-chat-inp", "second")
        assert page.locator("#taste-chat-send").get_attribute("aria-disabled") == "true"
        page.press("#taste-chat-inp", "Enter")
        assert len(stub.posts) == 1
        stub.held.pop().fulfill(status=429, json={"ok": False, "error": "chatting"})
        page.wait_for_function("() => !document.querySelector('.tp-msg--typing')")
        assert page.input_value("#taste-chat-inp") == "hello\nsecond"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_failed_send_never_puts_back_more_than_the_box_may_hold(
    browser: Any, watch_state: WatchApp
) -> None:
    page, stub = _open(browser, watch_state, "1280", hold=True)
    try:
        failed = "a" * 450
        page.fill("#taste-chat-inp", failed)
        page.press("#taste-chat-inp", "Enter")
        page.wait_for_function("() => document.querySelector('.tp-msg--typing')")
        page.fill("#taste-chat-inp", "b" * 100)
        stub.held.pop().fulfill(status=429, json={"ok": False, "error": "chatting"})
        page.wait_for_function("() => !document.querySelector('.tp-msg--typing')")
        value = page.input_value("#taste-chat-inp")
        assert len(value) == 500
        assert value.startswith(failed + "\n")
    finally:
        capture.close(page)
