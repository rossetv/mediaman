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
        # Dual audio that names neither language is the original one and an English dub.
        ("Fake.Movie.2020.Dual.Audio.1080p-GRP", [MULTI, "en"]),
        # A bare "DUAL" says two languages, not which the second is.
        ("Fake.Movie.2020.DUAL.1080p-GRP", [MULTI]),
        ("Fake.Movie.2020.1080p.WEB.DUAL-GRP", [MULTI]),
        ("Fake.Movie.2020.1080p.DUAL", [MULTI]),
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
    "name",
    [
        "Fake.Movie.2020.Dual.1080p-GRP",
        "Fake.Movie.2020.Dual.Brown.1080p",
        "Fake.Movie.2020.DUAL.Brown.1080p",
        "Fake.Movie.2020.DUAL.Subs.1080p",
        # A release group of that name.
        "Fake.Movie.2020.1080p.WEB-DL-DUAL",
    ],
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
        ("Made.Up.Show.S01E04.Japanese.Garden.Party.1080p.WEB.H264-GRP", [UNKNOWN]),
        ("Made.Up.Show.S02E01.Greek.Island.Recipes.REPACK.720p.WEB-DL-GRP", [UNKNOWN]),
        ("Made.Up.Show.S02E01.The.German.Job.1080p.WEB-DL-GRP", [UNKNOWN]),
        ("Made.Up.Show.S01E04.GERMAN.1080p.WEB-DL-GRP", ["de"]),
        ("Made.Up.Show.S01E04.Japanese.Garden.Party.1080p.WEB.FRENCH-GRP", ["fr"]),
        ("Made.Up.Show.S01E04.E05.GERMAN.DL.1080p.WEB-DL-GRP", ["de", UNKNOWN]),
        ("Made.Up.Show.E08.Ein.Titel.German.2011.AC3D.DL.1080p.BluRay-GRP", ["de", UNKNOWN]),
    ],
)
def test_a_language_word_inside_an_episode_title_is_not_audio(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Made.Up.Show.S01E01.GERMAN.AC3.DL.1080p.WEB.x264-GRP", ["de", UNKNOWN]),
        ("Made.Up.Show.S01E01.GERMAN.DUBBED.720p.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.AC3.WS.DVDRip.XviD-GRP", ["de"]),
        ("Made.Up.Show.S01E01.FRENCH.AC3.HDTV.x264-GRP", ["fr"]),
        ("Made.Up.Show.S01E01.ITA.ENG.AC3.1080p.WEB-DL-GRP", ["it", "en"]),
        ("Made.Up.Show.S01E01.GERMAN-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.AAC.1080p.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.DTS.1080p.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.DD5.1.1080p.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.HDR.1080p.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.UHD.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.10bit.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.NF.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.AMZN.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.READNFO.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.SUBFORCED.WEB-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.ENGLISH.1080p.WEB-GRP", ["de", "en"]),
    ],
)
def test_a_language_tag_followed_by_any_release_tag_is_still_audio(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    "name",
    [
        "Made.Up.Show.S01E01.Japanese.Garden.Party.1080p.WEB-GRP",
        "Made.Up.Show.S01E01.The.German.Job.720p.WEB-GRP",
    ],
)
def test_a_language_word_before_an_ordinary_word_stays_an_episode_title(name: str) -> None:
    assert parse_languages(name) == [UNKNOWN]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Made.Up.Show.S01E01.ITA.DLMux.1080p-GRP", ["it"]),
        ("Made.Up.Show.S01E01.ITA.WEBMux.x264-GRP", ["it"]),
        ("Made.Up.Show.S01E01.ITA.ENG.WEBMux.x264-GRP", ["it", "en"]),
        ("Made.Up.Show.S01E01.GERMAN.TVRip.XviD-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.DivX-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.LD.DVDRip.XviD-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.BD.1080p-GRP", ["de"]),
        ("Made.Up.Show.E08.German.ANiME.AC3D.DL.1080p.BluRay-GRP", ["de", UNKNOWN]),
        ("Made.Up.Show.S01E01.FRENCH.HDLight.1080p-GRP", ["fr"]),
        ("Made.Up.Show.S01E01.GERMAN.BDRemux.1080p-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.UNRATED.1080p-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.Directors.1080p-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.Theatrical.1080p-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.WEBHD.1080p-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.SATRip.XviD-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.DVDSCR.XviD-GRP", ["de"]),
        ("Made.Up.Show.S01E01.GERMAN.DSR.XviD-GRP", ["de"]),
    ],
)
def test_a_language_tag_before_a_source_word_is_audio(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    "name",
    [
        "Made.Up.Show.S01E01.GERMAN.XviD-GRP",
        "Made.Up.Show.S01E01.GERMAN.HDRip-GRP",
    ],
)
def test_a_language_tag_right_at_the_end_of_the_title_stretch_is_audio(name: str) -> None:
    assert parse_languages(name) == ["de"]


