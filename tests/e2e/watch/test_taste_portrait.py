"""Profile › What you like, in real browsers: opened by mouse, keyboard and its own address; the
portrait or, for someone without one, what to expect; what a rewrite moved; a rewrite followed
for as long as it runs; a new portrait put in place whole, with the focus kept; and what the
check-in is given to open on."""

from __future__ import annotations

import re
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture, states
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

_VIEW = '.you-view[data-view="profile/taste"]'
_ROW = '.you-view[data-view="profile"] [data-you-go="profile/taste"]'
_SIZES = ["390", "1920"]
# The check-in's own script is kept out where it would open over what is tested here.
_NO_CHECKIN = "**/static/js/profile-taste-checkin.js*"


def _page(
    browser: Any, app: WatchApp, viewport: str, who: str, path: str = "/", *, checkin: bool = True
) -> Any:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token(who), reduced=True
    )
    page = context.new_page()
    if not checkin:
        page.route(
            _NO_CHECKIN, lambda route: route.fulfill(body="", content_type="text/javascript")
        )
    page.goto(f"{app.url}{path}")
    capture.settle(page)
    return page


def _shown(page: Any) -> Any:
    page.wait_for_selector(f"{_VIEW}.is-on")
    capture.settle(page)
    return page.locator(_VIEW)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", _SIZES)
