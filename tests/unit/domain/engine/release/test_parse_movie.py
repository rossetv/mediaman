"""Movie release-name parsing: title, year, edition, group, ids, junk names."""

from __future__ import annotations

import time

import pytest

from mediaman.domain.engine.release.parse_movie import normalise_title, parse_movie


@pytest.mark.parametrize(
    ("name", "title", "year", "group"),
    [
        ("The.Quiet.Harbour.2019.1080p.BluRay.x264-GRPA", "The Quiet Harbour", 2019, "GRPA"),
        ("Quiet Harbour (2019) 720p WEB-DL DD5.1 H264-GRPB", "Quiet Harbour", 2019, "GRPB"),
        (
            "Mr.Fox.and.Co.1987.2160p.UHD.BluRay.REMUX.HDR.HEVC-GRPC.mkv",
            "Mr Fox and Co",
            1987,
            "GRPC",
        ),
        ("Dr.Nobody.2004.720p.HDTV.x264-GRPD", "Dr. Nobody", 2004, "GRPD"),
        ("Blade.Garden.2001.DTS-HD.MA.1080p.BluRay.x264-GRPE", "Blade Garden", 2001, "GRPE"),
    ],
)
def test_scene_names_give_title_year_and_group(name, title, year, group):
    parsed = parse_movie(name)
    assert not parsed.unparsed
    assert (parsed.title, parsed.year, parsed.release_group) == (title, year, group)


def test_a_title_made_of_a_year_keeps_the_later_year():
    parsed = parse_movie("2012.Rising.Tide.2015.1080p.WEB-DL.x264-GRPA")
    assert (parsed.title, parsed.year) == ("2012 Rising Tide", 2015)


def test_resolution_is_not_taken_for_a_year():
    assert parse_movie("Plain.Title.1080p.BluRay.x264-GRPA").unparsed


@pytest.mark.parametrize(
    ("name", "edition"),
    [
        ("Quiet.Harbour.2019.Directors.Cut.1080p.BluRay.x264-GRPA", "Directors Cut"),
        ("Quiet.Harbour.2019.Extended.1080p.BluRay.x264-GRPA", "Extended"),
        ("Quiet.Harbour.Unrated.2019.1080p.BluRay.x264-GRPA", "Unrated"),
        ("Quiet.Harbour.2019.1080p.BluRay.x264-GRPA", ""),
    ],
)
def test_edition_is_read_where_present(name, edition):
    parsed = parse_movie(name)
    assert parsed.edition == edition
    assert parsed.title == "Quiet Harbour"
    assert parsed.year == 2019


def test_aka_titles_are_alternatives_and_the_primary_stays_first():
    parsed = parse_movie("Le.Port.Calme.AKA.Quiet.Harbour.2019.1080p.BluRay.x264-GRPA")
    assert parsed.title == "Le Port Calme AKA Quiet Harbour"
    assert parsed.alternative_titles == ("Le Port Calme", "Quiet Harbour")


def test_bracketed_aka_is_unbracketed():
    parsed = parse_movie("Quiet Harbour (AKA Calm Port) (2019) 1080p BluRay x264-GRPA")
    assert "Calm Port" in parsed.alternative_titles
    assert "Quiet Harbour" in parsed.alternative_titles
    assert parsed.year == 2019


def test_embedded_ids_are_read():
    parsed = parse_movie("Quiet Harbour (2019) {imdb-tt1234567} tmdb-4242 1080p BluRay x264-GRPA")
    assert parsed.imdb_id == "tt1234567"
    assert parsed.tmdb_id == 4242
    assert parse_movie("Quiet.Harbour.2019.1080p.BluRay.x264-GRPA").tmdb_id == 0


def test_anime_style_subgroup_is_the_release_group():
    parsed = parse_movie("[SubGrp] Quiet Harbour (2019) [1080p] [ABCD1234]")
    assert (parsed.title, parsed.year, parsed.release_group) == ("Quiet Harbour", 2019, "SubGrp")


@pytest.mark.parametrize(
    "name",
    [
        "0123456789abcdef0123456789abcdef",
        "abcdefghijklmnopqrstuvwx",
        "abc.xyz.something",
        "",
        "-_-",
    ],
)
def test_hashed_or_empty_names_are_unparsed(name):
    parsed = parse_movie(name)
    assert parsed.unparsed
    assert parsed.title == ""


