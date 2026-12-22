"""A release named by the day its episode aired is that day's episode, or nobody's."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Episode, TitleContext, Unit
from mediaman.domain.engine.decide.whose import Says, Show, Told
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile

PROFILE = QualityProfile(
    kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_1080P, cutoff=q.WEBDL_1080P
)


def _told(aired: Told | str) -> Told:
    """An episode by the day it aired, which a question mark leaves unsure."""
    if isinstance(aired, Told):
        return aired
    return Told(aired=aired.rstrip("?"), sure=not aired.endswith("?"))


def _show(*told: Told | str, title: str = "Made Up Tonight", **fields) -> Show:
    """A show whose first season is *told*, each episode or the day it aired."""
    episodes = {(1, n): _told(t) for n, t in enumerate(told, 1)}
    return Show(title, episodes=episodes, **fields)


def _judged(name: str, show: Show, *namesakes: Show, daily: bool = False):
    ids = {place: n for n, place in enumerate(show.episodes, 1)}
    days = (date(2026, 12, 1),) if daily else ()
    ctx = TitleContext(
        unit=Unit("tv", 1),
        names=("Made Up Tonight",),
        profile=PROFILE,
        merged=PROFILE,
        year=show.year,
        episodes=tuple(Episode(i, *place, asked_days=days) for place, i in ids.items()),
        wanted=frozenset(ids.values()),
        show=show,
        namesakes=namesakes,
        daily=daily,
    )
    item = NewznabItem(
        title=name, guid="g", link="https://indexer.example.invalid/get/g", size=None, pubdate=None,
        indexer_id=3, categories=(), grabs=None, tvdbid=None, imdbid=None, tmdbid=None,
        tvmazeid=None,
    )  # fmt: skip
    candidate = build_candidate(item, ctx)
    return candidate, evaluate(candidate, ctx, blocklisted=False, free_bytes=None)


def _taken(name: str, show: Show, *namesakes: Show, daily: bool = False) -> tuple[int, ...]:
    candidate, verdict = _judged(name, show, *namesakes, daily=daily)
    return candidate.episode_ids if verdict.accepted else ()


def _on(day: str, rest: str = "") -> str:
    return f"Made.Up.Tonight.2026.12.{day}.{rest + '.' if rest else ''}1080p.WEB-DL-GRP"


def _nightly(count: int, first: date = date(2026, 11, 30)) -> list[str]:
    return [str(first + timedelta(days=n)) for n in range(count)]


WEEKLY = ("2026-11-24", "2026-12-01", "2026-12-08")
#: Known by a time in UTC alone, or by a source that may give the day after a night.
UNSURE = [f"{day}?" for day in _nightly(5)]


@pytest.mark.parametrize(
    ("aired", "day", "ids"),
    [
        (WEEKLY, "01", (2,)),
        (WEEKLY, "02", (2,)),  # another time zone
        (WEEKLY, "07", (3,)),
        (WEEKLY, "04", ()),
        (_nightly(3), "01", (2,)),
        # Tonight's episode is not listed yet: it is not last night's.
        (_nightly(3), "03", ()),
        (("2026-12-01", "2026-12-03"), "02", ()),
        # After a break too, for a show that ever aired two days in a row.
        ((*_nightly(3, date(2026, 11, 2)), "2026-12-01"), "02", ()),
        # Of a show with its first episode alone, nothing says how often it airs.
        (("2026-12-01",), "02", ()),
        (UNSURE, "02", ()),
        # Tomorrow's is listed by the source that may give the day after, tonight's is known.
        ((*_nightly(2), "2026-12-02?"), "01", (2,)),
        ((*_nightly(2), "2026-12-01?"), "01", ()),
        ((UNSURE[1], "2026-12-15"), "01", (1,)),
        ((UNSURE[2], "2026-12-15"), "01", (1,)),
        ((), "01", ()),
        ((Told("Some Guest"),), "01", ()),
    ],
)
def test_the_episode_is_the_one_aired_that_day_or_the_only_one_a_day_off(aired, day, ids):
    assert _taken(_on(day), _show(*aired)) == ids


def test_a_show_judged_daily_is_given_no_day_off():
    assert _taken(_on("02"), _show(*WEEKLY), daily=True) == ()
    assert _taken(_on("01", "Some.Guest"), _show(*WEEKLY), daily=True) == (2,)


NIGHTS = (Told("Ada Example", "2026-12-01"), Told("Bob Someone", "2026-12-02"))


@pytest.mark.parametrize(
    ("day", "rest", "ids"),
    [
        # A source dated them a day late, so that night is listed as the one before.
        ("01", "Bob.Someone", (2,)),
        ("02", "Ada.Example", (1,)),
        ("01", "Ada.Example", (1,)),
        ("01", "Cleo.Other", (1,)),
        ("03", "Bob.Someone", (2,)),
        ("03", "Cleo.Other", ()),
        ("05", "Bob.Someone", ()),
    ],
)
def test_a_title_of_the_night_beside_it_says_more_than_the_day(day, rest, ids):
    assert _taken(_on(day, rest), _show(*NIGHTS)) == ids


@pytest.mark.parametrize(
    ("day", "rest", "ids"),
    [
        ("01", "Ada.Example", (1,)),
        ("01", "Bob.Someone", (1,)),
        ("01", "Ada.Example.Bob.Someone", (1,)),
        ("02", "Ada.Example", (2,)),
        ("02", "Ada.Example.Bob.Someone", (1,)),
        ("01", "Ada", (1,)),
    ],
)
def test_a_night_whose_own_title_has_the_words_keeps_them(day, rest, ids):
    nights = (Told("Ada Example, Bob Someone", "2026-12-01"), Told("Ada Example", "2026-12-02"))
    assert _taken(_on(day, rest), _show(*nights)) == ids


def test_nights_whose_day_is_unsure_are_told_by_their_title_alone():
    nights = _show(*(Told(t.title, t.aired, sure=False) for t in NIGHTS))
    assert _taken(_on("01", "Bob.Someone"), nights) == (2,)
    assert _taken(_on("01", "Cleo.Other"), nights) == ()


RACES = (Told("Example Grand Prix", "2026-11-22"), Told("Second Grand Prix", "2026-12-06"))


@pytest.mark.parametrize(
    ("day", "rest", "ids"),
    [
        ("06", "FP3", ()),
        ("06", "Shakedown", ()),
        ("06", "Podium", ()),
        ("06", "", (2,)),
        ("06", "Second.Grand.Prix", (2,)),
        ("06", "Race", (2,)),
        ("07", "Second.Grand.Prix", (2,)),
        ("05", "Qualifying", ()),
        ("05", "Second.Grand.Prix.Practice.Three", ()),
        ("06", "Qualifying", ()),
        ("06", "Second.Grand.Prix.Qualifying", ()),
        ("06", "Pre.Race.Show", ()),
        ("07", "Highlights", ()),
    ],
)
def test_what_goes_with_a_race_is_not_the_race(day, rest, ids):
    assert _taken(_on(day, rest), _show(*RACES)) == ids


@pytest.mark.parametrize("rest", ["Election.Preview", "Year.In.Recap", "Jane.Practice"])
def test_a_guest_or_a_topic_of_a_daily_show_is_no_part_of_a_race(rest):
    assert _taken(_on("01", rest), _show(*NIGHTS), daily=True) == (1,)


def test_an_episode_that_is_the_qualifying_is_found_by_that_name():
    show = _show(Told("Second Warm-up", "2026-12-05"), Told("Second Race", "2026-12-06"))
    assert _taken(_on("05", "Warm.Up"), show) == (1,)


def test_a_special_is_taken_only_by_its_title():
    show = Show(
        "Made Up Tonight",
        episodes={(0, 1): Told("Long Special Night", "2026-12-31"), (1, 1): Told("x", "2026-12-30")},
    )  # fmt: skip
    assert _taken(_on("31", "Bob.Someone"), show) == ()
    assert _taken(_on("31"), show) == ()
    assert _taken(_on("31", "Long.Special.Night"), show) == (1,)


@pytest.mark.parametrize(
    ("title", "part", "ids"),
    [("Ada Example", 1, ()), ("Ada Example", 2, ()), ("The Storm (2)", 2, (1,)),
     ("The Storm (2)", 1, ())],
)  # fmt: skip
def test_a_part_of_a_night_listed_as_one_episode_is_not_the_whole_of_it(title, part, ids):
    show = _show(Told(title, "2026-12-01"))
    assert _taken(_on("01", f"Part.{part}"), show) == ids


def _two(first: str | None, second: str | None) -> Show:
    return _show(*(Told(title, "2026-12-01") for title in (first, second)))


@pytest.mark.parametrize(
    ("first", "second", "rest", "ids"),
    [
        ("Ada Example", "Bob Someone", "Bob.Someone", (2,)),
        ("Ada Example", "Bob Someone", "Cleo.Other", ()),
        ("Ada Example", "Bob Someone", "REPACK", ()),
        ("Ada Example", "Bob Someone", "Part.2", (2,)),
        ("Ada Example", "Bob Someone", "Part.3", ()),
        ("Ada Example", "Bob Someone", "Ada.Example.Part.2", ()),
        ("Ada Example", "Bob Someone", "Part.1.and.2", ()),
        ("The Storm (1)", "The Storm (2)", "The.Storm.Part.2", (2,)),
        ("The Storm (1)", "The Storm (2)", "The.Storm", ()),
        # The parts of a story go on from the day before.
        ("The Storm (2)", "The Storm (3)", "The.Storm.Part.2", (1,)),
        ("The Storm (II)", "The Storm (III)", "The.Storm.Part.2", ()),
        (None, None, "Part.1", (1,)),
    ],
)
def test_only_a_part_or_a_title_tells_two_episodes_of_one_day_apart(first, second, rest, ids):
    name = f"Made.Up.Tonight.2026.12.01.{rest}.1080p.WEB-DL-GRP"
    assert _taken(name, _two(first, second)) == ids


def test_a_dated_name_of_another_show_or_another_year_is_refused():
    show = _show(*WEEKLY, year=2015)
    assert _taken("Made.Up.Tonight.2015.2026.12.01.1080p.WEB-DL-GRP", show) == (2,)
    assert _taken("Made.Up.Tonight.1998.2026.12.01.1080p.WEB-DL-GRP", show) == ()
    assert _taken("Made.Up.Tonight.Extra.2026.12.01.1080p.WEB-DL-GRP", show) == ()


@pytest.mark.parametrize(
    ("theirs", "rest", "says"),
    [
        # Of two shows of one name only the one with an episode that day can be meant.
        (("2026-12-04",), "Some.Guest", Says.OURS),
        (("2026-12-01",), "Some.Guest", Says.NOTHING),
        ((Told("Bob Someone", "2026-12-01"),), "Bob.Someone", Says.OTHER),
    ],
)
def test_a_namesake_is_weighed_by_what_it_aired_that_day(theirs, rest, says):
    ours = _show(Told("Ada Example", "2026-11-24"), Told("Cleo Other", "2026-12-01"), year=2015)
    other = _show(*theirs, year=2024)
    name = f"Made.Up.Tonight.2026.12.01.{rest}.1080p.WEB-DL-GRP"
    assert _judged(name, ours, other)[0].whose.says is says


def test_one_episode_named_by_its_day_is_no_disc():
    assert _taken("Made.Up.Tonight.2026.12.01.1080p.BluRay.AVC-GRP", _show(*WEEKLY)) == (2,)
