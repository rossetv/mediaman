"""/tv driven by its remote in Chromium and WebKit: pairing, who is watching, Home, a title and
Find, with the work each costs counted against a budget; and a TV that goes on with its film
where it was when mediaman is killed and started again.

Run as ``python -m tests.e2e.test_tv <data dir> <port>``, it is the stand-in server (server.py)
that can be killed and started again on the same data, with Plex starting streams."""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

from mediaman.web.cookies import session_cookie_name
from tests.e2e.conftest import VIEWPORT, Server, Tv
from tests.e2e.server import AT_HOME, ELSEWHERE
from tests.e2e.watch import capture
from tests.e2e.watch.app import running

pytestmark = pytest.mark.e2e

# The on-screen keyboard's letters, line by line, as Find draws them.
KEYS = ["abcdef", "ghijkl", "mnopqr", "stuvwx", "yz1234", "567890"]
POLL = "/api/tv/device/poll"
# Budgets, counted without the TV's poll, which comes on a timer. Today first Home asks 28 times
# (the page, its CSS and JS, Home's rows, 24 pictures) and brings 447 KB besides the pictures;
# a press asks at most 2 (a card's picture and the backdrop of the card it rests on).
FIRST_HOME_REQUESTS = 32
FIRST_HOME_BYTES_BUT_PICTURES = 500_000
PRESS_REQUESTS = 4
# The widths the server sizes posters and backdrops to: a picture is never wider than the
# narrowest of these that covers it as drawn.
WIDTHS = (100, 200, 300, 360, 600, 1280, 1920)


def _home(tv) -> None:
    tv.page.goto(f"{tv.server.url}/tv")
    tv.page.wait_for_selector(".tva.on .tvc.is-f", timeout=20000)
    tv.focus_shown()
    tv.settle()


def _row(tv) -> str:
    return tv.page.evaluate(
        "() => TV.focus.current().closest('.tvr').querySelector('.tvr-h').textContent"
    )


def _bytes(requests) -> int:
    return sum(r.sizes()["responseBodySize"] for r in requests if r.response() is not None)


def test_a_tv_pairs_by_its_code_asks_who_is_watching_and_opens_their_home(unpaired, server):
    tv = unpaired
    context = tv.page.context
    tv.page.goto(f"{server.url}/tv")
    code = tv.page.locator("text=/^\\d{3} \\d{3}$/").first.inner_text()
    tv.pair("amy", re.sub(r"\D", "", code))
    tv.page.wait_for_selector("text=Connected to amy")
    tv.page.keyboard.press("Enter")
    tv.page.wait_for_selector(".tva.on .tvc.is-f")
    tv.focus_shown()

    # Bob joins from his phone, as Pair another person has him do.
    token = tv.page.evaluate("localStorage.getItem('mm-tv')")
    asked = context.request.post(
        f"{server.url}/api/tv/device/code", data={}, headers={"X-TV-Token": token}
    ).json()
    tv.pair("bob", asked["code"])
    joined = context.request.post(
        f"{server.url}/api/tv/device/poll", data={}, headers={"X-TV-Token": asked["token"]}
    )
    assert joined.json()["state"] == "joined"

    # Switched on again later: the screens it had open are not brought back.
    tv.page.close()
    page = context.new_page()
    page.add_init_script("localStorage.removeItem('mm-tv-route')")
    tv.watch(page)
    page.goto(f"{server.url}/tv")
    page.wait_for_selector(".tvp-who [data-f]")
    tv.focus_shown()
    faces = page.locator(".tvp-who [data-f]").all_inner_texts()
    assert any("amy" in f for f in faces) and any("bob" in f for f in faces)
    while "bob" not in tv.focused():
        tv.press("ArrowRight")
    tv.press("Enter")
    page.wait_for_selector(".tva.on .tvc.is-f")
    tv.focus_shown()
    heads = page.locator(".tvr-h").all_inner_texts()
    assert {"Recently added", "Movies", "TV"} <= set(heads)
    # Home asked for before the first person is chosen is told no one is, and the TV then
    # picks them: that is the one answer that may fail.
    assert {(status, urlsplit(url).path) for status, url in tv.failed} <= {
        (409, "/api/tv/device/app/home")
    }


def test_first_home_is_drawn_with_few_requests_and_bytes(tv):
    _home(tv)
    asked = [r for r in tv.requests if not r.url.endswith(POLL)]
    pictures = [r for r in asked if r.resource_type == "image"]
    rest = [r for r in asked if r.resource_type != "image"]
    assert len(asked) <= FIRST_HOME_REQUESTS
    assert _bytes(rest) <= FIRST_HOME_BYTES_BUT_PICTURES
    assert tv.failed == [] and pictures


