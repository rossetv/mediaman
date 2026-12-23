"""The AI card in Settings in a real browser, Chromium and WebKit: choosing the provider, which
needs a key, each job's model and thinking effort, a key saved, tested and refused, the month's
figures, no motion under reduced motion, and a phone's width. The provider's own check of a key
is answered in the browser, so nothing leaves the machine."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e

CARD = "#intg-ai"
DIALOG = ".ai2-dlg.on"
WORKS = {"ok": True}
REFUSED = {"ok": False, "error": "auth_failed", "message": "The service rejected the credentials."}


def _open(browser: Any, app: WatchApp, viewport: str = "1280", reduced: bool = False) -> Any:
    """Settings open at the AI card, signed in as amy. A key's check is answered with
    ``page.answer``, WORKS until a test changes it."""
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("amy"), reduced=reduced
    )
    page = context.new_page()
    page.answer = WORKS  # type: ignore[attr-defined]
    context.route(
        "**/api/settings/test/**",
        lambda route: route.fulfill(content_type="application/json", body=json.dumps(page.answer)),
    )
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.errors = errors  # type: ignore[attr-defined]
    page.goto(f"{app.url}/?you=settings/integrations/ai")
    page.wait_for_selector(f"{CARD}:not(.is-collapsed)")
    capture.settle(page)
    return page


def _gets_picks(app: WatchApp) -> None:
    """bob asked for a download this week and has played enough titles for picks to be made
    for him; amy, whose own history would start search's phrases, has not."""
    conn = sqlite3.connect(app.data / "mediaman.db")
    with conn:
        conn.executemany(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('bob', 'movie', ?, '2026-11-10T20:00:00+00:00')",
            [(title,) for title in "ABCDE"],
        )
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " SELECT id, 'movie', 1, '2026-12-10T20:00:00+00:00' FROM admin_users"
            " WHERE username = 'bob'"
        )
    conn.close()


def _text(page: Any, selector: str) -> str:
    return " ".join(page.inner_text(selector).replace(" ", " ").split())


def _note(page: Any, provider: str) -> str:
    return _text(page, f"[data-key-of={provider}] .ai2-note")


def _status(page: Any, provider: str) -> str:
    return _text(page, f".ai2-prov[data-prov={provider}] .ai2-prov-st")


def _row(page: Any, job: str) -> tuple[str, str]:
    """A job's row: its model and effort, and its month's estimate."""
    row = f".ai2-row[data-job={job}]"
    return _text(page, f"{row} [data-v]"), _text(page, f"{row} [data-m]")


# The fields a save would send now.
_EDITED = """() => [...document.querySelectorAll('#you input, #you select, #you textarea')]
  .filter(el => MM.settings.savebar.isEdited(el)).map(el => el.id)"""


def _is_put(response: Any) -> bool:
    return response.request.method == "PUT" and response.url.endswith("/api/settings")


