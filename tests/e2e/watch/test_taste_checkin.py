"""Profile › What you like: the check-in, in real browsers. A portrait the person has not been
through opens on its check-in by itself, once; closed, it counts as seen on the server. Each style
is answered Less, About right or More and kept as pressed; what misses can be pressed as wrong,
which starts a word to mediaman; and the last card lists what the visit changed and what the
rewrite is doing.

The portrait, styles and seen mark are the app's own (state ``taste_moved``, a portrait made since
the one amy last looked over); mediaman's answers to a message are stood in for by a route, so
no model is asked."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_taste_portrait import MISSED

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'
_DIALOG = "dialog.ck"
_TOMORROW_9 = (datetime.fromisoformat(lib.NOW) + timedelta(days=1)).isoformat()


def _open(browser: Any, app: WatchApp, viewport: str, *, reduced: bool = True) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=reduced
    )
    page = context.new_page()
    page.goto(f"{app.url}/profile/taste")
    return page


def _portrait(app: WatchApp) -> dict[str, Any]:
    return app.get_json("/api/account/taste/portrait", who="amy")


def _choices(app: WatchApp) -> dict[str, int]:
    styles = app.get_json("/api/account/taste/styles", who="amy")["styles"]
    return {s["key"]: s["choice"] for s in styles}


def _answer_chat(page: Any, body: dict[str, Any]) -> list[dict[str, Any]]:
    """mediaman's answer to whatever is sent: *body*. Returns the messages sent, as they come.

    Once an answer has said a rewrite started, the portrait read again says so too, as the
    server's would: one saying none runs tells the page that rewrite ended."""
    sent: list[dict[str, Any]] = []

    def chat(route: Any) -> None:
        if route.request.method != "POST":
            route.fallback()
            return
        sent.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(json={"ok": True, "status": "done", **body})

    def portrait(route: Any) -> None:
        if not (sent and body.get("updating")):
            route.fallback()
            return
        data = route.fetch().json()
        data.update(updating=True, updating_by="person", held=None)
        route.fulfill(json=data)

    page.route("**/api/account/taste/chat", chat)
    page.route("**/api/account/taste/portrait", portrait)
    return sent


def _to(page: Any, title: str) -> None:
    """Next, until the card titled *title* shows."""
    dialog = page.locator(_DIALOG)
    for _ in range(10):
        if dialog.locator("#ck-title").inner_text() == title:
            return
        dialog.locator("[data-ck-next]").click()
    raise AssertionError(f"no card {title!r}")


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_new_portrait_opens_its_check_in_once_and_closed_it_is_seen(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    made_at = _portrait(watch_state)["portrait"]["made_at"]
    assert _portrait(watch_state)["seen_made_at"] != made_at
    page = _open(browser, watch_state, viewport)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        expect(dialog.locator("#ck-title")).to_be_visible()
        assert page.evaluate(
            "() => document.querySelector('dialog.ck').contains(document.activeElement)"
        )
        card = dialog.locator(".ck__card").bounding_box()
        width, height = capture.VIEWPORTS[viewport]
        if viewport == "390":
            # On a phone it is a sheet over the whole screen.
            assert card["width"] == width and card["height"] == height
        else:
            assert card["width"] < width and card["height"] < height

        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        # The page under it is still open: Escape closed the check-in alone.
        expect(page.locator(f"{_VIEW}.is-on")).to_be_visible()
        page.wait_for_function(
            "() => !document.activeElement || !document.activeElement.closest('dialog')"
        )
        for _ in range(20):
            if _portrait(watch_state)["seen_made_at"] == made_at:
                break
            page.wait_for_timeout(100)
        assert _portrait(watch_state)["seen_made_at"] == made_at

        page.reload()
        page.locator(f"{_VIEW}.is-on").wait_for()
        page.wait_for_timeout(800)
        expect(page.locator(_DIALOG)).to_have_count(0)

        # The page's button opens it again, and closing gives the keyboard back to the button.
        button = page.locator(_VIEW).get_by_role("button", name="Check in")
        button.click()
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=5000)
        page.locator(_DIALOG).get_by_role("button", name="Close the check-in").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(button).to_be_focused()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("viewport", ["390"])