def test_no_picture_is_wider_than_the_size_drawn(tv):
    _home(tv)
    pictures = tv.page.evaluate(
        """() => [...document.images].filter(i => i.complete && i.naturalWidth).map(i => ({
            src: i.src, natural: i.naturalWidth, drawn: i.getBoundingClientRect().width}))"""
    )
    too_big = [
        p
        for p in pictures
        # A drawing (SVG) is sharp at any size, whatever width it says it has.
        if not urlsplit(p["src"]).path.endswith(".svg")
        and p["natural"] > next((w for w in WIDTHS if w >= p["drawn"]), WIDTHS[-1])
    ]
    assert pictures and too_big == []


def test_a_720p_tv_is_sent_posters_no_wider_than_its_screen_draws_them(tv):
    # Its browser draws the 1920 px stage at two thirds.
    tv.page.set_viewport_size({"width": 1280, "height": 720})
    # A wider copy may stand in the first time, while Plex sizes the picture.
    _home(tv)
    _home(tv)
    posters = tv.page.evaluate(
        """() => [...document.querySelectorAll('.tvc img, .tvh-poster')]
            .filter(i => i.complete && i.naturalWidth).map(i => ({
            src: i.src, natural: i.naturalWidth, drawn: i.getBoundingClientRect().width}))"""
    )
    too_big = [p for p in posters if p["natural"] > next(w for w in WIDTHS if w >= p["drawn"])]
    assert posters and too_big == []


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
def test_the_first_rows_focused_card_and_caption_end_inside_the_title_safe_area(tv, size):
    tv.page.set_viewport_size({"width": size[0], "height": size[1]})
    _home(tv)
    bottom = tv.page.evaluate(
        """() => Math.max(...[TV.focus.current(), ...TV.focus.current().querySelectorAll('*')]
            .map(n => n.getBoundingClientRect().bottom))"""
    )
    assert 0 < bottom <= 0.95 * size[1]


def test_the_row_below_the_first_shows_nothing_at_the_foot_of_a_720p_screen(tv):
    tv.page.set_viewport_size({"width": 1280, "height": 720})
    _home(tv)
    before = len(tv.errors)
    shot = tv.page.screenshot(clip={"x": 0, "y": 719, "width": 1280, "height": 1})
    # WebKit's shot puts a stylesheet of Playwright's in the page, which the page's policy refuses.
    tv.errors[before:] = [e for e in tv.errors[before:] if "Refused to apply a stylesheet" not in e]
    assert Image.open(io.BytesIO(shot)).convert("L").getextrema()[1] <= 8


def test_the_dpad_moves_across_rows_into_a_title_and_back(tv):
    _home(tv)
    first_row = _row(tv)
    counts = []
    for key in ["ArrowRight", "ArrowRight", "ArrowRight", "ArrowDown", "ArrowDown", "ArrowLeft"]:
        before = len(tv.requests)
        tv.press(key)
        tv.settle(400)
        counts.append(len([r for r in tv.requests[before:] if not r.url.endswith(POLL)]))
    assert max(counts) <= PRESS_REQUESTS, counts
    assert _row(tv) != first_row
    card = tv.page.evaluate("() => TV.focus.current().mmCard.title")

    tv.press("Enter")
    tv.page.wait_for_selector(f"h1.tvt-name:text-is({card!r})")
    tv.focus_shown()
    tv.press("Escape")
    tv.page.wait_for_function(f"() => TV.focus.current().textContent.includes({card!r})")
    tv.focus_shown()
    assert tv.failed == []


def test_find_types_with_the_onscreen_keyboard_and_finds_the_library(tv):
    _home(tv)
    tv.press("ArrowUp")
    while tv.focused() != "Find":
        tv.press("ArrowRight")
    tv.press("Enter")
    # It opens on the first letter, over what amy asked for: nothing yet.
    tv.page.wait_for_function("() => TV.focus.current().classList.contains('tv-k')")
    tv.page.wait_for_selector("h1:text-is('What would you like to watch?')")
    tv.focus_shown()
    for letter in "show":
        line, column = next(
            (n, keys.index(letter)) for n, keys in enumerate(KEYS) if letter in keys
        )
        at = tv.focused().lower()
        at_line, at_column = next((n, keys.index(at)) for n, keys in enumerate(KEYS) if at in keys)
        for _ in range(abs(line - at_line)):
            tv.press("ArrowDown" if line > at_line else "ArrowUp")
        for _ in range(abs(column - at_column)):
            tv.press("ArrowRight" if column > at_column else "ArrowLeft")
        assert tv.focused().lower() == letter
        tv.press("Enter")
    assert tv.page.locator("input").first.input_value() == "show"
    tv.page.wait_for_selector(".tv-f-list h2:text-is('Here')")
    titles = tv.page.locator(".tv-f-row b").all_inner_texts()
    assert titles and all(re.fullmatch(r"Show \d+", t) for t in titles), titles
    # Sideways off the letters is the list; down it, the focused row always shows whole.
    while not tv.focused().startswith("Show"):
        tv.press("ArrowRight")
    for _ in titles:
        tv.press("ArrowDown")
    row = tv.page.locator(".tv-f-row.is-f").bounding_box()
    assert row["y"] >= 0 and row["y"] + row["height"] <= VIEWPORT["height"]
    assert tv.focused().startswith(titles[-1])
    tv.press("Escape")
    tv.page.wait_for_selector(".tva-tab.is-f:has-text('Find')")
    assert tv.failed == []


