"""The Watch home's lead, as its sheet draws it."""

from __future__ import annotations

from tests.unit.web._css import rules, style

SHEET = "_watch_lead.css"
PHONE = "(max-width: 599.98px)"


def test_on_a_phone_the_lead_s_play_shares_its_row_with_details() -> None:
    play = style(".watch-banner.watch-lead .watch-actions .watch-btn--play", SHEET, PHONE)
    assert play["flex-basis"] == "auto"


def test_on_a_phone_dismiss_stays_on_that_row_as_a_button_of_its_icon_alone() -> None:
    dismiss = style(".watch-banner.watch-lead .watch-actions .watch-banner__dismiss", SHEET, PHONE)
    assert dismiss["flex"] == "0 0 44px"
    assert style(".watch-lead .watch-banner__dismiss > span", SHEET, PHONE)["display"] == "none"


def test_on_a_phone_the_lead_leaves_episodes_to_its_details() -> None:
    episodes = style('.watch-lead .watch-actions [data-title-at="episodes"]', SHEET, PHONE)
    assert episodes["display"] == "none"


def test_the_lead_and_the_doors_light_only_where_a_fine_pointer_hovers() -> None:
    hovered = [
        (where, sels) for where, sels, _ in rules(SHEET) if any(":hover" in sel for sel in sels)
    ]
    assert hovered
    assert all("(pointer: fine)" in " ".join(where) for where, _ in hovered), hovered


def test_a_card_s_button_takes_no_room_and_no_click_until_a_key_reaches_it() -> None:
    hidden = style(".watch-lead__show", SHEET)
    assert (hidden["position"], hidden["clip-path"]) == ("absolute", "inset(50%)")
    assert style(".watch-lead__show:focus-visible", SHEET)["clip-path"] == "none"
