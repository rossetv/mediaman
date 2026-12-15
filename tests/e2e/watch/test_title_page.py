"""The page of an evicted title as its copy comes back, in Chromium and WebKit, sampled at every
frame the browser draws from the download queued to Ready and two seconds on: no fact goes blank,
nothing glides further than half the screen, the thumbs stay; under reduced motion nothing moves."""

from __future__ import annotations

import itertools
import re
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

# Each test has a title of its own, so that none is brought back twice in one app.
FILM = ("tmdb-movie-6006", "Tallow Hill", None)
SHOW = ("tmdb-tv-17503", "Cobblestone Kings", None)
RATED_SHOW = ("tmdb-tv-17509", "Northern Line", [1, 2])
STILL_SHOW = ("tmdb-tv-17513", "Low Tide Radio", [1, 2, 3])
LINE = 48  # px: the most a line under the buttons is tall, on a phone

# Every frame: the thumbs, each fact as [label, value, label's opacity, value's opacity], and each
# part of the page's body as [name, top as seen, opacity, transform]. A part is seen where its
# first piece is, as its pieces may slide on their own.
_RECORD = """() => {
  const frames = window.__frames = [];
  const ttl = document.querySelector('.ttl');
  const op = (n) => +getComputedStyle(n).opacity;
  const top = (n) => ([...n.children].find((c) => c.getClientRects().length) || n)
    .getBoundingClientRect().top;
  (function frame() {
    const rate = ttl.querySelector('.rate');
    const body = ttl.querySelector('.ttl__body');
    frames.push({
      t: performance.now(),
      h: ttl.clientHeight,
      ready: !!ttl.querySelector('[data-ttl-act="primary"]')
        && /^(Ready|Play)/.test(ttl.querySelector('[data-ttl-act="primary"]').textContent.trim()),
      rate: !rate ? 'none' : rate.hidden || !rate.getClientRects().length ? 'hidden' : 'shown',
      facts: [...ttl.querySelectorAll('.ttl-facts dt')].map((dt) =>
        [dt.textContent, dt.nextElementSibling.textContent, op(dt), op(dt.nextElementSibling)]),
      parts: body ? [...body.children].map((n) => [n.className.split(' ')[0],
        top(n), op(n), getComputedStyle(n).transform]) : [],
    });
    requestAnimationFrame(frame);
  })();
}"""
_TWO_SECONDS_ON = """() => {
  const f = window.__frames, at = f.findIndex((x) => x.ready);
  return at >= 0 && f[f.length - 1].t - f[at].t > 2000;
}"""


def _to_ready(
    browser: Any,
    app: WatchApp,
    title: tuple[str, str, list[int] | None],
    *,
    reduced: bool = False,
    asked_late: bool = False,
) -> list[dict[str, Any]]:
    """Every frame of *title*'s page from its Download pressed to Ready and two seconds on, in
    a page at 1280 wide. *asked_late*: the home page's own rows learn of the title only after that."""
    ref, name, seasons = title
    context = capture.new_context(
        browser, app.url, token=app.token("amy"), reduced=reduced, clock=False
    )
    page = context.new_page()
    page.goto(f"{app.url}/watch#title={ref}")
    page.wait_for_selector('.ttl [data-ttl-act="primary"]')
    capture.settle(page)
    # Ready only once the download asked for is the server's.
    with page.expect_response(lambda r: r.request.method == "POST" and "download" in r.url):
        page.click('.ttl [data-ttl-act="primary"]')
    page.wait_for_function(
        "() => /Queued/.test(document.querySelector('.ttl [data-ttl-act=\"primary\"]').textContent)"
    )
    app.download(name, "queued", seasons=seasons)
    if asked_late:
        page.route(
            "**/api/watch/asked*", lambda route: (page.wait_for_timeout(8000), route.continue_())
        )
    page.evaluate(_RECORD)
    app.download(name, "ready", seasons=seasons)
    page.wait_for_function(_TWO_SECONDS_ON, timeout=20000)
    frames: list[dict[str, Any]] = page.evaluate("() => window.__frames")
    page.unroute_all(behavior="ignoreErrors")
    context.close()
    return frames


def _shift(transform: str) -> float:
    m = re.fullmatch(r"matrix\(([^)]+)\)", transform)
    return float(m.group(1).split(",")[5]) if m else 0.0


@pytest.mark.frames
@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_fact_shown_at_ready_reads_its_new_value_with_no_blank_frame(
    browser: Any, watch_state: WatchApp
) -> None:
    frames = _to_ready(browser, watch_state, FILM)
    blank = []
    arriving_split = []
    for was, now in itertools.pairwise(frames):
        shown = {label: value for label, value, _, value_op in was["facts"] if value_op >= 0.99}
        rows = {label for label, *_ in was["facts"]}
        for label, value, label_op, value_op in now["facts"]:
            if label in shown and value_op < 0.99:
                blank.append((label, shown[label], value, value_op))
            if label not in rows and abs(label_op - value_op) > 0.02:
                arriving_split.append((label, label_op, value_op))
    changed = {
        label
        for was, now in itertools.pairwise(frames)
        for label, value, *_ in now["facts"]
        if any(label == old and value != old_value for old, old_value, *_ in was["facts"])
    }
    assert changed, "no fact changed at Ready"
    assert blank == []
    assert arriving_split == []