# ── a season evicted for room, downloaded again, back in the library ──


@pytest.fixture(scope="module")
def watch_app(tmp_path_factory):
    """The stand-in app with the made-up library, where The Long Coast's Season 2 was evicted
    and amy had watched 32 minutes of its third episode."""
    with running(tmp_path_factory.mktemp("watch")) as app:
        yield app


@pytest.fixture
def evicted_tv(browser, watch_app):
    """A TV amy paired and is chosen on, against the made-up library, not yet opened."""
    watch_app.state("usual")
    server = Server(
        watch_app.url, watch_app.data, {n: p["token"] for n, p in watch_app.people.items()}
    )
    context = browser.new_context(viewport=VIEWPORT, extra_http_headers=AT_HOME)
    held = Tv(server, None)
    held.watch(context.new_page())
    api = context.request
    try:
        asked = api.post(f"{server.url}/api/tv/device/code", data={}, headers={"X-TV-Token": "new"})
        token = asked.json()["token"]
        # Over plain http its session cookie has no host prefix.
        paired = api.post(
            f"{server.url}/api/tvs/pair",
            data={"code": asked.json()["code"]},
            headers={"Cookie": f"session_token={server.people['amy']}", "Origin": server.url},
        )
        assert paired.status == 200, paired.text()
        me = api.get(f"{server.url}/api/tv/device/me", headers={"X-TV-Token": token}).json()
        amy = next(p for p in me["people"] if p["name"] == "amy")
        chosen = api.post(
            f"{server.url}/api/tv/device/viewer",
            data={"user_id": amy["id"]},
            headers={"X-TV-Token": token},
        )
        assert chosen.status == 200, chosen.text()
        held.page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(token)})")
        held.token = token
        yield held
        assert held.off_server() == [] and held.errors == []
    finally:
        context.close()


def test_a_season_got_back_from_its_tile_shows_its_episodes_with_the_place_left_in_them(
    evicted_tv, watch_app
):
    tv = evicted_tv
    found = tv.page.context.request.get(
        f"{tv.server.url}/api/tv/device/app/search?q=long", headers={"X-TV-Token": tv.token}
    ).json()
    ref = next(r["ref"] for r in found["library"] if r["title"] == "The Long Coast")
    _home(tv)
    tv.page.evaluate(f"() => TV.screen.push('title', {{ ref: {ref!r}, title: 'The Long Coast' }})")
    tv.page.wait_for_selector(".tvt-tile:has-text('Season 2')")
    tv.focus_shown()
    button = tv.focused()
    assert button.startswith(("Play", "Resume"))

    tv.press("ArrowDown")
    for key in ["ArrowLeft"] * 3 + ["ArrowRight"] * 3:
        if tv.focused().startswith("Season 2"):
            break
        tv.press(key)
    assert tv.focused().startswith("Season 2Evicted"), tv.focused()
    said = tv.page.locator(".tvt-none p")
    tv.page.wait_for_selector(".tvt-none p:has-text('Press OK to get it back.')")
    assert said.inner_text().startswith("Evicted on ")
    tv.press("Enter")
    # Asked for, its tile says how it stands, the focus still on it and the button where it was.
    tv.page.wait_for_function("() => !TV.focus.current().textContent.includes('Evicted')")
    assert tv.focused().startswith("Season 2")
    watch_app.download("The Long Coast", "queued", seasons=[2])
    watch_app.download("The Long Coast", "ready", seasons=[2])

    # Read again within a few seconds, the season is here, its episodes under its tile.
    tv.page.wait_for_selector(".is-eps .tvt-card.has-bar .tvt-num:text-is('3')", timeout=20000)
    tv.focus_shown()
    assert tv.focused().startswith("Season 2")
    assert tv.page.evaluate(
        "() => TV.focus.current() === document.querySelector('.tvt-tile.is-at')"
    )
    assert tv.page.locator(".is-eps .tvt-card.has-bar").count() == 1, "where amy left it"
    # The stand-in Plex has no episode pictures; nothing else may fail.
    assert [url for _, url in tv.failed if "/api/tv/device/img/" not in url] == []


# ── a TV paired from the phone, on its network or away from it ──


