"""The Downloads panel's sheet under reduced motion, where a browser test cannot see: no page is
told of a transition on a progress bar's own parts."""

from __future__ import annotations

from tests.unit.web._css import rules, style

SHEET = "_dl_panel.css"
REDUCED = "(prefers-reduced-motion: reduce)"


def test_no_progress_bar_creeps_under_reduced_motion() -> None:
    creeping = {
        selector
        for where, selectors, decls in rules(SHEET)
        if not any("reduced-motion" in w for w in where)
        and decls.get("transition", "none") != "none"
        for selector in selectors
        if "progress" in selector or "-bar" in selector
    }

    assert creeping
    for selector in creeping:
        assert style(selector, SHEET, REDUCED).get("transition") == "none", selector
