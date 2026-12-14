"""How the add-your-email prompt draws a wrong address."""

from __future__ import annotations

from tests.unit.web._css import style


def test_a_wrong_address_is_edged_dashed_where_forced_colours_drop_the_red() -> None:
    assert style(
        '.ep__field .inp[aria-invalid="true"]', "_email_prompt.css", "(forced-colors: active)"
    ) == {"border-style": "dashed"}


def test_a_wrong_address_keeps_the_glass_ring_flush_on_its_red_edge() -> None:
    # The ring's colour comes from the page's own ring; an offset leaves a gap that reads as two.
    assert style('.ep__field .inp[aria-invalid="true"]', "_email_prompt.css") == {
        "border-color": "var(--danger-text)"
    }
    assert style('.ep__field .inp[aria-invalid="true"]:focus-visible', "_email_prompt.css") == {
        "outline-offset": "0"
    }
