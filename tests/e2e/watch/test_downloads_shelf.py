"""The Downloads panel as a shelf of posters, in Chromium and WebKit: the tray under the pressed
poster's line, a title walked to ready while its tray stands open, what a person keeps as the panel
is drawn again, and the presses of a finger and a keyboard."""

from __future__ import annotations

import sys
from typing import Any

import pytest
from playwright.sync_api import Error, expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.arriving import row

pytestmark = pytest.mark.e2e

# A state's change reaches the page with its next read.
_READ = 10_000
_WHOLE = 0.99


class Feed:
    """What the strip answers with: *rows* and *items*, read anew at each ask."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.items: list[dict[str, Any]] = []

    def answer(self, route: Any) -> None:
        try:
            body = route.fetch().json()
        except Error:
            return  # the page that asked has gone, and its answer with it
        body.update(rows=self.rows, items=self.items, quiet=[])
        body["chip"].update(outage="", stops=[])
        route.fulfill(json=body)


def looking(n: int, title: str, **more: Any) -> dict[str, Any]:
    return row(
        n,
        title,
        **{
            "state": "looking",
            "percent": 0,
            "left": None,
            "none": "rules",
            "since": "2026-12-08T12:00:00Z",
            "next_look": "2026-12-16T12:00:00Z",
            "look": True,
            "copies": True,
            **more,
        },
    )


def shelf(count: int, **more: Any) -> list[dict[str, Any]]:
    return [looking(500 + n, f"Copper Lane {n}", **more) for n in range(1, count + 1)]


def _open(
    browser: Any,
    app: WatchApp,
    rows: list[dict[str, Any]],
    viewport: str = "1280",
    who: str = "amy",
    still: bool = False,
) -> tuple[Any, Feed]:
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token(who), reduced=still
    )
    feed = Feed(rows)
    context.route("**/api/downloads/strip*", feed.answer)
    page = context.new_page()
    page.goto(f"{app.url}/")
    capture.settle(page)
    page.click(".dl-chip")
    page.locator(".dlp.is-open .sh").first.wait_for()
    capture.settle(page)
    # A press within a moment of the panel appearing is dropped (core/dom.js).
    page.clock.run_for(500)
    return page, feed


def _read(page: Any) -> None:
    """Have the page ask again at once, its own short wait run out."""
    page.evaluate("() => MM.downloading.now()")
    page.clock.run_for(1000)


# What has left stays a moment as it goes, inert.
def _tile(page: Any, key: str) -> Any:
    return page.locator(f'.dlp .sh[data-row="{key}"]:not([inert])')


def _poster(page: Any, key: str) -> Any:
    return _tile(page, key).locator(".sh__b")


def _tray(page: Any, key: str) -> Any:
    return page.locator(f'.dlp .tr[data-row="{key}"]:not([inert])')


def _keys(page: Any) -> list[str]:
    return page.locator(".dlp .sh:not([inert])").evaluate_all("all => all.map(n => n.dataset.row)")


def _posts(page: Any, answers: dict[str, tuple[int, dict[str, Any]]]) -> list[str]:
    """Answer each POST whose address ends as a key of *answers* does; the addresses asked."""
    asked: list[str] = []

    def answer(route: Any) -> None:
        path = route.request.url.split("/api/", 1)[1]
        for end, (status, body) in answers.items():
            if path.endswith(end):
                asked.append(end)
                route.fulfill(status=status, json=body)
                return
        route.fallback()

    page.route("**/api/**", lambda r: answer(r) if r.request.method == "POST" else r.fallback())
    return asked


def test_a_tray_offers_its_buttons_and_a_stopped_title_comes_back_with_undo(
    browser: Any, watch_state: WatchApp
) -> None:
    amber = looking(501, "Amber Harbour")
    page, feed = _open(browser, watch_state, [amber, looking(502, "Salt Lamp")])
    asked = _posts(
        page,
        {
            "movie-501/stop": (200, {"ok": True, "all": False, "again": [{}]}),
            "tmdb-movie-501/wanted": (200, {"ok": True}),
        },
    )
    try:
        _poster(page, "movie-501").click()
        tray = _tray(page, "movie-501")
        expect(tray).to_contain_text("Looking since Tuesday.")
        acts = tray.locator(".tr__act")
        expect(acts).to_have_text(["See the copies", "Look now", "Open the film", "Stop looking"])
        expect(acts.first).to_have_class("tr__act is-do")
        expect(acts.last).to_have_class("tr__act is-stop")

        feed.rows = feed.rows[1:]
        acts.last.click()
        expect(_poster(page, "movie-501")).to_have_count(0)
        feed.rows = [amber, *feed.rows]
        page.get_by_role("button", name="Undo").click()

        expect(_poster(page, "movie-501")).to_be_visible(timeout=_READ)
        expect(_tray(page, "movie-501")).to_be_visible(timeout=_READ)
        assert asked == ["movie-501/stop", "tmdb-movie-501/wanted"]
    finally:
        capture.close(page)


def test_a_refused_stop_says_why_on_the_title(browser: Any, watch_state: WatchApp) -> None:
    page, _ = _open(browser, watch_state, [looking(501, "Amber Harbour")])
    _posts(page, {"movie-501/stop": (409, {"ok": False, "message": "The disk is busy."})})
    try:
        # The only title is open from the start.
        _tray(page, "movie-501").get_by_role("button", name="Stop looking").click()

        expect(_tray(page, "movie-501").get_by_role("alert")).to_have_text("The disk is busy.")
        expect(_poster(page, "movie-501")).to_be_visible()
    finally:
        capture.close(page)


# What the answer's row says at each stage on the way, and what the poster and the tray show of it:
# (changes, the poster's words, its step, the tray's current step).
_FILM = [
    ({"state": "finding"}, "Finding it…", None, None),
    ({"state": "waiting"}, "Waiting", None, None),
    ({"state": "downloading", "percent": 40, "left": 720}, "12 min", None, None),
    (
        {"state": "placing", "percent": 100, "step": "checking"},
        "Almost ready",
        "Checking",
        "Checking the files",
    ),
    (
        {"state": "placing", "percent": 100, "step": "unpacking"},
        "Almost ready",
        "Unpacking",
        "Unpacking the files",
    ),
    (
        {"state": "placing", "percent": 100, "step": "adding", "step_percent": 60},
        "Almost ready",
        "Adding",
        "Copying it into your library",
    ),
    (
        {"state": "placing", "percent": 100, "step": "listing"},
        "Almost ready",
        "To Plex",
        "Waiting for Plex to list it",
    ),
]


def _episodes(*states: str, **more: Any) -> list[dict[str, Any]]:
    return [
        {"season": 1, "n": n, "state": s, **more, "play": f"/play/{n}" if s == "there" else None}
        for n, s in enumerate(states, 1)
    ]


_SHOW = [
    ({"state": "finding", "eps": _episodes("waiting", "waiting")}, "Finding it…", None, None),
    (
        {"state": "downloading", "percent": 50, "left": 720, "ready": 1, "eps": "one"},
        "12 min",
        None,
        None,
    ),
    (
        {"state": "placing", "percent": 100, "step": "unpacking", "ready": 1, "eps": "one"},
        "Almost ready",
        "Unpacking",
        "Unpacking the files",
    ),
]


@pytest.mark.parametrize("kind", ["film", "show"])
def test_a_title_walks_from_asked_for_to_ready_with_its_tray_open(
    browser: Any, watch_state: WatchApp, kind: str
) -> None:
    show = kind == "show"
    start = looking(501, "Amber Harbour", none="", copies=False, look=False)
    if show:
        start.update(key="tv-501", kind="show", season=1, seasons=[1], of=2)
        start["eps"] = _episodes("waiting", "waiting")
    key = start["key"]
    page, feed = _open(browser, watch_state, [start])
    try:
        tray = _tray(page, key)
        expect(tray).to_be_visible()
        stood = None
        for changes, words, step, current in _SHOW if show else _FILM:
            if changes.get("eps") == "one":
                changes = {**changes, "eps": _episodes("there", "arriving", percent=50)}
            feed.rows = [{**start, "step": None, **changes}]
            _read(page)

            expect(_poster(page, key).locator(".sh__word")).to_contain_text(words, timeout=_READ)
            badge = _poster(page, key).locator(".sh__step")
            expect(badge).to_have_text([step] if step else [], timeout=_READ)
            now = tray.locator('.tr-step.is-now [aria-hidden="true"] + span')
            expect(now).to_have_text([current] if current else [])
            if changes["state"] == "downloading":
                bar = _poster(page, key).locator("progress")
                expect(bar).to_have_js_property("value", changes["percent"])
            if show and changes["state"] == "downloading":
                expect(tray.get_by_role("link", name="Play episode 1")).to_be_visible()
            expect(tray).to_be_visible()
            # Once on its way it keeps its place: the same tray all along, not one drawn anew.
            if stood is None:
                stood = tray.element_handle()
            assert stood.evaluate("n => n.isConnected"), words

        listed = {
            "key": key,
            "state": "ready",
            "play": None if show else "/play/501",
            "episodes": _episodes("there", "there") if show else [],
            "ready": 2 if show else 0,
            "of": 2 if show else 0,
        }
        feed.items = [{**_item(start), "listed": listed}]
        feed.rows = []
        _read(page)

        expect(_poster(page, key).locator(".sh__word")).to_contain_text("Ready", timeout=_READ)
        expect(_tile(page, key).locator(".sh__play")).to_be_visible()
        first = tray.locator(".tr__act").first
        expect(first).to_have_text("Play")
        expect(first).to_have_class("tr__act is-play")
        if show:
            expect(tray.get_by_role("link", name="Play episode 2")).to_be_visible()
        assert stood.evaluate("n => n.isConnected")
    finally:
        capture.close(page)


def _item(of: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": of["key"],
        "tmdb_ref": f"tmdb-{of['key']}",
        "kind": "movie" if of["kind"] == "film" else "tv",
        "title": of["title"],
        "href": of["href"],
        "poster_url": "",
        "mine": True,
        "state": "ready",
    }


def _show_of_three_seasons() -> dict[str, Any]:
    eps = [
        {"season": s, "n": n, "state": "missing" if s == 2 and n == 3 else "there", "play": None}
        for s in (1, 2, 3)
        for n in (1, 2, 3)
    ]
    return looking(
        601, "Copper Kitchen", key="tv-601", kind="show", seasons=[1, 2, 3], ready=8, of=9, eps=eps
    )


def test_the_keyboard_goes_through_posters_seasons_and_buttons_as_they_are_read(
    browser: Any, watch_state: WatchApp
) -> None:
    show = _show_of_three_seasons()
    film = looking(602, "Salt Lamp", state="downloading", play="/play/602")
    page, _ = _open(browser, watch_state, [film, show])
    # Safari on a Mac skips buttons with plain Tab.
    safari = sys.platform == "darwin" and browser.browser_type.name == "webkit"

    def tab() -> str:
        page.keyboard.press("Alt+Tab" if safari else "Tab")
        return page.evaluate(
            "() => { const a = document.activeElement; const of = a.closest('[data-row]');"
            " return (of ? of.dataset.row + ':' : '') + (a.dataset.key || a.className); }"
        )

    try:
        _poster(page, "tv-601").focus()
        page.keyboard.press("Enter")
        tray = _tray(page, "tv-601")
        season = tray.get_by_role("group", name="Season").get_by_role("button")
        expect(season).to_have_count(3)
        expect(tray.locator('[aria-pressed="true"]')).to_contain_text("Season 2")
        expect(tray.get_by_role("list", name="Episodes of season 2")).to_be_visible()
        expect(_poster(page, "tv-601")).to_have_attribute("aria-expanded", "true")

        _poster(page, "movie-602").focus()
        assert [tab() for _ in range(9)] == [
            "movie-602:pic-play",
            "tv-601:row",
            "tv-601:s1",
            "tv-601:s2",
            "tv-601:s3",
            "tv-601:copies",
            "tv-601:look",
            "tv-601:title",
            "tv-601:stop",
        ]

        season.nth(2).focus()
        page.keyboard.press("Enter")
        expect(tray.get_by_role("list", name="Episodes of season 3")).to_be_visible()
        expect(season.nth(2)).to_be_focused()

        page.keyboard.press("Escape")
        page.wait_for_function("() => !MM.downloads.panel.isOpen()")
        expect(page.locator(".dl-chip")).to_be_focused()
    finally:
        capture.close(page)


_PLACE = """key => {
  const of = s => document.querySelector('.dlp ' + s + '[data-row="' + key + '"]');
  const tray = of('.tr').getBoundingClientRect();
  const posters = [...of('.sh').parentNode.querySelectorAll('.sh')].map(n => ({
    key: n.dataset.row, top: n.offsetTop, box: n.getBoundingClientRect(),
  }));
  const top = posters.find(p => p.key === key).top;
  const count = y => posters.filter(p => p.top === y).length;
  return {
    across: count(posters[0].top),
    in_line: count(top),
    line: posters.filter(p => p.top === top).every(p => p.box.bottom <= tray.top),
    after: posters.filter(p => p.top > top).every(p => p.box.top >= tray.bottom),
  };
}"""


@pytest.mark.parametrize(("viewport", "across"), [("390", 3), ("1280", 4)])
def test_the_tray_opens_under_the_pressed_posters_line_and_can_be_seen_whole(
    browser: Any, watch_state: WatchApp, viewport: str, across: int
) -> None:
    page, _ = _open(browser, watch_state, shelf(14), viewport)
    try:
        # The first of the second line, and the last of the last, which holds two.
        for n, in_line in ((across + 1, across), (14, 2)):
            key = f"movie-{500 + n}"
            _poster(page, key).click()
            tray = _tray(page, key)
            expect(tray).to_be_in_viewport(ratio=_WHOLE)
            for act in tray.locator(".tr__act").all():
                expect(act).to_be_in_viewport(ratio=_WHOLE)
            capture.settle(page)
            expect(page.locator(".dlp .tr:not([inert])")).to_have_count(1)
            place = {"across": across, "in_line": in_line, "line": True, "after": True}
            assert page.evaluate(_PLACE, key) == place
    finally:
        capture.close(page)


def _scroll_to(page: Any, key: str, edge: str, from_middle: int) -> None:
    """Scroll the panel until the *edge* of *key*'s poster or tray (*edge* is "poster" or "tray":
    the poster's top, the tray's bottom) is *from_middle* pixels below the panel's middle."""
    page.evaluate(
        "([key, edge, by]) => { const main = document.querySelector('.dlp .dl-main');"
        " const box = main.getBoundingClientRect();"
        " const of = s => main.querySelector(s + '[data-row=\"' + key + '\"]').getBoundingClientRect();"
        " const at = edge === 'tray' ? of('.tr').bottom : of('.sh').top;"
        " main.scrollTop += at - (box.top + box.bottom) / 2 - by; }",
        [key, edge, from_middle],
    )
    capture.settle(page)