@pytest.fixture
def two_ends(browser, watch_app):
    """A new TV's page, opened, and amy's phone; the TV on the phone's network unless told
    otherwise. No script on either may have failed."""
    watch_app.state("usual")
    server = Server(
        watch_app.url, watch_app.data, {n: p["token"] for n, p in watch_app.people.items()}
    )
    opened = []

    def ends(tv_at=AT_HOME):
        context = browser.new_context(viewport=VIEWPORT, extra_http_headers=tv_at)
        tv = Tv(server, None)
        opened.append((context, tv))
        tv.watch(context.new_page())
        context = capture.new_context(
            browser, server.url, viewport="390", token=server.people["amy"], scale=2
        )
        context.set_extra_http_headers(AT_HOME)
        phone = Tv(server, None)
        opened.append((context, phone))
        phone.watch(context.new_page())
        tv.page.goto(f"{server.url}/tv")
        return tv, phone.page

    try:
        yield ends
        assert [held.errors for _, held in opened] == [[], []]
    finally:
        for context, _ in opened:
            capture.close(context.pages[0])


def _picture(page, name: str) -> None:
    """Saves what *page* shows as *name*, in Chromium, where ``$WATCH_FRAMES_DIR`` asks for it."""
    if os.environ.get(capture.FRAMES_ENV) and page.context.browser.browser_type.name == "chromium":
        page.screenshot(path=capture.frames_dir(Path()) / f"{name}.png", animations="disabled")


def _code_on(tv) -> str:
    return re.sub(r"\D", "", tv.page.locator(".code .big").inner_text())


def _number_on(tv) -> str:
    return tv.page.locator(".match .big").inner_text()


def test_a_phone_on_the_tvs_network_pairs_it_by_its_code_with_one_press(two_ends):
    tv, phone = two_ends()
    code = _code_on(tv)
    phone.goto(f"{tv.server.url}/pair#{code}")
    phone.wait_for_selector("#pair-agree:not([aria-disabled])")
    assert phone.locator("#pair-match-form").is_hidden()
    _picture(phone, "after-phone-same-network")
    _picture(tv.page, "after-tv-same-network")

    phone.click("#pair-agree")
    phone.wait_for_selector("#pair-name-form")
    tv.page.wait_for_selector("text=Connected to amy")


def test_a_phone_elsewhere_pairs_a_tv_with_the_number_it_shows(two_ends):
    tv, phone = two_ends(ELSEWHERE)
    phone.goto(f"{tv.server.url}/pair#{_code_on(tv)}")
    phone.wait_for_selector("#pair-match-form")
    number = _number_on(tv)
    _picture(phone, "after-phone-number")
    _picture(tv.page, "after-tv-number")

    phone.fill("#pair-match", number)
    _picture(phone, "after-phone-number-typed")
    phone.click("#pair-match-go")
    phone.wait_for_selector("#pair-name-form")
    tv.page.wait_for_selector("text=Connected to amy")
    _picture(phone, "after-phone-paired")


def test_a_wrong_number_pairs_nothing_and_the_tv_shows_a_new_code(two_ends):
    tv, phone = two_ends(ELSEWHERE)
    code = _code_on(tv)
    phone.goto(f"{tv.server.url}/pair#{code}")
    phone.wait_for_selector("#pair-match-form")
    wrong = 10 + (int(_number_on(tv)) - 9) % 90

    phone.fill("#pair-match", str(wrong))
    phone.click("#pair-match-go")
    phone.wait_for_selector("#pair-why:has-text('wasn’t the number')")
    tv.page.wait_for_selector("#cd:has-text('number typed was wrong')")
    assert _code_on(tv) != code
    _picture(phone, "after-phone-wrong")
    _picture(tv.page, "after-tv-wrong")


def test_i_didnt_start_this_ends_the_tvs_code(two_ends):
    tv, phone = two_ends(ELSEWHERE)
    code = _code_on(tv)
    phone.goto(f"{tv.server.url}/pair#{code}")
    phone.wait_for_selector("#pair-match-form")
    tv.page.wait_for_selector(".match .big")

    phone.click("#pair-stop")
    phone.wait_for_selector("#pair-stopped")
    tv.page.wait_for_selector("#cd:has-text('Pairing was stopped')")
    assert _code_on(tv) != code
    _picture(phone, "after-phone-stopped")
    _picture(tv.page, "after-tv-stopped")


def test_the_number_step_leaves_the_pairing_page_as_the_code_runs_out(two_ends):
    tv, phone = two_ends(ELSEWHERE)
    phone.goto(f"{tv.server.url}/pair")
    # Typed by hand, the code is sent at once: the refusal says how long it has left.
    phone.fill("#pair-code", _code_on(tv))
    phone.wait_for_selector("#pair-match-form")

    phone.context.clock.fast_forward(200_000)
    assert phone.locator("#pair-match-form").is_visible()
    phone.context.clock.fast_forward(101_000)
    phone.wait_for_selector("#pair-why:has-text('code ran out')")
    assert phone.locator("#pair-match-form").is_hidden()
    _picture(phone, "after-phone-ran-out")


