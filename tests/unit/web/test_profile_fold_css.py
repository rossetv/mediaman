"""The row that opens a fold at the foot of a profile group keeps square bottom corners while the
fold is open, so its fill meets the panel under it and is not rounded off mid-card."""

from __future__ import annotations

from tests.unit.web._css import rules


def _rounds_the_bottom(radius: str) -> bool:
    corners = radius.split()
    bottom = corners[2:4] if len(corners) == 4 else corners[-1:]
    return any(c not in ("0", "0px") for c in bottom)


def test_an_open_fold_row_is_not_rounded_at_the_bottom() -> None:
    rounded = [
        selector
        for _, selectors, decls in rules("_profile.css")
        for selector in selectors
        if "yo-fold" in selector
        and selector.endswith("summary")
        and _rounds_the_bottom(decls.get("border-radius", "0"))
    ]
    assert rounded, "the group's last fold row should follow the card's corners when shut"
    assert all(":not([open])" in selector for selector in rounded), rounded
