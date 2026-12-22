"""Tests for the copy taken in place of a Dolby Vision file."""

from __future__ import annotations

from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.media_actions.releases import engine_in_place_of, in_place_of


def _release(guid: str, title: str, height: int = 2160, **more) -> dict:
    return {
        "guid": guid,
        "indexerId": 4,
        "title": title,
        "quality": {"quality": {"name": f"WEBDL-{height}p", "resolution": height}},
        "customFormats": [],
        "rejected": False,
        "downloadAllowed": True,
        **more,
    }


def test_every_way_a_release_names_dolby_vision_rules_it_out() -> None:
    releases = [
        _release("dv", "Film.2020.2160p.WEB-DL.DV.HEVC"),
        _release("dovi", "Film.2020.2160p.DoVi.x265"),
        _release("named", "Film 2020 2160p Dolby Vision HEVC"),
        _release("format", "Film.2020.2160p.WEB-DL", customFormats=[{"name": "DV HDR10"}]),
        _release("hdr10", "Film.2020.2160p.WEB-DL.HDR10.HEVC"),
    ]

    found = in_place_of(releases, 2160, refuse_dolby_vision=True)

    assert found is not None and found.guid == "hdr10"


def test_a_copy_at_the_same_resolution_comes_before_a_1080p_one_the_service_ranks_higher() -> None:
    releases = [
        _release("1080", "Film.2020.1080p.BluRay.x264", 1080),
        _release("4k-sdr", "Film.2020.2160p.WEB-DL.SDR", 2160),
    ]

    assert in_place_of(releases, 2160, refuse_dolby_vision=True).guid == "4k-sdr"
    assert in_place_of(releases[:1], 2160, refuse_dolby_vision=True).guid == "1080"


def test_within_a_resolution_the_service_s_own_order_is_kept() -> None:
    releases = [
        _release("first", "Film.2020.2160p.HDR10"),
        _release("second", "Film.2020.2160p.HDR"),
    ]

    assert in_place_of(releases, 2160, refuse_dolby_vision=True).guid == "first"


def test_none_is_found_where_only_dolby_vision_or_unwanted_releases_are_there() -> None:
    releases = [
        _release("dv", "Film.2020.2160p.DV"),
        _release("720", "Film.2020.720p.WEB", 720),
        _release(
            "blocked", "Film.2020.2160p.HDR10", rejected=True, rejections=["Release is blocklisted"]
        ),
        _release("not-allowed", "Film.2020.2160p.HDR10", downloadAllowed=False),
    ]

    assert in_place_of(releases, 2160, refuse_dolby_vision=True) is None


def test_a_release_rejected_only_for_the_file_already_there_is_taken() -> None:
    # The Dolby Vision file there may rank above any copy without it.
    rejected = _release(
        "hdr10",
        "Film.2020.2160p.HDR10",
        rejected=True,
        rejections=["Existing file on disk is of equal or higher preference: WEBDL-2160p v1"],
    )

    assert in_place_of([rejected], 2160, refuse_dolby_vision=True).guid == "hdr10"


def test_an_engine_copy_at_the_files_height_comes_first_and_one_named_without_lines_is_placed():
    key = TitleKey("movie", 1)

    def offered(name: str, quality: str, **more) -> Release:
        return Release(key, name, 1, "Indexer", name, quality, 1, 1, **more)

    found = engine_in_place_of(
        [
            offered("raw", "Raw-HD"),
            offered("sd", "DVD"),
            offered("dv", "WEBDL-2160p", dolby_vision=True),
            offered("uhd", "Bluray-2160p"),
        ],
        2160,
        refuse_dolby_vision=True,
    )

    assert [r.guid for r in found] == ["uhd", "raw"]
