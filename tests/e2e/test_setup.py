"""First-time setup in Chromium and WebKit, against the stand-in app (tests/e2e/watch): an
install with no account goes from the code in its log to the list of what mediaman needs and
on to the app, the refusal screens show, a row stays open over a reload, and the Overview
opens the row its address names. plex.tv, Radarr, Sonarr and NZBGet are the stand-in's fakes."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import states
from tests.e2e.watch.app import WatchApp, running
from tests.e2e.watch.downloading_scenes import send_with_pane

pytestmark = pytest.mark.e2e

CODE = states.SETUP_CODE
PASSWORD = "Quiet-Engines-at-dawn-2026"
PLEX_TOKEN = "plex-tv-e2e"


def _open(browser, tmp_path, state: str) -> Iterator[tuple[WatchApp, object]]:
    with running(tmp_path, state) as app:
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        # Plex's own page opens in a new tab; this machine does not reach it.
        context.route(re.compile(r"^(?!http://127\.0\.0\.1)"), lambda route: route.abort())
        page = context.new_page()
        yield app, page
        context.close()
        assert app.escaped() == []


@pytest.fixture
def fresh(browser, tmp_path) -> Iterator[tuple[WatchApp, object]]:
    yield from _open(browser, tmp_path, "fresh")


def _press(page, selector: str) -> None:
    """Press as a person does: what has only just come takes no press, so wait until it could
    have been read.
    """
    page.wait_for_selector(selector)
    page.wait_for_timeout(450)
    page.click(selector)


def _create_account(page, app: WatchApp) -> None:
    page.goto(f"{app.url}/setup")
    # The code is sent at its eighth letter.
    page.fill(".fs-code__in", CODE)
    page.fill("#su-user", "amy")
    page.fill("#su-pass", PASSWORD)
    _press(page, "form.pwd button[type=submit]")
    page.wait_for_selector("#fs-list:not([hidden])")


def _row(page, name: str):
    return page.locator(f'[aria-controls="fs-row-{name}"]')


def test_a_fresh_install_goes_from_the_code_to_the_list_and_on_to_the_app(fresh) -> None:
    app, page = fresh
    # Nobody can sign in yet: the sign-in page sends the visitor to setup.
    page.goto(f"{app.url}/login")
    assert urlsplit(page.url).path == "/setup"

    _create_account(page, app)

    assert page.locator(".fs-item").count() == 5
    # The way on shows once there is something to watch.
    assert page.locator(".fs-end button").is_hidden()
    _press(page, "#fs-row-plex button[type=submit]")
    page.wait_for_selector("#fs-row-plex .fs-lib", timeout=20000)
    # The stand-in's Plex lists no folders, so each library is given one that is there.
    folders = []
    for i, field in enumerate(page.locator('#fs-row-plex [name^="at"]').all()):
        folders.append(app.data / f"media-{i}")
        folders[i].mkdir()
        field.fill(str(folders[i]))
    _press(page, "#fs-row-plex button[type=submit]")
    # A folder a person chose is taken as right, empty or not: the row is done with no question.
    page.locator(".fs-end button").wait_for()
    assert page.locator(".ui-confirm-overlay.is-visible").count() == 0
    _press(page, ".fs-end button")
    page.wait_for_selector(".ui-confirm-overlay.is-visible")
    # The question ignores a press made before it could be read.
    page.wait_for_timeout(400)
    with page.expect_navigation(url=f"{app.url}/"):
        page.click(".ui-confirm-card .btn--accent-soft")
    assert page.request.get(f"{app.url}/api/setup/state").json()["finished"] is True
    # Each chosen folder was marked.
    assert all((folder / ".mediaman-root").is_file() for folder in folders)
    page.goto(f"{app.url}/setup")
    assert urlsplit(page.url).path == "/"


def test_a_wrong_code_says_so_and_the_right_one_goes_on(fresh) -> None:
    app, page = fresh
    page.goto(f"{app.url}/setup")

    page.fill(".fs-code__in", "AAAAAAAA")
    page.wait_for_selector(".fs-code.is-bad")
    page.fill(".fs-code__in", CODE.lower())

    page.wait_for_selector("#su-user")


@pytest.mark.parametrize(
    ("state", "title"),
    [("fresh_closed", "Setup has closed"), ("fresh_spent", "This code no longer works")],
)
def test_a_closed_or_spent_setup_says_so_and_takes_no_code(browser, tmp_path, state, title) -> None:
    with running(tmp_path, state) as app:
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{app.url}/setup")
        page.wait_for_selector(".err-title")
        assert page.locator(".err-title").inner_text() == title
        assert page.locator(".fs-code__in").count() == 0
        # The right code is refused too, so nothing past the screen can be reached.
        answer = page.request.post(
            f"{app.url}/api/setup/code", data={"code": CODE}, headers={"Origin": app.url}
        )
        assert answer.status in (403, 409)
        context.close()


def test_signing_in_with_plex_saves_the_server_and_keeps_the_token_on_it(fresh) -> None:
    app, page = fresh
    _create_account(page, app)

    _press(page, "#fs-row-plex button[type=submit]")
    page.wait_for_selector("#fs-row-plex .fs-lib", timeout=20000)

    saved = page.request.get(f"{app.url}/api/settings").json()
    assert saved["plex_url"] == "http://plex.test:32400"
    assert PLEX_TOKEN not in page.content()
    assert PLEX_TOKEN not in page.request.get(f"{app.url}/api/settings").text()


def test_the_keyboard_goes_on_from_the_plex_row_to_the_libraries_it_read(fresh) -> None:
    app, page = fresh
    _create_account(page, app)

    page.press("#fs-row-plex button[type=submit]", "Enter")

    # The stand-in's Plex lists no folders, so the first one is asked for.
    page.wait_for_selector('#fs-row-plex [name^="at"]:focus', timeout=20000)


def test_an_open_row_stays_open_over_a_reload_and_back_shuts_it(fresh) -> None:
    app, page = fresh
    _create_account(page, app)
    _press(page, '[aria-controls="fs-row-tmdb"]')
    page.wait_for_url(f"{app.url}/setup#tmdb")

    page.reload()
    page.wait_for_selector("#fs-row-tmdb input")
    page.go_back()

    page.wait_for_selector('[aria-controls="fs-row-tmdb"][aria-expanded="false"]')
    assert urlsplit(page.url).path == "/setup"


def _overview(
    browser, tmp_path, state: str = "usual"
) -> Iterator[tuple[WatchApp, object, list[str]]]:
    """Settings' Overview, signed in, with what its scripts throw."""
    for app, page in _open(browser, tmp_path, state):
        thrown: list[str] = []
        page.on("pageerror", lambda error, thrown=thrown: thrown.append(str(error)))
        page.goto(f"{app.url}/login")
        page.fill('[name="username"]', "amy")
        page.fill('[name="password"]', app.people["amy"]["password"])
        page.press('[name="password"]', "Enter")
        page.wait_for_url(lambda url: urlsplit(url).path != "/login")
        yield app, page, thrown
        assert thrown == []


