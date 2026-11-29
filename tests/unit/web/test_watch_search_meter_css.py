"""On a laptop's width the open search field spreads over the storage meter, so the meter fades
while the field has the focus. These read the stylesheet rules, since no layout engine runs here."""

from __future__ import annotations

from tests.unit.web.test_css_system import CSS_DIR, _media_blocks, _rules, _text

CSS = _text(CSS_DIR / "_watch_search.css")


def test_the_storage_meter_fades_under_the_focused_field_from_1100_to_1400() -> None:
    blocks = _media_blocks(CSS, "(min-width: 1100px) and (max-width: 1399.98px)")
    assert len(blocks) == 1
    faded = [
        body
        for heads, body in _rules(blocks[0])
        if any(".is-focus" in h and "> .nav-end > .space-meter" in h for h in heads)
    ]
    assert faded, "no rule hides the meter while the field has the focus"
    assert "opacity: 0" in faded[0] and "pointer-events: none" in faded[0]