@pytest.mark.frames
@capture.steady_frames
@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_part_moved_over_half_the_screen_at_ready_leaves_and_arrives_and_does_not_glide(
    browser: Any, watch_state: WatchApp
) -> None:
    frames = _to_ready(browser, watch_state, SHOW)
    glided, jumped, left = [], [], set()
    for was, now in itertools.pairwise(frames):
        before = {name: (top, transform) for name, top, _, transform in was["parts"]}
        for name, top, opacity, transform in now["parts"]:
            if name not in before or abs(_shift(transform)) <= now["h"] / 2:
                continue
            seen_top, seen_transform = before[name]
            # Held where it leaves, its pieces may still slide by a line's height as the line above
            # the part goes, as may where it stands since the last frame drawn; no further.
            if abs(_shift(seen_transform)) <= now["h"] / 2 and abs(top - seen_top) > LINE:
                jumped.append((name, seen_top, top))
            elif abs(top - seen_top) > LINE and opacity > 0.05:
                glided.append((name, seen_top, top, opacity))
            if opacity < 0.99:
                left.add(name)
    assert glided == []
    assert jumped == []
    assert "ttl__askseasons" in left


@pytest.mark.frames
@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_the_thumbs_stay_on_screen_through_ready(browser: Any, watch_state: WatchApp) -> None:
    frames = _to_ready(browser, watch_state, RATED_SHOW, asked_late=True)
    assert frames[0]["rate"] == "shown"
    assert {f["rate"] for f in frames} == {"shown"}


@pytest.mark.frames
@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_under_reduced_motion_ready_changes_the_page_with_nothing_moving_or_fading(
    browser: Any, watch_state: WatchApp
) -> None:
    frames = _to_ready(browser, watch_state, STILL_SHOW, reduced=True)
    moving = [
        (name, opacity, transform)
        for f in frames
        for name, _, opacity, transform in f["parts"]
        if opacity < 0.999 or transform not in ("none", "")
    ]
    fading = [row for f in frames for row in f["facts"] if min(row[2], row[3]) < 0.999]
    assert any(f["ready"] for f in frames)
    assert moving == [] and fading == []


# A card as drawn: its caption, its badges, and whether its poster is filtered, masked or faded.
_CARD = """(card) => {
  const poster = card.querySelector('.watch-card__poster');
  const looks = [card, poster, ...poster.querySelectorAll('img')].map((n) => getComputedStyle(n))
    .filter((s) => s.filter !== 'none' || s.maskImage !== 'none' || +s.opacity < 1);
  return { cls: card.className, sub: card.querySelector('.watch-card__sub').textContent.trim(),
    badges: [...card.querySelectorAll('.watch-badge')].map((b) => b.textContent.trim()),
    greyed: looks.length,
    text: card.textContent };
}"""
_PAGE = """() => {
  const ttl = document.querySelector('.ttl');
  const art = [...ttl.querySelectorAll('.ttl__art, .ttl__poster')].map((n) => getComputedStyle(n));
  return { kind: ttl.querySelector('.ttl__kind').textContent.trim(),
    primary: ttl.querySelector('[data-ttl-act="primary"]').textContent.trim(),
    under: (ttl.querySelector('.ttl__evicted') || {}).textContent || null,
    lineColor: ttl.querySelector('.ttl__evicted')
      && getComputedStyle(ttl.querySelector('.ttl__evicted')).color,
    greyed: art.filter((s) => s.filter !== 'none').length,
    text: ttl.innerText };
}"""


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_an_evicted_film_s_card_and_page_look_as_any_film_s_to_download(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport=viewport, token=watch_state.token("amy")
    )
    page = context.new_page()
    page.goto(f"{watch_state.url}/?all=library&type=evicted")
    card = page.locator(".watch-card:visible", has_text="The Lantern Keepers").first
    card.wait_for()
    capture.settle(page)
    gone = card.evaluate(_CARD)
    assert (gone["greyed"], gone["badges"]) == (0, [])
    assert "evicted" not in gone["cls"] and "Evicted" not in gone["text"]
    assert "Download" not in gone["text"]
    assert gone["sub"].startswith("Movie")
    card.locator(".watch-card__link").click()
    page.wait_for_selector('.ttl [data-ttl-act="primary"]')
    capture.settle(page)
    shown = page.evaluate(_PAGE)
    assert (shown["kind"], shown["primary"], shown["greyed"]) == ("Movie", "Download", 0)
    assert shown["under"] == "Evicted yesterday to make room for Quiet Engines. Your place is kept."
    # The line is in the page's quiet text colour, as the overview is, not a warning's.
    quiet = page.evaluate("() => getComputedStyle(document.querySelector('.ttl__overview')).color")
    assert shown["lineColor"] == quiet
    context.close()


@pytest.mark.parametrize("watch_state", ["usual"], indirect=True)
def test_a_viewer_is_told_when_a_title_was_evicted_but_no_disk_or_size(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(browser, watch_state.url, token=watch_state.token("bob"))
    page = context.new_page()
    page.goto(f"{watch_state.url}/watch#title=tmdb-movie-6006")
    page.wait_for_selector('.ttl [data-ttl-act="primary"]')
    capture.settle(page)
    shown = page.evaluate(_PAGE)
    assert shown["under"] == "Evicted on 8 December to make room."
    assert "Films" not in shown["text"] and not re.search(r"\d+(\.\d+)? [GT]B", shown["text"])
    context.close()
