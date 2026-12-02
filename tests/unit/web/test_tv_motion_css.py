"""How the TV app's pictures, dialogs and menus move: a picture that comes in over the one it
replaces, and in and out as states that a transition turns back from where it got to."""

from __future__ import annotations

import re

import pytest

from tests.unit.web._css import rules, style, text


def test_the_old_hero_picture_stays_whole_under_the_one_fading_in() -> None:
    # Two pictures fading together would dim the hero between them.
    for _, selectors, decls in rules("tv-rows.css"):
        if any(".tvh-art" in s and ".is-old" in s for s in selectors):
            assert decls.get("opacity") != "0"
    assert style(".tvh-art.is-new", "tv-rows.css")["opacity"] == "0"
    # Half-clear layers (a poster's wash) must not show the old picture through.
    assert style(".tvh-art", "tv-rows.css")["background"] == "#000"


@pytest.mark.parametrize(
    ("sheet", "layers"),
    [
        ("tv-app.css", (".tvx-dim", ".tvx-dim.is-out", ".tvx-dlg")),
        ("tv-people.css", (".tvp-menu", ".tvp-veil.is-out .tvp-menu")),
    ],
)
def test_menus_and_dialogs_go_by_transition_so_an_interrupted_exit_does_not_snap(
    sheet: str, layers: tuple[str, ...]
) -> None:
    for selector in layers:
        assert "animation" not in style(selector, sheet)
    assert not re.search(r"keyframes (tvx-gone|tvx-rise|tvp-drop|tvp-lift)", text(sheet))


def test_a_dialog_and_a_menu_leave_to_nothing_and_come_from_it() -> None:
    assert style(".tvx-dim.is-in", "tv-app.css")["opacity"] == "0"
    assert style(".tvx-dim.is-out", "tv-app.css")["opacity"] == "0"
    assert style(".tvp-veil.is-in .tvp-menu", "tv-people.css")["opacity"] == "0"
    assert style(".tvp-veil.is-out .tvp-menu", "tv-people.css")["opacity"] == "0"


def test_the_button_a_leaving_menu_was_on_is_drawn_as_the_focus_is() -> None:
    for sheet, lit in (
        ("tv-app.css", ".tvx-btn.is-kept"),
        ("tv-people.css", ".tvx .tvp-item.is-kept"),
    ):
        assert any(lit in selectors for _, selectors, _ in rules(sheet))
    kept = style(".tvx .tvp-item.is-kept", "tv-people.css")
    assert kept == style(".tvx .tvp-item.is-f", "tv-people.css")


def test_the_app_fades_in_over_the_player_and_the_connected_page() -> None:
    assert "tvx-fade" in style(".tva.on", "tv-app.css")["animation"]


def test_the_pairing_codes_words_go_before_the_next_page_shows_its_own() -> None:
    assert style("#o .code", "tv.css")["animation-duration"] == ".12s"


def test_the_screen_under_the_app_fades_out_fast_as_the_app_fades_in() -> None:
    # Fully there under the app as it comes, its words would show through the app's own.
    rule = next(d for _, sels, d in rules("tv-app.css") if "html.is-app #s" in sels)
    assert rule["visibility"] == "hidden" and rule["opacity"] == "0"
    assert rule["transition"] == "opacity .06s linear, visibility 0s .25s"


def test_the_app_fades_out_as_the_player_comes() -> None:
    assert "tva-out .15s" in style(".tva.is-gone", "tv-app.css")["animation"]
    assert re.search(
        r"@keyframes tva-out \{ from \{ visibility: visible; opacity: 1; \}", text("tv-app.css")
    )
