"""Audio languages parsed from release names (made-up titles)."""

from __future__ import annotations

import time

import pytest

from mediaman.domain.engine.release import language
from mediaman.domain.engine.release.language import MULTI, UNKNOWN, parse_languages
from mediaman.domain.tv.cast.tracks import LANGUAGES


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Made.Up.Show.S01E02.1080p.WEB-DL.GERMAN.DL.x264-GRP", ["de"]),
        ("Fake.Movie.2020.1080p.BluRay.FRENCH.x264-GRP", ["fr"]),
        ("Fake.Movie.2020.TRUEFRENCH.1080p.BluRay-GRP", ["fr"]),
        ("Fake.Movie.2020.1080p.ENG.ITA.AAC-GRP", ["en", "it"]),
        ("Fake Movie 2020 Japanese 1080p WEB-DL-GRP", ["ja"]),
        ("Fake.Movie.2020.NORWEGIAN.1080p-GRP", ["no"]),
        ("Fake.Movie.2020.1080p.BluRay.x264-GRP", [UNKNOWN]),
    ],
)
def test_audio_language_tags(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Fake.Movie.2020.MULTi.1080p.BluRay-GRP", [MULTI]),
        ("Fake.Movie.2020.MULTi.VFF.1080p-GRP", [MULTI, "fr"]),
        ("Fake.Movie.2020.Multi-Audio.1080p-GRP", [MULTI]),
        ("Fake.Movie.2020.Dual.Audio.1080p-GRP", [MULTI]),
        ("Fake.Movie.2020.DUAL.ENG.SPA.1080p-GRP", [MULTI, "en", "es"]),
    ],
)
def test_multi_audio_tags(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    "name",
    [
        "Fake.Movie.2020.1080p.BluRay.ENG.SUBS-GRP",
        "Fake.Movie.2020.1080p.Sub.English-GRP",
        "Fake.Movie.2020.1080p.VOSTFR-GRP",
        "Fake.Movie.2020.1080p.FRENCH.Subbed-GRP",
        "Fake.Movie.2020.MULTi.ENG.GER.Subs-GRP",
    ],
)
def test_subtitle_only_tags_are_not_audio(name: str) -> None:
    assert parse_languages(name) == [UNKNOWN]


def test_subtitles_do_not_hide_the_audio_language() -> None:
    assert parse_languages("Fake.Movie.2020.GERMAN.DL.1080p.ENG.SUBS-GRP") == ["de"]


def test_a_language_word_inside_another_word_is_ignored() -> None:
    assert parse_languages("Englishman.Fake.Movie.2020.1080p-GRP") == [UNKNOWN]


def test_every_code_is_one_mediaman_knows() -> None:
    codes = set(language._CODE_BY_TOKEN.values())
    assert codes <= set(LANGUAGES)


def test_only_the_text_after_the_title_is_read() -> None:
    name = "Quiet.Chi.Orchard.S01E01.720p"
    assert parse_languages(name) == ["zh"]
    assert parse_languages(name, name.index("S01")) == [UNKNOWN]
    assert parse_languages("Fake.Movie.2020.GERMAN.1080p", len("Fake.Movie.2020")) == ["de"]


@pytest.mark.parametrize(
    "name", ["Fake.Movie.2020.Dual.1080p-GRP", "Fake.Movie.2020.Dual.Brown.1080p"]
)
def test_a_lone_dual_is_not_multi(name: str) -> None:
    assert parse_languages(name) == [UNKNOWN]


def test_a_name_over_the_length_cap_is_refused_fast() -> None:
    hostile = "Title" + " " * 1600 + "German"
    start = time.perf_counter()
    result = parse_languages(hostile)
    assert time.perf_counter() - start < 0.1
    assert result == [UNKNOWN]
