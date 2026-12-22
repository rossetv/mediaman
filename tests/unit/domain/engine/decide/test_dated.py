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


def _show(*told: Told | str, title: str = "Made Up Tonight", **fields) -> Show:
    """A show whose first season is *told*, each episode or the day it aired."""
    episodes = {(1, n): Told(aired=t) if isinstance(t, str) else t for n, t in enumerate(told, 1)}
    return Show(title, episodes=episodes, **fields)


def _judged(name: str, show: Show, *namesakes: Show):
    ctx = TitleContext(
        unit=Unit("tv", 1),
        names=("Made Up Tonight",),
        profile=PROFILE,
        merged=PROFILE,
        year=show.year,
        episodes=tuple(Episode(n, s, n) for s, n in show.episodes),
        wanted=frozenset(n for _, n in show.episodes),
        show=show,
        namesakes=namesakes,
    )
    item = NewznabItem(
        title=name, guid="g", link="https://indexer.example.invalid/get/g", size=None, pubdate=None,
        indexer_id=3, categories=(), grabs=None, tvdbid=None, imdbid=None, tmdbid=None,
        tvmazeid=None,
    )  # fmt: skip
    candidate = build_candidate(item, ctx)
    return candidate, evaluate(candidate, ctx, blocklisted=False, free_bytes=None)


def _taken(name: str, show: Show, *namesakes: Show) -> tuple[int, ...]:
    candidate, verdict = _judged(name, show, *namesakes)
    return candidate.episode_ids if verdict.accepted else ()


def _nightly(count: int, first: date = date(2026, 11, 30)) -> list[str]:
    return [str(first + timedelta(days=n)) for n in range(count)]


NAME = "Made.Up.Tonight.2026.12.{}.Some.Guest.1080p.WEB-DL-GRP"
WEEKLY = ("2026-11-24", "2026-12-01", "2026-12-08")
LATE = [f"{day}T04:35:00+00:00" for day in _nightly(5)]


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
        # Times in UTC may be the next day's: which of two nights it is, nobody can say.
        (LATE, "02", ()),
        ((LATE[1], "2026-12-15"), "01", (1,)),
        ((LATE[2], "2026-12-15"), "01", (1,)),
        ((), "01", ()),
        ((Told("Some Guest"),), "01", ()),
    ],
)
def test_the_episode_is_the_one_aired_that_day_or_the_only_one_a_day_off(aired, day, ids):
    assert _taken(NAME.format(day), _show(*aired)) == ids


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
