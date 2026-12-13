"""The subject names what is new."""

from __future__ import annotations

from mediaman.services.mail.newsletter.render import _build_subject


def _new(*titles: str) -> list:
    return [{"title": t} for t in titles]


def test_one_new_title_is_named():
    assert _build_subject(_new("Glasswater"), 0, trial=False) == "New this week: Glasswater"


def test_more_new_titles_are_counted_after_the_first():
    assert _build_subject(_new("A", "B", "C"), 3, trial=False) == "New this week: A and 5 more"


def test_a_week_with_nothing_new_has_a_plain_subject():
    assert _build_subject([], 0, trial=False) == "This week on mediaman"


def test_a_trial_run_is_marked_in_the_subject():
    assert _build_subject(_new("A"), 0, trial=True) == "[Trial run] New this week: A"
