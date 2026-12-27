"""Settings as a pane over Watch: its sections, its unsaved edits and the way out of it.

The real scripts load after the fragment is in the page, as the pane loads them, and run
under node against a small fake DOM with the shell's API stubbed.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "settings_pane_harness.js"


_run = partial(run_harness, HARNESS)


def test_a_malformed_escape_in_the_pane_address_names_no_section() -> None:
    assert _run("malformedAddress") == {"on": "overview"}


def test_an_edit_stays_unsaved_across_sections_and_only_leaving_settings_asks() -> None:
    out = _run("acrossSections")
    assert out["gone"] == ["settings/ai"]
    assert out["on"] == "ai"
    assert out["unsaved"] is True
    assert out["status"] == "In Connections"
    assert out["leaving"] == {"toSection": False, "toHistory": True, "closed": True}


def test_edits_held_elsewhere_on_watch_hold_a_redirect_but_ask_nothing_on_leaving() -> None:
    assert _run("elsewhereUnsaved") == {
        "unsaved": True,
        "leaving": {"toSection": False, "toHistory": False, "closed": False},
    }


def test_typing_in_watch_search_does_not_make_settings_unsaved() -> None:
    out = _run("watchSearch")
    assert out == {
        "unsaved": False,
        "bar": False,
        "leaving": {"toSection": False, "toHistory": False, "closed": False},
    }


def test_a_connections_address_opens_and_focuses_its_card() -> None:
    out = _run("cardAddress")
    assert out["on"] == "connections"
    assert out["open"] is True
    assert out["focused"] is True
    # The card is brought up by the section's own body, never by scrolling the pane's views sideways.
    assert out["revealed"] == []
    assert out["scrolled"] == ["stx__body"]


def test_the_old_link_to_the_openai_card_steps_to_it_and_opens_it() -> None:
    out = _run("openaiLink")
    assert out["prevented"] is True
    assert out["revealed"] == []
    assert out["scrolled"] == ["stx__body"]
    assert out["gone"] == ["settings/ai"]
    assert (out["on"], out["open"], out["focused"]) == ("ai", True, True)


def test_up_from_a_section_shows_the_list_again_with_its_row_focused_or_overview_beside_it() -> (
    None
):
    out = _run("upToList")
    assert out["narrow"] == {"inside": True, "after": False, "on": None, "focused": "ai"}
    assert out["wide"] == {"inside": False, "after": False, "on": "overview", "focused": None}


def test_an_expired_session_keeps_unsaved_edits_and_otherwise_signs_in_back_to_the_pane() -> None:
    out = _run("expired")
    assert out["edited"]["href"] == "/?you=settings/connections"
    assert any("expired" in m for m in out["edited"]["said"])
    assert out["clean"]["href"] == "/login?out=expired&next=%2F%3Fyou%3Dsettings%2Fconnections"


def test_a_window_widened_with_a_section_open_brings_the_section_list_back_beside_it() -> None:
    out = _run("widened")
    assert out["narrow"] == {
        "inside": True,
        "listInert": True,
        "on": "ai",
        "current": "ai",
    }
    # the list is in reach again with no step taken, its row for the open section marked
    assert out["wide"] == {
        "inside": False,
        "listInert": False,
        "on": "ai",
        "current": "ai",
    }
    assert out["gone"] == []


def test_the_save_bar_alone_marks_unsaved_edits_and_the_pane_s_discard_takes_it_down() -> None:
    out = _run("barMarked")
    assert out["before"] == {"bar": False, "page": ""}
    # the bar shows itself, and the page under the pane is not marked
    assert out["dirty"] == {"bar": True, "page": ""}
    assert out["discarded"] == {"bar": False, "page": ""}


def test_the_page_is_told_only_while_the_save_bar_is_on_show() -> None:
    out = _run("barLifts")
    assert out == {"before": False, "dirty": True, "away": False, "back": True, "discarded": False}


def test_a_step_into_a_section_pushes_it_over_the_list_as_the_pane_s_views_do_and_back() -> None:
    out = _run("sectionPush")
    narrow = out["narrow"]
    ease = "cubic-bezier(.32, .72, 0, 1)"
    into = {a[0]: a for a in narrow["into"]}
    body, nav = into["stx__body"], into["stx__nav"]
    # the section comes the full width from the right, opaque; the list slips a little way under it and fades
    assert body[1] == [["translateX(100%)", 1], ["none", 1]]
    assert nav[1] == [["none", 1], ["translateX(-28%)", 0]]
    assert body[2:] == nav[2:] == [250, ease]
    back = {a[0]: a[1] for a in narrow["back"]}
    assert back["stx__body"] == [["none", 1], ["translateX(100%)", 1]]
    assert back["stx__nav"] == [["translateX(-28%)", 0], ["none", 1]]
    # nothing is pushed where the list stays beside the section, with reduced motion (the stylesheet
    # fades them), nor when only the window's width changes
    assert out["wide"]["into"] == out["wide"]["back"] == []
    assert out["calm"]["into"] == out["calm"]["back"] == []
    assert narrow["resized"] == 0


def test_the_old_weekly_email_address_opens_email() -> None:
    assert _run("oldWeeklyAddress") == "email"


def test_opening_the_pane_sends_nothing_and_marks_nothing_unsaved() -> None:
    assert _run("opening") == {"sent": [], "unsaved": False}
