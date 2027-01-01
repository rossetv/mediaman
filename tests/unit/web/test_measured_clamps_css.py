"""Texts the page measures to learn whether their clamp cut them."""

from __future__ import annotations

import pytest

from tests.unit.web._css import rules


@pytest.mark.parametrize(
    ("sheet", "text"),
    [
        ("_taste_checkin.css", ".ck-ov__sum"),
        ("_watch_explore.css", ".explore-bio"),
        ("_watch_preview.css", ".pv__text"),
    ],
)
def test_a_measured_clamp_is_declared_by_its_prefixed_property_alone(sheet: str, text: str) -> None:
    # With line-clamp too, a newer WebKit leaves the hidden lines out of scrollHeight.
    clamps = [
        declared
        for _, selectors, declared in rules(sheet)
        if "-webkit-line-clamp" in declared and any(text in selector for selector in selectors)
    ]
    assert clamps
    assert not [declared["line-clamp"] for declared in clamps if "line-clamp" in declared]
