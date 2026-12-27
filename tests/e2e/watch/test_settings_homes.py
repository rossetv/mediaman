"""Where Settings' things are now, in a real browser, Chromium and WebKit, at a phone's width and a
laptop's: the weekly email in one place, old addresses, the disks on Overview, every section
inside the pane, and a library's page saving both its parts with one press."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from typing import Any
from urllib.parse import unquote

import pytest
from playwright.sync_api import expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.test_downloading_views import _SIDEWAYS
from tests.e2e.watch.test_title_quality import VIEW, _press

pytestmark = pytest.mark.e2e

VIEWPORTS = ["390", "1280"]
SECTIONS = [
    "overview",
    "libraries",
    "cleanup",
    "downloading",
    "email",
    "ai",
    "tvs",
    "users",
    "connections",
]
# The card waits for NZBGet, both indexers and the services to be asked.
_ASKED_MS = 60000
_LINE = '.stx-link[data-sec="overview"] .stx-link__sub'


def _open(browser: Any, app: WatchApp, viewport: str, path: str) -> Any:
    context = capture.new_context(browser, app.url, viewport=viewport, token=app.token("amy"))
    page = context.new_page()
    page.errors = []  # type: ignore[attr-defined]
    page.on("pageerror", lambda e: page.errors.append(str(e)))  # type: ignore[attr-defined]
    page.goto(f"{app.url}{path}")
    return page


def _section(page: Any, name: str) -> None:
    page.wait_for_selector(f'.stx-sec[data-sec="{name}"].is-on')
    capture.settle(page)


def _write(page: Any, app: WatchApp, button: str, method: str, path: str) -> None:
    """Press *button* and see its write through, giving amy's password when it is asked for."""

    def wanted(response: Any) -> bool:
        return response.request.method == method and response.url.endswith(path)

    with page.expect_response(wanted) as first:
        page.click(button)
    if first.value.status == 403:
        page.wait_for_selector(".reauth-sheet")
        page.fill(".reauth-sheet input", app.people["amy"]["password"])
        with page.expect_response(wanted) as again:
            page.click(".reauth-sheet .btn--primary")
        assert again.value.status < 300, again.value.text()
    else:
        assert first.value.status < 300, first.value.text()


@pytest.mark.parametrize("watch_state", ["settings_well"], indirect=True)
@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_the_weekly_email_is_set_up_and_sent_from_the_one_section(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    outbox = watch_state.data / "mail.jsonl"
    before = len(outbox.read_text().splitlines()) if outbox.exists() else 0
    page = _open(browser, watch_state, viewport, "/settings/email")
    try:
        _section(page, "email")
        for who in ("amy", "bob", "Nora"):
            expect(page.locator("#newsletter-people li", has_text=who)).to_contain_text("Gets it")

        # Both widths share one app, and picking the day already saved leaves nothing to save.
        saved = watch_state.get_json("/api/settings", who="amy").get("scan_day")
        day = "thu" if saved == "fri" else "fri"
        page.select_option("#scan_day", day)
        _write(page, watch_state, "#btn-save", "PUT", "/api/settings")
        assert watch_state.get_json("/api/settings", who="amy")["scan_day"] == day
        expect(page.locator("#newsletter-next")).to_contain_text(day.title())

        page.click("#btn-send-newsletter")
        panel = page.locator("#newsletter-recipient-list")
        panel.get_by_role("button", name="Select none").click()
        for who in ("amy", "Nora"):
            panel.locator(".recipient-item", has_text=who).locator("input").check()
        page.click("#btn-confirm-newsletter")
        page.wait_for_selector(".ui-confirm-overlay.is-visible")
        capture.settle(page)
        page.wait_for_timeout(450)  # it takes no answer in its first moments
        _write(
            page,
            watch_state,
            ".ui-confirm-overlay button:has-text('Send weekly email')",
            "POST",
            "/api/newsletter/send",
        )
        expect(page.locator(".ui-toast")).to_contain_text("Sent to 2 recipients", timeout=60000)

        sent = [json.loads(line)["to"] for line in outbox.read_text().splitlines()[before:]]
        assert sorted(sent) == ["amy@example.test", "nora@example.test"]
        assert unquote(page.url).endswith("settings/email")
        assert page.errors == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_old_addresses_open_the_sections_their_settings_moved_to(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, "/")
    try:
        for old, home in [
            ("files", "libraries"),
            ("general", "connections"),
            ("integrations", "connections"),
            ("newsletter", "email"),
        ]:
            page.goto(f"{watch_state.url}/settings/{old}")
            _section(page, home)
            assert unquote(page.url).endswith(f"settings/{home}")
        assert page.errors == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["settings_near"], indirect=True)
