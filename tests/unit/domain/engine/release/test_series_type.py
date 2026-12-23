from __future__ import annotations

import pytest

from mediaman.domain.engine.metadata.types import SeriesInfo
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.series_type import resolve_series_type, series_type_of


@pytest.mark.parametrize(
    ("override", "default", "expected"),
    [
        (None, "standard", "standard"),
        (None, "anime", "anime"),
        ("anime", "standard", "anime"),
        ("standard", "anime", "standard"),
        ("bogus", "anime", "anime"),
        (None, "bogus", "standard"),
    ],
)
def test_resolve(override: str | None, default: str, expected: str) -> None:
    assert resolve_series_type(override, default) == expected


@pytest.mark.parametrize(
    ("anime", "library", "expected"),
    [
        (True, {"kind": "tv", "series_type_default": "standard"}, "anime"),
        (True, None, "anime"),
        (False, {"kind": "tv", "series_type_default": "standard"}, "standard"),
        (False, {"kind": "tv", "series_type_default": "anime"}, "anime"),
        (False, {"kind": "anime", "series_type_default": "standard"}, "anime"),
        (False, None, "standard"),
    ],
)
def test_a_show_is_an_anime_by_its_own_record_or_by_its_library(anime, library, expected) -> None:
    info = SeriesInfo(tmdb_id=1, title="Lantern Tide", anime=anime)
    assert series_type_of(info, library) == expected


def test_parse_release_combines_the_parsers() -> None:
    tv = parse_release("Some.Show.S02E05.FRENCH.1080p.WEB-DL.DV.H264-GRP", "tv")
    assert tv.series is not None and tv.movie is None
    assert (tv.title, tv.series.seasons, tv.series.episodes) == ("Some Show", (2,), (5,))
    assert tv.quality.name == "WEBDL-1080p" and tv.dolby_vision and tv.languages == ["fr"]
    assert tv.release_group == "GRP" and not tv.unparsed
    movie = parse_release("Some.Movie.2019.2160p.BluRay.REMUX-GRP", "movie")
    assert movie.movie is not None and movie.series is None
    assert movie.title == "Some Movie" and movie.quality.name == "Remux-2160p"
    assert parse_release("a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6", "movie").unparsed