def _type_code_in_a_films_panel(tv, phone) -> None:
    phone.goto(f"{tv.server.url}/")
    phone.wait_for_function("() => window.MMWatch && window.MMWatch.detail")
    phone.evaluate("() => window.MMWatch.detail.open('movie-1021')")
    phone.locator("[data-play-on-title]:visible").click()
    phone.get_by_role("button", name="Pair a TV").click()
    phone.fill("input[data-key='code']", _code_on(tv))
    phone.wait_for_selector(".play-on__far")


def test_a_films_panel_pairs_a_tv_elsewhere_with_the_number_it_shows(two_ends):
    tv, phone = two_ends(ELSEWHERE)
    _type_code_in_a_films_panel(tv, phone)
    _picture(phone, "after-panel-number")

    phone.fill("input[data-key='match']", _number_on(tv))
    phone.get_by_role("button", name="Pair this TV").click()
    phone.wait_for_selector(".play-on__ok")
    tv.page.wait_for_selector("text=Connected to amy")


def test_the_number_step_leaves_a_films_panel_as_the_code_runs_out(two_ends):
    tv, phone = two_ends(ELSEWHERE)
    _type_code_in_a_films_panel(tv, phone)

    phone.context.clock.fast_forward(200_000)
    assert phone.locator(".play-on__far").is_visible()
    phone.context.clock.fast_forward(101_000)
    phone.wait_for_selector(".play-on__why:has-text('code ran out')")
    assert phone.locator(".play-on__far").count() == 0


# ── a season of thousands of episodes ──

HUGE = 9999
# A remote's presses, about eight a second.
REMOTE_MS = 125
# The longest a frame may take while the presses land; painting every card of the row took
# seconds a frame, so this leaves room for a slow, shared machine.
FRAME_GAP_MS = 1000
# The longest gap between two frames from now on.
_FRAME_GAPS = """() => {
  window.__gap = 0;
  let last = performance.now();
  const tick = (t) => { window.__gap = Math.max(window.__gap, t - last); last = t; requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
}"""

_TWO_FRAMES = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"

# The focused episode's place in its season, counted from 1; 0 off the episodes.
_EPISODE = """() => {
  const at = TV.focus.current();
  return at.closest('.is-eps') ? [...at.parentNode.children].indexOf(at) + 1 : 0;
}"""


# Whether each of the season's episodes *ns*, counted from 1, is drawn.
_SHOWN = """(ns) => ns.map((n) => getComputedStyle(
  document.querySelector(`.is-eps .tvt-card:nth-child(${n})`)).visibility === 'visible')"""


def _swell(route) -> None:
    """A season's episodes, told as thousands."""
    answer = route.fetch()
    data = json.loads(answer.text())
    one = (data.get("episodes") or [None])[0] if isinstance(data, dict) else None
    if not one:
        route.fulfill(response=answer)
        return
    data["episodes"] = [
        {**one, "number": n, "title": f"Episode {n}", "key": f"{one['key']}{n:05d}", "state": None}
        for n in range(1, HUGE + 1)
    ]
    route.fulfill(response=answer, body=json.dumps(data))


def test_presses_along_a_season_of_thousands_land_one_episode_each_without_a_hang(evicted_tv):
    tv = evicted_tv
    found = tv.page.context.request.get(
        f"{tv.server.url}/api/tv/device/app/search?q=long", headers={"X-TV-Token": tv.token}
    ).json()
    ref = next(r["ref"] for r in found["library"] if r["title"] == "The Long Coast")
    tv.page.route("**/api/tv/device/app/title/**", _swell)
    _home(tv)
    tv.page.evaluate(f"() => TV.screen.push('title', {{ ref: {ref!r}, title: 'The Long Coast' }})")
    tv.page.wait_for_selector(
        f".is-eps .tvt-card:nth-child({HUGE})", state="attached", timeout=30000
    )
    tv.focus_shown()
    while tv.page.evaluate(_EPISODE) != 1:
        tv.press("ArrowDown")
    tv.page.evaluate(_FRAME_GAPS)
    # Past the cards drawn either side of the focus, so those it leaves behind go.
    presses = 40
    for _ in range(presses):
        tv.page.keyboard.press("ArrowRight")
        tv.page.wait_for_timeout(REMOTE_MS)
    # The last press moves at the next frame.
    tv.page.evaluate(_TWO_FRAMES)
    tv.focus_shown()
    assert tv.page.evaluate(_EPISODE) == presses + 1
    assert tv.page.evaluate("() => window.__gap") < FRAME_GAP_MS
    shown = tv.page.evaluate(_SHOWN, [1, 11, presses + 1, presses + 31, presses + 32])
    assert shown == [False, True, True, True, False], shown


# ── mediaman killed while a TV plays, and started again ──

FILM = "1000"  # the stand-in library's first film
HLS_WORKER = "/static/vendor/hls/hls.worker.js"


