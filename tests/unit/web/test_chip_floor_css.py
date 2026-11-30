"""The dark floor under a see-through chip: a background layer every engine draws the same."""

from __future__ import annotations

import pytest

from tests.unit.web._css import rules, style, token

FLOORED_SHEETS = [
    "_watch_detail.css",
    "_download_page.css",
    "_watch_activity.css",
    "_history.css",
    "_settings_pg_panels.css",
    "_profile.css",
    "_watch_space.css",
    "_player.css",
]


def test_the_chip_floor_is_a_background_layer_and_not_a_wide_inset_shadow() -> None:
    # WebKit fills a pill narrower than an inset shadow's spread solid black.
    floor = token("--g-chip-floor")
    assert floor.startswith("linear-gradient("), floor
    assert "inset" not in floor and "px" not in floor, floor


@pytest.mark.parametrize("sheet", FLOORED_SHEETS)
def test_every_chip_lays_the_floor_as_its_background_image(sheet: str) -> None:
    uses = [
        (selectors, prop)
        for _, selectors, decls in rules(sheet)
        for prop, value in decls.items()
        if "--g-chip-floor" in value
    ]
    assert uses, sheet
    assert all(prop == "background-image" for _, prop in uses), uses


@pytest.mark.parametrize(
    ("tint", "sheet"),
    [
        (".watch-btn--keep:hover", "_watch_detail.css"),
        (".ttl-rating--imdb", "_watch_detail.css"),
        (".ttl-rating--rt", "_watch_detail.css"),
        (".ttl-rating--tmdb", "_watch_detail.css"),
        (".ttl-rating--meta", "_watch_detail.css"),
        (".setg-pg .intg-card-hd .conn.ok", "_settings_pg_panels.css"),
        (".setg-pg .intg-card-hd .conn.warn", "_settings_pg_panels.css"),
        (".setg-pg .intg-card-hd .conn.err", "_settings_pg_panels.css"),
        (".setg-pg .intg-card .intg-why.is-warn", "_settings_pg_panels.css"),
        (".yo-role__pill.is-admin", "_profile.css"),
    ],
)
def test_a_floored_chip_s_other_tint_keeps_the_floor_under_it(tint: str, sheet: str) -> None:
    # The background shorthand would reset the floor's layer to none.
    drawn = style(tint, sheet)
    assert "background" not in drawn and "background-color" in drawn, drawn