def _save(page: Any, app: WatchApp, button: str = "#btn-save") -> None:
    """Press *button* and see the save through, giving amy's password when it is asked for."""
    with page.expect_response(_is_put) as first:
        page.click(button)
    if first.value.status == 403:
        page.wait_for_selector(".reauth-sheet")
        page.fill(".reauth-sheet input", app.people["amy"]["password"])
        with page.expect_response(_is_put) as again:
            page.click(".reauth-sheet .btn--primary")
        assert again.value.status == 200, again.value.text()
    else:
        assert first.value.status == 200, first.value.text()
    capture.settle(page)


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_a_provider_with_a_key_answers_once_the_switch_is_saved(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        assert _text(page, "#ai-using") == "Claude"
        assert _status(page, "anthropic") == "Connected · in use"
        page.click(".ai2-prov[data-prov=openai]")
        page.wait_for_selector(".ai2-prov[data-prov=openai][aria-checked=true]")
        assert "OpenAI takes over when you save" in _note(page, "openai")
        assert page.input_value("#ai_provider") == "openai"
        # Nothing changes until it is saved.
        assert watch_state.get_json("/api/settings", who="amy")["ai_provider"] == "anthropic"
        _save(page, watch_state)
        assert watch_state.get_json("/api/settings", who="amy")["ai_provider"] == "openai"
        page.wait_for_function("() => document.getElementById('ai-using').textContent === 'OpenAI'")
        assert _status(page, "openai") == "Connected · in use"
        assert _status(page, "anthropic") == "Connected"
        assert page.errors == []
    finally:
        page.context.close()


def test_a_key_saved_turns_the_ai_on_and_a_provider_without_one_is_not_switched_to(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        assert page.is_hidden("#ai-using")
        assert "Paste a key to turn the AI on" in _note(page, "openai")
        page.fill("#openai_api_key", "sk-e2e-typed")
        _save(page, watch_state, "[data-key-of=openai] [data-ai-key-btn]")
        assert watch_state.get_json("/api/settings", who="amy")["openai_api_key"] == "****"
        page.wait_for_function("() => document.getElementById('ai-using').textContent === 'OpenAI'")
        assert page.is_visible("[data-key-of=openai] .inp-saved")
        assert _note(page, "openai").startswith("Saved. Replace it with a new key")

        page.click(".ai2-prov[data-prov=anthropic]")
        page.wait_for_selector("[data-key-of=anthropic]:not([hidden])")
        assert _status(page, "anthropic") == "Needs a key"
        note = _note(page, "anthropic")
        assert "Paste a key to switch to Claude" in note and "OpenAI keeps answering" in note
        # The choice is not one a save could send: the provider stays OpenAI, nothing to save.
        assert page.input_value("#ai_provider") == "openai"
        assert page.evaluate(_EDITED) == []
        assert _text(page, "#ai-using") == "OpenAI"
        assert page.errors == []
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_each_job_keeps_the_model_and_effort_chosen_for_it_and_cancel_keeps_none(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    try:
        assert _row(page, "picks")[0] == "Claude Opus 5.5 · Medium thinking"
        page.click(".ai2-row[data-job=picks]")
        page.wait_for_selector(DIALOG)
        assert _text(page, "#ai2-dlg-t") == "Recommendations"
        assert page.get_attribute(".ai2-model[data-id=claude-opus-5-5]", "aria-checked") == "true"
        page.click(".ai2-model[data-id=claude-sonnet-5-5]")
        page.click(".ai2-seg-btn[data-effort=high]")
        page.click(f"{DIALOG} [data-done]")
        page.wait_for_selector(DIALOG, state="detached")
        assert _row(page, "picks")[0] == "Claude Sonnet 5.5 · High thinking"

        page.click(".ai2-row[data-job=search]")
        page.wait_for_selector(DIALOG)
        page.click(".ai2-model[data-id=claude-fable-5-2]")
        page.keyboard.press("Escape")
        page.wait_for_selector(DIALOG, state="detached")
        assert _row(page, "search")[0] == "Claude Haiku 5.5 · Low thinking"

        _save(page, watch_state)
        saved = watch_state.get_json("/api/settings", who="amy")
        assert saved["anthropic_model"] == "claude-sonnet-5-5"
        assert saved["anthropic_picks_effort"] == "high"
        # Cancelled: still unsaved, so the default it was.
        assert saved.get("anthropic_search_model") in (None, "claude-haiku-5-5")
        # OpenAI's choices are its own.
        assert saved.get("openai_model") in (None, "", "gpt-6.2-sol")
        assert page.errors == []
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_a_key_tested_says_it_works_and_a_refused_one_is_marked_on_its_provider(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state)
    test = "[data-key-of=anthropic] [data-ai-key-btn]"
    try:
        assert page.is_visible("[data-key-of=anthropic] .inp-saved")
        page.click(test)
        page.wait_for_selector("[data-key-of=anthropic] .ai2-note.is-ok")
        assert _note(page, "anthropic") == "The key works."

        page.answer = REFUSED  # type: ignore[attr-defined]
        page.click(test)
        page.wait_for_selector("[data-key-of=anthropic] .ai2-note.is-err")
        note = _note(page, "anthropic")
        assert note.startswith("Claude refused this key.")
        assert "console.anthropic.com/settings/keys" in note
        assert _status(page, "anthropic") == "Key refused"
        assert _status(page, "openai") == "Connected"
        assert page.errors == []
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_the_month_s_calls_and_each_job_s_estimate_are_shown_and_follow_the_effort(
    browser: Any, watch_state: WatchApp
) -> None:
    _gets_picks(watch_state)
    page = _open(browser, watch_state)
    try:
        assert _text(page, "#ai2-usage") == ("This month · 14 calls (Claude $0.96, OpenAI $0.12)")
        assert _text(page, "#ai2-budget p") == "$1.08 of $200 this month"
        # Opus writes more for its picks than the others, as measured: a run each day for the one
        # person they are made for, and those they ask for. Search as people usually use it, and at
        # its daily limits.
        assert _row(page, "picks")[1] == "about $21 a month"
        assert _row(page, "search")[1] == "about $0.12 a month, at most $0.85"
        page.click(".ai2-row[data-job=picks]")
        page.wait_for_selector(DIALOG)
        opus = ".ai2-model[data-id=claude-opus-5-5]"
        assert _text(page, f"{opus} .ai2-model-c") == "~$21 / mo"
        assert _text(page, f"{opus} .ai2-model-p") == "$4 in · $20 out"
        page.click(".ai2-seg-btn[data-effort=high]")
        assert _text(page, f"{opus} .ai2-model-c") == "~$31 / mo"
        assert "About $31 a month." in _text(page, ".ai2-say")
        page.click(f"{DIALOG} [data-done]")
        page.wait_for_selector(DIALOG, state="detached")
        assert _row(page, "picks")[1] == "about $31 a month"
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_switching_choosing_and_folding_move_only_without_reduced_motion(
    browser: Any, watch_state: WatchApp, frames: Path, reduced: bool
) -> None:
    page = _open(browser, watch_state, reduced=reduced)
    # A box that grows or shrinks moves everything under it.
    moving = capture.MOVING | {"height", "max-height", "grid-template-rows"}

    def press(selector: str) -> None:
        # What the press starts is held at its first moment: a slow machine would otherwise
        # read the page after a motion this short has ended, and see none.
        page.evaluate(capture.HOLD_AT_CLICK)
        page.click(selector)

    steps = {
        "provider": lambda: press(".ai2-prov[data-prov=openai]"),
        "chooser": lambda: press(".ai2-row[data-job=picks]"),
        "fold": lambda: press("#ai2-more-btn"),
    }
    try:
        for name, action in steps.items():
            taken = capture.step_frames(
                page,
                action,
                frames,
                name=f"ai-{name}",
                state="ai_anthropic",
                viewport="1280",
                reduced=reduced,
                frames=2,
            )
            capture.settle(page)
            if reduced:
                assert taken.properties & moving == set(), (name, taken.properties)
            else:
                assert taken.properties & moving, (name, taken.properties)
            if name == "chooser":
                page.keyboard.press("Escape")
                page.wait_for_selector(DIALOG, state="detached")
                capture.settle(page)
        assert page.get_attribute("#ai2-more-btn", "aria-expanded") == "true"
        # More settings, in the AI features card, opens as the folds here do.
        page.goto(f"{watch_state.url}/?you=settings/general")
        page.wait_for_selector("#aio-cost:not(:empty)")
        capture.settle(page)
        taken = capture.step_frames(
            page,
            lambda: press("#aio-more-toggle"),
            frames,
            name="ai-options-more",
            state="ai_anthropic",
            viewport="1280",
            reduced=reduced,
            frames=2,
        )
        capture.settle(page)
        assert bool(taken.properties & moving) is not reduced, taken.properties
        assert page.eval_on_selector("#aio-more", "d => d.open")
        assert page.inner_text("#aio-more-toggle").strip() == "Fewer settings"
        assert page.errors == []
    finally:
        page.context.close()


# What is drawn wrong inside *sel*: a part outside it or the screen, text cut off, and two
# parts of one provider, job or model drawn over each other.
_FLAWS = """sel => {
  const box = document.querySelector(sel).getBoundingClientRect();
  const out = [];
  const seen = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !el.closest('[hidden], .sr-only'); };
  if (box.left < 0 || box.right > innerWidth) out.push(sel + ' leaves the screen');
  for (const el of document.querySelectorAll(sel + ' *')) {
    if (!seen(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.left < box.left - 1 || r.right > box.right + 1) out.push('outside: ' + el.className);
    if (!el.children.length && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== 'visible') out.push('cut: ' + el.className);
  }
  for (const row of document.querySelectorAll(sel + ' :is(.ai2-prov, .ai2-row, .ai2-model)')) {
    const parts = [...row.children].filter(seen).map(el => [el.className, el.getBoundingClientRect()]);
    parts.forEach(([n, a], i) => parts.slice(i + 1).forEach(([m, b]) => {
      if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1) out.push('over: ' + n + ' / ' + m);
    }));
  }
  return out;
}"""


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_on_a_phone_the_card_fits_and_the_chooser_is_a_sheet_at_the_foot_of_the_screen(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, viewport="390")
    try:
        assert page.evaluate(_FLAWS, CARD) == []
        # Each job reads down, label, model, estimate, in the width of the screen.
        k, v, m = (
            page.locator(f".ai2-row[data-job=picks] {s}").bounding_box()
            for s in (".ai2-row-k", "[data-v]", "[data-m]")
        )
        assert k["y"] + k["height"] <= v["y"] + 1 and v["y"] + v["height"] <= m["y"] + 1
        assert abs(k["x"] - v["x"]) <= 1 and abs(v["x"] - m["x"]) <= 1

        page.click(".ai2-row[data-job=picks]")
        page.wait_for_selector(DIALOG)
        capture.settle(page)
        assert page.evaluate(_FLAWS, DIALOG) == []
        sheet = page.locator(DIALOG).bounding_box()
        assert sheet["y"] >= 0 and abs(sheet["y"] + sheet["height"] - 844) <= 1
        assert sheet["x"] <= 0 and sheet["width"] >= 390
        done = page.locator(f"{DIALOG} [data-done]").bounding_box()
        top = page.evaluate(
            "([x, y]) => !!document.elementFromPoint(x, y).closest('[data-done]')",
            [done["x"] + done["width"] / 2, done["y"] + done["height"] / 2],
        )
        assert top
        assert page.errors == []
    finally:
        page.context.close()


@pytest.mark.parametrize("watch_state", ["ai_anthropic"], indirect=True)
def test_the_ai_options_step_save_and_move_the_estimate_on_both_cards(
    browser: Any, watch_state: WatchApp
) -> None:
    _gets_picks(watch_state)
    page = _open(browser, watch_state)
    try:
        picks_row = ".ai2-row[data-job=picks] [data-m]"
        assert page.text_content(picks_row) == "about $21 a month"
        page.goto(f"{watch_state.url}/?you=settings/general")
        page.wait_for_selector("#aio-cost:not(:empty)")
        # Every number waits in More settings, shut while each is its default; the keys open it.
        assert not page.eval_on_selector("#aio-more", "d => d.open")
        assert not page.is_visible("#ai_picks_per_person")
        page.focus("#aio-more-toggle")
        page.keyboard.press("Enter")
        capture.settle(page)
        assert page.eval_on_selector("#aio-more", "d => d.open")
        page.focus("#ai_picks_per_person")
        page.keyboard.press("End")
        more = "#ai_picks_per_person ~ [data-aio-by='1']"
        assert page.input_value("#ai_picks_per_person") == "40"
        assert page.is_disabled(more)
        assert _text(page, "[data-aio-reset=ai_picks_per_person]") == "Reset to 14"
        # Forty kept of sixty asked: the picks cost more, on this card and on the AI card.
        assert page.text_content(picks_row) == "about $33 a month"
        assert "$33 for picks" in _text(page, "#aio-cost")
        page.fill("#ai_phrases", "0")
        page.press("#ai_phrases", "Tab")
        assert _text(page, "#ai_phrases-unit") == "Off"
        # New picks every 3 days rather than each day: fewer made, so they cost less.
        page.click("[data-aio-every='3']")
        assert page.get_attribute("[data-aio-every='3']", "aria-checked") == "true"
        assert _text(page, "#aio-when").startswith("New picks are made every 3 days")
        assert page.text_content(picks_row) == "about $13 a month"
        _save(page, watch_state)
        saved = watch_state.get_json("/api/settings", who="amy")
        assert (saved["ai_picks_per_person"], saved["ai_phrases"]) == (40, 0)
        assert saved["ai_picks_every_days"] == 3
        # Served again with numbers off their defaults, More settings is still shut.
        page.reload()
        page.wait_for_selector("#aio-cost:not(:empty)")
        assert not page.eval_on_selector("#aio-more", "d => d.open")
        page.click("#aio-more-toggle")
        capture.settle(page)
        # Shut again, a save refused for a number in it opens it and puts the focus there.
        page.fill("#ai_answer_titles", "40")
        page.click("#aio-more-toggle")
        capture.settle(page)
        assert not page.eval_on_selector("#aio-more", "d => d.open")
        refusal = {"detail": [{"loc": ["body", "ai_answer_titles"], "msg": "too many"}]}
        page.route(
            "**/api/settings",
            lambda route: (
                route.fulfill(status=422, content_type="application/json", body=json.dumps(refusal))
                if route.request.method == "PUT"
                else route.continue_()
            ),
        )
        page.click("#btn-save")
        page.wait_for_selector("#ai_answer_titles[aria-invalid=true]")
        assert page.eval_on_selector("#aio-more", "d => d.open")
        assert page.evaluate("document.activeElement.id") == "ai_answer_titles"
        assert page.errors == []
    finally:
        page.context.close()