def test_a_token_pasted_during_a_check_takes_the_place_of_the_one_before(browser, tmp_path) -> None:
    opened = _open(browser, tmp_path, "usual")
    app, page = next(opened)
    # Applied to the running app: one started in it takes itself for set up long ago.
    app.state("setup_tmdb")
    held, checked, saved = [], [], []

    def check(route) -> None:
        checked.append(route.request.post_data_json["tmdb_read_token"])
        if not held:
            held.append(route)
        else:
            route.fulfill(json={"ok": True})

    def save(route) -> None:
        if route.request.method != "PUT":
            route.fallback()
            return
        saved.append(route.request.post_data_json["tmdb_read_token"])
        route.fulfill(json={"ok": True})

    page.context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    page.route("**/api/settings/test/tmdb", check)
    page.route("**/api/settings", save)
    first, second = "eyJ" + "a" * 100, "eyJ" + "b" * 100
    field = page.locator('[name="tok"]')
    said = page.locator('[data-field="tok"] .fs-help')
    for pasted in (first, second):
        held.clear(), checked.clear(), saved.clear()
        page.goto(f"{app.url}/setup")
        field.focus()
        # As a paste does, and unlike fill(), this goes in at the selection.
        page.keyboard.insert_text(first)
        expect(said).to_have_text("Checking with TMDB…")
        page.keyboard.insert_text(pasted)
        held[0].fulfill(json={"ok": True})
        expect(said).to_have_text("TMDB accepts it.")
        assert saved == [pasted]

    # Entered by leaving the field: the check does not take the focus back.
    held.append(None)
    page.goto(f"{app.url}/setup")
    field.press_sequentially("eyJ" + "c" * 45)
    page.keyboard.press("Tab")
    expect(said).to_have_text("TMDB accepts it.")
    expect(field).not_to_be_focused()
    next(opened, None)


