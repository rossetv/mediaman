"""Corpus tests for the series release-name parser (made-up titles only)."""

from __future__ import annotations

import time

import pytest

from mediaman.domain.engine.release.parse_tv import (
    normalize_title,
    parse_series,
)


def _shape(name: str, series_type: str = "standard"):
    p = parse_series(name, series_type)
    return (p.title, p.seasons, p.episodes, p.absolute_episodes)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "Midnight.Harbor.S02E05.1080p.WEB-DL.DD5.1.H.264-NOVA",
            ("Midnight Harbor", (2,), (5,), ()),
        ),
        ("Midnight Harbor - S02E05 - Tides [720p]", ("Midnight Harbor", (2,), (5,), ())),
        ("Copper.Valley.S01E01E02.720p.HDTV.x264-LOL", ("Copper Valley", (1,), (1, 2), ())),
        ("Copper.Valley.S01E01-E03.720p.HDTV.x264-LOL", ("Copper Valley", (1,), (1, 2, 3), ())),
        ("Copper.Valley.S01E05-06.720p.HDTV.x264-LOL", ("Copper Valley", (1,), (5, 6), ())),
        ("Copper.Valley.1x05.HDTV.x264-GRP", ("Copper Valley", (1,), (5,), ())),
        ("Copper.Valley.105.720p.HDTV-GRP", ("Copper Valley", (1,), (5,), ())),
        ("Copper.Valley.Season.2.Episode.4.720p.HDTV-GRP", ("Copper Valley", (2,), (4,), ())),
        ("Copper.Valley.S01E03.720p.HDTV.x264-GRP.mkv", ("Copper Valley", (1,), (3,), ())),
    ],
)
def test_episode_shapes(name, expected):
    assert _shape(name) == expected


def test_x264_after_an_episode_is_not_read_as_another_episode():
    assert parse_series("Copper.Valley.S01E01.x264-GRP").episodes == (1,)


def test_season_pack_has_no_episodes_and_is_full_season():
    p = parse_series("Lantern.Bay.S01.1080p.BluRay.x264-GRP")
    assert (p.title, p.seasons, p.episodes) == ("Lantern Bay", (1,), ())
    assert p.is_full_season and not p.is_multi_season


def test_long_form_season_pack():
    p = parse_series("Lantern.Bay.Season.3.1080p.WEB-DL-GRP")
    assert (p.seasons, p.is_full_season) == ((3,), True)


def test_bracketed_season_pack():
    p = parse_series("Lantern Bay (Season 2) [1080p]")
    assert (p.title, p.seasons, p.is_full_season) == ("Lantern Bay", (2,), True)


@pytest.mark.parametrize(
    "name",
    [
        "Lantern.Bay.S01-S03.1080p.BluRay-GRP",
        "Lantern.Bay.S01.S02.S03.1080p.BluRay-GRP",
        "Lantern.Bay.Seasons.1-3.1080p.BluRay-GRP",
    ],
)
def test_multi_season_pack(name):
    p = parse_series(name)
    assert p.seasons == (1, 2, 3)
    assert p.is_multi_season and p.is_full_season and p.episodes == ()


def test_season_zero_is_special():
    p = parse_series("Lantern.Bay.S00E03.Holiday.720p.HDTV-GRP")
    assert (p.seasons, p.episodes, p.is_special) == ((0,), (3,), True)


def test_regular_episode_is_not_special():
    assert not parse_series("Lantern.Bay.S01E03.720p.HDTV-GRP").is_special


@pytest.mark.parametrize(
    "name",
    ["Harbor Lights 2015 S01E03 720p HDTV-GRP", "Harbor.Lights.(2015).S01E03.720p.HDTV-GRP"],
)
def test_year_is_split_from_title(name):
    p = parse_series(name)
    assert (p.title, p.year) == ("Harbor Lights", 2015)


def test_release_group_taken_from_trailing_dash():
    assert parse_series("Copper.Valley.S01E03.720p.HDTV.x264-GRP").release_group == "GRP"


def test_web_dl_and_hyphenated_title_are_not_groups():
    p = parse_series("Spider-Wasp.S01E03.1080p.WEB-DL")
    assert p.release_group is None


