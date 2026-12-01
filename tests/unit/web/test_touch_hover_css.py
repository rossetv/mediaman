"""A finger leaves what it tapped under :hover until it taps elsewhere, so a phone or a tablet must
never be shown a hover: every :hover the web app's sheets hold sits inside `@media (hover: hover)`.

The TV's sheets are left out: a TV is worked by a pointer remote, whose hover is its only feedback,
on browsers too old to know the `hover` media feature."""

from __future__ import annotations

from pathlib import Path

from mediaman.web.bundles import BUNDLES
from tests.unit.web._css import CSS_DIR, rules

TV = {Path(f).name for f in BUNDLES["tv.css"]}


def test_nothing_in_the_web_app_stays_lit_after_a_finger_lifts() -> None:
    sheets = sorted(p.name for p in CSS_DIR.glob("*.css") if p.name not in TV)
    unguarded = [
        f"{sheet}: {sel}"
        for sheet in sheets
        for where, sels, _ in rules(sheet)
        if not any("(hover: hover)" in w for w in where)
        for sel in sels
        if ":hover" in sel
    ]
    assert not unguarded, "would stay lit after a tap:\n" + "\n".join(unguarded)


def test_a_hover_selector_is_written_once_per_condition_in_a_sheet() -> None:
    sheets = sorted(p.name for p in CSS_DIR.glob("*.css") if p.name not in TV)
    seen: dict[tuple[str, tuple[str, ...], str], int] = {}
    for sheet in sheets:
        for where, sels, _ in rules(sheet):
            for sel in sels:
                if ":hover" in sel and any("(hover: hover)" in w for w in where):
                    key = (sheet, where, sel)
                    seen[key] = seen.get(key, 0) + 1
    repeated = [f"{sheet}: {sel}" for (sheet, _, sel), n in seen.items() if n > 1]
    assert not repeated, "one rule per hover selector, merge these:\n" + "\n".join(repeated)
