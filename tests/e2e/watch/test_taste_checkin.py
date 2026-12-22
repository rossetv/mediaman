"""What you like, the check-in over Watch, in real browsers. Its address, the Profile row and an
answer's pill open it on how mediaman sees the person; Refresh taste walks on through each style
(Less, About right or More), what misses and a word in their own words, to what the visit
changed. Closed, the portrait counts as seen on the server.

The portrait, styles and seen mark are the app's own (state ``taste_moved``, a portrait made since
the one amy last looked over), made as long as live ones where the layout is under test;
mediaman's answers to a message are stood in for by a route, so no model is asked."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect

from tests.e2e.watch import capture, states, taste_data
from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_DIALOG = "dialog.ck"
_ROW = '.you-view[data-view="profile"] [data-you-go="profile/taste"]'
_TOMORROW_9 = (datetime.fromisoformat(lib.NOW) + timedelta(days=1)).isoformat()
#: The sizes the check-in is drawn at: a phone, a small laptop and a desktop.
SIZES = {"402": (402, 874), "1024": (1024, 768), "1440": (1440, 900)}

# Each press of the check-in a finger covers whole: a 42.5 px circle round its middle lands on it.
MISSED = """(within) => {
  const missed = [];
  for (const b of document.querySelector(within).querySelectorAll('button, a[href], [role="radio"]')) {
    if (b.closest('[hidden]') || !b.getClientRects().length) continue;
    b.scrollIntoView({ block: 'center', inline: 'center' });
    const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    for (const [dx, dy] of [[0, -21.25], [0, 21.25], [-21.25, 0], [21.25, 0]]) {
      const at = document.elementFromPoint(x + dx, y + dy);
      if (!at || !b.contains(at)) { missed.push(b.getAttribute('aria-label') || b.textContent.trim().slice(0, 40)); break; }
    }
  }
  return missed;
}"""


def context(
    browser: Any,
    app: WatchApp,
    size: str,
    *,
    who: str = "amy",
    reduced: bool = True,
    zone: str | None = None,
):
    """A signed-in browser context at one of SIZES, on the app's clock; in time *zone* when
    given, else the machine's."""
    width, height = SIZES[size]
    phone = width < 500
    options: dict[str, Any] = {
        "viewport": {"width": width, "height": height},
        "reduced_motion": "reduce" if reduced else "no-preference",
        "has_touch": phone,
        "device_scale_factor": 3 if phone else 1,
    }
    if phone and browser.browser_type.name == "chromium":
        options["is_mobile"] = True
    if zone:
        options["timezone_id"] = zone
    ctx = browser.new_context(**options)
    ctx.clock.install(time=datetime.fromisoformat(lib.NOW))
    ctx.add_cookies([{"name": "session_token", "value": app.token(who), "url": app.url}])
    return ctx


def _open(browser: Any, app: WatchApp, size: str = "1440", *, reduced: bool = True) -> Any:
    page = context(browser, app, size, reduced=reduced).new_page()
    page.goto(f"{app.url}/profile/taste")
    expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=8000)
    return page


def _portrait(app: WatchApp) -> dict[str, Any]:
    return app.get_json("/api/account/taste/portrait", who="amy")


def _choices(app: WatchApp) -> dict[str, int]:
    portrait = _portrait(app)["portrait"]
    return {s["key"]: s["choice"] for s in portrait["lanes"] + portrait["offers"]}


def _answer_chat(page: Any, body: dict[str, Any]) -> list[dict[str, Any]]:
    """mediaman's answer to whatever is sent: *body*. Returns the messages sent, as they come.

    Once an answer has said a rewrite started, the portrait read again says so too, as the
    server's would."""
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


def _rewrites(page: Any, answer: dict[str, Any] | None = None) -> list[str]:
    """Each rewrite the page asks for, as it asks. With *answer*, the server's is stood in for:
    in ``taste_moved`` amy plays enough for picks of her own, which follow a rewrite, and the
    stand-in makes none of those without the model."""
    asked: list[str] = []

    def rewrite(route: Any) -> None:
        asked.append(route.request.method)
        if answer is None:
            route.fallback()
        else:
            route.fulfill(json={"ok": True, **answer})

    page.route("**/api/account/taste/rewrite", rewrite)
    return asked


_NOT_NOW = {"updating": False, "updating_by": None, "held": None}


def _to(page: Any, title: str) -> None:
    """Next, until the card titled *title* shows."""
    dialog = page.locator(_DIALOG)
    for _ in range(12):
        if dialog.locator("#ck-title").inner_text() == title:
            return
        dialog.locator("[data-ck-next]").click()
    raise AssertionError(f"no card {title!r}")