def _serve(data_dir: Path, port: int) -> None:
    """The stand-in server, keeping its key and its library through a restart, with Plex
    answering a stream's start and its playlist."""
    from tests.e2e import fake_transcode
    from tests.e2e import server as stand_in

    key_file = data_dir / "secret"
    first = not key_file.exists()
    if first:
        key_file.write_text(secrets.token_hex(32))
    secret_key = key_file.read_text()
    os.environ.update(
        {
            "MEDIAMAN_SECRET_KEY": secret_key,
            "MEDIAMAN_DATA_DIR": str(data_dir),
            "MEDIAMAN_PORT": str(port),
            "MEDIAMAN_BIND_HOST": "127.0.0.1",
            "MEDIAMAN_ALLOWED_HOSTS": "127.0.0.1",
            "MEDIAMAN_TRUSTED_PROXIES": stand_in.TRUSTED_PEER,
        }
    )
    escaped = data_dir / "escaped.log"
    escaped.touch()
    stand_in._guard_sockets(escaped)
    guarded = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        # A fake's own address, looked up again by the outbound guard, is answered here: nothing
        # is ever sent to it.
        if host in stand_in.FAKE_HOSTS.values():
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port or 0))]
        return guarded(host, port, *args, **kwargs)

    socket.getaddrinfo = getaddrinfo
    stand_in._install_fakes(escaped)

    from mediaman.domain.library.metadata import plex_stream

    make_manager = plex_stream.init_stream_manager

    def init_stream_manager(credentials, **kwargs):
        manager = make_manager(credentials, **kwargs)
        plex = manager._session

        class Session:
            def request(self, method, url, *, params=None, **rest):
                segments = int(os.environ.get("E2E_FILM_SEGMENTS", "1"))
                answered = fake_transcode.answer(url, params, segments)
                return answered or plex.request(method, url, params=params, **rest)

            def close(self) -> None:
                pass

        manager._session = Session()
        return manager

    plex_stream.init_stream_manager = init_stream_manager
    if first:
        people = stand_in._seed(data_dir, secret_key)
        (data_dir / "people.json").write_text(json.dumps(people))

    import uvicorn

    from mediaman import app
    from mediaman.main import behind_proxies

    app.bootstrap_scheduling = lambda _app, _config: False
    uvicorn.run(
        behind_proxies(app.create_app(), stand_in.TRUSTED_PEER),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        proxy_headers=False,
    )


class _Mediaman:
    """The stand-in server in its own process, which a test may kill outright and start again."""

    def __init__(self, data: Path, env: dict[str, str] | None = None) -> None:
        self.data = data
        self.env = env or {}
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None

    @property
    def session_cookie(self) -> str:
        """The name of a session cookie on this server: plain where its cookies are not Secure."""
        return session_cookie_name(secure=self.env.get("MEDIAMAN_FORCE_SECURE_COOKIES") != "false")

    def start(self) -> None:
        root = Path(__file__).resolve().parents[2]
        env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIAMAN_")}
        self.log = (self.data / "server.log").open("a")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "tests.e2e.test_tv", str(self.data), str(self.port)],
            cwd=root,
            env={**env, **self.env, "PYTHONPATH": str(root / "src")},
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        for _ in range(160):
            if self.proc.poll() is not None:
                break
            with socket.socket() as knock:
                if knock.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.25)
        pytest.fail("mediaman did not come up:\n" + (self.data / "server.log").read_text()[-3000:])

    def kill(self) -> None:
        """Dead at once, as by a crash or a container killed: nothing saved on the way out."""
        assert self.proc is not None
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(timeout=10)
        self.log.close()

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.log.close()


@pytest.fixture
def mediaman(tmp_path):
    held = _Mediaman(tmp_path)
    held.start()
    try:
        yield held
    finally:
        held.stop()


class _Screen:
    """A TV's page, as it speaks to mediaman: its token, its polls and what it shows."""

    def __init__(self, http, url: str) -> None:
        self.http, self.url, self.ack, self.token = http, url, 0, ""

    def post(self, path: str, body: dict):
        return self.http.post(
            f"{self.url}/api/tv/device/{path}", data=body, headers={"X-TV-Token": self.token}
        )

    def poll(self, report: dict | None = None) -> dict:
        body: dict = {"ack": self.ack, "active": True, "decodes": {}}
        if report is not None:
            body["report"] = report
        answer = self.post("poll", body)
        assert answer.status == 200, answer.text()
        told = answer.json()
        self.ack = max([self.ack, *(c["id"] for c in told.get("commands", []))])
        return told


def _paired(http, mediaman: _Mediaman) -> _Screen:
    """A TV amy paired and is chosen on."""
    screen = _Screen(http, mediaman.url)
    asked = http.post(
        f"{mediaman.url}/api/tv/device/code", data={}, headers={**AT_HOME, "X-TV-Token": "new"}
    ).json()
    screen.token = asked["token"]
    amy = json.loads((mediaman.data / "people.json").read_text())["amy"]
    paired = http.post(
        f"{mediaman.url}/api/tvs/pair",
        data={"code": asked["code"]},
        headers={
            **AT_HOME,
            "Cookie": f"{mediaman.session_cookie}={amy}",
            "Origin": mediaman.url,
        },
    )
    assert paired.status == 200, paired.text()
    me = http.get(f"{mediaman.url}/api/tv/device/me", headers={"X-TV-Token": screen.token}).json()
    chosen = screen.post("viewer", {"user_id": me["people"][0]["id"]})
    assert chosen.status == 200, chosen.text()
    return screen


