"""The subject and preheader say what is most worth opening the weekly mail for."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from mediaman.services.mail.newsletter.render import week_preheader, week_subject
from tests.unit.services.mail.test_mail_templates import _week


def test_a_new_episode_of_a_show_in_progress_leads_the_subject():
    week = _week()

    assert week_subject(week) == "New episode: Harbour Lights"
    assert week_preheader(week) == "Episode 4 is here, plus new picks for you."


def test_without_a_new_episode_the_picks_and_what_was_asked_for_are_counted():
    week = _week()
    week = replace(week, up_next=week.up_next[1:], asked=week.asked * 3)

    assert week_subject(week) == "New picks for you, and three films you asked for"
    assert week_preheader(week) == "Up next: Other Shore, Season 2, Episode 4."


def test_what_was_asked_for_is_named_by_its_kind():
    week = _week(up_next=(), picks=())
    show = replace(week.asked[0], media_type="tv")

    assert week_subject(replace(week, asked=(show,))) == "One show you asked for arrived"
    assert week_subject(replace(week, asked=(show, week.asked[0]))) == (
        "Two titles you asked for arrived"
    )


def test_someone_mediaman_does_not_know_is_asked_what_they_like():
    week = _week(invite=True, up_next=(), picks=())

    assert week_subject(week) == "Tell mediaman what you like"
    assert week_preheader(week) == (
        "A quick check-in starts your own picks. New at home this week: Also Fresh."
    )


def test_a_title_with_line_breaks_or_control_characters_still_gives_a_sendable_subject():
    from mediaman.services.mail.sending import fold_subject, validate_header_value

    week = _week()
    week = replace(
        week, up_next=(replace(week.up_next[0], title="Glass\r\nwater\x00\t\x07  II\n"),)
    )

    subject = week_subject(week)

    assert subject == "New episode: Glass water II"
    validate_header_value(fold_subject(subject), "subject")


def test_picks_alone_say_this_week_unless_the_mail_covers_longer():
    week = _week(up_next=(), asked=(), library=())

    assert week_subject(week) == "New picks for you this week"
    assert (
        week_subject(replace(week, since=date(2026, 12, 7))) == "New picks for you since 7 December"
    )