def test_no_group_when_name_has_none():
    assert parse_series("Copper.Valley.S01E03.720p.HDTV.x264").release_group is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("[Aurora] Moon Tide - 05 [1080p][ABCD1234].mkv", ("Moon Tide", (), (), (5,))),
        ("[Aurora] Moon Tide - 05v2 [1080p]", ("Moon Tide", (), (), (5,))),
        ("[Aurora] Moon Tide - 112 [720p]", ("Moon Tide", (), (), (112,))),
        ("[Aurora] Moon Tide - 05 ~ 06 [720p]", ("Moon Tide", (), (), (5, 6))),
        ("[Aurora] Moon Tide (Season 2) - 05 [720p]", ("Moon Tide", (2,), (5,), (5,))),
        ("[Aurora] Moon Tide S02E05 [1080p]", ("Moon Tide", (2,), (5,), ())),
        ("[Aurora] Moon Tide Episode 07 [720p]", ("Moon Tide", (), (), (7,))),
        # "Series" is a word for a season, but not in front of a number that ends the title
        ("[Aurora] Moon Series 00 S1 [1080p]", ("Moon Series 00", (1,), (), ())),
        # a number in the title is not the episode: the one before the tags is
        ("[Aurora] Moon Tide - 100 Nights - 05 (1080p)", ("Moon Tide - 100 Nights", (), (), (5,))),
        ("[Aurora] Moon Tide 100 Nights 05 [720p]", ("Moon Tide 100 Nights", (), (), (5,))),
    ],
)
def test_anime_bracket_shapes(name, expected):
    assert _shape(name, "anime") == expected
    assert parse_series(name, "anime").release_group == "Aurora"


def test_anime_names_still_parse_for_a_standard_series():
    assert _shape("[Aurora] Moon Tide - 05 [1080p]") == ("Moon Tide", (), (), (5,))


def test_anime_season_pack_and_multi_season():
    p = parse_series("[Aurora] Moon Tide S01-S02 [1080p]", "anime")
    assert (p.seasons, p.is_multi_season, p.is_full_season) == ((1, 2), True, True)
    p = parse_series("[Aurora] Moon Tide S02 [BD 1080p]", "anime")
    assert (p.seasons, p.is_full_season) == ((2,), True)


def test_anime_ova_is_special():
    p = parse_series("[Aurora] Moon Tide - OVA [BD 1080p]", "anime")
    assert (p.title, p.is_special, p.unparsed) == ("Moon Tide", True, False)


def test_series_type_decides_how_a_bare_three_digit_number_reads():
    name = "Moon.Tide.105.1080p.WEB-DL-GRP"
    assert _shape(name, "anime") == ("Moon Tide", (), (), (105,))
    assert _shape(name, "standard") == ("Moon Tide", (1,), (5,), ())


def test_anime_plain_dash_absolute_without_bracket_group():
    assert _shape("Moon Tide - 12 [ABCD1234]", "anime") == ("Moon Tide", (), (), (12,))


@pytest.mark.parametrize(
    "name",
    [
        "",
        "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
        "abc.xyz.1080p",
        "Just a plain sentence with no episode",
    ],
)
def test_hashed_or_unrecognised_names_are_unparsed(name):
    p = parse_series(name)
    assert p.unparsed and p.title == "" and p.episodes == ()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("The Quiet Orchard", "thequietorchard"),
        ("Orchard & Moon", "orchardmoon"),
        ("Orchard and the Moon", "orchardmoon"),
        ("Café Noir", "cafenoir"),
        ("Quiet.Orchard", "quietorchard"),
        ("3% Rule", "3percentrule"),
        ("1999", "1999"),
    ],
)
def test_normalized_title_for_matching(raw, expected):
    assert normalize_title(raw) == expected


def test_parsed_result_carries_the_normalised_title():
    assert parse_series("The.Quiet.Orchard.S01E01.720p-GRP").normalized_title == "thequietorchard"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "Quiet.Orchard.S01E05-E07.1080p.WEB.H264-GRP",
            ("Quiet Orchard", (1,), (5, 6, 7), ()),
        ),
        ("Quiet.Orchard.S01E01-E03.720p-GRP", ("Quiet Orchard", (1,), (1, 2, 3), ())),
        ("Show.Name.S01.E01.720p-GRP", ("Show Name", (1,), (1,), ())),
    ],
)
def test_anime_mode_reads_an_explicit_season_episode_token_like_standard_mode(name, expected):
    assert _shape(name, "anime") == expected
    assert _shape(name, "anime") == _shape(name)