def test_the_overview_opens_the_row_its_address_names(browser, tmp_path) -> None:
    for app, page, _ in _overview(browser, tmp_path):
        page.goto(f"{app.url}/settings/overview/email")

        page.wait_for_selector('[aria-controls="fs-row-email"][aria-expanded="true"]')
        _press(page, '#fs-row-email a[href="#intg-email"]')
        page.wait_for_url(f"{app.url}/settings/email")


def test_an_indexer_added_on_the_overview_is_told_as_working(browser, tmp_path) -> None:
    for app, page, _ in _overview(browser, tmp_path):
        # Overview has a row for an indexer only while none is connected.
        with contextlib.closing(sqlite3.connect(app.data / "mediaman.db")) as db, db:
            db.execute("DELETE FROM engine_indexers")
        page.goto(f"{app.url}/settings/overview/indexer")
        page.fill('#fs-row-indexer [name="address"]', "http://indexer.test/second")
        page.fill('#fs-row-indexer [name="key"]', "k")

        _press(page, "#fs-row-indexer button[type=submit]")

        page.wait_for_selector(".ui-toast:has-text('works')", timeout=20000)
        expect(page.locator("#fs-row-indexer")).to_have_count(0)
        expect(
            page.locator("[data-ov-setup] [data-card] .fs-item__hd:visible").first
        ).to_be_focused()


def test_a_row_mended_on_the_overview_goes_and_keeps_the_keyboard(browser, tmp_path) -> None:
    down = {"code": "nzbget_down", "level": "stop", "about": "nzbget", "text": "Away."}
    for app, page, _ in _overview(browser, tmp_path):
        mended: list[bool] = []
        fault = {**down, "kinds": [], "path": None, "id": None}
        # The server knows of the fault as the page opens: one found later moves no row.
        known = page.request.get(f"{app.url}/api/engine/downloading?known=true").json()
        send_with_pane(page, {**known, "problems": [fault]})

        def answer(route, app=app, page=page, mended=mended, fault=fault) -> None:
            data = page.request.get(f"{app.url}/api/engine/downloading").json()
            data["problems"] = [] if mended else [fault]
            route.fulfill(json=data)

        def check(route, _, mended=mended, answer=answer) -> None:
            mended.append(True)
            answer(route)

        page.route("**/api/engine/downloading", lambda route, _, answer=answer: answer(route))
        page.route("**/api/engine/downloading/check", check)
        page.goto(f"{app.url}/settings/overview/nzbget")

        _press(page, '[data-card="left"] #fs-row-nzbget [data-go="checking"]')

        expect(page.locator("#fs-row-nzbget")).to_have_count(0, timeout=20000)
        expect(
            page.locator("[data-ov-setup] [data-card] .fs-item__hd:visible").first
        ).to_be_focused()
        page.unroute_all(behavior="ignoreErrors")


def test_a_folder_fault_of_downloads_leads_to_the_plex_row(browser, tmp_path) -> None:
    for app, page, _ in _overview(browser, tmp_path):
        page.goto(f"{app.url}/settings/overview/nzbget")

        _press(page, "#fs-row-nzbget [data-plex]")

        page.wait_for_selector('[aria-controls="fs-row-plex"][aria-expanded="true"]')


