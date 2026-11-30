"""A title with no picture stands in with a gradient in its tint and a glyph of its kind, read as
rules: on any box marked for it, on the Watch banner and on the title overlay's head."""

from __future__ import annotations

from tests.unit.web._css import rules, style

PHONE = "(max-width: 599.98px)"


def _ending(sheet: str, end: str, media: tuple[str, ...] = ()) -> list[tuple[str, dict[str, str]]]:
    return [
        (sel, decls)
        for where, sels, decls in rules(sheet)
        for sel in sels
        if where == media and sel.endswith(end)
    ]


def test_a_box_marked_as_having_no_picture_draws_the_glyph_over_its_tint() -> None:
    background = style("[data-tint][data-noart]", "_watch.css")["background"]
    assert "var(--glyph)" in background
    assert "var(--tint)" in background


def test_the_banner_stand_in_stays_until_a_picture_stands_whole_whatever_its_blur() -> None:
    hides = [
        sel
        for sel, decls in _ending("_watch.css", "> .watch-banner__blank")
        if decls.get("display") == "none"
    ]
    assert len(hides) == 1
    # A picture coming back late is marked "coming" while it fades in over the stand-in.
    assert ":not(" in hides[0] and '[data-broken=""]' not in hides[0]
    # The blurred copy is never marked when the picture it copies proves no wide one.
    assert ".mm-bg-blur" in hides[0]


def test_the_overlay_head_with_no_picture_has_the_tint_and_glyph_but_no_glyph_on_a_phone() -> None:
    wide = _ending("_watch_detail.css", "::before")
    tinted = [decls for sel, decls in wide if sel.startswith(".ttl__hero[data-tint]")]
    assert len(tinted) == 1
    assert "var(--glyph)" in tinted[0]["background"] and "var(--tint)" in tinted[0]["background"]

    phone = [
        decls
        for sel, decls in _ending("_watch_detail.css", "::before", (PHONE,))
        if sel.startswith(".ttl__hero[data-tint]")
    ]
    assert len(phone) == 1
    # The whole shorthand: the wide rule's size and place would draw the tint as a small box.
    assert "var(--tint)" in phone[0]["background"]
    assert "var(--glyph)" not in phone[0]["background"]
