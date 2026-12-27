"""The AI's answer as a page of its own, in real browsers: the top picks over a row for each
style, the ways to narrow it (by kind on the page, by its own words through the AI), other ways to
ask it, What you like, the bar once that changed, and an answer kept from before it had rows.
The AI is stood in for in the browser, with made-up titles."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e]

_ASK = "**/api/search/assist/ask"
_QUESTION = "films to watch tonight"
_TINTS = ["#3b2f63", "#1f4e5f", "#6b3a2e", "#2e5a3a", "#5a2e4f", "#4a4a1f", "#203a6b", "#6b2e2e"]

# Made-up titles: (title, kind, year, in the library).
_TITLES = [
    ("Paper Comets", "movie", 2019, True),
    ("The Quiet Harbour", "movie", 2021, False),
    ("Saltwater Kings", "movie", 2004, True),
    ("Lantern Season", "movie", 2016, False),
    ("Glass Orchard", "movie", 2022, False),
    ("Copper Moon", "movie", 2009, False),
    ("North of Nowhere", "movie", 1997, False),
    ("The Last Ferry", "movie", 2013, True),
    ("Harbour Lights", "tv", 2018, False),
    ("The Long Shift", "tv", 2020, False),
    ("Foxglove Lane", "tv", 2015, False),
    ("Skyward Lanterns", "anime", 2017, False),
    ("Velvet Static", "movie", 2024, False),
    ("Iron Meadow", "movie", 2011, False),
    ("Midnight Cartographer", "movie", 2023, False),
]

_ROWS = [
    {
        "title": "More gentle seaside comedies",
        "sub": "Like Brass Sparrow and Windward",
        "fresh": False,
        "refs": [0, 1, 2, 3, 7],
    },
    {
        "title": "Slow-burn mysteries",
        "sub": "Like Paper Lanterns",
        "fresh": False,
        "refs": [4, 5, 6, 13, 14],
    },
    {"title": "Cosy series to settle into", "sub": "", "fresh": False, "refs": [8, 9, 10, 11]},
    {"title": "Something new: quiet Nordic dramas", "sub": "", "fresh": True, "refs": [12, 13, 6]},
]


def _card(n: int, title: str, kind: str, year: int, held: bool) -> dict[str, Any]:
    tmdb_id = 91000 + n
    media = "movie" if kind == "movie" else "tv"
    return {
        "ref": f"tmdb-{media}-{tmdb_id}",
        "tmdb_ref": f"tmdb-{media}-{tmdb_id}",
        "library_ref": f"{'movie' if media == 'movie' else 'show'}-{9000 + n}" if held else None,
        "in_library": held,
        "kind": "movie" if media == "movie" else "show",
        "media_kind": kind,
        "title": title,
        "year": year,
        "minutes": 104,
        "season_count": None,
        "genre": "Comedy",
        "reason": f"{title} keeps it light and lands its ending.",
        "reason_lead": None,
        "href": None,
        "play_href": f"/watch/play/{9000 + n}" if held and media == "movie" else None,
        "poster_url": f"/api/watch/img/tmdb/w342/stub-{n}.jpg",
        "download_state": None,
        "rating": 7.1,
    }


def answer(
    *, rows: bool = True, kinds: bool = True, top: tuple[int, ...] = (1, 0, 4, 8, 3), **over: Any
) -> dict[str, Any]:
    """A done answer as the server sends it: the library's titles first, then the others, its
    top picks *top* (places in ``_TITLES``). One from before rows comes with none."""
    titles = [t for t in _TITLES if kinds or t[1] == "movie"]
    cards = [_card(n, *t) for n, t in enumerate(titles)]
    owned = [c for c in cards if c["in_library"]]
    others = [c for c in cards if not c["in_library"]]
    order = owned + others
    place = {c["title"]: i for i, c in enumerate(order)}

    def at(refs: list[int] | tuple[int, ...]) -> list[int]:
        return [place[titles[i][0]] for i in refs if i < len(titles)]

    out: dict[str, Any] = {
        "status": "done",
        "left": 16,
        "owned": owned,
        "others": others,
        "chips": ["Under 2 hours", "From the last 5 years"],
        "instead": [],
        "heading": "Films for tonight",
        "lead": "owned",
    }
    out.update(rows=[], hero=[], thin=False, rewordings=[])
    if rows:
        out.update(
            rows=[{**r, "refs": at(r["refs"])} for r in _ROWS if at(r["refs"])],
            hero=at(top),
            thin=False,
            rewordings=[
                "Feel-good films for a quiet night",
                "Short comedies to watch tonight",
                "Clever films with a twist",
            ],
        )
    out.update(over)
    return out


def _poster(route: Any) -> None:
    n = int(route.request.url.rsplit("stub-", 1)[1].split(".")[0])
    tint = _TINTS[n % len(_TINTS)]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="342" height="513" viewBox="0 0 342 513">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{tint}"/>'
        '<stop offset="1" stop-color="#0b0b10"/></linearGradient></defs>'
        '<rect width="342" height="513" fill="url(#g)"/>'
        f'<circle cx="{120 + n * 13 % 120}" cy="{150 + n * 29 % 140}" r="70" fill="#ffffff" fill-opacity=".12"/></svg>'
    )
    route.fulfill(status=200, content_type="image/svg+xml", body=svg)


def _preview(route: Any) -> None:
    ref = route.request.url.rsplit("/", 1)[1]
    route.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps(
            {
                "ref": ref,
                "kind": "movie",
                "in_library": False,
                "download": {"request": {"url": "/api/watch/download", "body": {}}},
                "seasons": [],
                "now": {
                    "setup": "",
                    "outage": None,
                    "item": None,
                    "copy": None,
                    "evicted": None,
                    "airs": None,
                    "seasons": [],
                },
            }
        ),
    )


def stub(page: Any, replies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The AI answers each question with the next of *replies* (the last again once they run
    out); returns the bodies the page sent it."""
    sent: list[dict[str, Any]] = []

    def ask(route: Any) -> None:
        sent.append(route.request.post_data_json or {})
        reply = replies[min(len(sent), len(replies)) - 1]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(reply))

    page.route(_ASK, ask)
    page.route("**/api/watch/img/tmdb/**/stub-*", _poster)
    page.route("**/api/watch/preview/tmdb-*", _preview)
    return sent


