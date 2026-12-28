"""Settings, Downloading's views of one indexer, NZBGet and a library in real browsers, on a
phone upright and on its side and on a laptop: nothing to scroll sideways, controls a finger can
hit, the save bar clear of the last control, each view reached and left by keyboard and kept by a
reload.

The views' read is the made-up one of ``downloading_scenes``; the last test takes the app's own.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from urllib.parse import unquote

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.downloading_scenes import NOW, read, send_with_pane, stand_in

pytestmark = pytest.mark.e2e

# Name: (width, height, held in the hand)
SIZES = {"upright": (402, 874, True), "sideways": (874, 402, True), "laptop": (1440, 900, False)}
HOME = "settings/downloading"
VIEW = ".stx__body--view:not(.is-ahead)"

# Each control of the view on show, scrolled to, must be hit 21px to every side of its middle,
# which is a 44px target whatever draws it; names those that are not.
_SMALL = """view => {
  const all = [...document.querySelectorAll(view)];
  const root = all[all.length - 1];
  const out = [];
  const controls = root.querySelectorAll(
    'button, input, select, summary, [role="switch"], [role="radio"], .dlg-acts a');
  for (const el of controls) {
    if (!el.checkVisibility({ checkVisibilityCSS: true, checkOpacity: true })) continue;
    el.scrollIntoView({ block: 'center', behavior: 'instant' });
    const r = el.getBoundingClientRect();
    const mid = [r.left + r.width / 2, r.top + r.height / 2];
    const field = el.closest('.inp-wrap, .dlgf-date');
    const hit = (dx, dy) => {
      const at = document.elementFromPoint(mid[0] + dx, mid[1] + dy);
      // A button inside a field is reached anywhere in the field's height.
      return !!at && (el === at || el.contains(at) || (!!field && field.contains(at)));
    };
    const short = Math.max(r.height, 0) < 44 && !(hit(0, -21) && hit(0, 21));
    const narrow = r.width < 44 && !(hit(-21, 0) && hit(21, 0));
    if (short || narrow) out.push(el.outerHTML.slice(0, 90) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
  }
  return out;
}"""

_SIDEWAYS = """() => [...document.querySelectorAll('.setg-pg .stx__body')]
  .filter(el => el.scrollWidth > el.clientWidth).map(el => el.scrollWidth - el.clientWidth)"""


@contextmanager
def _opened(
    browser: Any,
    app: WatchApp,
    size: str,
    place: str,
    scene: str | None,
    refuse: dict[str, Any] | None = None,
) -> Iterator[tuple[Any, list[tuple[str, str]]]]:
    width, height, held = SIZES[size]
    context = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=held,
        is_mobile=held,
        reduced_motion="reduce",
    )
    context.clock.install(time=datetime.fromisoformat(NOW))
    context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        writes = stand_in(page, scene, refuse) if scene else []
        page.goto(f"{app.url}/?you={place}")
        _shown(page, place)
        yield page, writes
        assert errors == []
    finally:
        capture.close(page)


def _shown(page: Any, place: str) -> None:
    """Wait until the view at *place* is drawn from its read, and at rest."""
    if place == HOME:
        page.wait_for_selector("[data-downloading] [data-group] [data-you-go]")
    else:
        page.wait_for_selector(f"{VIEW} .dlgf [data-cards] > *")
    capture.settle(page)


def _title(page: Any) -> str:
    return page.locator(f"{VIEW} section").last.get_attribute("aria-label")


@pytest.mark.parametrize("size", list(SIZES))
def test_each_view_fits_the_screen_and_its_controls_can_be_hit(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    for scene, view in [
        ("long", "indexer-1"),
        ("expiring", "indexer-1"),
        ("usual", "indexer-new"),
        ("login", "nzbget"),
        ("first", "nzbget"),
        ("renames", "nzbget"),
        ("nocat", "library-tv"),
        ("unseen", "library-movie"),
        ("long", "library-movie"),
    ]:
        with _opened(browser, watch_state, size, f"{HOME}/{view}", scene) as (page, _):
            for folded in page.locator(f"{VIEW} details > summary").all():
                folded.click()
            capture.settle(page)
            assert page.evaluate(_SIDEWAYS) == [], (scene, view)
            if SIZES[size][2]:
                assert page.evaluate(_SMALL, VIEW) == [], (scene, view)
            assert page.evaluate(_SIDEWAYS) == [], (scene, view)


@pytest.mark.parametrize("size", list(SIZES))
def test_the_save_bar_leaves_the_last_control_in_reach(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    with _opened(browser, watch_state, size, f"{HOME}/indexer-1", "usual") as (page, _):
        page.locator(f"{VIEW} [data-f=name]").fill("Renamed")
        bar = page.locator("#setg-downloading-bar")
        expect(bar).to_be_visible()
        capture.settle(page)
        page.evaluate(
            "view => { const el = document.querySelector(view); el.scrollTop = el.scrollHeight; }",
            VIEW,
        )
        remove = page.locator(f"{VIEW} [data-act=remove]").bounding_box()
        assert remove["y"] + remove["height"] <= bar.bounding_box()["y"]


@pytest.mark.parametrize("size", ["upright", "laptop"])
def test_a_view_is_opened_by_keyboard_and_back_returns_to_its_row(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    with _opened(browser, watch_state, size, HOME, "usual") as (page, _):
        for view, title in [
            ("indexer-2", "Northwind NZB"),
            ("nzbget", "NZBGet"),
            ("library-tv", "TV"),
        ]:
            row = f'[data-downloading] [data-you-go="{HOME}/{view}"]'
            page.focus(row)
            page.keyboard.press("Enter")
            _shown(page, f"{HOME}/{view}")
            assert _title(page) == title
            assert page.evaluate("() => !!document.activeElement.closest('.you__panel')")
            page.go_back()
            page.wait_for_selector(VIEW, state="detached")
            page.wait_for_function(
                "sel => document.activeElement === document.querySelector(sel)", arg=row
            )


@pytest.mark.parametrize("size", ["upright"])
def test_a_reload_keeps_each_view(browser: Any, watch_state: WatchApp, size: str) -> None:
    for view, title in [
        ("indexer-1", "Example Indexer"),
        ("indexer-new", "Add an indexer"),
        ("nzbget", "NZBGet"),
        ("library-anime", "Anime"),
    ]:
        with _opened(browser, watch_state, size, f"{HOME}/{view}", "usual") as (page, _):
            page.reload()
            _shown(page, f"{HOME}/{view}")
            assert _title(page) == title
            # A place the server has a page for is shown by its path, another as ?you=.
            assert unquote(page.url).endswith(f"{HOME}/{view}")


def test_save_takes_the_first_click_while_a_field_still_has_the_focus(
    browser: Any, watch_state: WatchApp
) -> None:
    with _opened(browser, watch_state, "laptop", f"{HOME}/indexer-1", "usual") as (page, writes):
        page.locator(f"{VIEW} [data-f=name]").fill("Renamed")
        # Answered, not only sent: the write is noted as it is answered.
        with page.expect_response(lambda r: r.request.method == "PUT"):
            page.locator("#setg-downloading-bar [data-save]").click()
        assert writes[0] == ("PUT", "indexers/1")


@pytest.mark.parametrize(
    ("view", "field", "typed", "sent"),
    [
        ("indexer-1", "name", "Renamed", ("name", "Renamed")),
        # Leaving the field is what gives a typed address its scheme.
        ("nzbget", "url", "other.example:6789", ("url", "http://other.example:6789")),
    ],
)
def test_enter_in_a_field_saves_once_as_the_save_button_does(
    browser: Any, watch_state: WatchApp, view: str, field: str, typed: str, sent: tuple[str, str]
) -> None:
    with _opened(browser, watch_state, "laptop", f"{HOME}/{view}", "usual") as (page, writes):
        box = page.locator(f"{VIEW} [data-f={field}]")
        box.fill(typed)
        with page.expect_request(lambda r: r.method == "PUT") as request:
            box.press("Enter")
            box.press("Enter")
        key, value = sent
        assert request.value.post_data_json[key] == value
        expect(page.locator("#setg-downloading-bar")).to_contain_text("Saved")
        assert [method for method, _ in writes if method == "PUT"] == ["PUT"]


@pytest.mark.parametrize("size", list(SIZES))
def test_what_is_wrong_with_a_field_is_told_in_sight(
    browser: Any, watch_state: WatchApp, size: str
) -> None:
    with _opened(browser, watch_state, size, f"{HOME}/indexer-1", "usual") as (page, _):
        field = page.locator(f"{VIEW} [data-f=lq]")
        field.fill("many")
        # As low as it can stand while still in sight.
        field.evaluate("el => el.scrollIntoView({block: 'end', behavior: 'instant'})")
        page.focus("#setg-downloading-bar [data-save]")
        page.keyboard.press("Enter")
        expect(page.get_by_text("A whole number, up to 1,000,000.")).to_be_in_viewport(ratio=1)


@pytest.mark.parametrize("width", [820, 1440])
@pytest.mark.parametrize(
    ("scene", "rows"), [("news", ["nzbget"]), ("refused", ["nzbget", "indexer"])]
)
def test_overviews_rows_say_their_fault_whole(
    browser: Any, watch_state: WatchApp, scene: str, rows: list[str], width: int
) -> None:
    context = browser.new_context(viewport={"width": width, "height": 900}, reduced_motion="reduce")
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    page = context.new_page()
    try:
        stand_in(page, scene)
        page.goto(f"{watch_state.url}/?you=settings/overview")
        for row in rows:
            line = page.locator(f'[aria-controls="fs-row-{row}"] .fs-item__s.is-bad')
            expect(line).not_to_be_empty()
            assert line.evaluate("el => el.scrollWidth <= el.clientWidth"), line.text_content()
    finally:
        capture.close(page)


def test_a_refused_save_keeps_what_was_typed_and_returns_to_the_field(
    browser: Any, watch_state: WatchApp
) -> None:
    refusal = {"loc": ["body", "name"], "msg": "Value error, must be a name without line breaks"}
    with _opened(browser, watch_state, "laptop", f"{HOME}/indexer-1", "usual", refusal) as (
        page,
        writes,
    ):
        field = page.locator(f"{VIEW} [data-f=name]")
        field.fill("Renamed")
        page.focus("#setg-downloading-bar [data-save]")
        page.keyboard.press("Enter")
        expect(page.locator("#setg-downloading-bar")).to_contain_text("Not saved")
        expect(field).to_be_focused()
        expect(field).to_have_value("Renamed")
        assert writes == [("PUT", "indexers/1")]


def test_the_apps_own_read_draws_nzbget_and_a_library(browser: Any, watch_state: WatchApp) -> None:
    with _opened(browser, watch_state, "laptop", f"{HOME}/nzbget", None) as (page, _):
        expect(page.locator(f"{VIEW} [data-f=url]")).to_have_value("http://nzbget.test:6789")
        expect(page.locator(f"{VIEW} .inp-saved")).to_be_visible()
        page.click(f"{VIEW} [data-view-up]")
        page.click(f'[data-downloading] [data-you-go="{HOME}/library-tv"]')
        _shown(page, f"{HOME}/library-tv")
        expect(page.locator(f"{VIEW} [data-cards]")).to_contain_text("Library folder")


@pytest.mark.parametrize("answer", ["ready", "not_ready"])
@pytest.mark.parametrize(("width", "held"), [(390, True), (1440, False)], ids=["390", "1440"])
def test_nothing_under_the_card_moves_as_nzbget_answers(
    browser: Any, watch_state: WatchApp, width: int, held: bool, answer: str
) -> None:
    ready = read("usual")
    # NZBGet has not answered before, so what is known of it says less than the answer will.
    known = {**ready, "checking": True, "nzbget": {**ready["nzbget"], "answered_at": None}}
    waiting: list[Any] = []
    answering = False

    def answered(route: Any) -> None:
        if answer == "ready":
            route.fulfill(json=ready)
        else:
            # The app's own: no library folder is chosen, so downloading is not ready.
            route.continue_()

    def reply(route: Any) -> None:
        if route.request.url.endswith("?known=true") and answer == "ready":
            route.fulfill(json=known)
        elif route.request.url.endswith("?known=true") or answering:
            answered(route)
        else:
            waiting.append(route)

    context = browser.new_context(
        viewport={"width": width, "height": 900}, has_touch=held, is_mobile=held
    )
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    try:
        page = context.new_page()
        page.route(re.compile(r"/api/engine/downloading(\?known=true)?$"), reply)
        if answer == "ready":
            send_with_pane(page, known)
        page.goto(f"{watch_state.url}/?you={HOME}")
        page.wait_for_selector(".dlg-now[aria-busy] .dlg-now__t")
        # At rest with the answer still out, so there is no quiet network to settle on yet.
        page.wait_for_function("() => document.fonts.status === 'loaded'")
        page.wait_for_function(capture._AT_REST)
        under = "() => document.querySelector('[data-groups]').getBoundingClientRect().top"
        before = page.evaluate(under)
        answering = True
        for route in waiting:
            answered(route)
        page.wait_for_selector("[data-now] .dlg-now__t")
        capture.settle(page)
        assert page.evaluate(under) == pytest.approx(before, abs=1)
    finally:
        capture.close(page)


def test_overview_asks_how_downloading_stands_once(browser: Any, watch_state: WatchApp) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    try:
        page = context.new_page()
        asked: list[str] = []
        page.on("request", lambda r: asked.append(r.url))
        page.goto(f"{watch_state.url}/?you=settings/overview")
        capture.settle(page)
        assert [u.split("/api/")[1] for u in asked if "/api/engine/downloading" in u] == [
            "engine/downloading"
        ]
    finally:
        capture.close(page)