def _seen_marks(page: Any) -> list[str]:
    """Each made_at the page marks as seen, as it marks it."""
    marked: list[str] = []

    def seen(route: Any) -> None:
        marked.append(json.loads(route.request.post_data or "{}").get("made_at"))
        route.fallback()

    page.route("**/api/account/taste/seen", seen)
    return marked


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("size", ["402", "1440"])
def test_its_address_opens_it_on_the_overview_and_closed_the_portrait_is_seen(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    made_at = _portrait(watch_state)["portrait"]["made_at"]
    assert _portrait(watch_state)["seen_made_at"] != made_at
    page = _open(browser, watch_state, size)
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog.locator(".ck-step.is-overview")).to_be_visible()
        expect(dialog.get_by_role("button", name="Refresh taste")).to_be_visible()
        assert page.evaluate(
            "() => document.querySelector('dialog.ck').contains(document.activeElement)"
        )
        # The address is Watch's own once it is open: a reload does not open it again.
        assert page.evaluate("() => location.pathname + location.search") == "/"
        card = dialog.locator(".ck__card").bounding_box()
        width, height = SIZES[size]
        if size == "402":
            assert card["width"] == width and card["height"] == height
        else:
            assert card["width"] < width and card["height"] < height

        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        for _ in range(20):
            if _portrait(watch_state)["seen_made_at"] == made_at:
                break
            page.wait_for_timeout(100)
        assert _portrait(watch_state)["seen_made_at"] == made_at
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_the_profile_row_opens_it_by_mouse_and_by_keyboard_and_closing_gives_the_row_back(
    browser: Any, watch_state: WatchApp
) -> None:
    page = context(browser, watch_state, "1440").new_page()
    try:
        page.goto(f"{watch_state.url}/account")
        row = page.locator(_ROW)
        row.wait_for()
        capture.settle(page)
        row.click()
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        # Over the pane, which stays where it was.
        assert page.evaluate("() => location.pathname") == "/profile"
        dialog.get_by_role("button", name="Close").first.click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(row).to_be_focused()

        page.keyboard.press("Enter")
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=8000)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("size", list(SIZES))
def test_a_portrait_as_long_as_a_live_one_reads_at_a_glance_at_every_size(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    taste_data.give_long_portrait(watch_state)
    page = _open(browser, watch_state, size)
    try:
        dialog = page.locator(_DIALOG)
        step = dialog.locator(".ck-step")
        # A first sentence of 38 words is no heading: it is said plainly, the whole summary under it.
        expect(dialog.locator("#ck-title")).to_have_text("This is how mediaman sees you.")
        summary = dialog.locator(".ck-ov__sum")
        expect(summary).to_have_text(taste_data.SUMMARY)
        clamped = summary.bounding_box()["height"]
        more = dialog.get_by_role("button", name="Read all")
        more.click()
        expect(dialog.get_by_role("button", name="Show less")).to_have_attribute(
            "aria-expanded", "true"
        )
        assert summary.bounding_box()["height"] > clamped
        expect(dialog.locator(".ck-tile")).to_have_count(6)
        expect(dialog.locator(".ck-ov__row dd").first).to_have_text(" · ".join(taste_data.AVOID))
        # Nothing runs wider than the sheet, at any size.
        wide = page.evaluate(
            """() => {
              const s = document.querySelector('.ck-step'), edge = s.getBoundingClientRect().right;
              return [...s.querySelectorAll('*')].filter(n => n.getBoundingClientRect().right > edge + 1)
                .map(n => n.className).slice(0, 5);
            }"""
        )
        assert wide == []
        assert step.evaluate("s => s.scrollWidth <= s.clientWidth")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize(
    ("press", "title"),
    [
        ("Clever heists", "Clever heists"),
        ('[data-go="avoid"]', "Is any of this wrong?"),
        ('[data-go="say"]', "Anything else mediaman should know?"),
    ],
)
def test_each_part_of_the_overview_opens_its_own_card(
    browser: Any, watch_state: WatchApp, press: str, title: str
) -> None:
    taste_data.give_long_portrait(watch_state)
    page = _open(browser, watch_state, "1024")
    try:
        dialog = page.locator(_DIALOG)
        if press == "Clever heists":
            dialog.locator('.ck-tile[data-go="clever-heists"]').click()
        else:
            dialog.locator(press).click()
        expect(dialog.locator("#ck-title")).to_have_text(title)
        # Back walks the cards in their order, to the overview at the first.
        for _ in range(12):
            if dialog.locator(".ck-step.is-overview").count():
                break
            dialog.get_by_role("button", name="Back").click()
        expect(dialog.get_by_role("button", name="Refresh taste")).to_be_visible()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_portrait_a_scan_moved_says_what_moved_on_the_overview(
    browser: Any, watch_state: WatchApp
) -> None:
    def by_a_scan(route: Any) -> None:
        data = route.fetch().json()
        data["portrait"]["made_by"] = "scan"
        route.fulfill(json=data)

    page = context(browser, watch_state, "1440").new_page()
    page.route("**/api/account/taste/portrait", by_a_scan)
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        expect(dialog.locator(".ck-kick").first).to_have_text("Your taste moved", timeout=8000)
        moved = dialog.locator(".ck-ov__moved")
        expect(moved).to_contain_text("New")
        expect(moved).to_contain_text("Clever heists")
        expect(moved).to_contain_text("52% →")
        # A share that fell is told apart from one that rose.
        fell = moved.locator(".ck-got", has_text="52% →")
        rose = moved.locator(".ck-got", has_text="20% →")
        expect(fell).not_to_have_class("ck-got ck-got--more")
        colour = "(n) => getComputedStyle(n.querySelector('.ico')).color"
        assert fell.evaluate(colour) != rose.evaluate(colour)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_updating"], indirect=True)
def test_while_a_rewrite_runs_the_overview_says_so_and_refresh_waits_for_it(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1440")
    try:
        dialog = page.locator(_DIALOG)
        expect(dialog.locator("[data-ck-line]")).to_contain_text("Rewriting your portrait")
        expect(dialog.get_by_role("button", name="Refresh taste")).to_be_disabled()
        expect(dialog.locator(".ck-tile").first).to_be_disabled()
        # Every style is shut, so the line over them does not ask for a press.
        sub = dialog.locator(".ck-ov__sub")
        expect(sub).to_contain_text("once the new portrait is here")
        expect(sub).not_to_contain_text("Press one")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_held"], indirect=True)
def test_a_rewrite_put_off_says_why_and_when_the_next_can_run(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1440")
    try:
        line = page.locator(_DIALOG).locator("[data-ck-line]")
        expect(line).to_contain_text("Your portrait updates later.")
        expect(line).to_contain_text("The next can run")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_each_style_is_answered_in_turn_and_done_lists_what_changed(
    browser: Any, watch_state: WatchApp
) -> None:
    before = _choices(watch_state)
    page = _open(browser, watch_state, "402")
    rewrites = _rewrites(page, _NOT_NOW)
    try:
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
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
        assert rewrites == ["POST"]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_press_the_server_refuses_is_put_back_and_said_so(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1440")
    try:
        page.route(
            "**/api/account/taste/styles/*",
            lambda route: route.fulfill(status=500, json={"ok": False, "error": "oops"}),
        )
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
        more = dialog.get_by_role("radio", name="More")
        more.click()
        page.locator(".ui-toast--error").first.wait_for()
        expect(dialog.get_by_role("radio", name="About right")).to_have_attribute(
            "aria-checked", "true"
        )
        assert _choices(watch_state).get("slow-burn-coastal-drama", 0) == 0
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
    page = _open(browser, watch_state, "1440")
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
def test_what_a_visit_changed_is_on_the_overview_when_it_opens_again(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1440")
    _rewrites(page, _NOT_NOW)
    try:
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)

        page.evaluate("() => window.MMTaste.openCheckin({ from: 'button' })")
        tile = page.locator(_DIALOG).locator('.ck-tile[data-go="slow-burn-coastal-drama"]')
        expect(tile).to_have_attribute("data-choice", "1")
        expect(tile.locator(".ck-tile__said")).to_have_text("You asked for more")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("size", ["402", "1440"])
def test_leaving_with_styles_changed_rewrites_the_portrait_once_and_it_shows_them_taken_in(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    page = _open(browser, watch_state, size)
    rewrites = _rewrites(page)
    toasts = page.locator(".ui-toast")
    try:
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        dialog.get_by_role("radio", name="Less").click()
        expect(dialog.locator("#ck-title")).to_have_text("Clever heists", timeout=3000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(toasts.filter(has_text="Updating your taste")).to_have_count(1)
        assert rewrites == ["POST"]

        # Opened again while the model writes, it says so; once written, the new portrait shows.
        page.evaluate("() => window.MMTaste.openCheckin({ from: 'button' })")
        expect(dialog.locator("[data-ck-line]")).to_contain_text("Rewriting your portrait")
        expect(dialog.locator("#ck-title")).to_have_text(
            states.NEW_PORTRAIT["summary"], timeout=10000
        )
        sea = dialog.locator('.ck-tile[data-go="slow-burn-coastal-drama"]')
        expect(sea.locator(".ck-tile__said")).to_have_text("You asked for more · in your taste")
        comedy = dialog.locator('.ck-tile[data-go="gentle-period-comedy"]')
        expect(comedy.locator(".ck-tile__said")).to_have_text("You asked for less · in your taste")
        sea.click()
        expect(dialog.get_by_role("radio", name="More")).to_have_attribute("aria-checked", "true")
        expect(dialog.locator(".ck-taken")).to_have_text("Taken into your taste")

        # Changed again within the hour, the next rewrite waits, and says until when.
        dialog.get_by_role("radio", name="Less").click()
        expect(dialog.locator(".ck-taken")).to_be_hidden()
        page.keyboard.press("Escape")
        expect(toasts.filter(has_text="Your portrait updates later.")).to_contain_text(
            "The next can run today at"
        )
        assert rewrites == ["POST", "POST"]
        page.evaluate("() => window.MMTaste.openCheckin({ from: 'button' })")
        expect(dialog.locator("[data-ck-line]")).to_contain_text("Your portrait updates later.")
    finally:
        capture.close(page)


#: Each "· in your taste" on the overview's tiles that starts a line of its own.
DOT_LEADS = """() => [...document.querySelectorAll('.ck-tile__in')].filter((tail) => {
  const before = tail.previousSibling, range = document.createRange();
  range.setStart(before, before.length - 1);
  range.setEnd(before, before.length);
  return tail.getClientRects()[0].top > range.getClientRects()[0].top + 2;
}).length"""


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("size", list(SIZES))
def test_a_choice_taken_in_keeps_its_mark_beside_what_was_asked_at_every_size(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    with taste_data.db(watch_state) as conn:
        made_at = conn.execute(
            "SELECT made_at FROM taste_portraits t JOIN admin_users u ON u.id = t.user_id"
            " WHERE u.username = 'amy'"
        ).fetchone()[0]
        conn.executemany(
            "INSERT INTO user_style_choices (user_id, key, name, anchors, choice, chosen_at)"
            " SELECT id, ?, ?, '[]', ?, ? FROM admin_users WHERE username = 'amy'",
            [
                (
                    key,
                    key,
                    choice,
                    (datetime.fromisoformat(made_at) - timedelta(hours=1)).isoformat(),
                )
                for key, choice in (("slow-burn-coastal-drama", 1), ("gentle-period-comedy", -1))
            ],
        )
    page = _open(browser, watch_state, size)
    try:
        tails = page.locator(_DIALOG).locator(".ck-tile__in")
        expect(tails).to_have_count(2)
        assert page.evaluate(DOT_LEADS) == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_viewer_leaving_with_a_style_changed_has_their_own_portrait_rewritten(
    browser: Any, watch_state: WatchApp
) -> None:
    with taste_data.db(watch_state) as conn:
        conn.execute(
            "INSERT INTO taste_portraits (user_id, portrait, summary, made_at, fingerprint,"
            " with_history, made_by) SELECT b.id, t.portrait, t.summary, t.made_at, t.fingerprint,"
            " t.with_history, t.made_by FROM taste_portraits t"
            " JOIN admin_users a ON a.id = t.user_id AND a.username = 'amy'"
            " JOIN admin_users b ON b.username = 'bob'"
        )
    page = context(browser, watch_state, "402", who="bob").new_page()
    rewrites = _rewrites(page)
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click(timeout=8000)
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        page.keyboard.press("Escape")
        expect(page.locator(".ui-toast").filter(has_text="Updating your taste")).to_have_count(1)
        expect(page.locator(".ui-toast--error")).to_have_count(0)
        assert rewrites == ["POST"]
        page.evaluate("() => window.MMTaste.openCheckin({ from: 'button' })")
        expect(dialog.locator("#ck-title")).to_have_text(
            states.NEW_PORTRAIT["summary"], timeout=10000
        )
        assert _portrait(watch_state)["portrait"]["summary"] != states.NEW_PORTRAIT["summary"]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_with_ai_off_leaving_with_a_style_changed_promises_and_asks_no_rewrite(
    browser: Any, watch_state: WatchApp
) -> None:
    page = context(browser, watch_state, "1440").new_page()
    page.route(
        "**/api/account/taste/portrait",
        lambda route: route.fulfill(json={**route.fetch().json(), "available": False}),
    )
    rewrites = _rewrites(page)
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click(timeout=8000)
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        _to(page, "That’s you, for now.")
        summary = dialog.locator("[data-ck-sum]")
        expect(summary).to_contain_text("Slow-burn coastal drama")
        expect(summary).not_to_contain_text("rewrites your portrait")
        dialog.get_by_role("button", name="Done").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(500)
        assert rewrites == []
        expect(page.locator(".ui-toast")).to_have_count(0)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_leaving_with_no_style_changed_rewrites_nothing(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1440")
    rewrites = _rewrites(page)
    try:
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        dialog.get_by_role("button", name="Back").click()
        dialog.get_by_role("radio", name="About right").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(500)
        assert rewrites == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_updating"], indirect=True)
def test_a_rewrite_landing_while_the_overview_shows_is_drawn_there(
    browser: Any, watch_state: WatchApp
) -> None:
    landed = {"now": False}

    def portrait(route: Any) -> None:
        data = route.fetch().json()
        if landed["now"]:
            data.update(updating=False, updating_by=None)
            data["portrait"]["made_at"] = "2026-12-12T11:59:00+00:00"
            data["portrait"]["summary"] = "You love the sea. Nothing more to say."
        route.fulfill(json=data)

    page = context(browser, watch_state, "1440").new_page()
    page.route("**/api/account/taste/portrait", portrait)
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        expect(dialog.get_by_role("button", name="Refresh taste")).to_be_disabled(timeout=8000)
        landed["now"] = True
        page.clock.run_for(5000)
        expect(dialog.locator("#ck-title")).to_have_text("You love the sea.", timeout=8000)
        expect(dialog.get_by_role("button", name="Refresh taste")).to_be_enabled()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_rewrite_the_check_in_started_that_lands_in_it_counts_as_seen(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "1440")
    marked = _seen_marks(page)
    try:
        dialog = page.locator(_DIALOG)
        _to(page, "Anything else mediaman should know?")
        box = dialog.get_by_role("textbox", name="Tell mediaman about your taste")
        box.fill("More clever heists, please.")
        box.press("Enter")
        expect(dialog.locator(".ck-said")).to_contain_text("Got it.")
        dialog.get_by_role("button", name="Finish").click()
        expect(dialog.locator("[data-ck-upd]")).to_contain_text("rewritten", timeout=20000)
        made_at = _portrait(watch_state)["portrait"]["made_at"]
        dialog.get_by_role("button", name="Done").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(300)
        assert made_at in marked
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_portrait_newer_than_the_one_walked_through_is_left_unseen(
    browser: Any, watch_state: WatchApp
) -> None:
    made_at = _portrait(watch_state)["portrait"]["made_at"]
    # Played too little for the moved strip, which reads the portrait too: only the check-in does.
    with taste_data.db(watch_state) as conn:
        conn.execute("DELETE FROM played_titles WHERE username = 'amy'")
    reads = {"n": 0}

    def portrait(route: Any) -> None:
        data = route.fetch().json()
        reads["n"] += 1
        # The first read has posters still being looked up, so it is read again; by then a
        # rewrite has landed.
        if reads["n"] == 1:
            data["filling"] = True
        else:
            data["portrait"]["made_at"] = "2099-01-01T00:00:00+00:00"
        route.fulfill(json=data)

    page = context(browser, watch_state, "1440").new_page()
    page.route("**/api/account/taste/portrait", portrait)
    marked = _seen_marks(page)
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
        page.clock.run_for(5000)
        page.wait_for_function("() => true")
        for _ in range(30):
            if reads["n"] >= 2:
                break
            page.wait_for_timeout(100)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.wait_for_timeout(300)
        assert marked == [made_at]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("reduced", [False, True])
def test_the_check_in_moves_only_when_motion_is_welcome(
    browser: Any, watch_state: WatchApp, reduced: bool
) -> None:
    page = _open(browser, watch_state, "1440", reduced=reduced)
    try:
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Refresh taste").click()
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
    page = _open(browser, watch_state, "1440", reduced=reduced)
    try:
        dialog = page.locator(_DIALOG)
        page.evaluate(
            """() => { window.__moves = [];
            document.addEventListener('transitionrun', e => {
              if (e.target.closest && e.target.closest('dialog.ck'))
                window.__moves.push(e.target.tagName + ' ' + e.propertyName);
            }, true); }"""
        )
        dialog.locator(".ck-tile").first.hover()
        dialog.get_by_role("button", name="Refresh taste").click()
        dialog.get_by_role("button", name="Next").hover()
        dialog.get_by_role("radio", name="More").click()
        expect(dialog.locator("#ck-title")).to_have_text("Gentle period comedy", timeout=3000)
        page.wait_for_timeout(200)
        moves = page.evaluate("() => window.__moves")
        if not reduced:
            moves = [m for m in moves if m.endswith("font-weight")]
        assert moves == [], sorted(set(moves))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_with_ai_off_the_overview_says_so_and_the_note_s_save_is_quieter_than_finish(
    browser: Any, watch_state: WatchApp
) -> None:
    page = context(browser, watch_state, "1440").new_page()
    page.route(
        "**/api/account/taste/portrait",
        lambda route: route.fulfill(json={**route.fetch().json(), "available": False}),
    )
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        expect(dialog.locator("[data-ck-line]")).to_contain_text(
            "The AI is off for now.", timeout=8000
        )
        _to(page, "Anything else mediaman should know?")
        save = dialog.locator(".ck-note").get_by_role("button", name="Save")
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
    page = _open(browser, watch_state, "1440")
    try:
        dialog = page.locator(_DIALOG)
        bar = dialog.locator(".ck__prog")
        assert bar.locator("> i.is-done, > i.is-on").count() == 0
        dialog.get_by_role("button", name="Refresh taste").click()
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


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_on_a_phone_every_press_of_the_check_in_takes_a_whole_finger(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.give_long_portrait(watch_state)
    page = _open(browser, watch_state, "402")
    try:
        missed = page.evaluate(MISSED, ".ck-step")
        for title in ("Is any of this wrong?", "Anything else mediaman should know?"):
            _to(page, title)
            missed += page.evaluate(MISSED, ".ck-step")
        assert missed == []
        width = SIZES["402"][0]
        for part in ("#ck-title", ".ck-tell__box"):
            box = page.locator(_DIALOG).locator(part).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width, part
    finally:
        capture.close(page)


# ── Someone mediaman does not know yet ──

_KNOW = {
    "kinds": ["Comedy", "Horror", "Animation", "Documentaries"],
    "titles": [{"ref": f"movie:{n}", "title": f"Film {n}", "poster": None} for n in range(1, 6)],
    "plays": 0,
    "available": True,
}


def _invite(app: WatchApp) -> tuple[Any, Any]:
    with taste_data.db(app) as conn:
        row = conn.execute(
            "SELECT taste_invite_seen_at, taste_invite_later_until FROM admin_users"
            " WHERE username = 'amy'"
        ).fetchone()
    return row[0], row[1]


def _knowing(page: Any) -> list[dict[str, Any]]:
    """The cards' choices stood in for, and their answers kept here, as they are sent."""
    sent: list[dict[str, Any]] = []

    def answers(route: Any) -> None:
        sent.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(json={"ok": True, "answered": True, "picks": True})

    page.route("**/api/account/taste/know", lambda route: route.fulfill(json=_KNOW))
    page.route("**/api/account/taste/answers", answers)
    return sent


def _watch(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.url}/")
    page.locator(".profile-btn").wait_for()
    page.clock.run_for(3000)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_it_opens_by_itself_once_for_someone_mediaman_does_not_know_and_never_again(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.forget(watch_state, "amy")
    page = context(browser, watch_state, "1440").new_page()
    _knowing(page)
    try:
        _watch(page, watch_state)
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        expect(dialog.locator("#ck-title")).to_have_text("What do you like to watch?")
        page.wait_for_timeout(300)
        assert _invite(watch_state)[0] is not None
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(page.locator(".ui-toast")).to_contain_text("It won’t open by itself again.")

        _watch(page, watch_state)
        page.wait_for_timeout(500)
        expect(page.locator(_DIALOG)).to_have_count(0)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_it_does_not_open_over_someone_typing_and_opens_once_they_stop(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.forget(watch_state, "amy")
    page = context(browser, watch_state, "1440").new_page()
    _knowing(page)
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".profile-btn").wait_for()
        box = page.locator("#watch-search")
        box.focus()
        typed = "slow typing across the open time"
        for letter in typed:
            page.keyboard.type(letter)
            page.clock.run_for(250)
        page.clock.run_for(3000)
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(box).to_have_value(typed)

        # A search puts its words in the address, which keeps Watch from being plain; clearing them
        # and leaving the box is what stopping looks like.
        box.fill("")
        box.blur()
        page.clock.run_for(3000)
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=8000)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_one_opened_by_hand_and_closed_does_not_come_by_itself_afterwards(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.forget(watch_state, "amy")
    page = context(browser, watch_state, "1440").new_page()
    _knowing(page)
    try:
        page.goto(f"{watch_state.url}/")
        page.locator(".profile-btn").wait_for()
        page.evaluate("MMTaste.openCheckin({ from: 'link' })")
        page.locator(_DIALOG).wait_for()
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        page.clock.run_for(6000)
        page.wait_for_timeout(1000)
        expect(page.locator(_DIALOG)).to_have_count(0)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_the_page_behind_does_not_scroll_under_it_and_is_where_it_was_once_closed(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.forget(watch_state, "amy")
    page = context(browser, watch_state, "1440").new_page()
    _knowing(page)
    try:
        _watch(page, watch_state)
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        for key in ("PageDown", "Space"):
            page.keyboard.press(key)
        page.wait_for_timeout(500)
        assert page.evaluate("() => window.scrollY") == 0

        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        # The focus lands on something in view, which the page is not scrolled to reach.
        assert _on_screen(page, ":focus")
        assert page.evaluate("() => window.scrollY") == 0
        # And the page is the person's to scroll again.
        page.mouse.wheel(0, 300)
        page.wait_for_function("() => window.scrollY > 0", timeout=5000)
    finally:
        capture.close(page)


def _on_screen(page: Any, selector: str, *, beside: str = "body") -> bool:
    """Whether *selector* comes to lie wholly in the viewport, and uncovered at its middle, within
    3 s, as a smooth scroll takes as long as the machine needs. *beside* must still be there when
    it does: a toast that covered it and has since gone proves nothing."""
    try:
        page.wait_for_function(
            """([s, beside]) => { const el = document.querySelector(s), r = el.getBoundingClientRect();
            const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return !!document.querySelector(beside) && r.top >= -1 && r.bottom <= innerHeight + 1
              && r.left >= -1 && r.right <= innerWidth + 1 && !!at && el.contains(at); }""",
            arg=[selector, beside],
            timeout=3000,
        )
    except PlaywrightTimeoutError:
        return False
    return True


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("size", ["402", "1440"])
@pytest.mark.parametrize("reduced", [True, False])
def test_escape_on_the_check_in_that_opened_by_itself_leaves_the_page_and_focus_in_view(
    browser: Any, watch_state: WatchApp, size: str, reduced: bool
) -> None:
    taste_data.forget(watch_state, "amy")
    with taste_data.db(watch_state) as conn:
        conn.execute("DELETE FROM user_picks WHERE username = 'amy'")
    page = context(browser, watch_state, size, reduced=reduced).new_page()
    _knowing(page)
    try:
        _watch(page, watch_state)
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=8000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        # The invitation waits further down: the person is not taken to it.
        expect(page.locator(".profile-btn")).to_be_focused()
        assert _on_screen(page, ".profile-btn")
        assert page.evaluate("() => window.scrollY") == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_closing_gives_the_focus_back_to_a_button_partly_on_screen_without_scrolling(
    browser: Any, watch_state: WatchApp
) -> None:
    _unknown_without_picks(watch_state)
    page = context(browser, watch_state, "1440").new_page()
    _knowing(page)
    try:
        _watch(page, watch_state)
        start = page.locator(".rec-ci__start")
        expect(start).to_be_visible(timeout=8000)
        # Scrolled so that the button's last 6 px lie past the bottom edge.
        page.evaluate(
            "() => scrollBy({ behavior: 'instant', top: document.querySelector('.rec-ci__start')"
            ".getBoundingClientRect().bottom - innerHeight - 6 })"
        )
        at = page.evaluate("() => window.scrollY")
        box = start.bounding_box()
        assert box is not None
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + 5)
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)

        expect(start).to_be_focused()
        assert page.evaluate("() => window.scrollY") == at
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_where_the_scrollbar_takes_room_that_room_is_kept_while_it_is_open(
    playwright: Any, watch_state: WatchApp
) -> None:
    _unknown_without_picks(watch_state)
    # A scrollbar that takes room, as on Windows: not hidden, and styled, so no overlay is drawn.
    browser = playwright.chromium.launch(ignore_default_args=["--hide-scrollbars"])
    try:
        page = context(browser, watch_state, "1440").new_page()
        _knowing(page)
        page.add_init_script(
            "addEventListener('DOMContentLoaded', () => { const s = new CSSStyleSheet();"
            " s.replaceSync('::-webkit-scrollbar { width: 15px }');"
            " document.adoptedStyleSheets = [...document.adoptedStyleSheets, s]; })"
        )
        _watch(page, watch_state)
        assert page.evaluate("() => innerWidth - document.documentElement.clientWidth") == 15
        # Read, not measured: beside a styled scrollbar Chromium does not always draw the gutter.
        gutter = "() => getComputedStyle(document.documentElement).scrollbarGutter"

        page.locator(".rec-ci__start").click()
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        assert page.evaluate(gutter) == "stable"
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        assert page.evaluate(gutter) == "auto"
    finally:
        browser.close()


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_not_now_on_the_check_in_that_opened_by_itself_leaves_the_invitation_waiting(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.forget(watch_state, "amy")
    with taste_data.db(watch_state) as conn:
        conn.execute("DELETE FROM user_picks WHERE username = 'amy'")
    page = context(browser, watch_state, "402").new_page()
    _knowing(page)
    try:
        _watch(page, watch_state)
        dialog = page.locator(_DIALOG)
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        dialog.get_by_role("button", name="Not now").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(page.locator(".ui-toast")).to_contain_text("It waits here, in Recommended.")
        expect(page.locator(".rec-ci")).to_be_visible()
        # Nobody asked for it: the page stays where it was, the keyboard on something in view.
        expect(page.locator(".profile-btn")).to_be_focused()
        assert _on_screen(page, ".profile-btn")
        assert page.evaluate("() => window.scrollY") == 0
        assert _invite(watch_state) == (_invite(watch_state)[0], None)
        assert _invite(watch_state)[0] is not None

        # The check-in the invitation brought puts the invitation aside with its own Not now.
        page.locator(".rec-ci [data-taste-checkin]").click()
        expect(dialog).to_have_attribute("open", "", timeout=8000)
        dialog.get_by_role("button", name="Not now").click()
        for _ in range(20):
            if _invite(watch_state)[1]:
                break
            page.wait_for_timeout(100)
        assert _invite(watch_state)[1] is not None
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_portrait_from_too_few_plays_gets_the_cards_from_the_invitation_and_itself_from_the_profile(
    browser: Any, watch_state: WatchApp
) -> None:
    page = context(browser, watch_state, "1440").new_page()
    _knowing(page)
    try:
        _watch(page, watch_state)
        page.evaluate("() => window.MMTaste.openCheckin({ from: 'invite' })")
        dialog = page.locator(_DIALOG)
        expect(dialog.locator("#ck-title")).to_have_text("What do you like to watch?", timeout=8000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)

        page.evaluate("() => window.MMTaste.openCheckin({ from: 'button' })")
        expect(dialog.locator(".ck-kick").first).to_have_text("How mediaman sees you", timeout=8000)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize(
    ("hours", "said"),
    [
        (3, "New picks can be made for you today at 15:00, so none are made from them yet."),
        (21, "New picks can be made for you tomorrow at 09:00, so none are made from them yet."),
        (69, "New picks can be made for you on 15 Dec at 09:00, so none are made from them yet."),
    ],
)
def test_answers_that_make_no_picks_now_say_so_and_until_when(
    browser: Any, watch_state: WatchApp, hours: int, said: str
) -> None:
    until = (datetime.fromisoformat(lib.NOW) + timedelta(hours=hours)).isoformat()
    _unknown_without_picks(watch_state)
    page = context(browser, watch_state, "1440", zone="UTC").new_page()
    page.route("**/api/account/taste/know", lambda route: route.fulfill(json=_KNOW))
    page.route(
        "**/api/account/taste/answers",
        lambda route: route.fulfill(
            json={
                "ok": True,
                "answered": True,
                "picks": False,
                "held": {"reason": "wait", "until": until},
            }
        ),
    )
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Start").click(timeout=8000)
        dialog.get_by_role("group", name="What you put on").get_by_role(
            "button", name="Comedy"
        ).click()
        while not dialog.get_by_role("textbox", name="In your words").is_visible():
            dialog.get_by_role("button", name="Next").click()
        dialog.get_by_role("button", name="Finish").click()
        status = dialog.locator(".ck-upd")
        expect(status).to_have_text(f"Your answers are kept. {said}".replace(" Dec", "\u00a0Dec"))
        expect(status).not_to_contain_text("Making your")
        expect(dialog.get_by_role("button", name="See your picks")).to_be_hidden()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("size", ["402", "1440"])
def test_the_cards_ask_what_they_put_on_loved_and_would_skip_and_send_it_once(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    taste_data.forget(watch_state, "amy")
    with taste_data.db(watch_state) as conn:
        conn.execute(
            "UPDATE admin_users SET taste_invite_seen_at = '2026-01-01' WHERE username = 'amy'"
        )
    page = context(browser, watch_state, size).new_page()
    sent = _knowing(page)
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        expect(dialog.locator("#ck-title")).to_have_text("What do you like to watch?", timeout=8000)
        dialog.get_by_role("button", name="Start").click()
        dialog.get_by_role("group", name="What you put on").get_by_role(
            "button", name="Comedy"
        ).click()
        dialog.get_by_role("button", name="Next").click()
        expect(dialog.locator("#ck-title")).to_have_text("Any of these you loved?")
        dialog.get_by_role("button", name="Film 2").click()
        dialog.get_by_role("button", name="Next").click()
        skip = dialog.get_by_role("group", name="What to skip")
        # What they put on is not theirs to skip.
        expect(skip.get_by_role("button", name="Comedy")).to_be_disabled()
        skip.get_by_role("button", name="Horror").click()
        dialog.get_by_role("button", name="Next").click()
        dialog.get_by_role("textbox", name="In your words").fill("Anything set at sea.")
        missed = page.evaluate(MISSED, ".ck-step") if size == "402" else []
        dialog.get_by_role("button", name="Finish").click()
        expect(dialog.locator(".ck-upd")).to_contain_text("Making your picks.")
        assert sent == [
            {
                "kinds": ["Comedy"],
                "loved": ["movie:2"],
                "nope": ["Horror"],
                "note": "Anything set at sea.",
            }
        ]
        assert missed == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_taste_a_scan_moved_puts_a_dot_on_the_avatar_and_never_opens_by_itself(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.give_long_portrait(watch_state, moved=True)
    with taste_data.db(watch_state) as conn:
        conn.executemany(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('amy', 'movie', ?, ?)",
            [(f"Played film {n}", lib.NOW) for n in range(5)],
        )
    page = context(browser, watch_state, "1440").new_page()
    try:
        _watch(page, watch_state)
        dot = page.locator(".profile-btn .taste-dot")
        expect(dot).to_be_visible()
        expect(page.locator(".profile-btn")).to_have_accessible_description(
            "What you like changed since you last looked"
        )
        expect(page.locator(_DIALOG)).to_have_count(0)

        page.locator(".profile-btn").click()
        row = page.locator("#account-row-taste")
        expect(row).to_be_in_viewport(timeout=8000)
        assert _row_dot(row) == "8px"

        row.click()
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=8000)
        page.keyboard.press("Escape")
        expect(dot).to_have_count(0)
        assert _row_dot(row) == "auto"
    finally:
        capture.close(page)


def _row_dot(row: Any) -> str:
    """The width of the dot after the What you like row: "auto" when there is none."""
    return str(row.evaluate("el => getComputedStyle(el, '::after').width"))


def _unknown_without_picks(app: WatchApp) -> None:
    """amy as someone mediaman does not know yet, with no picks, the check-in already offered."""
    taste_data.forget(app, "amy")
    with taste_data.db(app) as conn:
        conn.execute("DELETE FROM user_picks WHERE username = 'amy'")
        conn.execute(
            "UPDATE admin_users SET taste_invite_seen_at = '2026-01-01' WHERE username = 'amy'"
        )


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_answers_sent_to_the_server_are_kept_and_make_the_first_picks(
    browser: Any, watch_state: WatchApp
) -> None:
    _unknown_without_picks(watch_state)
    page = context(browser, watch_state, "1440").new_page()
    try:
        page.goto(f"{watch_state.url}/profile/taste")
        dialog = page.locator(_DIALOG)
        expect(dialog.locator("#ck-title")).to_have_text("What do you like to watch?", timeout=8000)
        dialog.get_by_role("button", name="Start").click()
        dialog.get_by_role("group", name="What you put on").get_by_role(
            "button", name="Comedy"
        ).click()
        while not dialog.get_by_role("textbox", name="In your words").is_visible():
            dialog.get_by_role("button", name="Next").click()
        dialog.get_by_role("textbox", name="In your words").fill("Anything set at sea.")
        dialog.get_by_role("button", name="Finish").click()
        expect(dialog.locator(".ck-upd")).to_contain_text("Making your picks.")
        made = []
        for _ in range(50):
            with taste_data.db(watch_state) as conn:
                made = conn.execute(
                    "SELECT reason FROM user_picks WHERE username = 'amy'"
                ).fetchall()
            if made:
                break
            page.wait_for_timeout(100)
        assert [r[0] for r in made] == ["Because you put Comedy on."]
        assert "Anything set at sea." in json.dumps(_portrait(watch_state))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("size", ["402", "1440"])
def test_not_now_on_the_home_invitation_puts_it_away_and_it_stays_away(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    _unknown_without_picks(watch_state)
    page = context(browser, watch_state, size).new_page()
    try:
        _watch(page, watch_state)
        invitation = page.locator(".rec-ci")
        expect(invitation).to_be_visible(timeout=8000)
        later = invitation.get_by_role("button", name="Not now")
        later.focus()
        later.press("Enter")
        expect(invitation).to_have_count(0)
        # The focus goes on to the next row, never back to the top of the page.
        assert page.evaluate("() => document.activeElement !== document.body")
        assert _invite(watch_state)[1] is not None
        expect(page.locator(_DIALOG)).to_have_count(0)

        _watch(page, watch_state)
        expect(page.locator('[data-discover-row="recommended"]')).to_be_attached(timeout=8000)
        expect(page.locator(".rec-ci")).to_have_count(0)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("held", [False, True])
def test_answered_from_the_invitation_the_focus_goes_to_recommended_where_it_stood(
    browser: Any, watch_state: WatchApp, held: bool
) -> None:
    _unknown_without_picks(watch_state)
    page = context(browser, watch_state, "1440").new_page()
    page.route("**/api/account/taste/know", lambda route: route.fulfill(json=_KNOW))
    answered = {"ok": True, "answered": True, "picks": not held, "held": None}
    if held:
        answered["held"] = {"reason": "wait", "until": _TOMORROW_9}
    page.route("**/api/account/taste/answers", lambda route: route.fulfill(json=answered))
    try:
        _watch(page, watch_state)
        page.locator(".rec-ci [data-taste-checkin]").click(timeout=8000)
        dialog = page.locator(_DIALOG)
        dialog.get_by_role("button", name="Start").click(timeout=8000)
        dialog.get_by_role("group", name="What you put on").get_by_role(
            "button", name="Comedy"
        ).click()
        while not dialog.get_by_role("textbox", name="In your words").is_visible():
            dialog.get_by_role("button", name="Next").click()
        dialog.get_by_role("button", name="Finish").click()
        dialog.get_by_role("button", name="Done").click()
        expect(page.locator(_DIALOG)).to_have_count(0)
        row = page.locator('[data-discover-row="recommended"]:not([inert])')
        expect(page.locator(".rec-ci")).to_have_count(0)
        # The row, or its What you like where it has one: never the top of the page.
        expect(page.locator('[data-discover-row="recommended"]:focus-within')).to_have_count(1)
        if held:
            expect(row).to_contain_text("Your answers are kept.")
        else:
            expect(row).to_have_class(re.compile(r"\brec-making\b"))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_answers_given_while_picks_were_held_make_them_once_the_hold_has_passed(
    browser: Any, watch_state: WatchApp
) -> None:
    _unknown_without_picks(watch_state)
    with taste_data.db(watch_state) as conn:
        conn.execute(
            "INSERT INTO user_style_choices (user_id, key, name, anchors, choice, chosen_at)"
            " SELECT id, 'comedy', 'Comedy', '[]', 1, ? FROM admin_users WHERE username = 'amy'",
            (lib.NOW,),
        )
    page = context(browser, watch_state, "1440").new_page()
    try:
        _watch(page, watch_state)
        expect(page.locator(".rec-making")).to_be_visible(timeout=8000)
        expect(page.locator(".rec-ci, .rec-strip")).to_have_count(0)
        made = []
        for _ in range(50):
            with taste_data.db(watch_state) as conn:
                made = conn.execute(
                    "SELECT reason FROM user_picks WHERE username = 'amy'"
                ).fetchall()
            if made:
                break
            page.wait_for_timeout(100)
        assert [r[0] for r in made] == ["Because you put Comedy on."]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_closed_from_the_moved_strip_the_focus_goes_to_recommended_s_what_you_like(
    browser: Any, watch_state: WatchApp
) -> None:
    taste_data.give_long_portrait(watch_state, moved=True)
    with taste_data.db(watch_state) as conn:
        conn.executemany(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('amy', 'movie', ?, ?)",
            [(f"Played film {n}", lib.NOW) for n in range(5)],
        )
    page = context(browser, watch_state, "1440").new_page()
    try:
        _watch(page, watch_state)
        page.locator('[data-discover-row="recommended"] [data-taste-checkin]').click(timeout=8000)
        expect(page.locator(_DIALOG)).to_have_attribute("open", "", timeout=8000)
        page.keyboard.press("Escape")
        expect(page.locator(_DIALOG)).to_have_count(0)
        expect(
            page.locator('[data-discover-row="recommended"] [data-taste-checkin]')
        ).to_have_count(0)
        expect(page.locator('[data-discover-row="recommended"] .rec-line__taste')).to_be_focused()
    finally:
        capture.close(page)
