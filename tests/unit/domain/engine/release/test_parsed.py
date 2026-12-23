"""The one-call release reader: languages are read only after the title."""

from __future__ import annotations

import time

import pytest

from mediaman.domain.engine.release.parsed import parse_release


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Quiet.Chi.Orchard.S01E01.720p.WEB-DL-GRP", "tv"),
        ("Quiet.Dan.Orchard.2019.1080p.BluRay.x264-GRP", "movie"),
        ("Quiet.French.Orchard.2021.1080p.BluRay.x264-GRP", "movie"),
    ],
)
def test_a_language_word_in_the_title_is_not_a_language_tag(name, kind):
    assert parse_release(name, kind).languages == ["unknown"]


def test_a_language_tag_after_the_title_is_still_read():
    parsed = parse_release("Quiet.French.Orchard.2021.GERMAN.1080p.BluRay.x264-GRP", "movie")
    assert parsed.languages == ["de"]


def test_an_unparsed_name_is_scanned_whole():
    parsed = parse_release("0123456789abcdef0123456789abcdef.FRENCH", "movie")
    assert parsed.unparsed
    assert parsed.languages == ["fr"]


def test_a_movie_with_no_release_group_gives_none():
    assert parse_release("Some.Movie.2019.1080p.BluRay.x264", "movie").release_group is None


def test_the_series_type_reaches_the_tv_parser():
    parsed = parse_release("[Grp] Quiet Orchard - 105 [1080p]", "tv", "anime")
    assert parsed.series is not None and not parsed.unparsed
    assert parsed.series.absolute_episodes == (105,)


def test_kind_anime_is_read_as_tv_of_the_anime_series_type():
    # only the anime reader takes "- 105" as absolute episode 105; the standard one reads S01E05
    name = "Quiet.Orchard.-.105.720p-GRP"
    assert parse_release(name, "tv").series.episodes == (5,)  # type: ignore[union-attr]
    parsed = parse_release(name, "anime")  # type: ignore[arg-type]
    assert parsed.kind == "tv" and parsed.series is not None and parsed.movie is None
    assert parsed.series.absolute_episodes == (105,) and parsed.series.episodes == ()


@pytest.mark.parametrize(
    ("name", "series_type", "quality"),
    [
        ("[Grp] Moon Tide - 05 (1080p) [C0D1E2F3].mkv", "anime", "WEBDL-1080p"),
        ("[Grp] Moon Tide - 05 (720p).mkv", "anime", "WEBDL-720p"),
        ("[Grp] Moon Tide - 05 [1080p][HDTV]", "anime", "HDTV-1080p"),
        ("Moon.Tide.S01E05.1080p.x264-GRP", "standard", "HDTV-1080p"),
    ],
)
def test_an_anime_name_with_a_resolution_and_no_source_is_a_web_copy(name, series_type, quality):
    assert parse_release(name, "tv", series_type).quality.name == quality


def test_entities_are_decoded_before_the_title_is_skipped_for_languages():
    parsed = parse_release("Quiet.Orchard.&amp;.Brook.S02E09.1080p.WEB-DL.GERMAN-GRP", "tv")
    assert (parsed.title, parsed.languages) == ("Quiet Orchard & Brook", ["de"])


def test_the_parsed_name_is_the_decoded_name():
    parsed = parse_release("Quiet.Orchard.&amp;.Brook.S02E09.1080p-GRP", "tv")
    assert parsed.name == "Quiet.Orchard.&.Brook.S02E09.1080p-GRP"


def test_a_name_over_the_length_cap_is_not_decoded():
    name = "Quiet.Orchard.&amp;." + "x" * 600 + ".S02E09.1080p-GRP"
    assert parse_release(name, "tv").name == name


def test_a_name_of_exactly_512_characters_is_decoded_and_one_longer_is_not():
    base = "Quiet.Orchard.S01E01.&amp;.720p-GRP"
    at_limit = base + "x" * (512 - len(base))
    over = at_limit + "x"
    assert parse_release(at_limit, "tv").name == at_limit.replace("&amp;", "&")
    assert parse_release(over, "tv").name == over


