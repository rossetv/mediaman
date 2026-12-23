"""What one weekly mail opens with, says first and leaves for later."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from unittest.mock import MagicMock

import pytest

from mediaman.domain.mail.newsletter._types import (
    Arrived,
    Links,
    Pick,
    Trending,
    UpNext,
    Week,
)
from mediaman.domain.mail.newsletter.recipients import worth_sending
from mediaman.domain.mail.newsletter.render import render_week, week_preheader, week_subject

SITE = "https://media.example.com"


def _arrived(title: str, **more) -> Arrived:
    return Arrived(
        key=title,
        title=title,
        year=2022,
        media_type="movie",
        url=f"{SITE}/movie/{title}",
        play_url=f"{SITE}/watch/play/{title}",
        poster_url="",
        arrived_on=date(2027, 3, 5),
        **{"trending": False, **more},
    )


def _next(title: str = "North Window", **more) -> UpNext:
    show = UpNext(
        key="1",
        title=title,
        url=f"{SITE}/show/1",
        play_url=f"{SITE}/watch/play/14",
        poster_url="",
        season=3,
        number=4,
        episode_title="The Ferry",
        new_on=date(2027, 3, 5),
        seen_season=3,
        seen_number=3,
        seen_on=date(2027, 2, 28),
    )
    return replace(show, **more)


def _pick(title: str = "Quiet Engines", **more) -> Pick:
    pick = Pick(
        title=title,
        year=2023,
        media_type="movie",
        url=f"{SITE}/movie/q",
        poster_url="",
        reason=None,
        download_url=f"{SITE}/download/t",
        download_state=None,
    )
    return replace(pick, **more)


def _week(**more) -> Week:
    empty = Week(
        sent_on=date(2027, 3, 9),
        since=date(2027, 3, 2),
        invite=False,
        up_next=(),
        picks=(),
        new=(),
        asked_earlier=0,
        asked_since=None,
        trending=(),
        links=Links(*[f"{SITE}/{name}" for name in ("", "picks", "taste", "settings", "stop")]),
    )
    return replace(empty, **more)


def _drawn(week: Week) -> dict:
    """What the template is given."""
    template = MagicMock()
    template.render.return_value = ""
    render_week(template, week, site=SITE)
    return template.render.call_args.kwargs


NEW = tuple(_arrived(t) for t in ("Low Tide", "Nine Hives", "City of Wires"))
ASKED = tuple(_arrived(t, asked=True) for t in ("Amber Fields", "Last Boat Out"))
TOLD = tuple(replace(a, told=True) for a in ASKED)


@pytest.mark.parametrize(
    ("week", "subject", "preview"),
    [
        (
            _week(up_next=(_next(),), new=(*ASKED, *NEW), picks=(_pick(), _pick("Upward"))),
            "North Window has a new episode",
            "Also: 2 you asked for are here, 3 more new titles and 2 picks.",
        ),
        (
            _week(up_next=(_next(new_on=None),), new=(*ASKED, NEW[0])),
            "New: Amber Fields and 2 more",
            "Three new films in the library.",
        ),
        (
            _week(new=NEW[:2], picks=(_pick(),)),
            "New: Low Tide and Nine Hives",
            "Two new films in the library. Also: 1 pick.",
        ),
        (_week(new=(*TOLD, NEW[0])), "New: Low Tide", "One new film in the library."),
        (_week(new=TOLD, picks=(_pick(),)), "Picked for you: Quiet Engines", "1 pick for you."),
        (
            _week(invite=True, new=NEW),
            "What do you like to watch?",
            "One minute of questions, and the picks become yours. Also: 3 new titles.",
        ),
        (_week(trending=(Trending("Loud", 2026, "tv", "", ""),)), "Your week on mediaman", ""),
    ],
    ids=["episode", "asked", "new", "told", "picks", "stranger", "nothing"],
)
def test_the_news_comes_first_and_the_line_beside_it_says_the_rest(week, subject, preview):
    assert (week_subject(week), week_preheader(week)) == (subject, preview)


def test_a_title_with_line_breaks_or_control_characters_still_gives_a_sendable_subject():
    from mediaman.domain.mail.sending import fold_subject, validate_header_value

    subject = week_subject(_week(new=(_arrived("Glass\r\nwater\x00\t\x07  II\n"),)))

    assert subject == "New: Glass water II"
    validate_header_value(fold_subject(subject), "subject")


def test_what_a_ready_mail_told_them_of_is_neither_the_cover_nor_a_reason_to_write():
    told = _week(new=TOLD)

    drawn = _drawn(told)
    assert drawn["lead"] is None
    assert [n["title"] for n in drawn["new"]] == ["Amber Fields", "Last Boat Out"]
    assert not worth_sending(told, weekly=True)
    assert worth_sending(_week(new=(*TOLD, NEW[0])), weekly=True)
    assert _drawn(_week(new=(*TOLD, NEW[0])))["lead"]["title"] == "Low Tide"


def test_the_next_episode_is_the_cover_and_all_that_is_new_is_one_list_with_one_count():
    many = tuple(_arrived(f"T{n}", trending=n == 0) for n in range(12))

    drawn = _drawn(_week(up_next=(_next(), _next("Small Hours")), new=(*ASKED, *many)))

    assert (drawn["lead"]["title"], drawn["lead"]["note"]) == ("North Window", "New on Friday")
    assert drawn["lead"]["line"] == "Season 3, episode 4: The Ferry"
    assert [(u["title"], u["caption"]) for u in drawn["up_next"]] == [
        ("Small Hours", "S3 E4 · New")
    ]
    marks = [n["mark"] for n in drawn["new"]]
    assert marks == ["You asked", "You asked", "Trending", *["Film"] * 6]
    assert len(drawn["new"]) + drawn["new_more"] == 14
    assert drawn["dates"].replace("\xa0", " ") == "Your week, 2 to 9 March"


def test_two_new_titles_and_nothing_else_are_one_cover_and_one_line():
    drawn = _drawn(_week(new=NEW[:2]))

    assert (drawn["lead"]["title"], drawn["lead"]["also"].title) == ("Low Tide", "Nine Hives")
    assert (drawn["new"], drawn["new_more"]) == ([], 0)


def test_a_window_longer_than_a_week_is_named():
    drawn = _drawn(_week(new=NEW, since=date(2027, 2, 23)))

    assert drawn["new_title"].replace("\xa0", " ") == "New since 23 February"
    assert drawn["dates"].replace("\xa0", " ") == "Your week, 23 February to 9 March"


@pytest.mark.parametrize(
    ("pick", "action"),
    [
        (_pick(), ("get", f"{SITE}/download/t")),
        (_pick(download_state="partial"), ("get", f"{SITE}/download/t")),
        (_pick(download_state="in_library", play_url=f"{SITE}/watch/play/9"),
         ("play", f"{SITE}/watch/play/9")),
        (_pick(download_state="in_library", media_type="tv"), ("open", f"{SITE}/movie/q")),
        (_pick(download_state="waiting_for_space"), ("way", "")),
        (_pick(download_url=""), ("open", f"{SITE}/movie/q")),
    ],
)  # fmt: skip
def test_a_pick_offers_what_can_be_done_with_it(pick, action):
    (drawn,) = _drawn(_week(picks=(pick,)))["picks"]

    assert (drawn["action"], drawn["action_url"]) == action


def test_three_picks_and_nine_new_titles_are_drawn_and_the_rest_counted():
    drawn = _drawn(
        _week(
            up_next=(_next(),),
            new=tuple(_arrived(f"T{n}") for n in range(12)),
            picks=tuple(_pick(f"P{n}") for n in range(12)),
        )
    )

    assert (len(drawn["picks"]), drawn["picks_more"]) == (3, 9)
    assert (len(drawn["new"]), drawn["new_more"]) == (9, 3)


@pytest.mark.parametrize(
    ("pick", "facts"),
    [
        (_pick(runtime=117), "Film · 2023 · 1 h 57 min"),
        (_pick(runtime=None), "Film · 2023"),
        # A show's is of one episode.
        (_pick(runtime=45, media_type="tv"), "Show · 2023"),
    ],
)
def test_a_pick_s_line_says_how_long_a_film_is(pick, facts):
    assert _drawn(_week(picks=(pick,)))["picks"][0]["facts"] == facts


def test_a_reason_is_kept_to_its_first_whole_sentences():
    first, second = "A slow film about a ship.", "Best watched late."
    (drawn,) = _drawn(_week(picks=(_pick(reason=f"{first} {second} {'And more. ' * 30}"),)))[
        "picks"
    ]

    assert drawn["reason"].startswith(f"{first} {second}")
    assert len(drawn["reason"]) <= 200 and drawn["reason"].endswith("And more.")


def test_a_mail_too_big_for_gmail_is_drawn_with_less_and_still_counts_all():
    week = _week(
        up_next=tuple(_next(f"S{n}") for n in range(4)),
        new=tuple(_arrived(f"T{n}") for n in range(20)),
        picks=tuple(_pick(f"P{n}") for n in range(10)),
        trending=(Trending("Loud", 2026, "tv", "", ""),),
    )
    template = MagicMock()
    template.render.side_effect = lambda **drawn: (
        "x" * (20_000 * (len(drawn["new"]) + len(drawn["picks"])) // 3)
    )

    html, _ = render_week(template, week, site=SITE)

    drawn = template.render.call_args.kwargs
    assert len(html) <= 102_000
    assert len(drawn["new"]) + drawn["new_more"] == 20
    assert len(drawn["picks"]) + drawn["picks_more"] == 10


def test_no_title_or_reason_from_outside_becomes_markup():
    from mediaman.domain.mail.newsletter.render import _get_jinja_env

    bad = '<script>alert(1)</script>" onmouseover="x'
    week = _week(
        up_next=(_next(bad, episode_title=bad), _next(bad)),
        new=(_arrived(bad),),
        picks=(_pick(bad, reason=bad),),
        trending=(Trending(bad, 2026, "tv", f"{SITE}/show/loud", ""),),
    )
    env = _get_jinja_env()
    assert env is not None

    html, _ = render_week(env.get_template("newsletter.html"), week, site=SITE)

    assert "<script" not in html and ' onmouseover="x' not in html
    assert html.count("&lt;script&gt;") >= 6
