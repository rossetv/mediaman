"""The subject names what is new."""

from __future__ import annotations

from mediaman.services.mail.newsletter.render import _build_subject


def _new(*titles: str) -> list:
    return [{"title": t} for t in titles]


def test_one_new_title_is_named():
    assert _build_subject(_new("Glasswater"), 0) == "New this week: Glasswater"


def test_more_new_titles_are_counted_after_the_first():
    assert _build_subject(_new("A", "B", "C"), 3) == "New this week: A and 5 more"


def test_a_week_with_nothing_new_has_a_plain_subject():
    assert _build_subject([], 0) == "This week on mediaman"


def test_a_title_with_line_breaks_or_control_characters_still_gives_a_sendable_subject():
    from mediaman.services.mail.sending import fold_subject, validate_header_value

    subject = _build_subject(_new("Glass\r\nwater\x00\t\x07  II\n"), 0)

    assert subject == "New this week: Glass water II"
    validate_header_value(fold_subject(subject), "subject")
