"""The one-call release reader: languages are read only after the title."""

from __future__ import annotations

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


@pytest.mark.parametrize(
    "name",
    [
        "Quiet.Orchard.S01E05.French.Toast.1080p.WEB-DL-GRP",
        "Quiet.Orchard.S01E05.Spa.Day.720p.HDTV.x264-GRP",
        "Quiet.Orchard.S01E05.Dan.1080p.WEB-DL-GRP",
    ],
)
def test_a_language_word_in_the_episode_title_is_not_a_language_tag(name):
    assert parse_release(name, "tv").languages == ["unknown"]


@pytest.mark.parametrize(
    ("name", "languages"),
    [
        ("Quiet.Orchard.S01E05.FRENCH.1080p.WEB-DL-GRP", ["fr"]),
        ("Quiet.Orchard.S01E05.Toast.Day.1080p.WEB-DL.GERMAN-GRP", ["de"]),
        ("Quiet.Orchard.S01E05.1080p.WEB-DL.ITALIAN-GRP", ["it"]),
        ("Quiet.Orchard.S01E05.SPANISH", ["es"]),
    ],
)
def test_a_language_tag_after_the_episode_marker_or_the_quality_is_read(name, languages):
    assert parse_release(name, "tv").languages == languages