# Where the open title stands as its news comes in: across the panel's middle, or wholly above it,
# so that other posters are nearer the middle.
@pytest.mark.parametrize(
    ("edge", "from_middle"), [("poster", -100), ("tray", -20)], ids=["at-the-middle", "above-it"]
)
def test_what_is_open_scrolled_to_and_focused_stays_as_news_comes_in(
    browser: Any, watch_state: WatchApp, edge: str, from_middle: int
) -> None:
    rows = shelf(16)
    page, feed = _open(browser, watch_state, rows, "390")
    key = "movie-508"
    try:
        _poster(page, key).click()
        stop = _tray(page, key).get_by_role("button", name="Stop looking")
        expect(stop).to_be_visible()
        capture.settle(page)
        _scroll_to(page, key, edge, from_middle)
        stop.focus()
        stood = _tray(page, key).element_handle()
        was = _poster(page, key).bounding_box()

        feed.rows = [row(700, "Paper Kite"), *rows]
        _read(page)
        expect(_poster(page, "movie-700")).to_have_count(1, timeout=_READ)
        page.wait_for_function(
            "() => !document.querySelector('.dlp [data-in]')?.getAnimations()[0]"
        )
        capture.settle(page)

        now = _poster(page, key).bounding_box()
        assert now["y"] == pytest.approx(was["y"], abs=2)
        assert stood.evaluate("n => n.isConnected")
        expect(stop).to_be_focused()

        started = {**rows[7], "state": "downloading", "percent": 5, "left": 720, "press": "stop"}
        feed.rows = [row(700, "Paper Kite"), *rows[:7], started, *rows[8:]]
        _read(page)
        come = page.locator(f'.dlp [data-key="come"] > .tr[data-row="{key}"]')
        expect(come).to_be_visible(timeout=_READ)
        capture.settle(page)

        expect(_poster(page, key)).to_be_in_viewport()
        stop = come.get_by_role("button", name="Stop", exact=True)
        expect(stop).to_be_focused()
        expect(stop).to_be_in_viewport(ratio=_WHOLE)
    finally:
        capture.close(page)