def test_anime_mode_still_reads_a_dash_number_as_absolute():
    assert _shape("Quiet Orchard - 105", "anime") == ("Quiet Orchard", (), (), (105,))


@pytest.mark.parametrize("series_type", ["standard", "anime"])
def test_a_name_over_the_length_cap_is_refused_fast(series_type):
    hostile = "Title" + " " * 1600 + "x"
    start = time.perf_counter()
    parsed = parse_series(hostile, series_type)
    assert time.perf_counter() - start < 0.1
    assert parsed.unparsed


@pytest.mark.parametrize("series_type", ["standard", "anime"])
def test_season_word_followed_by_dash_number_is_an_episode_not_a_pack(series_type):
    p = parse_series("Quiet Orchard Season 2 - 05 [1080p]", series_type)
    assert not p.is_full_season
    assert p.absolute_episodes == (5,) or p.unparsed


def test_bracketed_anime_season_word_dash_number_is_absolute_episode_five():
    p = parse_series("[Grp] Quiet Orchard Season 2 - 05 [1080p]", "anime")
    assert (p.title, p.seasons, p.absolute_episodes, p.is_full_season) == (
        "Quiet Orchard",
        (2,),
        (5,),
        False,
    )


@pytest.mark.parametrize("series_type", ["standard", "anime"])
def test_season_dot_ep_is_a_single_episode(series_type):
    assert _shape("Quiet.Orchard.S01.Ep01.720p-GRP", series_type) == (
        "Quiet Orchard",
        (1,),
        (1,),
        (),
    )
    assert not parse_series("Quiet.Orchard.S01.Ep01.720p-GRP", series_type).is_full_season


@pytest.mark.parametrize(
    ("name", "episodes"),
    [
        ("Quiet.Orchard.1x05-1x06.720p-GRP", (5, 6)),
        ("Quiet.Orchard.S01E05.S01E06.720p-GRP", (5, 6)),
        ("Quiet.Orchard.S01E05-S01E06.720p-GRP", (5, 6)),
        ("Quiet.Orchard.S01E01-S01E03.720p-GRP", (1, 2, 3)),
        ("Quiet.Orchard.1x01-1x03.720p-GRP", (1, 2, 3)),
        ("Quiet.Orchard.S01E05.E06.720p-GRP", (5, 6)),
        ("Quiet.Orchard.S01E05-E06.720p-GRP", (5, 6)),
        ("Quiet.Orchard.S01E05-2HD", (5,)),
        ("Quiet.Orchard.S01E05-2HD.mkv", (5,)),
        ("Quiet.Orchard.S01E05a.720p-GRP", (5,)),
        ("Quiet.Orchard.s01.05.720p-GRP", (5,)),
        ("Quiet Orchard - [02x01] - Pilot", (1,)),
        ("Quiet Orchard - [02x01x02] - Pilot", (1, 2)),
        ("Quiet Orchard [S01E11E12] 720p", (11, 12)),
        ("Quiet Orchard (S01E11-12) 720p", (11, 12)),
    ],
)
def test_episode_chains_and_extra_markers(name, episodes):
    p = parse_series(name)
    assert (p.title, p.episodes) == ("Quiet Orchard", episodes)
    assert not p.is_full_season


def test_bracketed_episode_season_numbers():
    assert parse_series("Quiet Orchard - [02x01] - Pilot").seasons == (2,)
    assert parse_series("Quiet.Orchard.1x05-1x06.720p-GRP").seasons == (1,)


@pytest.mark.parametrize(
    "name",
    ["[Grp] Quiet Orchard (01-12) [BD]", "[Grp] Quiet Orchard - 01 - 12"],
)
def test_anime_batch_range_is_every_absolute_episode(name):
    p = parse_series(name, "anime")
    assert (p.title, p.absolute_episodes) == ("Quiet Orchard", tuple(range(1, 13)))


