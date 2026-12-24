import pytest

from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.same import release_key

NAMES = {
    "movie": "Quiet.Orchard.2019.1080p.WEB.h264-GRP",
    "tv": "Quiet.Orchard.S01E02.1080p.WEB.h264-GRP",
}


@pytest.mark.parametrize("kind", NAMES)
@pytest.mark.parametrize(
    "noise",
    [
        ".REPOST",
        "-REPOST",
        " REPOST",
        ".mkv",
        ".nzb",
        " (1)",
        "[rarbg]",
        " [TGx]",
        "[eztv.re]",
        "-xpost.REPOST (2).nzb",
    ],
)
def test_noise_after_the_group_leaves_it_the_same_release(kind: str, noise: str) -> None:
    name = NAMES[kind]
    assert release_key(name + noise) == release_key(name)
    # A release with no group read from it is never matched as a repost.
    assert parse_release(name + noise, kind).release_group == "GRP"


@pytest.mark.parametrize("kind", NAMES)
@pytest.mark.parametrize(
    "tail",
    [
        "X",
        ".PROPER",
        ".REPACK",
        ".RERIP",
        ".REAL",
        ".2160p",
        ".BluRay",
        ".x265",
        ".HDR",
        ".GERMAN",
        ".Extended",
        ".2020",
        ".S02",
        ".E03",
        "[PROPER]",
        "[GERMAN]",
        ".Whatever",
    ],
)
def test_anything_else_after_the_group_is_another_release(kind: str, tail: str) -> None:
    name = NAMES[kind]
    assert release_key(name + tail, with_year=True) != release_key(name, with_year=True)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Quiet Orchard 2019 1080p WEB", "Quiet Orchard 2019 1080p WEB h264-GRP"),
        ("Quiet.Orchard.S01.1080p.WEB-GRP", "Quiet.Orchard.S01E02.1080p.WEB-GRP"),
    ],
)
def test_a_name_that_only_starts_like_another_is_another_release(one: str, other: str) -> None:
    assert release_key(one) != release_key(other)


def test_names_with_no_latin_letter_are_keyed_and_told_apart() -> None:
    one, other = release_key("Тихий сад"), release_key("Белый дом")
    assert one != other
    assert release_key("・・・") != release_key("！！！")
