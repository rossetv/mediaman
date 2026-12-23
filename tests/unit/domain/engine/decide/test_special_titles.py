"""A special is known by the title a release gives it."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.reading import read_series
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Episode, Unit
from mediaman.domain.engine.release.parse_tv import parse_series

from .test_specs import _judge, _tv

SPECIALS = (
    Episode(id=1, season=0, number=1, title="Behind the Door"),
    Episode(id=2, season=0, number=3, title="The Frost Supper", year=2025),
    Episode(id=3, season=0, number=4, title="Christmas Special", year=2025),
)


def _specials():
    return _tv(unit=Unit("tv", 1, 0), episodes=SPECIALS, wanted=frozenset({1, 2, 3}))


@pytest.mark.parametrize(
    "name",
    [
        "Example.Show.S00E01.The.Frost.Supper.720p.WEB-DL.H.264-GRP",
        "Example.Show.Christmas.Special.2025.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Example.Show.The.Frost.Supper.1080p.WEB.H264-GRP",
    ],
)
def test_a_special_is_the_one_whose_title_it_gives(name):
    ctx = _specials()
    candidate = build_candidate(_judge(name, ctx).candidate.item, ctx)
    assert candidate.episode_ids == (2,)
    assert not evaluate(candidate, ctx, blocklisted=False, free_bytes=None).rejections


@pytest.mark.parametrize(
    "name",
    [
        "Another.Example.Show.The.Frost.Supper.1080p.WEB.H264-GRP",
        # What stands before the title names an extra of the special.
        "Example.Show.Extra.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Example.Show.Christmas.Special.Making.of.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Example.Show.Special.Trailer.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Example.Show.Behind.the.Scenes.Special.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Example.Show.Special.Featurette.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Example.Show.Interview.Special.The.Frost.Supper.1080p.WEB.H264-GRP",
        # A film or a spin-off of another year.
        "Example.Show.The.Frost.Supper.2019.1080p.BluRay.x264-GRP",
        # What follows the title names an extra of the special.
        "Example.Show.The.Frost.Supper.2025.Behind.the.Scenes.1080p.WEB.H264-GRP",
        "Example.Show.The.Frost.Supper.2025.Trailer.1080p.WEB.H264-GRP",
        "Example.Show.The.Frost.Supper.2025.Making.Of.1080p.WEB.H264-GRP",
        "Example.Show.The.Frost.Supper.2025.Extras.1080p.WEB.H264-GRP",
        "Example.Show.Christmas.Special.2025.Behind.the.Scenes.1080p.WEB.H264-GRP",
        "Example.Show.The.Frost.Supper.1080p.Behind.the.Scenes.WEB.H264-GRP",
        "Example.Show.The.Frost.Supper.GERMAN.Making.Of.1080p.WEB.H264-GRP",
        # A title many shows give says nothing without its year.
        "Example.Show.Christmas.Special.1080p.WEB.H264-GRP",
        "Example.Show.2011.Christmas.Special.1080p.WEB.H264-GRP",
    ],
)
def test_no_special_is_read_into_a_name_that_may_be_of_something_else(name):
    ctx = _specials()
    assert not build_candidate(_judge(name, ctx).candidate.item, ctx).episode_ids


@pytest.mark.parametrize(
    "name",
    [
        "Example.Show.2025.Christmas.Special.1080p.WEB.H264-GRP",
        "Example.Show.Christmas.Special.2025.1080p.WEB.H264-GRP",
    ],
)
def test_a_title_many_shows_give_is_the_special_of_the_year_said(name):
    ctx = _specials()
    assert build_candidate(_judge(name, ctx).candidate.item, ctx).episode_ids == (3,)


def test_a_file_named_by_its_title_is_read_as_the_special_it_is():
    series = parse_series("Example.Show.S00E01.The.Frost.Supper.720p.WEB-DL.H.264-GRP")
    read = read_series(series, names=("Example Show",), aliases=(), episodes=SPECIALS, anime=False)
    assert (read.episode_ids, read.series.episodes) == ((2,), (3,))


@pytest.mark.parametrize(
    "name",
    [
        # A guide's special called "Trailer" is not every trailer.
        "Example.Show.S00E07.Trailer.1080p.WEB.H264-GRP",
        "Example.Show.S00E07.The.Frost.Supper.1080p.Behind.the.Scenes.WEB.H264-GRP",
    ],
)
def test_an_extra_keeps_the_number_it_is_posted_under(name):
    episodes = (*SPECIALS, Episode(id=4, season=0, number=5, title="Trailer", year=2025))
    read = read_series(
        parse_series(name), names=("Example Show",), aliases=(), episodes=episodes, anime=False
    )
    assert (read.episode_ids, read.series.episodes) == ((), (7,))


def test_a_special_whose_own_title_names_an_extra_is_still_it():
    episodes = (Episode(id=1, season=0, number=1, title="Behind the Scenes", year=2025),)
    ctx = _tv(unit=Unit("tv", 1, 0), episodes=episodes, wanted=frozenset({1}))
    name = "Example.Show.Special.Behind.the.Scenes.2025.1080p.WEB.H264-GRP"
    assert build_candidate(_judge(name, ctx).candidate.item, ctx).episode_ids == (1,)