@pytest.mark.parametrize(
    ("name", "group"),
    [
        ("Quiet.Orchard.S01E01.1080p.WEB-DL.H264.Fight-BB.mkv", "Fight-BB"),
        ("Quiet.Orchard.S01E05.1080p.WEB-DL.DDP5.1.H264-BEN.THE.MEN", "BEN.THE.MEN"),
        ("Quiet Orchard S02E05 2160p WEB-DL H265 MP4-BEN THE MEN", "BEN THE MEN"),
        ("Quiet.Orchard.S01.1080p.BluRay.DTS5.1.x264-D-Z0N3", "D-Z0N3"),
        ("Quiet Orchard (2008) S05E01 (1080p BDRip DDP2.0 x265) - Vialle", "Vialle"),
        ("Quiet Orchard (2022) S01 (1080p Webrip x265 10bit - Ainz)[TAoE]", "TAoE"),
        ("Quiet Orchard (2020) - S02E03 - Tides (1080p WEB-DL x265 t3nzin)", "t3nzin"),
        ("Quiet.Orchard.S01E01.1080p.WEB-DL-GRP", "GRP"),
        ("Quiet.Orchard.S01E01.1080p-WEB-DL", None),
        ("Quiet.Orchard.S01E01.1080p-WEB-Rip", None),
        ("Quiet.Orchard.S01E01.1080p-Blu-Ray", None),
    ],
)
def test_release_group_exceptions(name, group):
    assert parse_series(name).release_group == group


@pytest.mark.parametrize(
    ("name", "season"),
    [
        ("Made.Up.Show.S02.2025.1080p.WEB-DL.DDP5.1.H.264-GRP", 2),
        ("Made.Up.Show.S12.2015.Complete.1080p.WEB-DL.AAC-GRP", 12),
        ("Made.Up.Show.Season.3.2019.720p.WEB-DL-GRP", 3),
    ],
)
def test_a_season_pack_with_a_year_after_the_season_is_a_full_season(name, season):
    p = parse_series(name)
    assert (p.title, p.seasons, p.episodes, p.is_full_season) == (
        "Made Up Show",
        (season,),
        (),
        True,
    )


def test_a_number_after_the_season_that_is_not_a_year_is_not_a_pack():
    assert not parse_series("Made.Up.Show.S02.2500.1080p-GRP").is_full_season


@pytest.mark.parametrize(
    "name",
    [
        "Quiet.Orchard.S01E03-S01E01.720p-GRP",
        "Quiet.Orchard.S01E10-S02E01.720p-GRP",
        "Quiet.Orchard.1x03-1x01.720p-GRP",
        "Quiet.Orchard.S01E01-S02E05.720p-GRP",
    ],
)
def test_reversed_and_cross_season_chains_are_refused(name):
    p = parse_series(name)
    assert p.unparsed is True
    assert (p.title, p.seasons, p.episodes) == ("", (), ())


@pytest.mark.parametrize(
    "name",
    [
        "Quiet.Orchard.S01E05-E03.720p-GRP",
        "Quiet.Orchard.S01E05-03.720p-GRP",
        "Quiet.Orchard.S01E10-E02.720p-GRP",
        "Quiet.Orchard.S01E05E03.720p-GRP",
        "Quiet.Orchard.S01E05.E03.720p-GRP",
        "Quiet.Orchard.1x05-03.720p-GRP",
    ],
)
def test_a_reversed_range_in_any_pattern_is_refused(name):
    p = parse_series(name)
    assert p.unparsed is True
    assert (p.title, p.seasons, p.episodes) == ("", (), ())


@pytest.mark.parametrize(
    ("name", "episodes"),
    [
        ("Quiet.Orchard.S01E03-E05.720p-GRP", (3, 4, 5)),
        ("Quiet.Orchard.S01E03E04.720p-GRP", (3, 4)),
        ("Quiet.Orchard.1x03-05.720p-GRP", (3, 4, 5)),
    ],
)
def test_an_ascending_range_is_still_read(name, episodes):
    assert parse_series(name).episodes == episodes


def test_a_repeated_chain_fills_the_range_only_under_a_hundred_episodes_apart():
    assert len(parse_series("Quiet.Orchard.S01E01-S01E100.720p-GRP").episodes) == 100
    assert parse_series("Quiet.Orchard.S01E01-S01E101.720p-GRP").episodes == (1, 101)