def test_folder_name_with_year_first_parses_only_as_a_directory():
    folder = parse_movie("2019 Quiet Harbour", is_dir=True)
    assert (folder.title, folder.year) == ("Quiet Harbour", 2019)


def test_normalised_title_ignores_case_punctuation_and_inner_articles():
    assert normalise_title("The Quiet Harbour") == normalise_title("the.quiet-harbour!")
    assert normalise_title("Lord of the Rings") == "lordrings"
    assert normalise_title("Amélie") == normalise_title("Amelie")
    assert normalise_title("300") == "300"
    assert parse_movie("The.Quiet.Harbour.2019.1080p.BluRay.x264-GRPA").normalised_title == (
        normalise_title("The Quiet Harbour")
    )


@pytest.mark.parametrize(
    "tag",
    ["WEB-DL", "WEB-Rip", "Blu-Ray", "DTS-HD", "10-bit"],
)
def test_a_hyphenated_tag_before_the_group_is_not_part_of_the_group(tag):
    parsed = parse_movie(f"Quiet.Orchard.2019.1080p.{tag}-GRP")
    assert parsed.release_group == "GRP"


def test_a_trailing_tag_alone_is_no_group():
    assert parse_movie("Quiet.Orchard.2019.1080p.WEB-DL").release_group == ""


def test_a_hashed_name_with_a_year_is_still_unparsed():
    assert parse_movie("0123456789abcdef0123456789abcdef.2019.1080p").unparsed
    assert parse_movie("abc.xyz.2019.1080p.BluRay.x264-GRP").unparsed


def test_a_reversed_name_is_read_back_to_front():
    name = "Quiet.Orchard.2019.1080p.BluRay.x264-GRP"[::-1]
    parsed = parse_movie(name)
    assert (parsed.title, parsed.year) == ("Quiet Orchard", 2019)


def test_a_known_trailing_suffix_is_not_part_of_the_group():
    parsed = parse_movie("Quiet.Orchard.2019.1080p.BluRay.x264-GRP-Obfuscated")
    assert parsed.release_group == "GRP"


def test_a_listed_group_keeps_its_dotted_name():
    parsed = parse_movie("Quiet.Orchard.2019.720p.BluRay.x264-YTS.MX")
    assert parsed.release_group == "YTS.MX"


def test_a_name_over_the_length_cap_is_refused_fast():
    hostile = "Quiet Orchard (" * 100 + "2019) 1080p"
    assert len(hostile) > 512
    start = time.perf_counter()
    parsed = parse_movie(hostile)
    assert time.perf_counter() - start < 0.1
    assert parsed.unparsed


@pytest.mark.parametrize(
    ("name", "group"),
    [
        ("Quiet.Orchard.2019.1080p.BluRay.x264-BEN.THE.MEN", "BEN.THE.MEN"),
        ("Quiet Orchard 2019 1080p BluRay x264-BEN THE MEN", "BEN THE MEN"),
        ("Quiet.Orchard.2019.1080p.BluRay.x264-Fight-BB", "Fight-BB"),
        ("Quiet.Orchard.2019.1080p.BluRay.x264-D-Z0N3", "D-Z0N3"),
    ],
)
def test_listed_groups_match_with_dots_or_spaces(name, group):
    assert parse_movie(name).release_group == group


def test_a_title_with_an_abbreviation_has_no_double_space():
    parsed = parse_movie("Mr. Quiet's Orchard 2019 1080p")
    assert parsed.title == "Mr Quiet's Orchard"


def test_html_entities_in_a_movie_title_are_decoded():
    assert (
        parse_movie("Made Up Salt &amp;amp; Pepper 2020 1080p BluRay x264-GRP").title
        == "Made Up Salt & Pepper"
    )


@pytest.mark.parametrize(
    ("name", "bare"),
    [
        ("Plain.Old.Harbour.Title.1080p.BluRay.x264-GRPA", "Plain Old Harbour Title"),
        ("[Grp] Niwa no Tetsu Movie - Haiga (1080p) [E8D7C6B5].mkv", "Niwa no Tetsu Movie - Haiga"),
        ("Plain.Old.Harbour.Title.Recap.720p.WEB-GRP", "Plain Old Harbour Title Recap"),
        ("Plain.Old.Harbour.Title-GRP", ""),
    ],
)
def test_a_name_without_a_year_gives_only_what_stands_before_its_resolution(name, bare):
    parsed = parse_movie(name)
    assert (parsed.unparsed, parsed.title, parsed.bare_title) == (True, "", bare)