# The poster at the panel's middle, the first of its line.
_MIDDLE = """() => {
  const box = document.querySelector('.dlp .dl-main').getBoundingClientRect();
  const middle = (box.top + box.bottom) / 2;
  const far = n => {
    const r = n.getBoundingClientRect();
    return Math.max(0, r.top - middle, middle - r.bottom);
  };
  return [...document.querySelectorAll('.dlp .sh')].sort((a, b) => far(a) - far(b))[0].dataset.row;
}"""


@pytest.mark.parametrize("edge", ["top", "foot"])
def test_an_open_title_nearly_out_of_sight_does_not_take_the_page_with_it(
    browser: Any, watch_state: WatchApp, edge: str
) -> None:
    rows = shelf(30)
    page, feed = _open(browser, watch_state, rows, "390")
    key = "movie-514"
    try:
        _poster(page, key).click()
        expect(_tray(page, key)).to_be_visible()
        capture.settle(page)
        half = page.locator(".dlp .dl-main").bounding_box()["height"] / 2
        # A little of its tray left at the panel's top, or of its poster at the foot.
        if edge == "top":
            _scroll_to(page, key, "tray", round(20 - half))
        else:
            _scroll_to(page, key, "poster", round(half - 40))
        read = page.evaluate(_MIDDLE)
        was = _poster(page, read).bounding_box()

        started = {**rows[13], "state": "downloading", "percent": 5, "left": 720, "press": "stop"}
        feed.rows = [*rows[:13], started, *rows[14:]]
        _read(page)
        come = page.locator(f'.dlp [data-key="come"] > .tr[data-row="{key}"]')
        expect(come).to_have_count(1, timeout=_READ)
        capture.settle(page)

        assert _poster(page, read).bounding_box()["y"] == pytest.approx(was["y"], abs=2)
    finally:
        capture.close(page)


