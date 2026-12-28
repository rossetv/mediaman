"""Rules every field, switch and select keeps, on whichever page it stands."""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.web._css import SIZE_16

CSS = Path(__file__).parents[3] / "src" / "mediaman" / "web" / "static" / "css"


def _strip(sheet: str) -> str:
    return re.sub(r"/\*.*?\*/", "", (CSS / sheet).read_text(), flags=re.S)


def test_every_select_draws_its_own_chevron_clear_of_the_edge() -> None:
    forms = re.sub(r"/\*.*?\*/", "", (CSS / "_forms.css").read_text(), flags=re.S)
    rule = re.search(r"select\.inp \{([^{}]*)\}", forms)
    assert rule and "appearance: none" in rule.group(1)
    assert "background-position: right" in rule.group(1)
    forced = re.search(r"@media \(forced-colors: active\) \{[^{}]*\{([^{}]*)\}", forms)
    assert forced and "appearance: auto" in forced.group(1)


def test_no_field_rule_wipes_the_select_chevron() -> None:
    for sheet in ("_forms.css", "_settings_pg.css", "_watch_list.css"):
        css = re.sub(r"/\*.*?\*/", "", (CSS / sheet).read_text(), flags=re.S)
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            fields = [p.strip() for p in head.split(",")]
            if any(re.search(r"(\.inp)(:focus)?$", f) for f in fields):
                shorthand = re.search(r"(?<![\w-])background\s*:", body)
                assert not shorthand or "background-image" in body, (sheet, fields)


def test_a_switch_shows_in_forced_colours_and_no_page_redraws_its_thumb() -> None:
    forms = re.sub(r"/\*.*?\*/", "", (CSS / "_forms.css").read_text(), flags=re.S)
    blocks = re.findall(r"@media \(forced-colors: active\) \{((?:[^{}]*\{[^{}]*\})*)", forms)
    rules = {
        head.strip(): body
        for block in blocks
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", block)
    }
    assert "border: 1px solid CanvasText" in rules[".tog"]
    assert "background: CanvasText" in rules[".tog::after"]
    assert "Highlight" in rules[".tog.on"] and "Highlight" in rules[".tog.on::after"]
    # A later, more specific thumb would paint over the one above.
    for sheet in CSS.glob("*.css"):
        if sheet.name != "_forms.css":
            css = re.sub(r"/\*.*?\*/", "", sheet.read_text(), flags=re.S)
            assert not re.search(r"\.tog(\.on)?::after", css), sheet.name


def test_a_long_user_name_wraps_in_the_password_dialog() -> None:
    css = (CSS / "_settings_pg.css").read_text()
    title = re.search(r"\.reauth-title \{([^{}]*)\}", css)
    assert title and "overflow-wrap: anywhere" in title.group(1)


def test_the_search_field_is_16px_at_every_width() -> None:
    css = _strip("_search_field.css")
    base = re.search(r"\n\.hx-search input \{([^{}]*)\}", css)
    assert base and re.search(f"font-size: {SIZE_16};", base.group(1))
    # no rule, at any width or pointer, makes it smaller
    for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if ".hx-search input" in head and "font-size" in body:
            assert re.search(f"font-size: {SIZE_16}", body), head


def test_the_years_select_is_16px_where_touch_would_zoom() -> None:
    for sheet, field in (("_watch_explore.css", r"\.explore-years__select"),):
        css = _strip(sheet)
        pattern = (
            r"@media \(max-width: 639\.98px\), \(pointer: coarse\) \{\s*"
            + field
            + r" \{[^{}]*font-size: "
            + SIZE_16
        )
        assert re.search(pattern, css), sheet


def test_the_setup_pages_have_finger_tall_targets_on_touch_and_dark_field_parts() -> None:
    for sheet, targets in (
        ("_settings_pg_panels.css", (".btn--sm",)),
        ("_settings_pg.css", (".inp", ".reauth-actions .btn")),
    ):
        css = _strip(sheet)
        blocks = re.findall(r"@media [^{]*\(pointer: coarse\)[^{]*\{((?:[^{}]*\{[^{}]*\})*)", css)
        tall = [
            part.strip()
            for block in blocks
            for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", block)
            if "min-height: 44px" in body
            for part in head.split(",")
        ]
        for target in targets:
            assert any(part.endswith(target) for part in tall), (sheet, target)
    page = re.search(r"\.setg-pg\s*\{([^{}]*)\}", _strip("_settings_pg.css"))
    assert page and "color-scheme: dark" in page.group(1)
