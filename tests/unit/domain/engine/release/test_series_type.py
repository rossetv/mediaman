from __future__ import annotations

import pytest

from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.series_type import resolve_series_type, suggest_series_type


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
    ("kw", "expected"),
    [
        ({"library_kind": "anime"}, "anime"),
        ({"library_kind": "movie", "genres": ["Anime"]}, "standard"),
        ({"library_kind": "movies", "genres": ["Anime"]}, "standard"),
        ({"library_kind": "tv", "genres": ["Drama"]}, "standard"),
        ({"library_kind": "tv", "genres": ["Anime"]}, "anime"),
        ({"library_kind": "tv", "genres": ["animation"]}, "standard"),
        ({"library_kind": "tv", "genres": ["Animation"], "original_language": "en"}, "standard"),
        ({"library_kind": "tv", "genres": ["Animation"], "original_language": "ja"}, "anime"),
        ({"library_kind": "tv", "genres": ["Animation"], "original_language": "JA"}, "anime"),
        ({"library_kind": "tv", "genres": ["Animation"], "studio": "Madhouse"}, "anime"),
        ({"library_kind": "tv", "genres": ["Drama"], "original_language": "ja"}, "standard"),
    ],
)
def test_suggest(kw: dict[str, object], expected: str) -> None:
    assert suggest_series_type(**kw) == expected  # type: ignore[arg-type]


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
