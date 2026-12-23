"""A show's page whose season has thousands of episodes, in Chromium and WebKit: it opens and
answers at once, the rest of its rows come as they are needed, and the keyboard reaches them."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

HUGE = 9999
# The longest the page may go without answering, in ms; drawing every row at once took seconds.
STALL_MS = 1000
# Opening the title, from the page's first script on: WebKit on a shared CI runner goes over a
# second without answering there (up to two), where Chromium keeps under one; drawing every row
# took far longer still.
OPEN_STALL_MS = 5000

# From the page's first script on, the longest gap between two ticks of a 10 ms timer: how long
# the page went without answering.
_HEARTBEAT = """(() => {
  window.__stall = 0;
  let last = performance.now();
  setInterval(() => {
    const now = performance.now();
    window.__stall = Math.max(window.__stall, now - last);
    last = now;
  }, 10);
})();"""

_ROWS = "() => document.querySelectorAll('.ttl .watch-eprow').length"
# How far down the season its rows are drawn.
_DRAWN = (
    "() => Number([...document.querySelectorAll('.ttl .watch-eprow')].pop()"
    ".getAttribute('aria-posinset'))"
)


def _row(n: int) -> str:
    """The episode row *n* of the season, counted from 1."""
    return f".ttl .watch-eprow[aria-posinset='{n}']"


def _focus(page: Any, selector: str) -> None:
    """Give the focus to *selector*, leaving the list where it stands: WebKit brings a focused
    control into view a turn later, and that late move would undo a scroll made in between."""
    page.locator(selector).evaluate("(n) => n.focus({ preventScroll: true })")


def _open_show(
    browser: Any,
    app: WatchApp,
    n: int,
    viewport: str = "1280",
    long: bool = False,
    show: str = "/show/",
) -> Any:
    """The page of the first show whose address starts *show*, each of whose seasons is told to
    have *n* episodes, marked as the page asks; *long*: each with words long enough for its More
    button to show."""
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    context.add_init_script(_HEARTBEAT)
    page = context.new_page()
    marked: set[str] = set()

    def swell(route: Any) -> None:
        answer = route.fetch()
        data = json.loads(answer.text())
        if not isinstance(data, dict) or not data.get("episodes"):
            route.fulfill(response=answer)
            return
        one = data["episodes"][0]
        data["episodes"] = [
            {
                **one,
                "number": i,
                "title": f"Episode {i}",
                "key": f"{one['key']}{i:05d}",
                "href": f"{one['href']}?n={i}",
                "watched": f"{one['key']}{i:05d}" in marked,
                "state": None,
                **({"summary": f"Episode {i}, told at length. " * 12} if long else {}),
            }
            for i in range(1, n + 1)
        ]
        route.fulfill(response=answer, body=json.dumps(data))

    def mark(route: Any) -> None:
        key = route.request.url.rsplit("/", 1)[1].split("?")[0]
        watched = route.request.method == "POST"
        (marked.add if watched else marked.discard)(key)
        route.fulfill(json={"ok": True, "changed": True, "watched": watched})

    page.route("**/api/watch/title/**", swell)
    page.route("**/api/watch/watched/episode/*", mark)
    page.goto(f"{app.url}/")
    href = page.locator(f'a[href^="{show}"]').first.get_attribute("href")
    page.goto(f"{app.url}{href}")
    page.wait_for_selector(".ttl .watch-eprow", timeout=60000)
    # An admin's facts are asked for once the title has come, and what stands below glides when
    # they take their placeholder's place: a reading of the rows taken then sees that glide.
    page.wait_for_function(
        "() => !document.querySelector('.ttl-facts[aria-busy=\"true\"]')", timeout=10000
    )
    return page


# The list as it stands, for a draw that never came: its place, its first and last rows and how
# far they stand from the screen, whether it waits or has gone, and how many frames the page
# drew in half a second.
_LIST_STATE = """async () => {
  const ttl = document.querySelector('.ttl');
  const ol = ttl.querySelector('.watch-episodes');
  const view = ttl.getBoundingClientRect();
  const at = (li) => li.getAttribute('aria-posinset');
  let frames = 0;
  const from = performance.now();
  await new Promise((done) => {
    const tick = () => { frames += 1; if (performance.now() - from > 500) done(); else requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
  });
  return { lists: ttl.querySelectorAll('.watch-episodes').length, gone: !!ol.closest('.is-gone'),
    inert: ol.inert, scrollTop: ttl.scrollTop, scrollHeight: ttl.scrollHeight, pad: ol.style.paddingTop,
    rows: ol.children.length, first: at(ol.firstElementChild), last: at(ol.lastElementChild),
    firstAbove: view.top - ol.firstElementChild.getBoundingClientRect().top,
    lastBelow: ol.lastElementChild.getBoundingClientRect().bottom - view.bottom,
    focus: document.activeElement.className, frames, visibility: document.visibilityState };
}"""


def _draw_rows(page: Any, at_least: int) -> None:
    """Scroll down the list until its rows are drawn as far as row *at_least*."""
    while (drawn := page.evaluate(_DRAWN)) < at_least:
        page.evaluate(
            "() => document.querySelector('.ttl .watch-episodes').lastElementChild"
            ".scrollIntoView({ block: 'end' })"
        )
        try:
            page.wait_for_function(f"() => ({_DRAWN})() > {drawn}", timeout=10000)
        except PlaywrightTimeoutError as e:
            raise AssertionError(f"no rows drawn past {drawn}: {page.evaluate(_LIST_STATE)}") from e


# Counts the episode rows put on the page from now on, and starts the stall afresh.
_COUNT_ROWS_ADDED = """() => {
  window.__added = 0;
  window.__stall = 0;
  new MutationObserver((all) => all.forEach((m) => m.addedNodes.forEach((n) => {
    if (n.nodeType !== 1) return;
    window.__added += n.matches('.watch-eprow') + n.querySelectorAll('.watch-eprow').length;
  }))).observe(document.querySelector('.ttl'), { childList: true, subtree: true });
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_season_of_thousands_of_episodes_opens_without_a_long_stall(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, HUGE)
    page.wait_for_timeout(1500)
    stall = page.evaluate("() => window.__stall")
    rows = page.evaluate(_ROWS)
    page.context.close()
    assert stall < OPEN_STALL_MS
    assert rows < HUGE


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_scrolling_to_the_last_row_drawn_brings_more_and_leaves_the_rows_on_screen_still(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, HUGE, viewport="390")
    capture.settle(page)
    first = page.evaluate(_ROWS)
    seen = page.evaluate(
        """() => {
          const ttl = document.querySelector('.ttl');
          const last = [...ttl.querySelectorAll('.watch-eprow')].pop();
          ttl.scrollTop += last.getBoundingClientRect().bottom - ttl.clientHeight;
          return [ttl.scrollTop, last.getBoundingClientRect().top];
        }"""
    )
    page.wait_for_function(f"() => ({_ROWS})() > {first}", timeout=10000)
    now = page.evaluate(
        """n => {
          const ttl = document.querySelector('.ttl');
          return [ttl.scrollTop, ttl.querySelector(`.watch-eprow[aria-posinset="${n}"]`).getBoundingClientRect().top];
        }""",
        first,
    )
    page.context.close()
    assert now == seen


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_tab_goes_on_from_the_last_row_drawn_into_the_rows_after_it(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, HUGE)
    first = page.evaluate(_ROWS)
    page.locator(".ttl .watch-eprow .watch-ep").nth(first - 1).focus()
    for _ in range(6):
        page.keyboard.press("Tab")
    at = page.evaluate(
        """() => {
          const row = document.activeElement.closest('.watch-eprow');
          return row && [row.getAttribute('aria-posinset'), row.getAttribute('aria-setsize')];
        }"""
    )
    page.context.close()
    assert at is not None
    assert int(at[0]) > first
    assert at[1] == str(HUGE)


# The first row whose foot is below the top of the panel, and what has the focus.
_PLACE = """() => {
  const ttl = document.querySelector('.ttl');
  const top = ttl.getBoundingClientRect().top;
  const row = [...ttl.querySelectorAll('.watch-eprow')].find((li) => li.getBoundingClientRect().bottom > top + 1);
  const focus = document.activeElement.closest('.watch-eprow');
  return [row && row.querySelector('.watch-ep__title').textContent,
    focus && focus.querySelector('.watch-ep__title').textContent];
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_back_from_another_title_finds_a_huge_season_where_it_was_left(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 1000, long=True)
    capture.settle(page)
    _draw_rows(page, 500)
    _focus(page, f"{_row(392)} .watch-ep__more")
    page.evaluate(
        f"() => document.querySelector(\"{_row(392)}\").scrollIntoView({{ block: 'start' }})"
    )
    left = page.evaluate(_PLACE)
    page.evaluate("() => MMWatch.detail.open('movie-1021')")
    page.wait_for_function("() => !document.querySelector('.ttl .watch-eprow')", timeout=10000)
    with page.expect_response("**/api/watch/title/show-*"):
        page.go_back()
    page.wait_for_selector(".ttl .watch-eprow", timeout=10000)
    # Until its fade ends, a copy of the title just left stands on the page, before the show.
    capture.settle(page)
    back = page.evaluate(_PLACE)
    page.context.close()
    assert left[0] in ("Episode 392", "Episode 391")
    assert back == left


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_marking_an_episode_deep_in_a_huge_season_changes_its_row_alone_and_holds_still(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 2400)
    capture.settle(page)
    _draw_rows(page, 2000)
    row = page.locator(_row(1950))
    row.scroll_into_view_if_needed()
    mark = row.locator(".mk-ep").bounding_box()
    page.mouse.move(mark["x"] + mark["width"] / 2, mark["y"] + mark["height"] / 2)
    capture.settle(page)
    page.evaluate(_COUNT_ROWS_ADDED)
    top = row.bounding_box()["y"]
    with page.expect_response("**/api/watch/title/*/season/*"):
        page.mouse.down()
        page.mouse.up()
    page.wait_for_timeout(1000)
    added, stall = page.evaluate("() => [window.__added, window.__stall]")
    after = page.evaluate(
        """() => {
          const row = document.querySelector(".ttl .watch-eprow[aria-posinset='1950']");
          return [row.getBoundingClientRect().top, row.querySelector('.mk-ep').getAttribute('aria-pressed'),
            document.activeElement === row.querySelector('.mk-ep')];
        }"""
    )
    page.context.close()
    assert added <= 2
    assert stall < STALL_MS
    assert abs(after[0] - top) < 1
    assert after[1:] == ["true", True]


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_another_season_opens_on_its_first_rows_and_lets_the_last_one_s_go(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 1500, show="/show/little-hours")
    capture.settle(page)
    _draw_rows(page, 1300)
    pill = page.locator(".ttl .watch-pill[aria-pressed='false']").first
    pill.scroll_into_view_if_needed()
    # The rows let go of above are drawn again as the list's head comes near.
    page.wait_for_selector(_row(1), state="attached", timeout=10000)
    last = page.locator(".ttl .watch-episodes").element_handle()
    page.evaluate(_COUNT_ROWS_ADDED)
    with page.expect_response("**/api/watch/title/*/season/*"):
        pill.click()
    # Its rows on screen stay until they have faded out, however late the frames come.
    page.wait_for_function("(list) => !list.isConnected", arg=last, timeout=10000)
    added, stall, rows = page.evaluate(f"() => [window.__added, window.__stall, ({_ROWS})()]")
    page.context.close()
    assert added <= 100
    assert rows <= 100
    assert stall < STALL_MS


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_rows_scrolled_far_past_are_let_go_and_come_back_where_they_stood(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 2400)
    capture.settle(page)
    # Where the first row stands in the scrolled panel.
    at = (
        '() => document.querySelector("'
        + _row(1)
        + "\").getBoundingClientRect().top + document.querySelector('.ttl').scrollTop"
    )
    was = page.evaluate(at)
    _draw_rows(page, 2000)
    deep = page.evaluate(_ROWS)
    page.evaluate(f"() => {{ document.querySelector('.ttl').scrollTop = {was} - 200; }}")
    page.wait_for_selector(_row(1), state="attached", timeout=10000)
    page.wait_for_timeout(300)
    back = page.evaluate(at)
    rows = page.evaluate(_ROWS)
    page.context.close()
    assert deep < 400
    assert abs(back - was) < 1
    assert rows < 400


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_row_with_the_focus_far_above_is_let_go_and_has_it_again_once_back(
    browser: Any, watch_state: WatchApp
) -> None:
    focus = (
        "() => document.activeElement.closest('.watch-eprow')?.getAttribute('aria-posinset')"
        " ?? document.activeElement.className"
    )
    page = _open_show(browser, watch_state, 2400)
    capture.settle(page)
    _focus(page, f"{_row(3)} .watch-ep")
    _draw_rows(page, 400)
    away = page.evaluate(focus)
    page.evaluate("() => { document.querySelector('.ttl').scrollTop = 0; }")
    page.wait_for_selector(_row(3), state="attached", timeout=10000)
    page.wait_for_timeout(300)
    again = page.evaluate(focus)
    _draw_rows(page, 2000)
    deep = page.evaluate(_ROWS)
    page.locator(_row(1950)).scroll_into_view_if_needed()
    capture.settle(page)
    page.evaluate(_COUNT_ROWS_ADDED)
    with page.expect_response("**/api/watch/title/*/season/*"):
        page.locator(_row(1950)).locator(".mk-ep").dispatch_event("click")
    page.wait_for_timeout(1000)
    added = page.evaluate("() => window.__added")
    page.context.close()
    assert away == "watch-episodes"
    assert again == "3"
    assert deep < 300
    assert added <= 2


# Frames drawn after the panel is scrolled to *at* until one shows an episode row on screen; it
# gives up at 120, which is what a list that stays blank comes to. *late*: the page is told of
# the scroll no sooner than that, as an engine on a slow machine can tell it frames late.
_BLANK_FRAMES = """([at, late]) => new Promise((done) => {
  const ttl = document.querySelector('.ttl');
  const hush = (e) => { if (e.target === ttl) e.stopImmediatePropagation(); };
  if (late) window.addEventListener('scroll', hush, true);
  ttl.scrollTop = at;
  let frames = 0;
  const look = () => {
    const view = ttl.getBoundingClientRect();
    const seen = [...ttl.querySelectorAll('.watch-eprow')].some((li) => {
      const r = li.getBoundingClientRect();
      return r.bottom > view.top && r.top < view.bottom;
    });
    if (seen || frames > 120) {
      window.removeEventListener('scroll', hush, true);
      done(frames);
    }
    else { frames += 1; requestAnimationFrame(look); }
  };
  requestAnimationFrame(look);
})"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
@pytest.mark.parametrize("late", [False, True], ids=["told-at-once", "told-late"])
def test_a_jump_into_the_middle_of_a_huge_season_shows_its_rows_at_once(
    browser: Any, watch_state: WatchApp, late: bool
) -> None:
    page = _open_show(browser, watch_state, HUGE)
    capture.settle(page)
    _draw_rows(page, 4000)
    capture.settle(page)
    middle = page.evaluate(
        "() => { const ol = document.querySelector('.ttl .watch-episodes');"
        " return document.querySelector('.ttl').scrollTop + ol.getBoundingClientRect().top"
        " + parseFloat(ol.style.paddingTop) / 2; }"
    )
    blank = page.evaluate(_BLANK_FRAMES, [middle, late])
    at = page.evaluate(
        "() => [...document.querySelectorAll('.ttl .watch-eprow')].map((li) =>"
        " Number(li.getAttribute('aria-posinset')))[0]"
    )
    page.context.close()
    # Linux WebKit tells the page of the scroll some 5 frames late, before the page can act on it.
    assert blank <= 10
    assert 1300 < at < 2700


# Where the panel stands, and whether what has the focus is an episode row's control on screen.
_FOCUS_ON_SCREEN = """() => {
  const ttl = document.querySelector('.ttl');
  const a = document.activeElement;
  const r = a.getBoundingClientRect();
  const v = ttl.getBoundingClientRect();
  return [ttl.scrollTop, !!a.closest('.watch-eprow') && r.top >= v.top - 1 && r.bottom <= v.bottom + 1];
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
@pytest.mark.parametrize("key", ["Tab", "Shift+Tab"])
def test_tab_from_a_list_whose_focused_row_was_let_go_stays_among_the_rows_on_screen(
    browser: Any, watch_state: WatchApp, key: str
) -> None:
    page = _open_show(browser, watch_state, 2400)
    capture.settle(page)
    _focus(page, f"{_row(3)} .watch-ep")
    _draw_rows(page, 600)
    page.locator(".ttl .watch-eprow").last.scroll_into_view_if_needed()
    capture.settle(page)
    held = page.evaluate("() => document.activeElement.className")
    was = page.evaluate(_FOCUS_ON_SCREEN)[0]
    page.keyboard.press(key)
    page.wait_for_timeout(300)
    now, on_screen = page.evaluate(_FOCUS_ON_SCREEN)
    page.context.close()
    assert held == "watch-episodes"
    assert on_screen
    assert abs(now - was) < 1


# Scrolls the panel up by *step* (down if less than 0), a few frames at a time, *n* times, and gives
# the most an episode row on screen moved against the scroll as rows were drawn or let go.
_SCROLL = """async ([step, n]) => {
  const ttl = document.querySelector('.ttl');
  const ol = ttl.querySelector('.watch-episodes');
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  let most = 0;
  for (let i = 0; i < n && (step < 0 || ttl.scrollTop > 0); i++) {
    const v = ttl.getBoundingClientRect();
    const seen = [...ol.children].filter((li) => {
      const r = li.getBoundingClientRect();
      return r.top > v.top && r.bottom < v.bottom;
    });
    const row = seen[Math.floor(seen.length / 2)];
    const at = row && row.getAttribute('aria-posinset');
    const top = row && row.getBoundingClientRect().top;
    const st = ttl.scrollTop;
    ttl.scrollTop = st - step;
    const moved = ttl.scrollTop - st;
    await frame(); await frame(); await frame();
    const again = at && ol.querySelector(`[aria-posinset="${at}"]`);
    if (again) most = Math.max(most, Math.abs(again.getBoundingClientRect().top - (top - moved)));
  }
  return most;
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_fast_scroll_up_a_huge_season_keeps_the_rows_on_screen_where_they_stand(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 2400)
    capture.settle(page)
    page.evaluate(_SCROLL, [-2500, 80])
    most = page.evaluate(_SCROLL, [2500, 110])
    page.context.close()
    # Rows drawn again above the screen eased in anew, which moved those on it by 1 to 8 px.
    assert most < 0.5


# Scrolls the panel up until the first row drawn stands just under its top, then at once a screen
# and 2000 px further, as a slow engine tells of two scrolls as one; that row's place, and where
# the second scroll put it.
_TOLD_LATE = """() => {
  const ttl = document.querySelector('.ttl');
  const first = ttl.querySelector('.watch-eprow');
  ttl.scrollTop += first.getBoundingClientRect().top - ttl.getBoundingClientRect().top - 100;
  const st = ttl.scrollTop, was = first.getBoundingClientRect().top;
  ttl.scrollTop -= ttl.clientHeight + 2000;
  return [first.getAttribute('aria-posinset'), was - (ttl.scrollTop - st)];
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_rows_a_late_told_scroll_left_in_reach_are_drawn_back_and_stay_where_they_stand(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 2400)
    capture.settle(page)
    _draw_rows(page, 1000)
    capture.settle(page)
    at, put = page.evaluate(_TOLD_LATE)
    # The rows above it come.
    page.wait_for_function(
        f"() => Number(document.querySelector('.ttl .watch-eprow').getAttribute('aria-posinset')) < {at}",
        timeout=10000,
    )
    page.wait_for_timeout(300)
    now = page.evaluate(
        f'() => document.querySelector("{_row(int(at))}")?.getBoundingClientRect().top ?? null'
    )
    page.context.close()
    # Drawn afresh from the rows' height on average, it stood several px off.
    assert now is not None
    assert abs(now - put) < 0.5, (now, put)


# Scrolls the panel so that the first row wholly in it starts just under its top, behind the bar
# that stays there on a phone; that row's place, and the bar's foot.
_ROW_UNDER_BAR = """() => {
  const ttl = document.querySelector('.ttl');
  const top = () => ttl.getBoundingClientRect().top;
  const first = () => [...ttl.querySelectorAll('.watch-eprow')]
    .find((li) => li.getBoundingClientRect().top >= top());
  ttl.scrollTop += first().getBoundingClientRect().top - top() - 2;
  const li = first();
  return [li.getAttribute('aria-posinset'), li.getBoundingClientRect().top,
    document.querySelector('.ttl__bar').getBoundingClientRect().bottom];
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_tab_from_a_list_on_a_phone_skips_the_row_behind_the_bar(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open_show(browser, watch_state, 2400, viewport="390")
    capture.settle(page)
    _focus(page, f"{_row(3)} .watch-ep")
    _draw_rows(page, 600)
    page.locator(".ttl .watch-eprow").last.scroll_into_view_if_needed()
    capture.settle(page)
    held = page.evaluate("() => document.activeElement.className")
    hidden, top, bar = page.evaluate(_ROW_UNDER_BAR)
    capture.settle(page)
    page.keyboard.press("Tab")
    page.wait_for_timeout(300)
    row = page.evaluate(
        "() => { const li = document.activeElement.closest('.watch-eprow');"
        " return [li.getAttribute('aria-posinset'), li.getBoundingClientRect().top]; }"
    )
    page.context.close()
    assert held == "watch-episodes"
    assert top < bar, (top, bar)
    assert row[0] != hidden
    assert row[1] >= bar - 1, (row, bar)