def test_a_language_tag_followed_by_the_group_after_a_hyphen_is_audio() -> None:
    assert parse_languages("Made.Up.Show.S01E01.GERMAN-GRP.x264") == ["de"]


def test_subtitle_words_between_language_runs_in_an_episode_title_keep_the_first_run() -> None:
    assert parse_languages("Made.Up.Show.S01E01.ENG.SUBS.FRE.Wedding.1080p-GRP") == ["en"]


@pytest.mark.parametrize(
    "name",
    [
        "Made.Up.Show.S02E05.The.Irish.1080p.WEB-GRP",
        "Made.Up.Show.S02E05.The.Georgian.720p.WEB-GRP",
        "Made.Up.Show.S02E05.The.Persian.HDTV-GRP",
        "Made.Up.Show.S02E05.The.Brazilian.1080p.WEB-GRP",
        "Made.Up.Show.S02E05.A.Catalan.1080p.WEB-GRP",
        "Made.Up.Show.S02E05.The.Irish-GRP",
        "Made.Up.Show.S02E05.The.French.1080p.WEB-GRP",
        "Made.Up.Show.S02E05.Tale.Of.The.Irish.1080p.WEB-GRP",
        "MADE.UP.SHOW.S02E05.THE.IRISH.1080p.WEB-GRP",
        "made.up.show.s02e05.the.french.1080p.web-grp",
        "Made.Up.Show.2x05.The.Irish",
        "Made.Up.Show.2024.05.06.The.Irish",
        "[Grp] Made Up Show - 05 The Irish [1080p]",
        "[Grp]_Made_Up_Show_-_05v2_The_Irish_[1080p]",
        "Made.Up.Show.S02E05.1080p.WEB.H264-Irish",
        "Fake.Movie.2020.1080p.WEB.H264-Irish",
        "Fake.Movie.2020.1080p.WEB.H264-Irish[rarbg].mkv",
    ],
)
def test_a_nationality_in_an_episode_title_or_a_group_name_is_not_audio(name: str) -> None:
    assert parse_languages(name) == [UNKNOWN]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Made.Up.Show.S02E05.Irish.Dubbed.1080p.WEB-GRP", ["ga"]),
        ("Made.Up.Show.S02E05.Persian.Audio.1080p.WEB-GRP", ["fa"]),
        ("Made.Up.Show.S02E05.DUB.Catalan.1080p.WEB-GRP", ["ca"]),
        ("Made.Up.Show.S02E05.1080p.WEB.Georgian-GRP", ["ka"]),
        ("Made.Up.Show.S02E05.720p.BRAZILIAN.WEB-GRP", ["pt"]),
        ("Made.Up.Show.S02E05.The.French.Dubbed.1080p.WEB-GRP", ["fr"]),
        ("Fake.Movie.2020.Irish.1080p.WEB-GRP", ["ga"]),
        ("Irish", ["ga"]),
    ],
)
def test_a_nationality_beside_a_dub_word_or_among_the_tags_is_audio(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("tag", "code"),
    [("SKDUB", "sk"), ("SKDABING", "sk"), ("UADUB", "uk"), ("CZDUBBED", "cs")],
)
def test_a_short_code_and_a_dub_word_written_as_one_are_audio(tag: str, code: str) -> None:
    assert parse_languages(f"Fake.Movie.2020.1080p.{tag}-GRP") == [code]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Show.S02E05.Some.Title.CATALAN.1080p.WEB-GRP", ["ca"]),
        ("Show.S02E05.PERSIAN.1080p", ["fa"]),
        ("Show.S02E05.CATALAN.HDTV", ["ca"]),
        ("Show.S02E05.Title.BRAZILIAN.720p", ["pt"]),
        ("Show.S02E05.Some.Title.Irish.1080p.WEB-GRP", ["ga"]),
        ("Show.S02E05.Georgian.720p.WEB-GRP", ["ka"]),
        ("Show.S02E05.What.Is.The.FRENCH.1080p", ["fr"]),
        ("Show.S02E05.Enter.The.GERMAN.DL.1080p", ["de", UNKNOWN]),
        ("Show.S02E05.Enter.The.German.DL.1080p", ["de", UNKNOWN]),
        ("Show.S02E05.Enter.The.French.ML.1080p", ["fr"]),
        ("Show.S02E05.Find.A.CATALAN.1080p", ["ca"]),
        ("Show.2x05.What.Is.The.FRENCH.1080p", ["fr"]),
        ("Show.S02E05.Part.A.German.1080p", ["de"]),
        ("Show - 05 GERMAN Uncensored [1080p]", ["de"]),
    ],
)
def test_a_dub_tag_standing_where_an_episode_title_stands_is_audio(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


def test_capitals_say_dub_when_only_the_series_title_shows_the_name_is_mixed_case() -> None:
    name = "Show.S02E05.A.CATALAN.1080p"
    assert parse_languages(name, len("Show")) == ["ca"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Moon Tide - 05 [German][Judas][1080p]", ["de"]),
        ("Moon Tide - 05 [RUS(ext), JAP+Sub] [720p]", ["ru"]),
        ("Moon Tide - 05 [ITA][Funsub][1080p]", ["it"]),
        ("Moon Tide - 05 (French) [Judas] [1080p]", ["fr"]),
        ("Moon Tide - 05 GERMAN Version [1080p]", ["de"]),
        ("Moon Tide - 01-12 [German][Batch][1080p]", ["de"]),
        ("Show 2x05 [Spanish][Newpct][720p]", ["es"]),
        ("Show.2024.05.06.GERMAN.DOKU.1080p.WEB-GRP", ["de"]),
        ("Movie.2020.1080p.BluRay.DDP5.1x264.GERMAN.Synced-GRP", ["de"]),
        ("Movie.2020.1080p.BluRay.DDP5.1x264.The.German.Synced-GRP", ["de"]),
    ],
)
def test_a_dub_tag_followed_by_a_word_after_a_loose_episode_marker_is_audio(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "[Grp] Moon Tide - 05 [1080p][Multiple Subtitle][ENG][POR-BR][SPA-LA][SPA][ARA][FRE]",
            [UNKNOWN],
        ),
        ("[Grp] Moon Tide - 05 [1080p][Multi-Subs][ENG][IND][MAY][THA][VIE][GER]", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 (Multiple Subtitles: ENG, SPA-LA, FRE)", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [MultiSub ENG FRE]", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [ENG][POR-BR][SPA-LA][Subs]", [UNKNOWN]),
        ("Fake.Movie.2020.1080p.HardSub.FRE-GRP", [UNKNOWN]),
        # Sound named beside a list of subtitles stays sound.
        ("[Grp] Moon Tide - 05 [Dual Audio][ENG][JPN]", [MULTI, "en", "ja"]),
        ("[Grp] Moon Tide - 05 [Dual Audio][Multi-Subs]", [MULTI, "en"]),
        ("Fake.Movie.2020.MULTi.AAC.1080p-GRP", [MULTI]),
        ("Fake.Movie.2020.iTA.ENG.AAC.1080p.Sub.iTA.ENG-GRP", ["it", "en"]),
        ("Fake.Movie.2020.Dub.GER.Sub.ENG.FRE-GRP", ["de"]),
        ("[Grp] Moon Tide - 05 [Multi-Subs][ENG DUB]", ["en"]),
        ("Fake.Movie.2020.GERMAN.No.Subs.1080p-GRP", ["de"]),
    ],
)
def test_a_list_of_subtitle_languages_is_not_sound(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Fake.Movie.2020.iTALiAN.MULTiSUB.1080p-GRP", ["it"]),
        ("Fake.Movie.2020.GERMAN.MULTiSUBS.1080p-GRP", ["de"]),
        ("Fake.Movie.2020.German.Multi.Subs.1080p-GRP", ["de"]),
        ("Fake.Movie.2020.GERMAN.1080p.Multi-Subs-GRP", ["de"]),
        ("Fake.Movie.2020.KOR.MultiSub.1080p-GRP", ["ko"]),
        ("Fake.Movie.2020.iTA.ENG.MULTiSUB.1080p-GRP", ["it", "en"]),
        ("Fake.Movie.2020.SPANiSH.SOFTSUBS.1080p-GRP", [UNKNOWN]),
        ("Fake.Movie.2020.1080p.FRE.SoftSubs-GRP", [UNKNOWN]),
        ("Fake.Movie.2020.ENG.SoftSubs.1080p-GRP", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [JPN+ENG][Multi-Subs]", ["ja", "en"]),
        ("[Grp] Moon Tide - 05 [ENG.JPN][MultiSub]", ["en", "ja"]),
        ("Fake.Movie.2020.MULTiSUBS.FRENCH.1080p-GRP", ["fr"]),
        # A list behind the word is one of subtitles when it is bracketed or holds several.
        ("[Grp] Moon Tide - 05 [Multiple Subtitle] [ENG][POR-BR]", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [Multi-Subs][FRE]", [UNKNOWN]),
        ("Fake.Movie.2020.MULTiSUBS.FRENCH.GERMAN.1080p-GRP", [UNKNOWN]),
        ("Fake.Movie.2020.ENG.SUBS.1080p-GRP", [UNKNOWN]),
        ("Fake.Movie.2020.iTA.SUB.1080p-GRP", [UNKNOWN]),
    ],
)
def test_a_language_before_a_word_for_many_subtitles_is_sound(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("[Grp] Moon Tide - 05 [ENG] [1080p]", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [ENG][FRE][GER]", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [CHS]", [UNKNOWN]),
        ("[Grp] Moon Tide - 05 [1080p][CHT]", [UNKNOWN]),
        ("[Grp][Moon Tide][05][CHS]", [UNKNOWN]),
        # Japanese in the list, or a word for the sound, says what is heard.
        ("[Grp] Moon Tide - 05 [JPN+ENG]", ["ja", "en"]),
        ("[Grp] Moon Tide - 05 [ENG.JPN]", ["en", "ja"]),
        ("[Grp] Moon Tide - 05 [ENG DUB]", ["en"]),
        ("[Grp] Moon Tide - 05 ITA DUB SUB ITA", ["it"]),
        ("[Grp] Moon Tide - 05 [Dual Audio][ENG][GER]", [MULTI, "en", "de"]),
        ("[Grp] Moon Tide - 05 [MULTi][FRE]", [MULTI, "fr"]),
        ("[Grp] Moon Tide - 05 TRUEFRENCH", ["fr"]),
        ("Moon.Tide.S01E05.GERMAN.1080p-GRP", ["de"]),
        # A title that is itself in brackets is not a group.
        ("[Moon].2020.GERMAN.1080p-GRP", ["de"]),
    ],
)
def test_a_bare_tag_on_an_anime_style_name_says_nothing_of_the_sound(
    name: str, expected: list[str]
) -> None:
    assert parse_languages(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Fake.Movie.2020.DUBBED.1080p-GRP", ["en"]),
        ("Fake.Movie.2020.1080p.WEB-DL.DUBBED-GRP", ["en"]),
        ("[Grp] Moon Tide - 05 (Dub) [1080p]", ["en"]),
        ("[Grp] Moon Tide - 05 [Dub]", ["en"]),
        ("[Grp] Moon Tide - 05 [Eng-Subs] DUBBED", ["en"]),
        ("Moon.Tide.S01E02.DUBBED.1080p-GRP", ["en"]),
        # A language, or several, says more than the word.
        ("Fake.Movie.2020.GERMAN.DUBBED-GRP", ["de"]),
        ("Fake.Movie.2020.MULTi.DUBBED-GRP", [MULTI]),
        ("[Grp] Moon Tide - 05 [Dual Audio][Dub]", [MULTI, "en"]),
        ("Fake.Movie.2020.NORDiC.DUBBED-GRP", [UNKNOWN]),
        # A word of an episode's title, and a group.
        ("Moon.Tide.S01E02.Rub.a.Dub.1080p-GRP", [UNKNOWN]),
        ("Fake.Movie.2020.1080p.x264-DUB", [UNKNOWN]),
    ],
)
def test_a_dub_with_no_language_named_is_an_english_one(name: str, expected: list[str]) -> None:
    assert parse_languages(name) == expected