@pytest.mark.parametrize(
    ("piece", "kind"),
    [
        (".[a]", "movie"),
        ("[a]1x", "movie"),
        ("x[12345678].[a].", "movie"),
        ("]", "movie"),
        ("2020.german ", "movie"),
    ],
)
def test_a_hostile_name_is_read_fast(piece, kind):
    name = ("[g] " + piece * 512)[:511] + "!"
    start = time.perf_counter()
    parse_release(name, kind)
    assert time.perf_counter() - start < 0.3


def test_a_film_name_with_a_group_and_hash_and_no_year_is_read():
    parsed = parse_release("[Grp] Quiet Orchard [1080p][ABCD1234].mkv", "movie")
    assert (parsed.title, parsed.movie.year) == ("Quiet Orchard", 0)  # type: ignore[union-attr]


def test_a_reposts_suffix_is_not_part_of_an_episodes_group():
    name = "Moon.Tide.S02E05.1080p.WEB-DL.H.264-GRP-Rakuv"
    assert parse_release(name, "tv").release_group == "GRP"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Quiet.Orchard.2019.2160p.AI.Upscale.BluRay.x265-GRP", "movie"),
        ("Quiet Orchard 2019 AI Enhanced 4K 2160p WEB-DL x265-GRP", "movie"),
        ("Quiet.Orchard.2019.UpScaled.2160p.WEB-DL.x265-GRP", "movie"),
        ("Quiet.Orchard.2019.2160p.WEB-DL.x265-AI-Upscale", "movie"),
        ("Quiet.Orchard.S01E02.2160p.Upscaled.WEB-DL.x265-GRP", "tv"),
        ("Quiet.Orchard.S01.AIUpscale.2160p.WEB-DL.x265-GRP", "tv"),
    ],
)
def test_an_upscaled_picture_is_unfit(name, kind):
    assert parse_release(name, kind).unfit == "it is an upscaled picture"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("The.Upscale.2019.1080p.BluRay.x264-GRP", "movie"),
        ("Upscaled.S01E02.1080p.WEB-DL.x264-GRP", "tv"),
        ("Quiet.Orchard.S01E02.Upscale.Living.1080p.WEB-DL.x264-GRP", "tv"),
    ],
)
def test_a_title_that_says_upscale_is_not_unfit(name, kind):
    assert parse_release(name, kind).unfit is None


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Quiet.Orchard.2019.1080p.BluRay.x264-GRP.exe", "movie"),
        ("Quiet.Orchard.2019.1080p.BluRay.x264.SCR", "movie"),
        ("Quiet.Orchard.2019.1080p.BluRay.x264-GRP.lnk", "movie"),
        ("Quiet.Orchard.S01E02.1080p.WEB-DL.x264-GRP.bat", "tv"),
        ("Quiet.Orchard.S01.1080p.WEB-DL.x264-GRP.msi", "tv"),
    ],
)
def test_a_name_that_ends_like_a_program_is_unfit(name, kind):
    assert parse_release(name, kind).unfit == "its name ends like a program"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Quiet.Exe.2019.1080p.BluRay.x264-GRP", "movie"),
        ("Quiet.Orchard.2019.1080p.BluRay.x264-MSI", "movie"),
        ("Quiet.Orchard.S01E02.The.Bat.1080p.WEB-DL.x264-GRPexe", "tv"),
    ],
)
def test_a_name_that_merely_holds_a_programs_letters_is_not_unfit(name, kind):
    assert parse_release(name, kind).unfit is None


@pytest.mark.parametrize(
    "tags",
    [
        "1080p.WEB-DL.Passworded",
        "PASSWORD.PROTECTED.1080p.WEB-DL",
        "1080p.pw-protected",
        "1080p.FULL.MOVIE.password.in.nfo",
        "1080p.password.inside",
        "1080p pass in nfo",
        "1080p PW in the description",
    ],
)
def test_a_post_that_says_it_needs_a_password_is_unfit(tags):
    assert parse_release(f"Quiet.Orchard.2019.{tags}-GRP", "movie").unfit == "it needs a password"


