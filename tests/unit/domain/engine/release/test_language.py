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
        ("Made.Up.Show.S01E02.1080p.WEB-DL.GERMAN.DL.x264-GRP", ["de", UNKNOWN]),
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
    assert parse_languages("Fake.Movie.2020.GERMAN.DL.1080p.ENG.SUBS-GRP") == ["de", UNKNOWN]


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


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Fake.Movie.2020.German.DL.1080p.BluRay.x264-GRP", ["de", UNKNOWN]),
        ("Fake.Movie.2020.GERMAN.1080p.WEB-DL.x264-GRP", ["de"]),
        ("Fake.Movie.2020.GERMAN.1080p.WEB.DL.x264-GRP", ["de"]),
        ("Fake.Movie.2020.DL.1080p.BluRay.x264-GRP", [UNKNOWN]),
        ("Fake.Movie.2020.German.ENG.DL.1080p.BluRay-GRP", ["de", "en"]),
    ],
)
def test_german_dual_language_adds_the_original_audio(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Fake.Movie.2019.ITA.SPA.Sub.Ita.Eng.1080p-GRP", ["it", "es"]),
        ("Fake.Movie.2019.1080p.ita.jap.sub.ita.eng.ac3-GRP", ["it", "ja"]),
        ("Fake.Movie.2019.1080p.ENG.SUBS-GRP", [UNKNOWN]),
    ],
)
def test_audio_before_a_sub_tag_stays_audio(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize("token", ["Fre", "FRA", "Esp"])
def test_short_scene_aliases_are_read(token: str) -> None:
    expected = ["es"] if token == "Esp" else ["fr"]
    assert parse_languages(f"Fake.Movie.2020.{token}.1080p.BluRay-GRP") == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Made.Up.Show.S01E04.Japanese.Week.1080p.WEB.H264-GRP", [UNKNOWN]),
        ("Made.Up.Show.S02E01.Greek.Vases.and.Pots.REPACK.720p.WEB-DL-GRP", [UNKNOWN]),
        ("Made.Up.Show.S02E01.The.German.Job.1080p.WEB-DL-GRP", [UNKNOWN]),
        ("Made.Up.Show.S01E04.GERMAN.1080p.WEB-DL-GRP", ["de"]),
        ("Made.Up.Show.S01E04.Japanese.Week.1080p.WEB.FRENCH-GRP", ["fr"]),
        ("Made.Up.Show.S01E04.E05.GERMAN.DL.1080p.WEB-DL-GRP", ["de", UNKNOWN]),
        ("Made.Up.Show.E08.Ein.Titel.German.2011.AC3D.DL.1080p.BluRay-GRP", ["de", UNKNOWN]),
    ],
)
def test_a_language_word_inside_an_episode_title_is_not_audio(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected
