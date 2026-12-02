"""The storage meter and the profile button light inside the island under a pointer, the keyboard,
a press and an open panel, without moving anything beside them, and never stick after a tap on a
touch screen. The island's swell round them is nav.js's (test_nav_js.py)."""

from __future__ import annotations

import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[3] / "src" / "mediaman" / "web" / "static" / "css"
BUTTONS = (".profile-btn", ".space-meter")
# What may change under a pointer: nothing that takes room, so nothing beside it moves.
ROOMLESS = {
    "opacity",
    "transform",
    "color",
    "filter",
    "background",
    "background-color",
    "outline-color",
}


def _rules(name: str) -> list[tuple[str, list[str], dict[str, str]]]:
    """(the at-rules round it, its selectors, its declarations) for every rule of a sheet."""
    css = re.sub(r"/\*.*?\*/", "", (CSS / name).read_text(encoding="utf-8"), flags=re.S)
    out, stack, start = [], [], 0
    for m in re.finditer(r"[{}]", css):
        head = css[start : m.start()].strip()
        if m.group() == "{":
            if head.startswith("@"):
                stack.append(head)
                start = m.end()
                continue
            end = css.index("}", m.end())
            body = css[m.end() : end]
            decls = {
                k.strip(): v.strip()
                for k, v in (d.split(":", 1) for d in body.split(";") if ":" in d)
            }
            out.append((" ".join(stack), [s.strip() for s in head.split(",")], decls))
            start = end + 1
        elif m.start() >= start:
            if stack:
                stack.pop()
            start = m.end()
    return out


def _all() -> list[tuple[str, list[str], dict[str, str]]]:
    return _rules("_nav.css") + _rules("_watch_space.css")


def _decls(selector: str, media: str = "", sheet: str = "") -> dict[str, str]:
    found: dict[str, str] = {}
    for at, sels, decls in _rules(sheet) if sheet else _all():
        if selector in sels and at == media:
            found.update(decls)
    return found


def test_a_pointer_left_on_either_after_a_tap_lights_nothing() -> None:
    for at, sels, _ in _all():
        if "prefers-reduced-motion: reduce" in at:
            continue  # what reduced motion takes back lights nothing
        for sel in sels:
            if any(sel.startswith(b) for b in BUTTONS) and ":hover" in sel:
                assert "(hover: hover)" in at, f"{sel} would stay lit after a tap"


def test_the_keyboard_a_press_and_an_open_panel_below_the_bar_light_the_item() -> None:
    for button in BUTTONS:
        assert (
            _decls(f"{button}:focus-visible::before", "@media (hover: hover)").get("opacity") == "1"
        )
        assert _decls(f"{button}:active::before").get("opacity") == "1"
    # Open, it stays lit only where its panel lies below the bar: not a phone's sheet over the
    # page, nor the pane Watch opens over the bar itself.
    wide = "@media (min-width: 700px)"
    assert _decls('.space-meter[aria-expanded="true"]::before', wide).get("opacity") == "1"
    assert (
        _decls('.nav-glass:not(.wbar) .profile-btn[aria-expanded="true"]::before', wide).get(
            "opacity"
        )
        == "1"
    )
    assert not _decls('.profile-btn[aria-expanded="true"]::before')
    assert not _decls('.space-meter[aria-expanded="true"]::before')


def test_the_light_stays_inside_the_island_with_no_outline_or_shadow_of_its_own() -> None:
    for button in BUTTONS:
        lit = _decls(f"{button}::before", sheet="_nav.css")
        assert lit.get("inset") == "0"
        assert "border" not in lit and "box-shadow" not in lit
        # It fades; nothing grows.
        assert "transform" not in lit and "transform" not in lit.get("transition", "")


def test_what_lights_under_a_pointer_takes_no_room() -> None:
    hovered = [
        (sel, decls)
        for at, sels, decls in _all()
        for sel in sels
        if any(sel.startswith(b) for b in BUTTONS) and ":hover" in sel
    ]
    assert len(hovered) >= 4
    for sel, decls in hovered:
        assert set(decls) <= ROOMLESS, f"{sel} sets {set(decls) - ROOMLESS}"


def test_reduced_motion_keeps_still_what_grows_inside_them() -> None:
    reduce = {
        s
        for at, sels, decls in _all()
        if "prefers-reduced-motion: reduce" in at and decls.get("transform") == "none"
        for s in sels
    }
    for _at, sels, decls in _all():
        for sel in sels:
            inside = any(sel.startswith(b) for b in BUTTONS) and " " in sel
            if inside and (":hover" in sel or ":focus-visible" in sel) and "transform" in decls:
                assert sel in reduce, f"{sel} grows under reduced motion"


def test_the_pill_s_percent_is_as_heavy_as_the_words_beside_it():
    css = (CSS / "_nav.css").read_text(encoding="utf-8")

    assert re.search(r"\.dl-chip__say > b \{ font-weight: 600; \}", css)


def test_nothing_in_the_bar_a_swell_at_the_screen_s_edge_among_them_makes_the_page_wider() -> None:
    assert _decls(".nav-glass", sheet="_nav.css").get("overflow-x") == "clip"


def test_the_phone_s_bar_once_scrolled_is_wholly_opaque() -> None:
    drawn = _decls(".nav-glass::before", "@media (max-width: 699.98px)", "_nav.css")
    assert drawn["background"] == "var(--g-opaque)"


def test_a_chip_slot_the_server_drew_open_is_as_wide_as_its_chip_before_the_script_sets_a_width() -> (
    None
):
    open_slot = _decls(".dl-chip-slot.is-on:not([style])", sheet="_nav.css")
    assert open_slot["width"] == "auto"