@pytest.mark.parametrize(
    "title", ["Password.Protected", "The.Password.Inside", "Pass.in.Description"]
)
def test_a_title_about_passwords_needs_none(title):
    assert parse_release(f"{title}.2019.1080p.WEB-DL-GRP", "movie").unfit is None


@pytest.mark.parametrize(
    "tail",
    [
        "1080p.WEB.H264-GRP password in nfo",
        "1080p.WEB.H264-GRP password in comments",
        "1080p.WEB.H264-GRP.pass.in.NFO",
        "1080p.WEB.H264-GRP (passworded)",
        "1080p.WEB.H264-GRP PASSWORD PROTECTED",
        "1080p.WEB.H264-GRP [PASSWORD PROTECTED]",
        "1080p.WEB.H264-GRP.PASSWORDED",
    ],
)
@pytest.mark.parametrize(
    ("name", "kind"),
    [("Quiet.Orchard.2019.", "movie"), ("Quiet.Orchard.S01E04.", "tv")],
)
def test_a_password_said_behind_the_release_group_is_seen(name, kind, tail):
    assert parse_release(name + tail, kind).unfit == "it needs a password"


@pytest.mark.parametrize(
    "name",
    [
        "Quiet.Orchard.S01E05.Password.Protected.1080p.WEB.H264-GRP",
        "Quiet.Orchard.S01E05.Passworded.720p.HDTV.x264-GRP",
        "Quiet.Orchard.S01E05.The.Password.Inside.WEB.H264-GRP",
    ],
)
def test_an_episode_titled_about_passwords_needs_none(name):
    assert parse_release(name, "tv").unfit is None


@pytest.mark.parametrize(
    "prefix", ["[ Site.example ] ", "[Site.sh] ", "[GRP] ", "[PRiVATE]-[WtF]-"]
)
@pytest.mark.parametrize(("word", "code"), [("FRENCH", "fr"), ("GERMAN", "de"), ("iTALiAN", "it")])
@pytest.mark.parametrize(
    ("name", "kind", "series_type"),
    [
        ("Copper.Vale.2019.{}.1080p.BluRay.x264", "movie", "standard"),
        ("Copper Vale (2019) [1080p] [{}]", "movie", "standard"),
        ("Paper.Kettle.S01E04.{}.720p.WEB.H264", "tv", "standard"),
        ("Paper Kettle S01E04 [720p] [{}]", "tv", "standard"),
    ],
)
def test_a_prefix_in_brackets_does_not_hide_the_dub(prefix, word, code, name, kind, series_type):
    parsed = parse_release(prefix + name.format(word), kind, series_type)
    assert parsed.languages == [code]


@pytest.mark.parametrize(
    ("name", "kind", "series_type", "expected"),
    [
        ("[Grp] Moon Tide - 05 [ENG] [1080p]", "tv", "anime", ["unknown"]),
        ("[Grp] Moon Tide - 05 [1080p][CHS]", "tv", "anime", ["unknown"]),
        ("[Grp] Moon Tide - 05 [1080p][JPN+ENG][Multi-Subs]", "tv", "anime", ["ja", "en"]),
        # A file's name is read again with no series type at hand.
        ("[Grp] Moon Tide - 05 [ENG] [1080p]", "tv", "", ["unknown"]),
        ("[Grp] Moon Tide (1080p) [CHS] [9C41D0AA]", "movie", "standard", ["unknown"]),
        # A language word of a dotted name is one.
        ("[Grp] Moon Tide - 05 [1080p].GERMAN", "tv", "anime", ["de"]),
    ],
)
def test_the_lone_tag_of_an_anime_name_says_nothing_of_the_sound(name, kind, series_type, expected):
    assert parse_release(name, kind, series_type).languages == expected


