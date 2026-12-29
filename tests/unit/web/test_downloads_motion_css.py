"""The Downloads panel's sheet under reduced motion, where a browser test cannot see: no page is
told of a transition on a progress bar's own parts."""

from __future__ import annotations

from tests.unit.web._css import rules

SHEET = "_panel_downloads.css"


def _dropped(selectors: list[str]) -> bool:
    """A browser drops the whole rule whose list names a part it does not know."""
    return all(any(engine in s for s in selectors) for engine in ("::-webkit-", "::-moz-"))


def test_no_progress_bar_creeps_under_reduced_motion() -> None:
    creeping, stilled = set(), set()
    for where, selectors, decls in rules(SHEET):
        if not any("reduced-motion" in w for w in where):
            if decls.get("transition", "none") != "none":
                creeping |= {s for s in selectors if "progress" in s or "-bar" in s}
        elif decls.get("transition") == "none" and not _dropped(selectors):
            stilled |= set(selectors)

    assert creeping
    assert creeping <= stilled
