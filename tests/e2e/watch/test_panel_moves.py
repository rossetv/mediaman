"""Moving about the panel over Watch with a real browser's history, in Chromium and WebKit: each way
in, Back, Escape, the browser's own back and forward, a reload and Close; and nothing changing
anything while mediaman does not answer."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# The panel open on a place and slid all the way in, as its buttons move from under a press until
# then: its address, its name, what Back says (null where there is none) and the view drawn.
_ON = """([path, title, back, view]) => {
  const you = document.getElementById('you');
  if (!you) return false; // between two documents
  const button = you.querySelector('.you__back');
  const shown = you.querySelector('.you-view.is-on');
  return location.pathname === path && you.classList.contains('is-open') &&
    document.documentElement.classList.contains('has-you') &&
    you.querySelector('.you__title').textContent === title &&
    (button.classList.contains('is-off') ? null : button.textContent.trim()) === back &&
    !!shown && shown.getAttribute('data-view') === view &&
    !you.querySelector('.you__panel').getAnimations().length;
}"""
# What the page shows instead, for a failure to say.
_STANDS = """() => {
  const you = document.getElementById('you');
  return you && [location.pathname, you.className, you.querySelector('.you__title').textContent,
    you.querySelector('.you__back').textContent.trim(), you.querySelector('.you__back').className,
    (you.querySelector('.you-view.is-on') || you).getAttribute('data-view'),
    you.querySelector('.you__panel').getAnimations().length];
}"""
_SHUT = """(path) => location.pathname === path && !!document.getElementById('you')?.hidden &&
  !document.documentElement.classList.contains('has-you')"""


def _on(page: Any, place: str, title: str, back: str | None, view: str | None = None) -> None:
    try:
        page.wait_for_function(_ON, arg=[f"/{place}", title, back, view or place])
    except PlaywrightTimeoutError:
        raise AssertionError(f"not on {place}: {page.url} {page.evaluate(_STANDS)}") from None


def _shut(page: Any, path: str = "/") -> None:
    page.wait_for_function(_SHUT, arg=path)


def _go(page: Any, place: str) -> None:
    """A step a page of the panel takes: what its rows and tiles do."""
    page.evaluate("(to) => MM.you.go(to)", place)


def _back(page: Any) -> None:
    page.locator(".you__back").click()


def _close(page: Any) -> None:
    page.locator(".you__close").click()


@contextlib.contextmanager
def _page(browser: Any, app: WatchApp, **options: Any) -> Iterator[Any]:
    options.setdefault("token", app.token("amy"))
    context = capture.new_context(browser, app.url, viewport="1280", **options)
    errors: list[str] = []
    try:
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        yield page
        assert errors == []
    finally:
        context.close()


def _home(page: Any, app: WatchApp) -> None:
    page.goto(f"{app.url}/")
    page.wait_for_function("() => window.MM && MM.you && MM.parts")
    capture.settle(page)


def test_opened_from_the_top_bar_it_leads_up_to_the_tiles_and_home(
    browser: Any, watch_state: WatchApp
) -> None:
    with _page(browser, watch_state) as page:
        _home(page, watch_state)
        page.locator(".space-meter").click()
        _on(page, "storage", "Disk space", "Settings")
        _back(page)
        _on(page, "settings", "Settings", None)
        page.keyboard.press("Escape")
        _shut(page)

        page.locator(".profile-btn").click()
        _on(page, "profile", "Profile", "Settings")
        page.keyboard.press("Escape")
        _on(page, "settings", "Settings", None)
        _close(page)
        _shut(page)

        page.locator(".space-meter").click()
        _on(page, "storage", "Disk space", "Settings")
        page.go_back()
        _shut(page)
        page.go_forward()
        _on(page, "storage", "Disk space", "Settings")
        _close(page)
        _shut(page)


def test_back_is_the_page_come_from_and_the_browser_s_own_back_and_forward_keep_step(
    browser: Any, watch_state: WatchApp
) -> None:
    with _page(browser, watch_state) as page:
        _home(page, watch_state)
        _go(page, "downloads")
        _on(page, "downloads", "Downloads", "Settings")
        _go(page, "storage")
        _on(page, "storage", "Disk space", "Downloads")

        _back(page)
        _on(page, "downloads", "Downloads", "Settings")
        page.go_forward()
        _on(page, "storage", "Disk space", "Downloads")
        page.keyboard.press("Escape")
        _on(page, "downloads", "Downloads", "Settings")

        _go(page, "history")
        _on(page, "history", "Activity", "Downloads")
        page.go_back()
        _on(page, "downloads", "Downloads", "Settings")
        page.go_forward()
        _on(page, "history", "Activity", "Downloads")
        _close(page)
        _shut(page)


def test_opened_by_its_address_back_climbs_to_the_tiles_and_the_browser_s_back_leaves(
    browser: Any, watch_state: WatchApp
) -> None:
    with _page(browser, watch_state) as page:
        page.goto(f"{watch_state.url}/storage/evicted")
        _on(page, "storage/evicted", "Evicted", "Disk space")
        _back(page)
        _on(page, "storage", "Disk space", "Settings")
        page.keyboard.press("Escape")
        _on(page, "settings", "Settings", None)
        _back_is_gone = page.locator(".you__back").evaluate("(b) => b.inert")
        assert _back_is_gone
        page.keyboard.press("Escape")
        _shut(page)

        page.goto(f"{watch_state.url}/downloads")
        _on(page, "downloads", "Downloads", "Settings")
        page.go_back()
        _shut(page)
        page.go_forward()
        _on(page, "downloads", "Downloads", "Settings")
        _close(page)
        _shut(page)


def test_a_reload_two_pages_deep_keeps_back_s_name_and_where_it_goes(
    browser: Any, watch_state: WatchApp
) -> None:
    with _page(browser, watch_state) as page:
        _home(page, watch_state)
        _go(page, "downloads")
        _on(page, "downloads", "Downloads", "Settings")
        _go(page, "storage")
        _on(page, "storage", "Disk space", "Downloads")
        _go(page, "storage/evicted")
        _on(page, "storage/evicted", "Evicted", "Disk space")

        page.reload()
        _on(page, "storage/evicted", "Evicted", "Disk space")
        _back(page)
        _on(page, "storage", "Disk space", "Downloads")
        page.reload()
        _on(page, "storage", "Disk space", "Downloads")
        page.go_back()
        _on(page, "downloads", "Downloads", "Settings")
        page.go_forward()
        _on(page, "storage", "Disk space", "Downloads")
        page.go_forward()
        _on(page, "storage/evicted", "Evicted", "Disk space")
        _close(page)
        _shut(page)


@pytest.mark.parametrize(
    ("old", "place", "title", "back"),
    [
        ("/settings#setg-cleanup", "storage", "Disk space", "Settings"),
        ("/settings/overview/email", "settings/setup/email", "Finish setting up", "Settings"),
    ],
    ids=["a hash", "a path"],
)
def test_an_old_address_opens_its_new_page_after_signing_in(
    browser: Any, watch_state: WatchApp, old: str, place: str, title: str, back: str
) -> None:
    view = "settings/setup/*" if place.endswith("email") else place
    with _page(browser, watch_state, token=None) as page:
        page.goto(watch_state.url + old)
        page.locator("#username").fill("amy")
        page.locator("#password").fill(watch_state.people["amy"]["password"])
        page.locator(".login-btn").click()
        _on(page, place, title, back, view)
        _back(page)
        _on(page, "settings", "Settings", None)
        _close(page)
        _shut(page)


@pytest.mark.parametrize("watch_state", ["files_titles"], indirect=True)
def test_opened_from_a_title_s_page_every_way_back_leads_to_the_title(
    browser: Any, watch_state: WatchApp
) -> None:
    at = "/movie/copper-lane-2021-1021"
    row = ".adm-card [data-k='quality']"
    with _page(browser, watch_state, clock=False) as page:
        page.goto(watch_state.url + at)

        def open_it() -> None:
            page.locator(row).click()
            _on(
                page,
                "settings/libraries/title-movie-5021",
                "Copper Lane",
                "Copper Lane",
                "settings/libraries/*",
            )

        def back_on_the_title() -> None:
            _shut(page, at)
            page.wait_for_selector(row, state="visible")

        for leave in (
            lambda: _back(page),
            lambda: page.keyboard.press("Escape"),
            lambda: page.go_back(),
            lambda: _close(page),
        ):
            open_it()
            leave()
            back_on_the_title()

        open_it()
        page.reload()
        _on(
            page,
            "settings/libraries/title-movie-5021",
            "Copper Lane",
            "Copper Lane",
            "settings/libraries/*",
        )
        _back(page)
        back_on_the_title()


# The page's reads of the API not yet answered and taken.
_COUNT_READS = """(() => {
  const real = window.fetch;
  window.reading = 0;
  window.fetch = (...args) => {
    if (!String(args[0]).startsWith('/api/')) return real(...args); // a pane says nothing of it
    window.reading += 1;
    const over = () => { window.reading -= 1; };
    return real(...args).then((answer) => {
      const json = answer.json.bind(answer);
      answer.json = () => json().finally(over);
      return answer;
    }, (error) => { over(); throw error; });
  };
})()"""


def test_while_mediaman_does_not_answer_nothing_in_the_page_changes_anything(
    browser: Any, watch_state: WatchApp
) -> None:
    with _page(browser, watch_state) as page:
        page.add_init_script(_COUNT_READS)
        _home(page, watch_state)
        _go(page, "storage")
        _on(page, "storage", "Disk space", "Settings")
        # A button of its own stands for what a page draws, on top where a click reaches it.
        page.locator('.you-view.is-on [data-dk="body"]').wait_for()
        page.evaluate("""() => {
          window.sent = [];
          window.draw = (name) => {
            const b = document.createElement('button');
            b.id = name;
            b.textContent = name;
            b.setAttribute('data-changes', '');
            b.addEventListener('click', () => sent.push(name));
            document.querySelector('.you-view.is-on [data-dk="body"]').prepend(b);
          };
          draw('before');
          document.addEventListener('mm:you-shown', (e) => { if (e.detail.again) sent.push('read again'); });
        }""")

        # An answer on its way would say mediaman is there, however late it came.
        page.wait_for_function("() => window.reading === 0")
        page.context.set_offline(True)
        page.evaluate("() => MM.reach.failed()")
        page.clock.run_for(4000)
        # Said in the same breath as mediaman is found away, so none of its time passes before.
        page.evaluate("""() => {
          MM.parts.say('Saved', { undo: () => sent.push('undo') });
          MM.reach.failed();
        }""")
        line = page.locator(".st-note--line")
        line.wait_for()
        assert "Everything here is as it was at " in line.inner_text()

        page.evaluate("() => draw('during')")
        page.wait_for_selector("#during[aria-disabled='true']")
        page.evaluate("() => { MM.parts.confirm({ title: 'Delete?', ok: 'Delete' }); }")
        yes = page.locator(".ui-confirm-actions button").last
        page.wait_for_selector(".ui-confirm-actions button[data-changes][aria-disabled='true']")
        capture.wait_for_keyboard(page.locator(".ui-confirm-overlay"))
        yes.press("Enter")
        yes.click(force=True)
        assert page.locator(".ui-confirm-overlay:not(.is-leaving)").count() == 1
        page.locator(".ui-confirm-actions button").first.click()
        page.wait_for_selector(".ui-confirm-overlay", state="detached")
        for name in ("#before", "#during"):
            page.locator(name).press("Enter")
            page.locator(name).press("Space")
            page.locator(name).click(force=True)
        page.locator(".ui-toast__action").click(force=True)
        page.locator(".you__title").focus()
        page.keyboard.press("Control+z")
        assert page.evaluate("() => sent") == []
        # Its Undo waits out a long silence, with no pointer or focus on it to hold it there.
        page.mouse.move(0, 0)
        page.clock.run_for(30_000)

        page.context.set_offline(False)
        page.clock.run_for(1000)
        line.wait_for(state="detached")
        assert page.locator("[data-offline]").count() == 0
        page.locator(".ui-toast__action").click()
        page.locator("#before").click()
        page.locator("#during").press("Enter")
        assert page.evaluate("() => sent") == ["read again", "undo", "before", "during"]


# When watch/you.js hides the shut panel, from the slide's start.
_HIDE_MS = 260
# How far the panel stands from its open place as it shuts, read at set times of its slide: a busy
# machine may draw no frame on the way. As the slide's own time runs out WebKit can draw the panel
# back in its place for a frame, so that has to come long after it is hidden.
_SHUTTING = f"""() => new Promise(done => {{
  const you = document.getElementById('you'), panel = you.querySelector('.you__panel');
  const stands = () => {{
    const at = new DOMMatrix(getComputedStyle(panel).transform);
    return Math.round(at.m41 + at.m42);
  }};
  new MutationObserver((_, seen) => {{
    if (you.classList.contains('is-open')) return;
    seen.disconnect();
    stands();
    const slide = panel.getAnimations().find((a) => a.transitionProperty === 'transform');
    const lasts = slide.effect.getComputedTiming().endTime, read = [];
    slide.pause();
    for (let ms = 0; ms <= {_HIDE_MS}; ms += 20) {{ slide.currentTime = ms; read.push(stands()); }}
    slide.cancel();
    done({{ read, lasts, out: stands() }});
  }}).observe(you, {{ attributeFilter: ['class'] }});
  you.querySelector('.you__close').click();
}})"""


@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_the_shut_panel_rests_out_of_its_place_until_it_is_hidden(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    try:
        page = context.new_page()
        _home(page, watch_state)
        _go(page, "profile")
        page.wait_for_selector(".you.is-open .you-view.is-on")
        capture.settle(page)
        shut = page.evaluate(_SHUTTING)
        read = shut["read"]
        assert read[0] == 0 and read == sorted(read)
        # Out as far as it goes by then, in a slide that runs on well after that.
        assert read[-1] == shut["out"] > 0
        assert shut["lasts"] >= 2 * _HIDE_MS
    finally:
        context.close()