def test_a_tv_playing_when_mediaman_is_killed_goes_on_where_it_was_once_mediaman_is_back(
    mediaman, playwright
):
    http = playwright.request.new_context()
    screen = _paired(http, mediaman)
    screen.poll()
    asked = screen.post("play", {"rating_key": FILM, "position_s": 600, "confirm": False})
    assert asked.status == 200, asked.text()
    play = screen.poll()["play"]
    assert play is not None and play["rating_key"] == FILM and play["url"]
    lost = play["play_id"]
    # Watched on to 15 minutes in: a jump that far is kept at once, where a restart finds it.
    playing = {"play_id": lost, "state": "playing", "position_s": 900, "played_s": 300}
    screen.poll(playing)

    mediaman.kill()
    mediaman.start()

    # The page still shows the film, a little further on, as it does through a restart.
    shown = {**playing, "position_s": 910, "played_s": 310}
    back = None
    for _ in range(10):
        back = screen.poll(shown)["play"]
        if back is not None:
            break
        time.sleep(0.5)
    assert back is not None, "the TV was not started again"
    assert back["rating_key"] == FILM and back["play_id"] != lost
    assert back["start_s"] == 910 and back["by"] == "amy" and back["url"]
    assert mediaman.data.joinpath("escaped.log").read_text() == ""
    http.dispose()


def test_a_720p_tv_is_sent_backdrops_no_wider_than_its_screen_draws_them(tv):
    tv.page.set_viewport_size({"width": 1280, "height": 720})
    _home(tv)
    art = [r for r in tv.requests if "/plex-art/" in r.url]
    widths = {parse_qs(urlsplit(r.url).query).get("w", [""])[0] for r in art}
    assert art and widths == {"1280"}


# A TV whose browser plays no HLS itself, as many do, so that hls.js plays the film.
NO_HLS_OF_ITS_OWN = """(() => {
  const own = HTMLMediaElement.prototype.canPlayType;
  HTMLMediaElement.prototype.canPlayType = function (type) {
    return /mpegurl/i.test(type) ? '' : own.call(this, type);
  };
})()"""


# WebKit can freeze a film after a seek made as it starts, as hls.js makes one over a gap at its
# start (video-dev/hls.js#8177). *still*: from its first "playing" on, the playhead reads still,
# though the video holds plenty past it, until the page itself moves it (hls.js's own seek, which
# may come after that "playing", only moves where it stands still); *seeking*: so too, and the
# seek never ends, as Linux WebKit's GStreamer media can leave one; *hung*: hls.js's first seek
# never ends, so no "seeked", "timeupdate" or "playing" ever comes, until the page moves it;
# *late*: the playhead reads still and seeking at the film's very start, and hls.js's first seek
# (to where the film was left off) is made only four seconds later, unless the page has moved it
# meanwhile. The media itself is held too, while it reads as playing: left to run on, the
# three-second film would end before a slow page looked at it.
def _frozen_at_start(way: str) -> str:
    return """(() => {
  const HUNG = WAY === 'hung', LATE = WAY === 'late', SEEKING = WAY !== 'still';
  const own = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime');
  const seek = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'seeking');
  const paused = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'paused');
  const {play, pause} = HTMLMediaElement.prototype;
  let held = null, frozen = false, resumed = false, late = false;
  Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', {
    configurable: true,
    get() { return held === null ? own.get.call(this) : held; },
    set(t) {
      const byHls = new Error().stack.includes('/vendor/hls/');
      if (LATE && !late && byHls) {
        late = frozen = true;
        if (held === null) held = own.get.call(this);
        pause.call(this);
        setTimeout(() => {
          if (held === null) return;
          held = null;
          own.set.call(this, t);
          resumed = true;
          play.call(this);
        }, 4000);
        return;
      }
      own.set.call(this, t);
      if (HUNG && !frozen && byHls) { frozen = true; held = t; pause.call(this); return; }
      if (held === null) return;
      if (byHls) { held = t; return; }
      held = null;
      resumed = true;
      play.call(this);
    },
  });
  Object.defineProperty(HTMLMediaElement.prototype, 'paused', {
    configurable: true,
    get() { return held === null && paused.get.call(this); },
  });
  if (SEEKING) Object.defineProperty(HTMLMediaElement.prototype, 'seeking', {
    configurable: true,
    get() { return held !== null || seek.get.call(this); },
  });
  addEventListener('playing', (e) => {
    if (LATE && held !== null) pause.call(e.target);
    else if (!frozen) { frozen = true; held = own.get.call(e.target); pause.call(e.target); }
  }, true);
  // The hold and its end are no pause and no play of the page's.
  addEventListener('pause', (e) => { if (held !== null) e.stopImmediatePropagation(); }, true);
  addEventListener('play', (e) => { if (resumed) { resumed = false; e.stopImmediatePropagation(); } }, true);
  if (HUNG) for (const name of ['seeked', 'timeupdate', 'playing'])
    addEventListener(name, (e) => { if (held !== null) e.stopImmediatePropagation(); }, true);
})()""".replace("WAY", repr(way))


