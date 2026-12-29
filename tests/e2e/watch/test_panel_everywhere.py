"""The panel as a whole, in Chromium and WebKit: from a download to Disk space and back, a link in
an email sent before the pages moved, a viewer on a phone, every place at a phone's width, reduced
motion, and a message that never covers what the page holds to be saved."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.states_household import HELD
from tests.e2e.watch.test_panel_moves import _back, _go, _home, _on, _shut

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.parametrize("watch_state", ["household"], indirect=True),
]

_PLACES = [
    "settings",
    "storage",
    "storage/reclaimable",
    "storage/evicted",
    "storage/films",
    "storage/tv",
    "storage/anime",
    "storage/other",
    "downloads",
    "downloads/indexer-new",
    "downloads/order",
    "downloads/nzbget",
    "downloads/library-movie",
    "downloads/library-tv",
    "downloads/library-anime",
    "settings/libraries",
    "settings/libraries/choose",
    "settings/libraries/paths",
    "settings/libraries/not-taken",
    "settings/users",
    "history",
    "settings/ai",
    "settings/email",
    "settings/email/letter",
    "tvs",
    "tvs/pair",
    "settings/connections",
    "settings/connections/plex",
    "settings/connections/tmdb",
    "settings/connections/omdb",
    "profile",
    "profile/picture",
    "profile/notifications",
    "profile/password",
    "profile/plex",
    "profile/devices",
    "profile/audio",
    "profile/subtitles",
    "profile/subtitles/language",
    "profile/security",
    "settings/setup",
]
# A place with an id in it, found by the first link to one on the page above.
_BY_ID = {
    "settings/users": "settings/users/",
    "downloads": "downloads/indexer-",
    "settings/libraries": "settings/libraries/library-",
}
_LINKED = """(prefix) => [...document.querySelectorAll('#you .you-view.is-on a, #you .you-view.is-on [data-you-go]')]
  .map((n) => n.getAttribute('data-you-go') || (n.getAttribute('href') || '').replace(/^\\/\\?you=/, ''))
  .find((p) => p.startsWith(prefix) && /\\d/.test(p)) || null"""

# What of the panel reaches past a side of the screen, or scrolls sideways and is no row of
# pictures. What a part of a page clips to itself is not on the screen to be wider than it.
_TOO_WIDE = """() => {
  const panel = document.querySelector('#you .you__panel');
  const page = '.you__views, .you-view, .stx, .stx__body';
  const sideways = (n) => /auto|scroll/.test(getComputedStyle(n).overflowX) && n.scrollWidth > n.clientWidth + 1;
  const row = (n) => !n.matches(page) && !!n.querySelector('img, .gl-poster, .sh__art');
  const inside = (r) => r.left >= -0.5 && r.right <= innerWidth + 0.5;
  const clipped = (n) => {
    for (let a = n.parentElement; a && !a.matches(page); a = a.parentElement) {
      if (getComputedStyle(a).overflowX !== 'visible' && inside(a.getBoundingClientRect())) {
        return !sideways(a) || row(a);
      }
    }
    return false;
  };
  const out = [];
  if (document.documentElement.scrollWidth > innerWidth) out.push('the document');
  for (const n of panel.querySelectorAll('*')) {
    if (n.closest('.you-view:not(.is-on)') || !n.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    const r = n.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) continue;
    const name = n.tagName + '.' + n.getAttribute('class');
    if (sideways(n) && !row(n)) out.push(name + ' scrolls sideways');
    if (!inside(r) && !clipped(n)) out.push(name + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
  }
  return out;
}"""
_ARRIVED = """(path) => location.pathname === '/' + path &&
  !document.getElementById('you')?.classList.contains('is-loading') &&
  !!document.querySelector('#you .you-view.is-on')"""
_REFUSED = """window.__refused = [];
  document.addEventListener('securitypolicyviolation', (e) => {
    window.__refused.push(e.violatedDirective + ' ' + e.blockedURI + ' ' + e.sourceFile + ':' + e.lineNumber);
  });"""
_SAVE_AND_MESSAGE = """() => {
  const save = document.querySelector('#you [data-dk="save"]');
  const undo = document.querySelector('.ui-toast__action');
  const a = save.getBoundingClientRect();
  const b = undo.closest('.ui-toast').getBoundingClientRect();
  const pressable = (n) => {
    const r = n.getBoundingClientRect();
    return n.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
  };
  return {
    covered: a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom,
    save: pressable(save),
    undo: pressable(undo),
  };
}"""


@contextlib.contextmanager
def _opened(
    browser: Any,
    app: WatchApp,
    who: str | None = "amy",
    viewport: str = "1280",
    reduced: bool = False,
) -> Iterator[Any]:
    context = capture.new_context(
        browser,
        app.url,
        viewport=viewport,
        token=app.token(who) if who else None,
        reduced=reduced,
    )
    errors: list[str] = []
    try:
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        yield page
        assert errors == []
    finally:
        capture.close(page)


def _held_title(page: Any) -> Any:
    """The poster of the title waiting for room, opened."""
    poster = page.locator(f'#you .you-view.is-on button[title="{HELD}"]')
    poster.wait_for()
    if poster.get_attribute("aria-expanded") != "true":
        poster.click()
    expect(poster).to_have_attribute("aria-expanded", "true")
    return poster


def test_a_download_waiting_for_room_leads_to_disk_space_and_back_to_it_still_open(
    browser: Any, watch_state: WatchApp
) -> None:
    with _opened(browser, watch_state) as page:
        _home(page, watch_state)
        page.locator(".dl-chip").click()
        _on(page, "downloads", "Downloads", "Settings")
        poster = _held_title(page)
        page.get_by_role("link", name=re.compile("Make room in Disk space")).click()
        _on(page, "storage", "Disk space", "Downloads")

        _back(page)
        _on(page, "downloads", "Downloads", "Settings")
        expect(poster).to_have_attribute("aria-expanded", "true")
        _back(page)
        _on(page, "settings", "Settings", None)
        page.keyboard.press("Escape")
        _shut(page)


def test_a_link_in_an_old_email_signs_in_and_stands_on_the_page_that_holds_it_now(
    browser: Any, watch_state: WatchApp
) -> None:
    sent = "/login?next=" + quote("/?you=settings/downloading/nzbget", safe="")
    with _opened(browser, watch_state, who=None) as page:
        page.goto(watch_state.url + sent)
        page.locator("#username").fill("amy")
        page.locator("#password").fill(watch_state.people["amy"]["password"])
        page.locator(".login-btn").click()
        page.wait_for_selector("#you", state="attached")
        _on(page, "downloads/nzbget", "NZBGet", "Downloads")


def test_a_viewer_on_a_phone_has_four_tiles_takes_back_a_film_and_gets_no_disk_space(
    browser: Any, watch_state: WatchApp
) -> None:
    with _opened(browser, watch_state, who="bob", viewport="390") as page:
        _home(page, watch_state)
        page.locator(".profile-btn").tap()
        _on(page, "profile", "Profile", "You")
        _back(page)
        _on(page, "settings", "You", None)
        tiles = page.locator("#you .you-view.is-on [data-tile]")
        expect(tiles).to_have_count(4)
        assert sorted(tiles.evaluate_all("(all) => all.map((n) => n.dataset.tile)")) == [
            "activity",
            "downloads",
            "profile",
            "tvs",
        ]

        page.locator('#you [data-tile="downloads"]').tap()
        _on(page, "downloads", "Downloads", "You")
        poster = _held_title(page)
        page.get_by_role("button", name="Take back").click()
        expect(poster).to_have_count(0)
        strip = watch_state.get_json("/api/downloads/strip", who="bob")
        assert HELD not in [item["title"] for item in strip["items"] if item["mine"]]

        page.goto(f"{watch_state.url}/storage")
        _shut(page)


def test_every_place_fits_a_phone_and_draws_no_style_its_policy_refuses(
    browser: Any, watch_state: WatchApp
) -> None:
    with _opened(browser, watch_state, viewport="390", reduced=True) as page:
        page.context.add_init_script(_REFUSED)
        _home(page, watch_state)
        places = list(_PLACES)
        wrong: dict[str, list[str]] = {}
        for place in places:  # grows as places with an id are found
            pairing = place == "tvs/pair"
            if pairing:  # its address is the TVs page with the dialog open
                page.goto(f"{watch_state.url}/{place}")
                dialog = page.get_by_role("dialog", name="Pair a TV")
                dialog.wait_for()
            else:
                _go(page, place)
            page.wait_for_function(_ARRIVED, arg="tvs" if pairing else place)
            capture.settle(page)
            found = page.evaluate(_TOO_WIDE) + page.evaluate("() => window.__refused.splice(0)")
            if pairing:
                box = dialog.bounding_box()
                if box["x"] < 0 or box["x"] + box["width"] > page.viewport_size["width"]:
                    found.append("the dialog")
                page.keyboard.press("Escape")
                dialog.wait_for(state="detached")
                # The dialog's own entry of the history goes with it, a moment later.
                page.wait_for_function("() => !(history.state && history.state.mmBack)")
            if found:
                wrong[place] = found[:8]
            if place in _BY_ID and (linked := page.evaluate(_LINKED, _BY_ID[place])):
                places.append(linked)
        assert wrong == {}


@pytest.mark.frames
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_pages_and_tiles_move_unless_less_motion_is_asked_for(
    browser: Any, watch_state: WatchApp, frames: Path, reduced: bool
) -> None:
    with _opened(browser, watch_state, reduced=reduced) as page:
        _home(page, watch_state)
        _go(page, "settings")
        _on(page, "settings", "Settings", None)
        capture.settle(page)
        moved: set[str] = set()
        for name, pressed in (
            ("to-a-page", '#you [data-tile="disk"]'),
            ("to-the-tiles", "#you .you__back"),
        ):
            taken = capture.step_frames(
                page,
                lambda: page.click(pressed),  # noqa: B023 - called within this turn
                frames,
                name=name,
                state="household",
                viewport="1280",
                reduced=reduced,
                frames=2,
            )
            moved |= taken.properties & capture.MOVING
            capture.settle(page)
        assert bool(moved) is not reduced, moved


@pytest.mark.parametrize("size", [(1024, 700), (1280, 720)], ids=["narrow", "short"])
def test_a_message_with_undo_covers_neither_the_save_a_page_holds_nor_is_covered(
    browser: Any, watch_state: WatchApp, size: tuple[int, int]
) -> None:
    with _opened(browser, watch_state) as page:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        _home(page, watch_state)
        _go(page, "storage")
        _on(page, "storage", "Disk space", "Settings")
        keep = page.locator('#you [data-dk="field"]')
        expect(keep).not_to_have_value("")
        keep.fill(str(int(keep.input_value()) + 50))
        save = page.locator('#you [data-dk="save"]')
        expect(save).to_be_visible()

        # A lower limit a day is saved as it is changed, and said with Undo.
        page.locator('#you [data-dk="more"]').click()
        limit = page.get_by_label("Most per disk each day, in GB")
        limit.fill(str(int(limit.input_value()) - 10))
        limit.press("Enter")
        sheet = page.get_by_role("dialog", name="Confirm it’s you")
        sheet.get_by_label("Your password").fill(watch_state.people["amy"]["password"])
        sheet.get_by_role("button", name="Confirm").click()
        expect(page.locator(".ui-toast__action")).to_be_visible()
        save.scroll_into_view_if_needed()
        page.wait_for_function(
            "() => !document.querySelector('.ui-toast').getAnimations()"
            ".some((a) => a.playState === 'running')"
        )
        assert page.evaluate(_SAVE_AND_MESSAGE) == {"covered": False, "save": True, "undo": True}