@pytest.mark.parametrize(
    "name",
    [
        "Quiet.Orchard.&amp;.Brook.S02E09.1080p-GRP",
        "Quiet.Orchard.&amp;amp;.Brook.S02E09.1080p-GRP",
    ],
)
def test_html_entities_in_the_title_are_decoded(name):
    assert parse_series(name).title == "Quiet Orchard & Brook"


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("[Grp] Example Show S2 05 [1080p]", "Example Show"),
        ("[Grp] Example Show 2nd Season 05 [1080p]", "Example Show 2nd Season"),
    ],
)
def test_an_episode_after_a_season_with_no_dash_is_not_a_season_pack(name, title) -> None:
    parsed = parse_series(name, "anime")
    assert (parsed.title, parsed.seasons, parsed.episodes) == (title, (2,), (5,))
    assert not parsed.is_full_season


@pytest.mark.parametrize(
    ("name", "title", "year", "air_date"),
    [
        ("Made.Up.Tonight.2026.12.01.Some.Guest.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Made Up Tonight - 2026-12-01 - Some Guest [1080p]", "Made Up Tonight", None, "2026-12-01"),
        ("Made Up Tonight 2026 12 01 Some Guest 1080p WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Made Up Tonight (2026-12-01) 1080p", "Made Up Tonight", None, "2026-12-01"),
        ("Made.Up.Tonight.2019.2026.12.01.1080p.WEB-GRP", "Made Up Tonight", 2019, "2026-12-01"),
        ("Made.Up.Tonight.20261201.Some.Guest.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Made.Up.Tonight.25.12.2026.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-25"),
        ("Made.Up.Tonight.12.25.2026.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-25"),
        ("Made.Up.Tonight.05.05.2026.1080p.WEB-GRP", "Made Up Tonight", None, "2026-05-05"),
        ("Made.Up.Tonight.2026.12.01.Part.2.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Newsroom.360.2026.12.01.1080p.WEB-GRP", "Newsroom 360", None, "2026-12-01"),
        ("Made.Up.Tonight.2026.12.01.The.911.Call.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Made.Up.Tonight.2026.12.01.10th.Anniversary.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Made.Up.Tonight.2026.12.01.12.Angry.Guests.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("Made Up Tonight - 2026-12-01 - 24 Hours in Example [1080p]", "Made Up Tonight", None, "2026-12-01"),
        ("Made.Up.Tonight.2026.12.01.30fps.1080p.WEB-GRP", "Made Up Tonight", None, "2026-12-01"),
        ("made.up.tonight.2026.12.01.mkv", "made up tonight", None, "2026-12-01"),
    ],
)  # fmt: skip
def test_a_name_with_an_air_date_gives_the_show_and_the_day(name, title, year, air_date):
    p = parse_series(name)
    assert (p.title, p.year, str(p.air_date)) == (title, year, air_date)
    assert (p.unparsed, p.seasons, p.episodes, p.part) == (False, (), (), None)
    assert not p.is_full_season


@pytest.mark.parametrize(
    "name",
    [
        "Made.Up.Tonight.01.12.2026.1080p.WEB-GRP",  # the first of December or the 12th of January
        "Made.Up.Tonight.2026.13.01.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.02.30.1080p.WEB-GRP",
        "Made.Up.Tonight.20261301.1080p.WEB-GRP",
        "Made.Up.Tonight.120261201.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01-05.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01-2026.12.05.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.and.2026.12.02.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.and.02.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01-12.05.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01-05.Some.Guest.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.05.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.05.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.05-GRP",
        "Made.Up.Tonight.2026.12.01.05.December.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.12.Dec.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.01.02.Bob.Someone.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.11.12.Bob.Someone.1080p.WEB-GRP",
        "Made.Up.Tonight.Special.1080p.WEB.H264-GRP.20261201",  # the day it was posted
        "Made.Up.Tonight.Special.1080p.WEB.H264-GRP.2026.12.01",
        "Made.Up.Tonight.2026.1080p.WEB-GRP",
        "Made.Up.Tonight.2026.12.1080p.WEB-GRP",
    ],
)
def test_a_date_that_could_be_misread_is_not_read(name):
    assert parse_series(name).unparsed


@pytest.mark.parametrize(
    ("name", "series_type", "title", "numbers"),
    [
        ("Made.Up.Show.S02E05.2026.12.01.1080p.WEB-GRP", "standard", "Made Up Show", ((2,), (5,))),
        ("Made.Up.Show.2x05.2026-12-01.HDTV-GRP", "standard", "Made Up Show", ((2,), (5,))),
        ("Made.Up.Show.S02.2026.12.01.1080p.WEB-GRP", "standard", "Made Up Show", ((2,), ())),
        ("Made.Up.Show.105.1080p.WEB-GRP", "standard", "Made Up Show", ((1,), (5,))),
        ("Made.Up.Show.2026.12.01.S02E05.1080p.WEB-GRP", "standard",
         "Made Up Show 2026 12 01", ((2,), (5,))),
        ("[Grp] Made Up Show - 105 [20261201]", "anime", "Made Up Show", ((), ())),
    ],
)  # fmt: skip
def test_a_numbered_name_that_also_holds_a_date_is_read_by_its_number(
    name, series_type, title, numbers
):
    p = parse_series(name, series_type)
    assert (p.title, (p.seasons, p.episodes), p.air_date) == (title, numbers, None)


def test_a_miniseries_part_beside_a_date_is_still_read_by_its_part():
    p = parse_series("Made.Up.Show.3of8.2026.12.01.1080p.WEB-GRP")
    assert (p.title, p.part, p.parts, p.air_date) == ("Made Up Show", 3, 8, None)


@pytest.mark.parametrize(
    ("name", "series_type", "full"),
    [
        ("[Grp] Example Show S2 - NCOP1 [1080p]", "anime", False),
        ("[Grp] Example Show S2 - NCED [1080p]", "anime", False),
        ("Example.Show.S2.NCOP1.1080p-GRP", "standard", False),
        ("[Grp] Example Show S2 [NCOP+NCED included] [1080p]", "anime", True),
        ("[Grp] Example Show S2 + NCOP [1080p]", "anime", True),
    ],
)
def test_a_seasons_creditless_opening_is_not_the_season(name, series_type, full) -> None:
    assert parse_series(name, series_type).is_full_season is full


@pytest.mark.parametrize(
    "tags",
    [
        "Completed",
        "COMPLETED",
        "Completed [1080p]",
        "Final",
        "TV",
        "OVA",
        "Specials",
        "Hi10P",
        "1080p-GRP",
        "BD-GRP",
        "BD 1080p-GRP",
        "WEB-DL-GRP",
        "x265-GRP[720p]",
        "Hi10P-GRP",
        "Completed-Judas",
        "Batch-Judas",
        "Web-Judas",
        "Remux-Judas",
        "Bluray-Judas",
        "Dubbed-Judas",
    ],
)
def test_a_range_from_a_later_episode_is_read_before_a_lone_tag(tags):
    p = parse_series(f"Moon Tide - 13 - 24 {tags}", "anime")
    assert p.absolute_episodes == tuple(range(13, 25))


@pytest.mark.parametrize(
    "title", ["Final Days", "TV Dinner", "Real-Time", "Proper-Manners", "Jean-Paul"]
)
def test_a_number_that_opens_an_episode_title_ends_no_range(title):
    assert parse_series(f"Moon Tide - 07 - 10 {title}", "anime").absolute_episodes == (7,)


@pytest.mark.parametrize(
    ("name", "air_date"),
    [
        ("Made.Up.Tonight.21st.December.2026.1080p.WEB-GRP", "2026-12-21"),
        ("Made.Up.Tonight.21.Dec.2026.720p.HDTV-GRP", "2026-12-21"),
        ("Made Up Tonight 2nd of Sept 2026 Mara Quill 1080p", "2026-09-02"),
    ],
)
def test_a_date_written_with_the_months_name_is_the_day_the_episode_aired(name, air_date):
    p = parse_series(name)
    assert (p.title, str(p.air_date)) == ("Made Up Tonight", air_date)


@pytest.mark.parametrize(
    "name",
    [
        "Made.Up.Tonight.31st.April.2026.1080p.WEB-GRP",  # no such day
        "Made.Up.Tonight.21st.December.2026.to.22nd.December.2026.1080p.WEB-GRP",
        "Made.Up.Tonight.21.Dec.2026-22.1080p.WEB-GRP",
        "Made.Up.Tonight.December.2026.1080p.WEB-GRP",
        "Made.Up.Tonight.21st.December.1080p.WEB-GRP",
        "Made.Up.Tonight.1080p.WEB.21.December.2026-GRP",  # the day of the post, after the tags
    ],
)
def test_a_written_date_that_is_not_sure_to_be_one_day_gives_none(name):
    p = parse_series(name)
    assert (p.air_date, p.episodes) == (None, ())