def _plays_by_hls(
    browser, mediaman: _Mediaman, *, worker_found: bool = True, frozen: str | None = None
) -> tuple[list, list]:
    """Plays the film on a /tv page in *browser* through hls.js: the paths of the workers the page
    asked for and of those it started. *frozen*: an init script that freezes it as it starts."""
    context = browser.new_context(viewport=VIEWPORT)
    try:
        page = context.new_page()
        errors: list[str] = []
        asked_for: list[str] = []
        workers: list[str] = []
        page.on("request", lambda r: asked_for.append(urlsplit(r.url).path))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("worker", lambda w: workers.append(urlsplit(w.url).path))
        if not worker_found:
            page.route(f"**{HLS_WORKER}*", lambda route: route.fulfill(status=404))
        screen = _paired(context.request, mediaman)
        page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(screen.token)})")
        page.add_init_script(NO_HLS_OF_ITS_OWN)
        if frozen:
            page.add_init_script(frozen)
        page.goto(f"{mediaman.url}/tv")
        page.wait_for_selector(".tva.on .tvc.is-f")
        asked = screen.post("play", {"rating_key": FILM, "position_s": 0, "confirm": False})
        assert asked.status == 200, asked.text()
        page.wait_for_function(
            "() => window.Hls && document.getElementById('v').currentTime > 1", timeout=20000
        )
        assert page.evaluate("Hls.version") == "1.7.4"
        assert errors == []
        return [p for p in asked_for if "worker" in p], workers
    finally:
        context.close()


def test_hls_js_plays_a_film_on_the_tv_demuxing_in_its_own_versions_worker(browser, mediaman):
    assert _plays_by_hls(browser, mediaman, worker_found=True) == ([HLS_WORKER], [HLS_WORKER])


def test_hls_js_plays_a_film_on_the_tv_without_a_worker_where_its_worker_cannot_start(
    browser, mediaman
):
    asked_for, _ = _plays_by_hls(browser, mediaman, worker_found=False)
    assert asked_for == [HLS_WORKER]


@pytest.mark.parametrize("way", ["still", "seeking", "hung"])
def test_a_film_frozen_as_it_starts_is_stepped_on_and_plays(browser, mediaman, way):
    _plays_by_hls(browser, mediaman, frozen=_frozen_at_start(way))


# The page's failed start, its buttons shown in the middle of a page of its own: a start that
# never played. (Idle's buttons sit a level further in.)
FAILED_START = "() => !!document.querySelector('.page > .mid #b0') && !document.getElementById('v').currentTime"


def _start_failing(browser, mediaman: _Mediaman, status: int):
    """A /tv page playing the film through hls.js, its playlist answered *status* until the page
    gives the start up: the page, and how many times it asked for the playlist."""
    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    failing = {"on": True, "asked": 0}

    def playlist(route) -> None:
        failing["asked"] += 1
        if failing["on"]:
            route.fulfill(status=status, body="no")
        else:
            route.continue_()

    page.route("**/index.m3u8*", playlist)
    screen = _paired(context.request, mediaman)
    page.add_init_script(f"localStorage.setItem('mm-tv', {json.dumps(screen.token)})")
    page.add_init_script(NO_HLS_OF_ITS_OWN)
    page.goto(f"{mediaman.url}/tv")
    page.wait_for_selector(".tva.on .tvc.is-f")
    asked = screen.post("play", {"rating_key": FILM, "position_s": 0, "confirm": False})
    assert asked.status == 200, asked.text()
    page.wait_for_function(FAILED_START, timeout=60000)
    return page, failing


def test_a_start_plex_failed_tries_again_by_itself_and_plays_once_plex_answers(browser, mediaman):
    page, failing = _start_failing(browser, mediaman, 500)
    try:
        failing["on"] = False
        # No key is pressed: the TV asks again by itself.
        page.wait_for_function("() => document.getElementById('v').currentTime > 1", timeout=30000)
    finally:
        page.context.close()


def test_a_start_mediaman_refused_waits_for_a_key_and_is_not_asked_again(browser, mediaman):
    page, failing = _start_failing(browser, mediaman, 404)
    try:
        asked = failing["asked"]
        # Past the first try by itself, which comes five seconds after a start that could clear.
        page.wait_for_timeout(8000)
        assert failing["asked"] == asked
        assert page.evaluate(FAILED_START)
    finally:
        page.context.close()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]), int(sys.argv[2]))
