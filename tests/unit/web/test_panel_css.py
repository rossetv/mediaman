"""The panel's sheets reach nothing outside the panel and hold nothing wider than a phone."""

from __future__ import annotations

import re

from tests.unit.web._css import CSS_DIR, rules

# Old rules kept word for word, as they stood over the whole page.
KEPT = "_panel_kept.css"
SHEETS = sorted(p.name for p in CSS_DIR.glob("_panel_*.css") if p.name != KEPT)
PHONE = 390
SCOPE = re.compile(r"(#you|html\.has-you)(?![\w-])")
FIXED = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?)px")


def _wide_only(where: tuple[str, ...]) -> bool:
    return any(int(n) > PHONE for w in where for n in re.findall(r"min-width:\s*(\d+)", w))


def test_the_panel_s_parts_are_among_the_sheets_checked() -> None:
    assert "_panel_parts.css" in SHEETS


def test_every_rule_of_the_panel_s_sheets_starts_in_the_panel() -> None:
    stray = [
        f"{sheet}: {sel}"
        for sheet in SHEETS
        for _, sels, _ in rules(sheet)
        if not sels[0].startswith("@")
        and not sels[0].endswith("%")
        and sels[0] not in ("from", "to")
        for sel in sels
        if not SCOPE.match(sel)
    ]
    assert stray == []


def test_no_panel_sheet_sets_a_width_wider_than_a_phone_for_every_screen() -> None:
    wide = [
        f"{sheet}: {', '.join(sels)} {{ {prop}: {value} }}"
        for sheet in SHEETS
        for where, sels, decls in rules(sheet)
        if not _wide_only(where)
        for prop, value in decls.items()
        if prop in ("width", "min-width", "flex-basis")
        and (found := FIXED.fullmatch(value))
        and float(found[1]) > PHONE
    ]
    assert wide == []


def test_setup_links_the_sheets_it_draws_with_before_the_sheets_that_follow_them() -> None:
    page = (CSS_DIR.parents[1] / "templates" / "setup_list.html").read_text(encoding="utf-8")
    linked = re.findall(r'<link rel="stylesheet" href="/static/(?:css|bundle)/([\w.]+)', page)
    start, end = linked.index("app.css"), linked.index("watch.css")
    assert linked[start + 1 : end] == [
        "_settings.css",
        "_settings_pg.css",
        "_settings_pg_panels.css",
        "_settings_ai.css",
        "_setup_checklist.css",
    ]