def test_putting_a_row_off_and_undoing_it_keeps_the_keyboard(browser, tmp_path) -> None:
    for app, page, _ in _overview(browser, tmp_path):
        page.goto(f"{app.url}/settings/overview/address")
        hide = page.locator("#fs-row-address [data-hide]")
        hide.focus()

        page.keyboard.press("Enter")
        page.wait_for_selector(".ui-toast__action:focus")
        page.keyboard.press("Enter")

        page.wait_for_selector('[aria-controls="fs-row-address"]:focus')


def test_before_setup_is_finished_the_overview_says_one_thing(browser, tmp_path) -> None:
    for app, page, _ in _overview(browser, tmp_path):
        with contextlib.closing(sqlite3.connect(app.data / "mediaman.db")) as db, db:
            db.execute("DELETE FROM settings WHERE key = 'setup_finished'")
        page.goto(f"{app.url}/settings/overview")

        page.wait_for_selector('[data-ov-setup] [aria-controls="fs-row-plex"]')
        expect(page.locator("#ov-now .dlg-now__t")).to_have_text("Nothing is searched for yet")


# --- read with large text -----------------------------------------------------------------------

# As a style sheet would be refused by the page's rules, it is set on the element.
_LARGE = "() => { document.documentElement.style.fontSize = '212.5%'; }"
_WIDTHS = [390, 1280]
_NAMES = ["Marrow Field", "Northern Bakery", "The Unposted", "Harrow Lane", "Low Tide", "Signal"]

# The words of the titles' names that are split over lines or cut short in their line, and the
# names cut short.
_SPLIT = """() => [...document.querySelectorAll('.fs-title .watch-card__title')].flatMap((name) => {
  const split = [], texts = document.createTreeWalker(name, NodeFilter.SHOW_TEXT);
  for (let text = texts.nextNode(); text; text = texts.nextNode()) {
    for (const word of text.data.matchAll(/\\S+/g)) {
      const range = document.createRange();
      range.setStart(text, word.index);
      range.setEnd(text, word.index + word[0].length);
      const box = text.parentElement;
      if (range.getClientRects().length > 1 || box.scrollWidth > box.clientWidth + 1 && box !== name)
        split.push(word[0]);
    }
  }
  return name.scrollHeight > name.clientHeight + 1 ? split.concat(name.textContent) : split;
})"""

# How much wider the search field's own words are than the room for them, and how far into
# that room its icon reaches.
_SEARCH = """(input) => {
  const icon = input.parentNode.querySelector('.ico').getBoundingClientRect();
  const box = input.getBoundingClientRect(), style = getComputedStyle(input);
  const pen = document.createElement('canvas').getContext('2d');
  const words = getComputedStyle(input, '::placeholder');
  pen.font = `${words.fontWeight} ${words.fontSize} ${words.fontFamily}`;
  // Not clientWidth, which WebKit and Chromium do not agree on for a search field.
  const room = ['borderLeftWidth', 'paddingLeft', 'paddingRight', 'borderRightWidth']
    .reduce((left, side) => left - parseFloat(style[side]), box.width);
  return [pen.measureText(input.placeholder).width - room,
          icon.right + 4 - (box.left + input.clientLeft + parseFloat(style.paddingLeft))];
}"""

_COLUMNS = "(g) => getComputedStyle(g).gridTemplateColumns.split(' ').length"
_OVERFLOW = """() => Math.max(...[document.documentElement,
  document.querySelector('#fs-row-plex')].map((e) => e.scrollWidth - e.clientWidth))"""


def _shot(page, name: str) -> None:
    if folder := os.environ.get("MEDIAMAN_E2E_SHOTS"):
        engine = page.context.browser.browser_type.name
        page.screenshot(path=f"{folder}/{engine}-{name}.png", full_page=True)


def _part_way(browser, tmp_path, state: str, width: int) -> Iterator[tuple[WatchApp, object]]:
    for app, page in _open(browser, tmp_path, "usual"):
        # Applied to the running app: one started in it takes itself for set up long ago.
        app.state(state)
        page.set_viewport_size({"width": width, "height": 900})
        page.context.add_cookies(
            [{"name": "session_token", "value": app.token("amy"), "url": app.url}]
        )
        yield app, page


