"""How the rows of the Profile page feel under a finger and a pointer."""

from __future__ import annotations

from tests.unit.web._css import px, rules, style

# The rules the Profile page shares, then the panel's parts and its own.
SHEETS = ("_panel_kept.css", "_panel_parts.css", "_panel_profile.css")


def test_a_hover_lights_a_row_only_where_there_is_a_pointer_to_hover_with() -> None:
    # A tap on a phone leaves :hover on, so a hover rule outside the media query would stay lit.
    found = [(media, sels) for sheet in SHEETS for media, sels, _ in rules(sheet)]
    assert not [s for media, sels in found if media == () for s in sels if ":hover" in s]
    lit = [s for media, sels in found if media == ("(hover: hover)",) for s in sels]
    assert any(".yo-row" in s and ":hover" in s for s in lit)


def test_the_keyboard_ring_on_a_row_is_drawn_and_its_group_does_not_clip_it() -> None:
    row = "#you .setg-pg :is(.yo-row, .gl-row):is(a, button):focus-visible::before"
    ring = style(row, "_panel_parts.css")
    assert ring["opacity"] == "1" and "var(--g-focus)" in ring["box-shadow"]
    group = "#you .setg-pg :is(.setg-card, .yo-group, .dlg-now, .svc-one, .gl-group)"
    assert style(group, "_panel_parts.css")["overflow"] == "visible"


def test_the_clear_button_is_reached_from_44px_though_it_is_drawn_shorter() -> None:
    mini = style(".yo-mini", "_panel_kept.css")
    assert mini["position"] == "relative"
    assert px(mini["min-height"]) < 44
    assert "44px" in style(".yo-mini::after", "_panel_kept.css")["inset"]