def test_a_double_tap_on_a_later_line_presses_nothing_in_the_tray_it_brings(
    browser: Any, watch_state: WatchApp
) -> None:
    rows = shelf(18, copies=False, look=False)
    page, _ = _open(browser, watch_state, rows, "390", still=True)
    asked = _posts(page, {"stop": (200, {"ok": True, "all": False, "again": []})})
    first, later = "movie-501", "movie-507"
    try:
        _poster(page, first).tap()
        expect(_tray(page, first)).to_be_visible()
        capture.settle(page)
        _scroll_to(page, later, "poster", -150)
        box = _poster(page, later).bounding_box()
        where = (box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.75)
        # From here the page's time passes only as the test moves it on, however slow the machine.
        page.clock.pause_at(page.evaluate("() => Date.now() / 1000 + 1"))

        page.touchscreen.tap(*where)
        expect(_tray(page, later)).to_have_count(1)
        under = "([x, y]) => !!document.elementFromPoint(x, y).closest('.tr__act')"
        assert page.evaluate(under, where), "no button came under the finger"
        page.clock.run_for(290)
        page.touchscreen.tap(*where)
        page.clock.run_for(1000)

        expect(_tray(page, later)).to_have_count(1)
        assert page.url == f"{watch_state.url}/"
        assert asked == []
        assert len(_keys(page)) == 18
    finally:
        capture.close(page)


