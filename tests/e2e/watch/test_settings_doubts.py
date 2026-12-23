"""Settings' Quality & Files on a phone, Chromium and WebKit: where the files that may be another
title's open, that what is asked next, and what went wrong, is seen whole, and that the question of
an empty folder is in view. What the server says of them is made up here."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = [pytest.mark.e2e, pytest.mark.parametrize("watch_state", ["files"], indirect=True)]

FILMS = [
    {
        "file_id": n, "shown": f"s{n}", "film": True, "title_id": n, "season_number": None,
        "series_title": f"{name} (2019)", "episode_number": None, "title": None, "episodes": 1,
        "which": "", "asks": True,
        "reason": f"This may be another film of the same name, {name} (2021). Replace it, or keep it?",
    }
    for n, name in enumerate(("Salt Lantern", "Ember Road", "Copper Tide", "Night Signal"), 1)
]  # fmt: skip
# Whether a press anywhere on either button of a file reaches that button.
REACHED = """(key) => [...document.querySelectorAll(`[data-file='${key}'] button`)].filter((b) => {
  const r = b.getBoundingClientRect();
  return b.contains(document.elementFromPoint(r.x + r.width / 2, r.bottom - 2)) &&
    b.contains(document.elementFromPoint(r.x + r.width / 2, r.top + 2)); }).length === 2"""
# Whether the first file's button, or the last button *selector* finds, has stood in one place longer
# than a press is refused after a move. That last one is kept at the foot of the view: it is scrolled
# there after it is looked at, and does not stand still while a look finds the view pulled away.
STILL = """(selector) => { const all = document.querySelectorAll(selector || '.stxl-file button');
  const b = all[selector ? all.length - 1 : 0];
  const r = b.getBoundingClientRect();
  const at = r.top + ',' + r.left;
  const view = b.closest('.stx__body');
  const pulled = selector && view.scrollHeight - view.clientHeight - view.scrollTop > 1;
  if (pulled || window.stoodAt !== at) [window.stoodAt, window.stoodSince] = [at, performance.now()];
  if (selector) view.scrollTop = view.scrollHeight;
  return performance.now() - window.stoodSince > 450; }"""


def _open(browser: Any, app: WatchApp, *, fails: bool = False) -> Any:
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, reduced_motion="reduce"
    )  # fmt: skip
    context.add_cookies([{"name": "session_token", "value": app.token("amy"), "url": app.url}])
    left = list(FILMS)

    def with_films(route: Any) -> None:
        got = route.fetch()
        body = got.json()
        if "doubts" in body:
            body["doubts"] |= {"other_files": len(left), "files_to_check": len(left)}
        else:
            body["others"] = left
        route.fulfill(response=got, body=json.dumps(body))

    def answered(route: Any) -> None:
        if fails:
            route.fulfill(status=500, content_type="application/json", body="{}")
            return
        left[:] = [x for x in left if not route.request.url.endswith(f"/{x['file_id']}")]
        body = {"ok": True, "reason": "", "looked_for": True, "others": left}
        route.fulfill(content_type="application/json", body=json.dumps(body))

    context.route("**/api/engine/quality-files", with_films)
    context.route("**/api/engine/numbering-review", with_films)
    context.route("**/api/engine/other-films/*", answered)
    page = context.new_page()
    page.goto(f"{app.url}/?you=settings/files")
    page.get_by_role("button", name="4 titles to check").tap()
    page.wait_for_selector(".stxl-file")
    capture.settle(page)
    # A person's first press, not one made while the list is still opening.
    page.wait_for_function(STILL)
    return page


def test_the_titles_open_in_view_and_no_message_covers_the_next_question(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    head = page.get_by_role("heading", name="Files that may be another title’s").bounding_box()
    # Below the pane's bar, and as high as the list's end lets it be.
    assert 60 < head["y"] < 422

    for n, press in ((1, "keep"), (2, "replace"), (3, "keep")):
        page.locator(f"[data-file='other-films/{n}'] [data-settle={press}]").tap()
        page.wait_for_selector(f"[data-file='other-films/{n}']", state="detached")
        page.wait_for_selector(f".ui-toast.is-visible:has-text('{FILMS[n - 1]['series_title']}')")
        # Sooner than the message goes by itself.
        page.wait_for_function(REACHED, arg=f"other-films/{n + 1}", timeout=2000)
        assert page.locator(".ui-toast.is-visible").count() > 0
        # A person's next press, not the second of a double tap.
        page.wait_for_timeout(450)
    page.context.close()


def test_why_an_answer_failed_is_seen_at_the_foot_of_the_list(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, fails=True)
    last = page.locator("[data-file='other-films/4']")
    # Its buttons end where the screen does, so that what is said below them starts out of sight.
    last.evaluate(
        """(li) => { const box = li.closest('.stx__body');
        box.scrollTop += li.querySelector('button').getBoundingClientRect().bottom + 4 - innerHeight; }"""
    )
    last.locator("[data-settle=keep]").tap()
    said = last.locator(".stxl-err")
    said.wait_for()
    page.wait_for_function(
        "(p) => p.getBoundingClientRect().bottom <= innerHeight", arg=said.element_handle(), timeout=2000
    )  # fmt: skip
    page.context.close()


def test_a_folder_that_waits_is_asked_about_in_view_as_its_library_opens(
    browser: Any, watch_state: WatchApp
) -> None:
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, reduced_motion="reduce"
    )  # fmt: skip
    context.add_cookies(
        [{"name": "session_token", "value": watch_state.token("amy"), "url": watch_state.url}]
    )
    waits = [True]

    def with_question(route: Any) -> None:
        got = route.fetch()
        body = got.json()
        for root in body["roots"]:
            root["asks"] = waits[0] and "1" in root["libraries"]
        route.fulfill(response=got, body=json.dumps(body))

    def answered(route: Any) -> None:
        waits[0] = False
        route.fulfill(content_type="application/json", body='{"ok": true}')

    context.route("**/api/engine/quality-files", with_question)
    context.route("**/api/engine/roots/*/connected", answered)
    page = context.new_page()
    page.goto(f"{watch_state.url}/?you=settings/files/library-1")
    question = page.get_by_text("Is its disk connected?")
    question.wait_for()
    capture.settle(page)

    yes = page.get_by_role("button", name="Yes, it is")
    box = yes.bounding_box()
    assert box["y"] + box["height"] < 844  # without scrolling

    yes.tap()
    question.wait_for(state="hidden")


def _question(series_id: int, title: str) -> dict[str, Any]:
    other = f"{title} (2024)"
    none = {"files": 0, "downloads": 0, "bytes": 0}
    return {
        "file_id": series_id, "shown": "s", "series_id": series_id, "title": f"{title} (2005)",
        "other": other, "other_in_library": True, "state": "asks", "reading": None,
        "reason": f"13 files here may be {other}.", "files": 13, "ours": 0, "theirs": 0,
        "untold": 13, "kept": 0, "replacing": 0, "elsewhere": 0, "seasons": [], "move": None,
        "replace": {"theirs": none, "untold": none, "may_remove": False}, "keep": {"files": 13},
    }  # fmt: skip


@pytest.mark.parametrize(("gap", "taps"), [(150, 4), (200, 3), (250, 3)])
def test_a_run_of_taps_on_keep_settles_one_show_and_a_tap_after_a_pause_the_next(
    browser: Any, watch_state: WatchApp, gap: int, taps: int
) -> None:
    context = capture.new_context(
        browser, watch_state.url, viewport="390", token=watch_state.token("amy"), reduced=True
    )
    left = [
        _question(31, "Salt Lantern"),
        _question(44, "Ember Road"),
        _question(52, "Copper Tide"),
    ]
    kept: list[str] = []

    def said(route: Any) -> None:
        got = route.fetch()
        body = got.json()
        if "doubts" in body:
            body["doubts"] |= {"other_files": 3, "files_to_check": 3}
        else:
            body |= {"others": [], "shows": left, "moves": []}
        route.fulfill(response=got, body=json.dumps(body))

    def answered(route: Any) -> None:
        kept.append(route.request.url)
        left[:] = [q for q in left if not route.request.url.endswith(f"/{q['file_id']}")]
        body = {"ok": True, "others": [], "shows": left, "moves": []}
        route.fulfill(content_type="application/json", body=json.dumps(body))

    context.route("**/api/engine/quality-files", said)
    context.route("**/api/engine/numbering-review", said)
    context.route("**/api/engine/mixed-shows/*", answered)
    page = context.new_page()
    try:
        page.goto(f"{watch_state.url}/?you=settings/files")
        page.get_by_role("button", name="3 titles to check").tap()
        keep = page.locator(".stxl-mix [data-answer=keep]")
        keep.first.wait_for()
        capture.settle(page)
        # The last card at the foot of the view: with it gone, the one above comes down to its place.
        # A first press, not one made while the list is still opening.
        page.wait_for_function(STILL, arg=".stxl-mix [data-answer=keep]")
        box = keep.last.bounding_box()
        where = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.clock.pause_at(page.evaluate("() => Date.now() / 1000 + 1"))

        page.touchscreen.tap(*where)
        page.locator(".stxl-mix").nth(2).wait_for(state="detached")
        under = keep.last.bounding_box()
        assert under["y"] == pytest.approx(
            box["y"], abs=2
        )  # the next card's Keep, under the finger
        for _ in range(taps - 1):
            page.clock.run_for(gap)
            page.touchscreen.tap(*where)
        page.clock.run_for(100)
        assert len(kept) == 1

        page.clock.run_for(700)
        with page.expect_request("**/api/engine/mixed-shows/44"):
            page.touchscreen.tap(*where)
    finally:
        capture.close(page)