def test_the_profile_row_opens_the_portrait_by_mouse_and_by_keyboard(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy")
    try:
        page.click(".profile-btn")
        page.click(_ROW)
        view = _shown(page)
        assert page.url.endswith("/profile/taste")
        lead = view.locator(".tp-lead")
        expect(lead).to_be_visible()
        assert (
            lead.inner_text()
            == "You love stories that take their time: weathered coastlines, close families and quiet tension."
        )
        for lane in ("Slow-burn coastal drama", "Gentle period comedy", "Clever heists"):
            expect(view.get_by_role("heading", name=lane)).to_be_visible()
        for head in ("Your mix", "Outside your usual", "Tends to miss with you", "In your words"):
            assert view.get_by_role("heading", name=head).count() == 1
        expect(view.locator(".tp-meta time")).to_be_visible()
        expect(view.locator(".tp-private")).to_have_text("Only you can see this")
        # The pane's bar names the page; nothing in it names it again.
        assert view.get_by_text("What you like", exact=True).count() == 0

        page.click(".you__back")
        page.wait_for_selector('.you-view[data-view="profile"].is-on')
        capture.settle(page)
        page.focus(_ROW)
        page.keyboard.press("Enter")
        _shown(page)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", _SIZES)
def test_its_address_opens_the_portrait_and_someone_without_one_is_told_what_to_expect(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste")
    try:
        expect(_shown(page).locator(".tp-lead")).to_be_visible()
    finally:
        capture.close(page)
    page = _page(browser, watch_state, viewport, "bob", "/profile/taste")
    try:
        view = _shown(page)
        expect(view.locator(".tp-hero.is-bare")).to_contain_text("after the next library scan")
        assert view.locator(".tp-lanes").count() == 0
        expect(view.locator(".tp-ghost")).to_be_visible()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_a_portrait_new_to_the_person_says_what_moved_from_the_one_before(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1920", "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        coast = view.locator('[data-style="slow-burn-coastal-drama"] .tp-lane__was')
        expect(coast).to_have_text("from 52%")
        expect(view.locator('[data-style="gentle-period-comedy"] .tp-lane__was')).to_have_text(
            "from 20%"
        )
        expect(view.locator('[data-style="clever-heists"] .tp-lane__was')).to_have_text("New")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_held"], indirect=True)
def test_a_rewrite_put_off_before_the_page_opened_says_why_and_when_the_next_can_run(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "390", "amy", "/profile/taste", checkin=False)
    try:
        status = _shown(page).locator("#tp-status")
        expect(status).to_contain_text("at most once an hour, so the next can start at")
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_updating"], indirect=True)
def test_a_rewrite_is_followed_past_three_minutes_and_says_it_is_taking_longer(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1920", "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        status = view.locator('#tp-status[data-state="updating"]')
        expect(status).to_contain_text("This takes about a minute")
        portrait = "**/api/account/taste/portrait"
        # Each look is set once the one before has come back, so the clock is moved a look at a time.
        for _ in range(60):
            if "taking longer" in status.inner_text():
                break
            with page.expect_response(portrait):
                page.clock.run_for(4000)
        expect(status).to_contain_text("taking longer than usual")
        with page.expect_response(portrait):
            page.clock.run_for(20000)
        expect(status).to_be_visible()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", _SIZES)
def test_a_new_portrait_is_put_in_whole_with_the_focus_where_it_was(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    # The check-in, which opens over a new portrait, is kept out: the focus is this page's.
    page = _page(browser, watch_state, viewport, "amy", checkin=False)
    try:
        # The note has a form of its own only while mediaman cannot talk it through.
        page.route(
            "**/api/account/taste/chat",
            lambda route: route.fulfill(json={"messages": [], "left": 0, "available": False}),
        )
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        # Every lane a new portrait brings is drawn whole as it comes in: words, posters, presses.
        page.evaluate(
            """() => { window.__bare = [];
            new MutationObserver(cs => cs.forEach(c => c.addedNodes.forEach(n => {
              if (!n.querySelectorAll) return;
              n.querySelectorAll('.tp-lane[data-style]').forEach(l => {
                if (!l.querySelector('.tp-lane__posters .tp-pp') || !l.querySelector('[data-steer]'))
                  window.__bare.push(l.dataset.style);
              });
            }))).observe(document.body, {childList: true, subtree: true}); }"""
        )
        page.fill("#taste-note", "I have gone off horror, and I love anything set at sea.")
        page.focus("#taste-note-save")
        page.keyboard.press("Enter")
        result = view.locator("#taste-note-result")
        expect(result).to_contain_text("rewriting your portrait")
        expect(view.locator('#tp-status[data-state="updating"]')).to_be_visible()
        more = view.locator('[data-steer="gentle-period-comedy"][data-want="1"]')
        more.focus()

        lead = view.locator(".tp-lead")
        expect(lead).to_have_text(states.NEW_PORTRAIT["summary"], timeout=15000)
        expect(view.locator('#tp-status[data-state="landed"]')).to_contain_text(
            "Updated from what you wrote"
        )
        assert view.locator("#taste-portrait[data-updating]").count() == 0
        focused = page.evaluate(
            "() => document.activeElement.dataset.steer + ':' + document.activeElement.dataset.want"
        )
        assert focused == "gentle-period-comedy:1"
        assert page.evaluate("() => window.__bare") == []
        # What the person wrote stays as they left it.
        assert page.input_value("#taste-note") == (
            "I have gone off horror, and I love anything set at sea."
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_new_portrait_without_the_focused_style_puts_the_focus_on_the_status_strip(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1920", "amy", checkin=False)
    try:
        page.route(
            "**/api/account/taste/chat",
            lambda route: route.fulfill(json={"messages": [], "left": 0, "available": False}),
        )
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        page.fill("#taste-note", "I have gone off horror, and I love anything set at sea.")
        page.focus("#taste-note-save")
        page.keyboard.press("Enter")
        expect(view.locator('#tp-status[data-state="updating"]')).to_be_visible()
        # "Clever heists" is in the portrait now and not in the one that comes in.
        gone = view.locator('[data-steer="clever-heists"][data-want="1"]')
        gone.focus()
        expect(view.locator(".tp-lead")).to_have_text(states.NEW_PORTRAIT["summary"], timeout=15000)
        assert view.locator('[data-steer="clever-heists"]').count() == 0
        # The strip that says what landed takes the focus, so a keyboard user stays where the news is.
        focused = page.evaluate("() => document.activeElement.id")
        assert focused == "tp-status"
        assert page.evaluate("() => document.activeElement.getAttribute('tabindex')") == "-1"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_new_portrait_without_the_focused_share_puts_the_focus_on_the_status_strip(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1920", "amy", checkin=False)
    try:
        page.route(
            "**/api/account/taste/chat",
            lambda route: route.fulfill(json={"messages": [], "left": 0, "available": False}),
        )
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        page.fill("#taste-note", "I have gone off horror, and I love anything set at sea.")
        page.focus("#taste-note-save")
        page.keyboard.press("Enter")
        expect(view.locator('#tp-status[data-state="updating"]')).to_be_visible()
        # The mix's button for "Clever heists", a style the portrait that comes in lacks.
        gone = view.locator('button[data-mix="clever-heists"]')
        gone.focus()
        expect(view.locator(".tp-lead")).to_have_text(states.NEW_PORTRAIT["summary"], timeout=15000)
        assert view.locator('[data-mix="clever-heists"]').count() == 0
        # Not whichever control now stands where it stood.
        assert page.evaluate("() => document.activeElement.id") == "tp-status"
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_portrait_landing_leaves_alone_a_focus_the_person_moved_while_it_came(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1920", "amy", checkin=False)
    try:
        page.route(
            "**/api/account/taste/chat",
            lambda route: route.fulfill(json={"messages": [], "left": 0, "available": False}),
        )
        held: list[Any] = []
        gate = {"shut": False}
        page.route(
            "**/api/account/taste/styles",
            lambda route: held.append(route) if gate["shut"] else route.continue_(),
        )
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        # A rewrite made elsewhere, as the check-in makes one: this page does not follow it.
        page.evaluate(
            "() => MM.api.put('/api/account/taste/note',"
            " { note: 'I have gone off horror, and I love anything set at sea.' })"
        )
        made = view.locator("#taste-portrait").get_attribute("data-made")
        for _ in range(60):
            p = page.evaluate("() => MM.api.get('/api/account/taste/portrait')")
            if not p["updating"] and p["portrait"]["made_at"] != made:
                break
            page.wait_for_timeout(250)
        else:
            raise AssertionError("the rewrite never landed")
        # The focus is on a style the new portrait lacks, with no strip to take it: it goes
        # to the Tell button while the styles are on their way.
        view.locator('[data-steer="clever-heists"][data-want="1"]').focus()
        gate["shut"] = True
        page.evaluate("() => document.dispatchEvent(new CustomEvent('mm:taste-changed'))")
        expect(view.locator(".tp-lead")).to_have_text(states.NEW_PORTRAIT["summary"], timeout=15000)
        expect(view.locator(".tp-hero [data-tell]")).to_be_focused()
        # The person moves on before the strip says what landed: it never takes the focus back.
        back = page.locator("[data-you-back]")
        back.focus()
        expect(back).to_be_focused()
        gate["shut"] = False
        for route in held:
            route.continue_()
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_attached(timeout=15000)
        page.wait_for_timeout(300)
        assert page.evaluate("() => document.activeElement.hasAttribute('data-you-back')"), (
            "the strip took the focus back"
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_the_check_in_is_given_the_portrait_and_opened_from_its_button(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1920", "amy", checkin=False)
    try:
        page.add_init_script(
            script="""window.__portraits = []; window.__opened = 0;
            document.addEventListener('mm:taste-portrait', e => window.__portraits.push(e.detail));
            window.MMTasteCheckin = { open: () => { window.__opened += 1; } };"""
        )
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        page.wait_for_function("() => window.__portraits.length > 0")
        made = page.evaluate("() => window.__portraits[0].portrait.made_at")
        assert view.locator("#taste-portrait").get_attribute("data-made") == made
        button = view.get_by_role("button", name="Check in")
        expect(button).to_be_visible()
        button.click()
        assert page.evaluate("() => window.__opened") == 1
    finally:
        capture.close(page)


# Each press within a part of the page, brought to the middle of the screen, that a finger just
# inside 44px around its centre, up, down, left or right, would miss. A hair short of 22px, as
# the browser snaps a point to its device pixels.
MISSED = """(within) => {
  const missed = [];
  for (const b of document.querySelector(within).querySelectorAll('button, a[href], [role="radio"]')) {
    if (b.closest('[hidden], .tp-dock') || !b.getClientRects().length) continue;
    b.scrollIntoView({ block: 'center', inline: 'center' });
    const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    for (const [dx, dy] of [[0, -21.25], [0, 21.25], [-21.25, 0], [21.25, 0]]) {
      const at = document.elementFromPoint(x + dx, y + dy);
      if (!at || !b.contains(at)) { missed.push(b.getAttribute('aria-label') || b.textContent.trim().slice(0, 40)); break; }
    }
  }
  return missed;
}"""


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_on_a_phone_every_press_of_the_portrait_takes_a_whole_finger(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "390", "amy", "/profile/taste", checkin=False)
    try:
        _shown(page)
        assert page.evaluate(MISSED, ".you-view.is-on") == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_style_whose_name_wraps_in_the_mix_keeps_its_swatch_on_its_first_line(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "390", "amy", "/profile/taste", checkin=False)
    try:
        key = _shown(page).locator(".tp-mix__key button").first
        key.locator("span").evaluate("n => { n.textContent += ' and a great deal more besides'; }")
        swatch, share = key.locator("i").bounding_box(), key.locator("b").bounding_box()
        assert key.locator("span").bounding_box()["height"] > 1.5 * share["height"]
        middle = share["y"] + share["height"] / 2
        assert abs(swatch["y"] + swatch["height"] / 2 - middle) < 2
    finally:
        capture.close(page)


# Whether the focused press, outside the line held at the foot of the view, sits under it.
_UNDER_DOCK = """() => {
  const a = document.activeElement, dock = document.querySelector('.tp-dock:not([hidden])');
  if (!dock || dock.contains(a)) return null;
  const r = a.getBoundingClientRect(), d = dock.querySelector('.tp-tell__box').getBoundingClientRect();
  return r.bottom > d.top && r.top < d.bottom && r.right > d.left && r.left < d.right
    ? (a.getAttribute('aria-label') || a.textContent).trim() : null;
}"""


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_press_reached_by_the_keyboard_is_never_left_under_the_line_to_tell_mediaman(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1280", "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        expect(view.locator(".tp-dock")).to_be_visible()
        hidden = []
        for _ in range(30):
            page.keyboard.press("Tab")
            if page.evaluate("() => document.activeElement.matches('.tp-tell__in')"):
                break
            hidden.append(page.evaluate(_UNDER_DOCK))
        assert [h for h in hidden if h] == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "768", "1280"])
def test_the_banner_s_words_start_on_the_same_line_as_the_page_s(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        lead = view.locator(".tp-lead").bounding_box()
        mix = view.locator("#tp-mix-h").bounding_box()
        assert abs(lead["x"] - mix["x"]) < 1
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("strip", ["on screen", "scrolled away"])
def test_a_new_portrait_is_toasted_only_where_its_strip_cannot_be_seen(
    browser: Any, watch_state: WatchApp, viewport: str, strip: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        page.wait_for_selector("#taste-dock:not([hidden])")
        box = page.locator("#taste-tell-in")
        box.fill("Less horror, please.")
        box.press("Enter")
        status = view.locator('#tp-status[data-state="updating"]')
        expect(status).to_be_visible()
        # The line left idle, so it is put away as the portrait lands.
        expect(view.locator("#taste-said-log")).to_contain_text("Got it.")
        page.locator(".tp-tell__eg").first.focus()
        if strip == "on screen":
            status.evaluate("n => n.scrollIntoView({ block: 'center' })")
        else:
            view.evaluate("n => { n.scrollTop = n.scrollHeight; }")
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_visible(timeout=15000)
        page.wait_for_timeout(300)
        toast = page.locator(".ui-toast", has_text="Your portrait was updated")
        expect(toast).to_have_count(0 if strip == "on screen" else 1)
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280", "1920"])
def test_a_style_with_few_posters_keeps_them_to_the_edge_its_row_reads_from(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        posters = view.locator(".tp-lane__posters").first
        # One poster left of the style's titles.
        posters.evaluate("n => { while (n.children.length > 1) n.lastElementChild.remove(); }")
        strip = posters.bounding_box()
        one = posters.locator(".tp-pp").bounding_box()
        if viewport == "390":
            # Below the words, the row scrolls from its start.
            assert one["x"] < strip["x"] + strip["width"] / 2
        else:
            # Beside them, it closes on the page's right edge, as every fuller row does.
            assert abs(one["x"] + one["width"] - (strip["x"] + strip["width"])) < 1
    finally:
        capture.close(page)


def _scan_s(page: Any) -> None:
    """The portrait, and any rewrite of it, said to be a library scan's."""

    def portrait(route: Any) -> None:
        data = route.fetch().json()
        if data.get("portrait"):
            data["portrait"]["made_by"] = "scan"
        if data.get("updating"):
            data["updating_by"] = "scan"
        route.fulfill(json=data)

    page.route("**/api/account/taste/portrait", portrait)


@pytest.mark.parametrize("watch_state", ["taste_updating"], indirect=True)
def test_a_rewrite_a_scan_began_is_never_said_to_come_from_the_person(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1280", "amy", checkin=False)
    try:
        _scan_s(page)
        page.goto(f"{watch_state.url}/profile/taste")
        status = _shown(page).locator('#tp-status[data-state="updating"]')
        expect(status).to_contain_text("Updating your portrait…")
        assert "what you said" not in status.inner_text()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_portrait_a_scan_made_lands_as_updated_and_no_more(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1280", "amy", checkin=False)
    try:
        _scan_s(page)
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        page.wait_for_selector("#taste-dock:not([hidden])")
        box = page.locator("#taste-tell-in")
        box.fill("Less horror, please.")
        box.press("Enter")
        expect(view.locator('#tp-status[data-state="updating"]')).to_be_visible()
        expect(view.locator("#taste-said-log")).to_contain_text("Got it.")
        page.locator(".tp-tell__eg").first.focus()
        view.evaluate("n => { n.scrollTop = n.scrollHeight; }")
        landed = view.locator('#tp-status[data-state="landed"]')
        expect(landed.locator("b").first).to_have_text("Updated", timeout=15000)
        expect(page.locator(".ui-toast", has_text="Your portrait was updated.")).to_have_count(1)
        assert "what you wrote" not in page.locator("#ui-toast-host").inner_text()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_updating"], indirect=True)
def test_a_scan_s_rewrite_that_ends_without_a_portrait_speaks_of_no_words_of_the_person_s(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1280", "amy", checkin=False)
    try:
        ended: list[bool] = []

        def portrait(route: Any) -> None:
            data = route.fetch().json()
            data["updating"], data["updating_by"] = (False, None) if ended else (True, "scan")
            route.fulfill(json=data)

        page.route("**/api/account/taste/portrait", portrait)
        page.goto(f"{watch_state.url}/profile/taste")
        view = _shown(page)
        expect(view.locator('#tp-status[data-state="updating"]')).to_be_visible()
        ended.append(True)
        stalled = view.locator('#tp-status[data-state="stalled"]')
        expect(stalled).to_contain_text("tries again after the next library scan", timeout=8000)
        assert "Your words" not in stalled.inner_text()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_portrait_landing_leaves_the_line_open_under_someone_still_typing(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        page.wait_for_selector("#taste-dock:not([hidden])")
        box = page.locator("#taste-tell-in")
        box.fill("Less horror, please.")
        box.press("Enter")
        expect(view.locator("#taste-said-log")).to_contain_text("Got it.")
        box.press_sequentially("And more")
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_attached(timeout=15000)
        page.wait_for_timeout(300)
        expect(page.locator("#taste-dock")).to_have_class("tp-dock is-open")
        expect(box).to_be_focused()
        expect(box).to_have_value("And more")
    finally:
        capture.close(page)


_OVER_THE_LINE = """() => {
  const line = document.querySelector('#taste-tell').getBoundingClientRect();
  return [...document.querySelectorAll('.ui-toast')].map(t => t.getBoundingClientRect())
    .filter(t => t.bottom > line.top && t.top < line.bottom && t.right > line.left && t.left < line.right)
    .length;
}"""


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("then", ["shown a style", "still writing"])
def test_a_portrait_landing_is_never_toasted_over_the_line_to_tell_mediaman(
    browser: Any, watch_state: WatchApp, viewport: str, then: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        page.wait_for_selector("#taste-dock:not([hidden])")
        view.locator(".tp-hero [data-tell]").click()
        box = page.locator("#taste-tell-in")
        box.fill("more gentle period comedy please")
        box.press("Enter")
        log = view.locator("#taste-said-log")
        chip = log.locator('[data-show-style="gentle-period-comedy"]')
        chip.click()
        if then == "still writing":
            box.click()
            box.press_sequentially("And")
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_attached(timeout=15000)
        page.wait_for_timeout(600)
        assert page.evaluate(_OVER_THE_LINE) == 0
        if page.locator("#taste-dock.is-open").count():
            # Open, the line says it itself, with a way to the strip.
            expect(log).to_contain_text("Portrait updated")
            expect(page.locator(".ui-toast", has_text="Your portrait")).to_have_count(0)
            log.get_by_role("button", name="See it").click()
            expect(view.locator("#tp-status")).to_be_in_viewport()
        else:
            expect(page.locator(".ui-toast", has_text="Your portrait")).to_have_count(1)
    finally:
        capture.close(page)


def _tell(page: Any, view: Any) -> Any:
    """A word sent to mediaman from the banner; returns the line's log."""
    page.wait_for_selector("#taste-dock:not([hidden])")
    view.locator(".tp-hero [data-tell]").click()
    box = page.locator("#taste-tell-in")
    box.fill("more gentle period comedy please")
    box.press("Enter")
    return view.locator("#taste-said-log")


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
def test_see_it_scrolls_to_the_strip_on_a_phone_with_motion_welcome(
    browser: Any, watch_state: WatchApp
) -> None:
    context = browser.new_context(
        viewport={"width": 402, "height": 874},
        is_mobile=True,
        has_touch=True,
        device_scale_factor=3,
    )
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    page = context.new_page()
    page.route(_NO_CHECKIN, lambda route: route.fulfill(body="", content_type="text/javascript"))
    page.goto(f"{watch_state.url}/profile/taste")
    try:
        view = _shown(page)
        log = _tell(page, view)
        # Gone down the page while it was made, so the strip is out of sight.
        view.evaluate("v => { v.scrollTop = v.scrollHeight; }")
        expect(log).to_contain_text("Portrait updated", timeout=15000)
        log.get_by_role("button", name="See it").click()
        expect(view.locator("#tp-status")).to_be_in_viewport(timeout=3000)
        expect(view.locator(".tp-hero [data-tell]")).to_be_focused()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste_moved"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_a_portrait_landing_leaves_the_keyboard_on_the_banner_button_it_was_on(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _page(browser, watch_state, viewport, "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        _tell(page, view)
        page.keyboard.press("Escape")
        tell = view.locator(".tp-hero [data-tell]")
        expect(tell).to_be_focused()
        expect(view.locator('#tp-status[data-state="landed"]')).to_be_attached(timeout=15000)
        page.wait_for_timeout(300)
        expect(tell).to_be_focused()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_toasts_are_lifted_only_while_the_line_to_tell_mediaman_stands(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _page(browser, watch_state, "1280", "amy", "/profile/taste", checkin=False)
    try:
        view = _shown(page)
        page.wait_for_selector("#taste-dock:not([hidden])")
        html = page.locator("html")
        expect(html).to_have_class(re.compile(r"\btp-line-up\b"))
        page.evaluate("document.querySelector('#taste-dock').hidden = true")
        expect(html).not_to_have_class(re.compile(r"\btp-line-up\b"))
        page.evaluate("document.querySelector('#taste-dock').hidden = false")
        expect(html).to_have_class(re.compile(r"\btp-line-up\b"))
        view.evaluate("v => v.classList.remove('is-on')")
        expect(html).not_to_have_class(re.compile(r"\btp-line-up\b"))
    finally:
        capture.close(page)