@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_a_nearly_full_disk_that_can_be_cleared_is_told_plainly(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    # Far from its limit, so that the AI says nothing over the disk.
    with closing(sqlite3.connect(watch_state.data / "mediaman.db", timeout=20)) as conn, conn:
        conn.execute("UPDATE settings SET value = '100' WHERE key = 'ai_monthly_budget'")
    page = _open(browser, watch_state, viewport, "/settings/overview")
    try:
        card = page.locator("#ov-now")
        expect(card.locator(".dlg-lead")).to_have_text("All well", timeout=_ASKED_MS)
        expect(card).to_contain_text("The Films disk is almost full")
        expect(card).not_to_contain_text("Needs attention")
        films = page.locator("#ov-disks .dsk-row", has_text="Films")
        expect(films).to_contain_text(re.compile(r"Room for 30\sGB more before titles are evicted"))
        expect(page.locator("#ov-disks .dsk-row.is-low")).to_have_count(0)
        expect(page.locator(_LINE)).to_have_text("All well")
        expect(page.locator(_LINE)).not_to_have_class(re.compile(r"is-(warn|bad)"))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["settings_full"], indirect=True)
@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_a_full_disk_that_cannot_be_cleared_warns_on_overview_and_in_the_menu(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, "/settings/overview")
    try:
        card = page.locator("#ov-now")
        expect(card.locator(".dlg-now__t")).to_have_text(
            "The Films disk is almost full", timeout=_ASKED_MS
        )
        expect(card.locator(".dlg-lead")).to_have_text("Needs attention")
        expect(page.locator("#ov-disks .dsk-row.is-low")).to_contain_text("Films")
        expect(page.locator(_LINE)).to_have_text("The Films disk is almost full")
        expect(page.locator(_LINE)).to_have_class(re.compile(r"\bis-warn\b"))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["settings_well"], indirect=True)
@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_two_libraries_on_one_disk_share_one_row_and_are_counted_once(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, "/settings/overview")
    try:
        card = page.locator("#ov-disks:not(.is-loading)")
        expect(card.locator(".dsk-row")).to_have_count(2)
        shared = card.locator(".dsk-row", has_text="TV & Anime")
        expect(shared).to_contain_text("/media/anime and /media/tv")
        # 1126 GB and 3686 GB free; counted twice the second would make 8.3 TB.
        expect(card.locator(".dsk-sum b")).to_have_text(re.compile(r"^4\.7\sTB\sfree$"))
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["settings_well"], indirect=True)
def test_on_a_phone_the_menu_leads_to_the_disks_and_back(
    browser: Any, watch_state: WatchApp
) -> None:
    page = _open(browser, watch_state, "390", "/settings")
    try:
        capture.settle(page)
        overview = page.locator('.stx-link[data-sec="overview"]')
        expect(overview).to_be_visible()
        overview.click()
        _section(page, "overview")
        rows = page.locator("#ov-disks:not(.is-loading) .dsk-row")
        expect(rows).to_have_count(2)
        for row in rows.all():
            box = row.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= 390, box
        assert page.evaluate(_SIDEWAYS) == []

        page.click(".you__back")

        page.wait_for_function("() => !document.querySelector('.stx__nav').inert")
        expect(overview).to_be_visible()
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["settings_well"], indirect=True)
@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_every_section_stays_inside_the_pane_and_a_phone_goes_back_from_each(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    page = _open(browser, watch_state, viewport, "/settings")
    try:
        capture.settle(page)
        for name in SECTIONS:
            page.click(f'.stx-link[data-sec="{name}"]')
            _section(page, name)
            assert page.evaluate(_SIDEWAYS) == [], name
            wider = page.eval_on_selector(
                f'.stx-sec[data-sec="{name}"]', "el => el.scrollWidth - el.clientWidth"
            )
            assert wider <= 0, name
            if viewport == "390":
                page.click(".you__back")
                page.wait_for_function("() => !document.querySelector('.stx__nav').inert")
                capture.settle(page)
        assert page.errors == []
    finally:
        capture.close(page)


@pytest.mark.parametrize("watch_state", ["files"], indirect=True)
@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_a_library_s_page_saves_both_its_parts_with_one_press(
    browser: Any, watch_state: WatchApp, viewport: str
) -> None:
    def stored() -> tuple[list[str], str]:
        looked = watch_state.get_json("/api/settings", who="amy")["plex_libraries"]
        rules = watch_state.get_json("/api/engine/quality-files", who="amy")
        library = next(x for x in rules["libraries"] if x["plex_library_id"] == "1")
        profile = next(p for p in rules["profiles"] if p["id"] == library["profile_id"])
        return looked, profile["max_quality"]

    looked, quality = stored()
    assert "1" in looked and quality != "Bluray-2160p"
    page = _open(browser, watch_state, viewport, "/?you=settings/libraries/library-1")
    try:
        page.wait_for_selector(f"{VIEW} .stxf-own [data-tog='look']")
        capture.settle(page)
        _press(page, "[data-tog='look']")
        page.locator(f"{VIEW} [data-seg='pick'] button:text-is('4K')").click()

        page.locator("#setg-libraries-bar [data-save]").click()

        password = page.locator(".reauth-sheet input")
        password.or_(page.locator("#setg-libraries-bar.is-saved")).first.wait_for()
        if password.is_visible():
            password.fill(watch_state.people["amy"]["password"])
            password.press("Enter")
        page.wait_for_selector("#setg-libraries-bar.is-saved")
        after_looked, after_quality = stored()
        assert "1" not in after_looked
        assert after_quality == "Bluray-2160p"
        assert page.errors == []
    finally:
        capture.close(page)