def open_page(
    browser: Any,
    app: WatchApp,
    replies: list[dict[str, Any]],
    *,
    viewport: str = "1280",
    reduced: bool = False,
) -> tuple[Any, list[dict[str, Any]]]:
    """bob's Watch page (a viewer's: the answers left show), with the question asked and its
    answer drawn."""
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("bob"), reduced=reduced
    )
    page = context.new_page()
    sent = stub(page, replies)
    page.goto(f"{app.url}/")
    # bob is not known yet, so the check-in comes by itself over a quiet page; a field in use keeps
    # it away however slow the page is to settle.
    page.focus("#watch-search")
    capture.settle(page)
    page.fill("#watch-search", _QUESTION)
    page.press("#watch-search", "Enter")
    page.wait_for_selector(".ask .ask__line:has-text('titles')")
    return page, sent


def _names(page: Any, where: str) -> list[str]:
    return page.locator(where).evaluate_all("els => els.map(e => e.textContent.trim())")


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_the_answer_draws_its_top_picks_over_a_row_for_each_style(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = open_page(browser, watch_state, [answer()])
    try:
        # The header counts the titles and the answers left, never what is held apart.
        line = page.locator(".ask .ask__line").inner_text()
        assert line == "15 titles · 16 AI answers left today"
        # The top picks, best first, as the spotlight's carousel.
        hero = page.locator(".ask .ask__hero .rec-spot")
        assert hero.get_attribute("aria-roledescription") == "carousel"
        assert _names(page, ".ask .rec-spot__name") == [
            "The Quiet Harbour",
            "Paper Comets",
            "Glass Orchard",
            "Harbour Lights",
            "Lantern Season",
        ]
        # A title the library holds offers Play; the others, Get.
        shown = page.locator(".ask .rec-spot__slide.is-on")
        assert shown.locator(".rec-spot__get").inner_text().strip() == "Get this film"
        page.locator(".ask .rec-spot__tab").nth(1).click()
        play = page.locator(".ask .rec-spot__slide.is-on .rec-spot__get")
        assert play.inner_text().strip() == "Play"
        assert play.get_attribute("href") == "/watch/play/9000"
        # A row for each style, with its title and what of the person's it is like.
        heads = _names(page, ".ask .ask__style .watch-row__title")
        assert heads == [r["title"] for r in _ROWS]
        subs = _names(page, ".ask .ask__style .ask__style-sub")
        assert subs[0] == "Like Brass Sparrow and Windward"
        cards = _names(page, ".ask .ask__style >> nth=0 >> .watch-card__title")
        assert [c.replace("AI pick", "").strip() for c in cards] == [
            "Paper Comets",
            "The Quiet Harbour",
            "Saltwater Kings",
            "Lantern Season",
            "The Last Ferry",
        ]
        # The new style is marked as outside the person's usual.
        fresh = page.locator(".ask .ask__style.is-fresh")
        assert fresh.count() == 1
        assert fresh.locator(".ask__usual").inner_text() == "Not your usual"
        # No grid under the rows.
        assert page.locator(".ask .watch-grid .watch-card").count() == 0
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
@pytest.mark.parametrize("viewport", ["390", "1280"])
def test_play_on_a_top_pick_the_library_holds_is_one_line_as_tall_as_its_neighbours(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    # With less motion, so the picks stand still while they are measured.
    page, _ = open_page(
        browser, watch_state, [answer(top=(0, 1, 4))], viewport=viewport, reduced=True
    )
    try:
        slide = page.locator(".ask .rec-spot__slide.is-on")
        play = slide.locator(".rec-spot__get")
        assert play.inner_text().strip() == "Play"
        # Measured at one moment, as the slide may still be coming in.
        mark, word, tall, beside = play.evaluate(
            """b => {
              const box = e => {
                const r = e.getBoundingClientRect();
                return [r.x, r.y, r.width, r.height];
              };
              const word = [...b.querySelectorAll('span')]
                .find(s => !s.children.length && s.textContent === 'Play');
              const more = b.closest('.rec-spot__slide').querySelector('.rec-spot__more');
              return [box(b.querySelector('svg')), box(word), box(b)[3], box(more)[3]];
            }"""
        )
        # The icon sits beside the word, on its row, not over it.
        assert mark[0] + mark[2] <= word[0]
        assert abs((mark[1] + mark[3] / 2) - (word[1] + word[3] / 2)) < 3
        assert abs(tall - beside) < 1
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_kind_chips_narrow_the_answer_on_the_page_without_asking_the_ai(
    browser: Any, watch_state: WatchApp
) -> None:
    page, sent = open_page(browser, watch_state, [answer()])
    try:
        kinds = page.locator(".ask .refine .chip[data-kind]")
        assert _names(page, ".ask .refine .chip[data-kind]") == ["Movies", "TV", "Anime"]
        asked = len(sent)
        kinds.nth(1).click()
        assert kinds.nth(1).get_attribute("aria-pressed") == "true"
        page.wait_for_function("document.querySelectorAll('.ask .ask__style').length === 1")
        assert _names(page, ".ask .ask__style .watch-row__title") == ["Cosy series to settle into"]
        assert _names(page, ".ask .rec-spot__link") == ["Harbour Lights"]
        assert page.locator(".ask .ask__line").inner_text().startswith("3 titles")
        # Pressed again, the whole answer is back.
        kinds.nth(1).click()
        page.wait_for_function("document.querySelectorAll('.ask .ask__style').length === 4")
        assert len(sent) == asked
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_an_answer_of_one_kind_has_no_kind_chips(browser: Any, watch_state: WatchApp) -> None:
    page, _ = open_page(browser, watch_state, [answer(kinds=False)])
    try:
        assert page.locator(".ask .ask__style").count() > 0
        assert page.locator(".ask .refine .chip[data-kind]").count() == 0
        assert _names(page, ".ask .refine .chip") == [
            "Under 2 hours",
            "From the last 5 years",
            "Different picks",
        ]
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_rewording_asks_that_question(browser: Any, watch_state: WatchApp) -> None:
    page, sent = open_page(
        browser, watch_state, [answer(), answer(heading="Feel-good films", rewordings=[])]
    )
    try:
        tries = page.locator(".ask .ask__tries .chip")
        assert _names(page, ".ask .ask__tries .chip") == [
            "Feel-good films for a quiet night",
            "Short comedies to watch tonight",
            "Clever films with a twist",
        ]
        tries.first.click()
        page.wait_for_selector(".ask .ask__title:has-text('Feel-good films')")
        assert sent[-1]["q"] == "Feel-good films for a quiet night"
        assert page.input_value("#watch-search") == "Feel-good films for a quiet night"
        # The new answer offers no other ways to ask it.
        assert page.locator(".ask .ask__tries").is_hidden()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_what_you_like_is_a_button_that_opens_the_check_in_over_the_answer(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = open_page(browser, watch_state, [answer()])
    try:
        # The answer's own pill: the Recommended row under it has a What you like of its own.
        taste = page.get_by_role("region", name="AI answer").get_by_role(
            "button", name="What you like"
        )
        assert taste.evaluate("b => b.tagName") == "BUTTON"
        assert taste.locator("svg use").get_attribute("href") == "#i-sliders"
        at = page.evaluate("location.pathname + location.search")
        taste.click()
        page.wait_for_selector("dialog.ck[open]")
        # Over the answer, which stays at its own address.
        assert page.evaluate("location.pathname + location.search") == at
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_update_picks_shows_once_what_you_like_changed_and_closed_and_asks_once_when_pressed(
    browser: Any, watch_state: WatchApp
) -> None:
    page, sent = open_page(browser, watch_state, [answer(), answer(heading="Films for you, now")])
    try:
        bar = page.locator(".ask .ask__news")
        assert bar.is_hidden()
        page.get_by_role("region", name="AI answer").get_by_role(
            "button", name="What you like"
        ).click()
        page.wait_for_selector("dialog.ck[open]")
        page.evaluate("document.dispatchEvent(new CustomEvent('mm:taste-changed'))")
        # Not while the check-in is open.
        assert bar.is_hidden()
        page.keyboard.press("Escape")
        bar.wait_for()
        assert "What you like changed" in bar.inner_text()
        asked = len(sent)
        page.wait_for_timeout(600)
        assert len(sent) == asked, "nothing is asked by itself"
        bar.get_by_role("button", name="Update picks").click()
        page.wait_for_selector(".ask .ask__title:has-text('Films for you, now')")
        assert len(sent) == asked + 1
        assert not sent[-1].get("fresh") and not sent[-1].get("refine")
        assert bar.is_hidden()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_thin_answer_says_it_fits_the_question_not_yet_the_person(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = open_page(browser, watch_state, [answer(thin=True)])
    try:
        thin = page.locator(".ask .ask__thin")
        assert thin.is_visible()
        assert "These fit your question, not yet you" in thin.inner_text()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_an_answer_kept_from_before_rows_draws_as_one_grid(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = open_page(browser, watch_state, [answer(rows=False)])
    try:
        page.wait_for_function(
            "document.querySelectorAll('.ask .watch-grid .watch-card').length === 15"
        )
        assert page.locator(".ask .ask__style").count() == 0
        assert page.locator(".ask .rec-spot").count() == 0
        assert page.locator(".ask .refine .chip[data-kind]").count() == 0
        assert page.locator(".ask .ask__tries").is_hidden()
        assert (
            page.locator(".ask .ask__line").inner_text() == "15 titles · 16 AI answers left today"
        )
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_under_reduced_motion_the_top_picks_stand_still(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = open_page(browser, watch_state, [answer()], reduced=True)
    try:
        hero = page.locator(".ask .rec-spot")
        assert "is-running" not in (hero.get_attribute("class") or "")
        assert page.locator(".ask .rec-spot__pause").is_hidden()
        first = page.locator(".ask .rec-spot__tab.is-on .rec-spot__name").inner_text()
        page.wait_for_timeout(1500)
        assert page.locator(".ask .rec-spot__tab.is-on .rec-spot__name").inner_text() == first
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_an_answer_with_no_top_picks_draws_its_rows_and_no_carousel(
    browser: Any, watch_state: WatchApp
) -> None:
    page, _ = open_page(browser, watch_state, [answer(hero=[])])
    try:
        page.wait_for_function("document.querySelectorAll('.ask .ask__style').length === 4")
        assert page.locator(".ask .rec-spot").count() == 0
        assert page.locator(".ask .ask__hero").is_hidden()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["taste"], indirect=True)
def test_a_search_refused_while_mediaman_answers_a_message_says_ai_is_busy(
    browser: Any, watch_state: WatchApp
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="1280", token=watch_state.token("bob")
    )
    page = context.new_page()
    page.route(
        _ASK,
        lambda route: route.fulfill(
            status=409, json={"ok": False, "error": "chatting", "run_id": None}
        ),
    )
    try:
        page.goto(f"{watch_state.url}/")
        # Keeps the check-in that comes by itself away, as in open_page.
        page.focus("#watch-search")
        capture.settle(page)
        page.fill("#watch-search", _QUESTION)
        page.press("#watch-search", "Enter")
        ask = page.locator(".ask")
        ask.get_by_text("AI is busy just now").wait_for()
        assert ask.get_by_text("couldn’t answer").count() == 0
        assert ask.get_by_role("button", name="Try again").is_visible()
    finally:
        capture.close(page)