@pytest.mark.parametrize("width", _WIDTHS)
def test_the_first_title_card_splits_no_word_at_large_text(browser, tmp_path, width) -> None:
    items = [
        {"kind": "movie", "title": name, "year": 2001, "ref": f"movie-{n}", "poster_url": None}
        for n, name in enumerate(_NAMES, start=900)
    ]

    rows = {"rows": [{"id": "popular_movies", "items": items}]}

    def read(route) -> None:
        state = route.fetch().json()
        state["library"]["read"] = True
        route.fulfill(json=state)

    for app, page in _part_way(browser, tmp_path, "setup_library", width):
        page.route("**/api/setup/state", read)
        page.route("**/api/watch/discover", lambda route: route.fulfill(json=rows))
        page.goto(f"{app.url}/setup")
        expect(page.locator(".fs-title")).to_have_count(6, timeout=30000)
        assert page.eval_on_selector(".fs-titles", _COLUMNS) == 3
        _shot(page, f"title-{width}")

        page.evaluate(_LARGE)

        _shot(page, f"title-{width}-large")

        assert page.evaluate(_SPLIT) == []
        wider, under_icon = page.eval_on_selector(".fs-find .inp", _SEARCH)
        assert wider <= 0 and under_icon <= 0


_AWAY = "The library folder {} isn’t connected, so nothing is downloaded for it. Check its disk."


def _save_libraries(app: WatchApp, page) -> None:
    page.goto(f"{app.url}/setup#plex")
    page.evaluate(_LARGE)
    _press(page, "#fs-row-plex button[type=submit]")
    password = page.locator(".reauth-sheet input")
    password.or_(page.locator('[aria-controls="fs-row-plex"][aria-expanded="false"]')).or_(
        page.locator("#fs-row-plex [data-continue]")
    ).first.wait_for(timeout=20000)
    if password.is_visible():
        password.fill(app.people["amy"]["password"])
        password.press("Enter")


@pytest.mark.parametrize("width", _WIDTHS)
def test_a_folder_to_see_to_is_said_in_the_plex_row_and_over_no_form(
    browser, tmp_path, width
) -> None:
    def faulty(route) -> None:
        if route.request.method != "POST":
            route.fallback()
            return
        response = route.fetch()
        if not response.ok:
            route.fulfill(response=response)
            return
        # As the server does, of the folders that were chosen.
        said = [_AWAY.format(c["folder"]) for c in route.request.post_data_json["libraries"][:2]]
        route.fulfill(response=response, json={**response.json(), "said": said})

    for app, page in _part_way(browser, tmp_path, "setup_libraries", width):
        page.route("**/api/setup/libraries", faulty)

        _save_libraries(app, page)

        row = page.locator("#fs-row-plex")
        expect(row).to_contain_text("…/setup-media/tv", timeout=20000)
        expect(row.locator(".fs-msg").first).not_to_contain_text("pytest")
        expect(page.locator(".ui-toast")).to_have_count(0)
        assert page.evaluate(_OVERFLOW) <= 0
        _shot(page, f"folders-{width}-large")

        _press(page, "#fs-row-plex [data-continue]")

        expect(_row(page, "plex")).to_have_attribute("aria-expanded", "false")
        expect(page.locator(".ui-toast")).to_have_count(0)


@pytest.mark.parametrize("width", _WIDTHS)
def test_empty_folders_hold_setup_up_for_nothing_and_their_message_soon_goes(
    browser, tmp_path, width
) -> None:
    for app, page in _part_way(browser, tmp_path, "setup_libraries", width):
        _save_libraries(app, page)

        expect(_row(page, "plex")).to_have_attribute("aria-expanded", "false", timeout=20000)
        said = page.locator(".ui-toast")
        expect(said).to_contain_text("empty now")
        expect(said).not_to_contain_text("/")
        # It fades in, and the row it came from folds away.
        page.wait_for_timeout(700)
        _shot(page, f"empty-{width}-large")
        expect(said).to_have_count(0, timeout=8000)