def test_a_viewer_is_offered_no_copies_and_can_take_back_their_own_request(
    browser: Any, watch_state: WatchApp
) -> None:
    mine = looking(501, "Amber Harbour", press="forget")
    page, feed = _open(browser, watch_state, [mine, looking(502, "Salt Lamp")], who="bob")
    asked = _posts(page, {"movie-501/forget": (200, {"ok": True, "all": False, "again": [{}]})})
    try:
        expect(page.locator(".dlp .dl-head > span")).to_have_text(["Not found yet"])
        _poster(page, "movie-501").click()
        acts = _tray(page, "movie-501").locator(".tr__act")
        expect(acts).to_have_text(["Open the film", "Take back"])

        feed.rows = feed.rows[1:]
        acts.last.click()

        expect(_poster(page, "movie-501")).to_have_count(0)
        assert asked == ["movie-501/forget"]
    finally:
        capture.close(page)


# Every animation the panel starts that takes any time, of a style or a script.
_NOTE_MOTION = """() => {
  window.__moved = [];
  const note = (node, what) => node.closest && node.closest('#dlp') && window.__moved.push(what);
  const lasts = (node, kind) => getComputedStyle(node)[kind].split(',').some(d => parseFloat(d) > 0.001);
  addEventListener('transitionrun',
    e => lasts(e.target, 'transitionDuration') && note(e.target, e.propertyName), true);
  addEventListener('animationstart',
    e => lasts(e.target, 'animationDuration') && note(e.target, e.animationName), true);
  const animate = Element.prototype.animate;
  Element.prototype.animate = function () {
    note(this, 'animate ' + this.className);
    return animate.apply(this, arguments);
  };
}"""


def test_with_reduced_motion_nothing_in_the_panel_moves(
    browser: Any, watch_state: WatchApp
) -> None:
    rows = [row(601, "Salt Lamp"), _show_of_three_seasons(), looking(603, "Amber Harbour")]
    page, feed = _open(browser, watch_state, rows, still=True)
    try:
        page.evaluate(_NOTE_MOTION)
        _poster(page, "tv-601").click()
        _tray(page, "tv-601").get_by_role("button", name="Season 3").click()
        _poster(page, "movie-603").click()
        feed.rows = [{**rows[0], "state": "placing", "step": "checking"}, rows[2]]
        _read(page)
        expect(_poster(page, "movie-601").locator(".sh__step")).to_be_visible(timeout=_READ)
        expect(_poster(page, "tv-601")).to_have_count(0)
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )

        assert page.evaluate("() => window.__moved") == []
    finally:
        capture.close(page)
