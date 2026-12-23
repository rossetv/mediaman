"""A special is known by its title, and a trailer under an episode's number is none of it."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.api import Reason
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.reading import read_series
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Episode, Unit
from mediaman.domain.engine.release.parse_tv import parse_series

from .test_specs import _judge, _tv

SPECIALS = (
    Episode(id=1, season=0, number=1, title="Behind the Door"),
    Episode(id=2, season=0, number=3, title="The Frost Supper"),
)


def _specials():
    return _tv(unit=Unit("tv", 1, 0), episodes=SPECIALS, wanted=frozenset({1, 2}))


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
        "Example.Show.Extra.The.Frost.Supper.1080p.WEB.H264-GRP",
        "Another.Example.Show.The.Frost.Supper.1080p.WEB.H264-GRP",
    ],
)
def test_other_words_before_a_title_make_it_no_special_of_the_show(name):
    ctx = _specials()
    assert not build_candidate(_judge(name, ctx).candidate.item, ctx).episode_ids


def test_a_file_named_by_its_title_is_read_as_the_special_it_is():
    series = parse_series("Example.Show.S00E01.The.Frost.Supper.720p.WEB-DL.H.264-GRP")
    read = read_series(series, names=("Example Show",), aliases=(), episodes=SPECIALS, anime=False)
    assert (read.episode_ids, read.series.episodes) == ((2,), (3,))


@pytest.mark.parametrize(
    ("title", "word", "refused"),
    [
        ("The Frost Supper", "Featurette", True),
        ("The Frost Supper", "Trailer", True),
        # The words may be the title where none is known.
        (None, "Featurette", False),
        ("Episode 2", "Featurette", False),
        # A real episode named like an extra.
        ("The Making Of", "Making.Of", False),
        ("Trailer Park", "Trailer.Park", False),
    ],
)
def test_an_extra_under_an_episodes_number_is_refused_where_its_title_is_known(
    title, word, refused
):
    ctx = _tv(episodes=(Episode(id=1, season=1, number=2, title=title),), wanted=frozenset({1}))
    verdict = _judge(f"Example.Show.S01E02.{word}.1080p.WEB.H264-GRP", ctx)
    assert (Reason.EXTRAS in {r.reason for r in verdict.rejections}) is refused