def test_each_style_is_answered_in_turn_and_done_lists_what_changed(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    before = _choices(watch_state)
    page = _open(browser, watch_state, viewport)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        dialog.get_by_role("button", name="Start").click()
        expect(dialog.locator("#ck-title")).to_have_text("Slow-burn coastal drama")
        group = dialog.get_by_role("radiogroup", name="How much of this do you want?")
        lit = "true" if before.get("slow-burn-coastal-drama", 0) == 0 else "false"
        expect(group.get_by_role("radio", name="About right")).to_have_attribute(
            "aria-checked", lit
        )

        group.get_by_role("radio", name="More").click()
        expect(group.get_by_role("radio", name="More")).to_have_attribute("aria-checked", "true")
        # Seen lit, the answer moves on to the next style by itself.
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        dialog.get_by_role("radio", name="Less").click()
        expect(dialog.locator("#ck-title")).to_have_text("Clever heists", timeout=3000)

        _to(page, "That’s you, for now.")
        summary = dialog.locator("[data-ck-sum]")
        expect(summary).to_contain_text("More")
        expect(summary).to_contain_text("Slow-burn coastal drama")
        expect(summary).to_contain_text("Gentle period comedy")
        assert "Clever heists" not in summary.inner_text()
        after = _choices(watch_state)
        assert after["slow-burn-coastal-drama"] == 1
        assert after["gentle-period-comedy"] == -1

        made_at = _portrait(watch_state)["portrait"]["made_at"]
        dialog.get_by_role("button", name="Done").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(300)
        assert _portrait(watch_state)["seen_made_at"] == made_at
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize(
    ("rewrite", "status"),
    [
        ({"updating": True, "held": None}, "Rewriting your portrait"),
        (
            {"updating": False, "held": {"reason": "daily", "next_at": _TOMORROW_9}},
            "today’s rewrites. The next can run tomorrow at",
        ),
    ],
)
def test_what_misses_pressed_as_wrong_is_said_and_done_tells_the_rewrite(
    browser: Any, watch_state: WatchApp, rewrite: dict[str, Any], status: str
) -> None:
    page = _open(browser, watch_state, "1280")
    sent = _answer_chat(
        page,
        {
            "reply": "Noted: some gore is fine.",
            "note": "Likes a little gore.",
            "choices": [],
            "left": 3,
            **rewrite,
        },
    )
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        _to(page, "Is any of this wrong?")
        chip = dialog.get_by_role("button", name="Gore and jump scares")
        chip.click()
        expect(chip).to_have_attribute("aria-pressed", "true")

        _to(page, "Anything else mediaman should know?")
        box = dialog.get_by_role("textbox", name="Tell mediaman about your taste")
        expect(box).to_have_value("Actually, I do like gore and jump scares.")
        dialog.get_by_role("button", name="Send").click()
        expect(dialog.locator(".ck-said")).to_contain_text("Noted: some gore is fine.")
        expect(dialog.locator(".ck-said")).to_contain_text("Kept in your words")
        assert sent == [{"message": "Actually, I do like gore and jump scares."}]
        expect(dialog.locator(".ck-tell__line")).to_contain_text("3 answers left today")

        dialog.get_by_role("button", name="Finish").click()
        expect(dialog.locator("#ck-title")).to_have_text("That’s you, for now.")
        expect(dialog.locator("[data-ck-sum]")).to_contain_text("Kept in your words")
        expect(dialog.locator("[data-ck-upd]")).to_contain_text(status)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_what_the_check_in_changed_is_on_the_page_once_it_closes(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        dialog.get_by_role("button", name="Start").click()
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        _to(page, "Anything else mediaman should know?")
        box = dialog.get_by_role("textbox", name="Tell mediaman about your taste")
        box.fill("More clever heists, please.")
        box.press("Enter")
        expect(dialog.locator(".ck-said")).to_contain_text("Got it.")
        left = dialog.locator(".ck-tell__line").inner_text().split(" ")[0]
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)

        view = page.locator(_VIEW)
        more = view.locator('[data-steer="slow-burn-coastal-drama"][data-want="1"]').first
        expect(more).to_have_attribute("aria-pressed", "true")
        expect(view.locator("#tp-note")).to_contain_text("More clever heists, please.")
        expect(view.locator("#taste-said-log")).to_contain_text("More clever heists, please.")
        expect(page.locator("#taste-tell-line")).to_contain_text(f"{left} answers left today")
        # The rewrite the message started is followed until the new portrait is in.
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_visible(timeout=15000)
    finally:
        capture.close(page)


def _seen_marks(page: Any) -> list[str]:
    """Each made_at the page marks as seen, as it marks it."""
    marked: list[str] = []

    def seen(route: Any) -> None:
        marked.append(json.loads(route.request.post_data or "{}").get("made_at"))
        route.fallback()

    page.route("**/api/account/taste/seen", seen)
    return marked


def _made_by_a_scan(page: Any) -> None:
    """The portrait, and any rewrite of it, said to be a library scan's."""

    def portrait(route: Any) -> None:
        data = route.fetch().json()
        if data.get("portrait"):
            data["portrait"]["made_by"] = "scan"
        if data.get("updating"):
            data["updating_by"] = "scan"
        route.fulfill(json=data)

    page.route("**/api/account/taste/portrait", portrait)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("by", ["person", "scan"])
def test_a_rewrite_landing_while_the_page_is_open_is_shown_there_and_not_covered(
    browser: Any, watch_state: WatchApp, by: str
) -> None:
    page = _open(browser, watch_state, "1280")
    marked = _seen_marks(page)
    if by == "scan":
        _made_by_a_scan(page)
    try:
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=5000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        view = page.locator(_VIEW)
        view.get_by_role("button", name="Not right? Say so").click()
        box = page.locator("#taste-tell-in")
        expect(box).to_have_value("Actually, I do like ")
        box.press_sequentially("gore.")
        box.press("Enter")
        expect(view.locator("#taste-said-log")).to_contain_text("Got it.")
        # Left idle: the box empty and the keyboard elsewhere on the line.
        page.locator(".tp-tell__eg").first.focus()
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_visible(timeout=15000)
        made_at = _portrait(watch_state)["portrait"]["made_at"]
        # The strip says it; the check-in is kept for the next visit, and the idle line is put away.
        page.wait_for_timeout(1500)
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(page.locator("#taste-dock")).not_to_have_class("tp-dock is-open")
        # Seen as it lands when the person asked for it; a scan's waits for their next visit.
        assert (made_at in marked) == (by == "person")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_rewrite_the_check_in_started_that_lands_in_it_counts_as_seen(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    marked = _seen_marks(page)
    # Said to be a scan's, the page leaves it be: the check-in, whose visit asked for it, marks it.
    _made_by_a_scan(page)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        _to(page, "Anything else mediaman should know?")
        box = dialog.get_by_role("textbox", name="Tell mediaman about your taste")
        box.fill("More clever heists, please.")
        box.press("Enter")
        expect(dialog.locator(".ck-said")).to_contain_text("Got it.")
        dialog.get_by_role("button", name="Finish").click()
        expect(dialog.locator("[data-ck-upd]")).to_contain_text("rewritten", timeout=15000)
        made_at = _portrait(watch_state)["portrait"]["made_at"]
        dialog.get_by_role("button", name="Done").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(300)
        assert made_at in marked
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("reduced", [False, True])
def test_the_check_in_moves_only_when_motion_is_welcome(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "1280", reduced=reduced)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        dialog.get_by_role("button", name="Start").click()
        moves = page.evaluate(
            """() => {
              const d = document.querySelector('dialog.ck'), s = getComputedStyle;
              return [s(d).transitionDuration, s(d.querySelector('.ck__card')).transitionDuration,
                      s(d.querySelector('.ck-step')).animationName];
            }"""
        )
        if reduced:
            # The app's own stillness leaves a hundredth of a millisecond: nothing to see.
            assert [float(t.rstrip("s")) < 0.001 for t in moves[:2]] == [True, True]
            assert moves[2] == "none"
        else:
            assert moves == ["0.2s", "0.25s", "ck-in"]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("reduced", [False, True])
def test_with_less_motion_nothing_in_the_check_in_changes_by_degrees_and_a_weight_never_does(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "1280", reduced=reduced)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        page.evaluate(
            """() => { window.__moves = [];
            document.addEventListener('transitionrun', e => {
              if (e.target.closest && e.target.closest('dialog.ck'))
                window.__moves.push(e.target.tagName + ' ' + e.propertyName);
            }, true); }"""
        )
        dialog.get_by_role("button", name="Start").click()
        next_ = dialog.get_by_role("button", name="Next")
        next_.hover()
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        page.wait_for_timeout(200)
        moves = page.evaluate("() => window.__moves")
        # A weight never changes by degrees, with motion or without.
        if not reduced:
            moves = [m for m in moves if m.endswith("font-weight")]
        assert moves == [], sorted(set(moves))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_with_ai_off_the_note_s_save_is_quieter_than_finish(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")

    def off(route: Any) -> None:
        route.fulfill(json={**route.fetch().json(), "available": False})

    page.route("**/api/account/taste/portrait", off)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        _to(page, "Anything else mediaman should know?")
        save = dialog.locator(".ck-note").get_by_role("button", name="Save")
        expect(save).to_be_visible()
        # One lead press on the card, Finish; Save beside it is a grey one.
        expect(save).to_have_class("btn btn--secondary")
        expect(dialog.get_by_role("button", name="Finish")).to_have_class(
            "btn btn--lg watch-btn--play"
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_the_progress_bar_counts_the_cards_the_hint_counts(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1280")
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        bar = dialog.locator(".ck__prog")
        dialog.get_by_role("button", name="Start").click()
        for card in (1, 2):
            hint = dialog.locator(".ck__hint").inner_text()
            assert hint.startswith(f"Card {card} of ")
            of = int(hint.rsplit(" ", 1)[1])
            assert bar.locator("> i").count() == of
            assert bar.locator("> i.is-done, > i.is-on").count() == card
            assert bar.get_attribute("aria-valuemax") == str(of)
            assert bar.get_attribute("aria-valuenow") == str(card)
            dialog.get_by_role("button", name="Next").click()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_portrait_newer_than_the_one_walked_through_is_left_unseen(
    browser: Any, watch_state: WatchApp
) -> None:
    made_at = _portrait(watch_state)["portrait"]["made_at"]
    page = _open(browser, watch_state, "1280")
    marked: list[dict[str, Any]] = []

    def seen(route: Any) -> None:
        marked.append(json.loads(route.request.post_data or "{}"))
        route.fallback()

    page.route("**/api/account/taste/seen", seen)
    try:
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=5000)
        # A rewrite lands while the check-in is open.
        page.evaluate(
            """async (newer) => {
              const d = await (await fetch('/api/account/taste/portrait')).json();
              d.portrait.made_at = newer;
              document.dispatchEvent(new CustomEvent('mm:taste-portrait', { detail: d }));
            }""",
            "2099-01-01T00:00:00+00:00",
        )
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(300)
        assert marked == [{"made_at": made_at}]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_on_a_phone_the_card_to_write_on_fits_the_screen(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=5000)
        _to(page, "Anything else mediaman should know?")
        width = capture.VIEWPORTS["390"][0]
        for part in ("#ck-title", ".ck-tell__box"):
            box = dialog.locator(part).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width, part
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_on_a_phone_every_press_of_the_check_in_takes_a_whole_finger(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390")
    try:
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=5000)
        missed = []
        for title in ("Would you try any of these?", "Anything else mediaman should know?"):
            _to(page, title)
            missed += page.evaluate(MISSED, ".ck-step")
        assert missed == []
    finally:
        capture.close(page)