@pytest.mark.parametrize(
    ("name", "kind", "unfit"),
    [
        ("Quiet.Orchard.S01E02.Upscale.1080p.WEB.H264-GRP", "tv", None),
        ("Quiet.Orchard.S01E02.The.Upscale.1080p.WEB.H264-GRP", "tv", None),
        ("Quiet.Orchard.S01E02.Upscale.WEB.H264-GRP", "tv", None),
        ("Quiet.Orchard.S01E02.1080p.Upscale.WEB.H264-GRP", "tv", "it is an upscaled picture"),
        ("Quiet.Orchard.S01E02.Upscaled.1080p.WEB.H264-GRP", "tv", "it is an upscaled picture"),
        ("Quiet.Orchard.S01E02.AI.Upscale.1080p.WEB-GRP", "tv", "it is an upscaled picture"),
        ("Quiet.Orchard.2019.2160p.NOT.UPSCALED.BluRay-GRP", "movie", None),
        ("Quiet.Orchard.S01E02.2160p.Not.Upscaled.WEB-GRP", "tv", None),
        ("Quiet.Orchard.2019.2160p.UPSCALED.BluRay-GRP", "movie", "it is an upscaled picture"),
        ("Quiet.Orchard.2019.1080p.WEB.exe ", "movie", "its name ends like a program"),
        ("Quiet.Orchard.2019.1080p.WEB.exe.", "movie", "its name ends like a program"),
        ("Quiet.Orchard.2019.1080p.WEB.scr.nzb", "movie", "its name ends like a program"),
        ("Quiet.Orchard.S01E02.1080p.WEB.exe.mkv", "tv", "its name ends like a program"),
        ("Quiet.Orchard.2019.1080p.WEB.scr.x264-GRP", "movie", None),
    ],
)
def test_upscaled_and_program_names_are_told_from_titles(name, kind, unfit):
    assert parse_release(name, kind).unfit == unfit


@pytest.mark.parametrize(
    ("name", "kind", "series_type", "expected"),
    [
        ("[Grp] Moon Tide (1080p) [CHS]", "movie", "standard", ["unknown"]),
        ("[Grp] Moon Tide [ENG] [1080p]", "movie", "standard", ["unknown"]),
        ("[Grp] Moon Tide [ENG DUB] [1080p]", "movie", "standard", ["en"]),
        ("[Grp.moe] Moon Tide - 05 [ENG] [1080p]", "tv", "anime", ["unknown"]),
        ("Moon.Tide.2019.1080p.BluRay.MultiSubs.ENG.x264-GRP", "movie", "standard", ["unknown"]),
        ("Moon.Tide.2019.1080p.BluRay.ENG.Multi-Subs.x264-GRP", "movie", "standard", ["unknown"]),
        ("Moon.Tide.2019.KOREAN.ENG.Multi-Subs.1080p-GRP", "movie", "standard", ["ko", "en"]),
    ],
)
def test_a_tag_for_subtitles_alone_is_not_heard_as_english_or_chinese(
    name, kind, series_type, expected
):
    assert parse_release(name, kind, series_type).languages == expected


@pytest.mark.parametrize(
    ("name", "kind", "locked"),
    [
        ("Quiet.Orchard.2019.1080p.WEB.H264-GRP.password", "movie", True),
        ("Quiet.Orchard.S01E04.1080p.WEB.H264-GRP.password.nzb", "tv", True),
        ("Quiet.Orchard.2019.1080p.WEB.H264-GRP{{secret}}", "movie", True),
        ("Quiet.Orchard.S01E04.1080p.WEB.H264-GRP {{password}}", "tv", True),
        ("Quiet.Orchard.S01E04.{{x9Qa}}", "tv", True),
        ("The.Password.2019.1080p.WEB.H264-GRP", "movie", False),
        ("Quiet.Orchard.S01E04.The.Password.1080p.WEB.H264-GRP", "tv", False),
        ("Quiet.Orchard.S01E04.Half-Spare.Password", "tv", False),
        ("Quiet.Orchard.S01E04.1080p.WEB.The.Password", "tv", False),
    ],
)
def test_the_marks_posters_give_a_password_are_read(name, kind, locked):
    assert (parse_release(name, kind).unfit == "it needs a password") is locked
