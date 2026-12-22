"""The page a download was asked for on, of one that cannot be imported without a person, run
under node against a fake DOM."""

from __future__ import annotations

from tests.unit.web._css import style
from tests.unit.web.test_download_page_js import _run


def test_it_says_it_needs_attention_with_no_bar_and_no_colour_of_almost_ready() -> None:
    seen = _run("attention")
    almost = _run("run")["almost"]
    assert (seen["step"], seen["bar"], seen["said"]) == (
        "Needs attention",
        False,
        "Needs attention",
    )
    assert seen["colour"] < almost["colour"]


def test_it_does_not_promise_a_stuck_download_carries_on_by_itself() -> None:
    seen = _run("attention")
    assert "carries on" not in seen["words"]
    assert seen["held"] is True


def test_it_says_an_admin_has_to_sort_it_out() -> None:
    assert "admin" in _run("attention")["words"]


def test_its_step_is_drawn_in_the_warning_colour_and_does_not_pulse() -> None:
    dot = style(".share-steps.is-held .is-now i::after", "_download_page.css")
    assert dot["background"] == "var(--warning)" and dot["animation"] == "none"


def test_a_paused_download_is_told_as_paused_not_as_looked_for() -> None:
    seen = _run("paused")
    assert (seen["step"], seen["bar"], seen["said"]) == ("Paused", False, "Paused")
