import dataclasses

import pytest

from mediaman.domain.engine.metadata.types import (
    AltTitle,
    Dispute,
    EpisodeInfo,
    MovieInfo,
    SeasonInfo,
    SeriesInfo,
)


def test_special_season_zero_is_allowed_but_episode_zero_is_not():
    assert EpisodeInfo(season_number=0, episode_number=1).season_number == 0
    with pytest.raises(ValueError):
        EpisodeInfo(season_number=1, episode_number=0)


@pytest.mark.parametrize("field", ["absolute_number", "scene_episode", "tvdb_episode_id"])
def test_episode_rejects_non_positive_numbers(field):
    with pytest.raises(ValueError):
        EpisodeInfo(season_number=1, episode_number=1, **{field: -1})


def test_values_are_frozen():
    ep = EpisodeInfo(season_number=1, episode_number=1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ep.title = "x"  # type: ignore[misc]


def test_season_rejects_episode_of_another_season():
    with pytest.raises(ValueError):
        SeasonInfo(season_number=2, episodes=(EpisodeInfo(season_number=1, episode_number=1),))


def test_series_rejects_duplicate_season_and_blank_title():
    with pytest.raises(ValueError):
        SeriesInfo(tmdb_id=1, title="Show", seasons=(SeasonInfo(1), SeasonInfo(1)))
    with pytest.raises(ValueError):
        SeriesInfo(tmdb_id=1, title=" ")


def test_movie_and_alt_title_validation():
    with pytest.raises(ValueError):
        MovieInfo(tmdb_id=0, title="Film")
    with pytest.raises(ValueError):
        AltTitle(title="", source="tmdb")
    with pytest.raises(ValueError):
        AltTitle(title="Other", source="tmdb", season_number=-1)


def test_dispute_is_for_regular_seasons_only():
    assert Dispute(season_number=1, episode_number=None, reason="count").episode_number is None
    with pytest.raises(ValueError):
        Dispute(season_number=0, episode_number=1, reason="title")
