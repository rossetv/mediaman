"""Quality, revision and HDR flags read from release names (made-up titles)."""

from __future__ import annotations

import time

import pytest

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.quality_parse import parse_quality


@pytest.mark.parametrize(
    ("name", "kind", "expected"),
    [
        ("Some.Show.S01E01.1080p.WEB-DL.DDP5.1.H.264-GRP", "tv", q.WEBDL_1080P),
        ("Some.Show.S01E01.1080p.WEBRip.x264-GRP", "tv", q.WEBRIP_1080P),
        ("Some.Show.S01E01.720p.HDTV.x264-GRP", "tv", q.HDTV_720P),
        ("Some.Show.S01E01.HDTV.x264-GRP", "tv", q.SDTV),
        ("Some.Show.S01E01.2160p.WEB-DL.H.265-GRP", "tv", q.WEBDL_2160P),
        ("Some.Show.S01E01.720p.BluRay.x264-GRP", "tv", q.BLURAY_720P),
        ("Some.Movie.2020.1080p.BluRay.x264-GRP", "movie", q.BLURAY_1080P),
        ("Some.Movie.2020.DVDRip.XviD-GRP", "movie", q.DVD),
        ("Some.Movie.2020.2160p.UHD.BluRay.x265-GRP", "movie", q.BLURAY_2160P),
        ("Some.Movie.2020.1080p.MBluRay.x264-GRP", "movie", q.BLURAY_1080P),
        ("Some.Movie.2020.German.DL.1080p.UHDBD.x265-GRP", "movie", q.BLURAY_1080P),
        ("Some.Movie.2020.German.DL.1080p.UHD2BD.x264-GRP", "movie", q.BLURAY_1080P),
        ("Some.Movie.2020.German.DL.2160p.Hybrid.WEB.DV.HEVC-GRP", "movie", q.WEBDL_2160P),
    ],
)
def test_source_and_resolution_pick_the_tier(name: str, kind: str, expected: q.Quality) -> None:
    assert parse_quality(name, kind).quality == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Some.Movie.2020.1080p.BluRay.REMUX.AVC.DTS-HD.MA-GRP", q.REMUX_1080P),
        ("Some.Movie.2020.2160p.UHD.BluRay.Remux.HEVC-GRP", q.REMUX_2160P),
        ("Some.Movie.2020.Remux.1080p.AVC-GRP", q.REMUX_1080P),
        ("Some.Movie.2020.720p.BluRay.Remux-GRP", q.BLURAY_720P),
    ],
)
def test_remux_wins_over_plain_bluray_at_1080_and_2160_only(name: str, expected: q.Quality) -> None:
    assert parse_quality(name, "movie").quality == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Some.Movie.2020.1080p-GRP", q.HDTV_1080P),
        ("Some.Show.S01E01.720p-GRP", q.HDTV_720P),
        ("Some.Show.S01E01.2160p-GRP", q.HDTV_2160P),
        ("Some.Show.S01E01.480p-GRP", q.SDTV),
    ],
)
def test_a_name_with_only_a_resolution_is_taken_as_hdtv(name: str, expected: q.Quality) -> None:
    assert parse_quality(name, "tv").quality == expected


def test_a_name_with_nothing_is_unknown() -> None:
    assert parse_quality("Some.Show.S01E01-GRP", "tv").quality == q.UNKNOWN
    assert parse_quality("", "tv").quality == q.UNKNOWN


@pytest.mark.parametrize(
    "name",
    ["Some.Show.S01E01.Raw-HD.1080i.MPEG2-GRP", "Some.Show.S01E01.1080i.HDTV.MPEG2-GRP"],
)
def test_raw_hd_is_detected_and_always_rejected(name: str) -> None:
    got = parse_quality(name, "tv").quality
    assert got == q.RAWHD
    assert got.always_rejected


def test_a_full_bluray_disc_is_br_disk_and_rejected() -> None:
    name = "Some.Movie.2020.COMPLETE.BLURAY-GRP"
    got = parse_quality(name, "movie").quality
    assert got == q.BRDISK
    assert got.always_rejected
    assert parse_quality("Some.Movie.2020.1080p.BluRay.AVC.ISO-GRP", "movie").quality == q.BRDISK


def test_a_bluray_rip_is_not_taken_for_a_disc() -> None:
    assert parse_quality("Some.Movie.2020.1080p.BluRay.x264-GRP", "movie").quality == q.BLURAY_1080P


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Some.Movie.2020.CAM.x264-GRP", q.CAM),
        ("Some.Movie.2020.HDTS.x264-GRP", q.TELESYNC),
        ("Some.Movie.2020.TELECINE.x264-GRP", q.TELECINE),
        ("Some.Movie.2020.DVDSCR.x264-GRP", q.DVDSCR),
        ("Some.Movie.2020.WORKPRINT-GRP", q.WORKPRINT),
    ],
)
def test_movie_names_can_be_cam_era(name: str, expected: q.Quality) -> None:
    assert parse_quality(name, "movie").quality == expected


def test_cam_era_tags_are_not_read_in_tv_names() -> None:
    assert parse_quality("Some.Show.S01E01.CAM.x264-GRP", "tv").quality != q.CAM


def test_anime_bracket_names() -> None:
    assert parse_quality("[Grp] Some Show - 01 [BD 1080p HEVC]", "tv").quality == q.BLURAY_1080P
    assert parse_quality("[Grp] Some Show - 01 [WEB 720p]", "tv").quality == q.WEBDL_720P


@pytest.mark.parametrize(
    ("name", "version", "repack"),
    [
        ("Some.Show.S01E01.1080p.WEB-DL-GRP", 1, False),
        ("Some.Show.S01E01.PROPER.1080p.WEB-DL-GRP", 2, False),
        ("Some.Show.S01E01.REPACK.1080p.WEB-DL-GRP", 2, True),
        ("Some.Show.S01E01.REPACK2.1080p.WEB-DL-GRP", 3, True),
        ("Some.Show.S01E01.RERIP.1080p.WEB-DL-GRP", 2, True),
        ("[Grp] Some Show - 03v2 [1080p]", 2, False),
        ("[Grp] Some Show - 03 [v3] [1080p]", 3, False),
    ],
)
def test_revision_version(name: str, version: int, repack: bool) -> None:
    rev = parse_quality(name, "tv").revision
    assert rev.version == version
    assert rev.is_repack is repack


def test_real_counts_once_and_only_in_upper_case() -> None:
    assert parse_quality("Some.Show.S01E01.REAL.720p.HDTV-GRP", "tv").revision.real == 1
    assert parse_quality("Some.Show.S01E01.REAL.REAL.720p.HDTV-GRP", "tv").revision.real == 1
    assert parse_quality("Some.Show.S01E01.real.720p.HDTV-GRP", "tv").revision.real == 0


def test_a_word_containing_proper_is_not_a_proper() -> None:
    assert parse_quality("Some.Show.S01E01.Properties.720p.HDTV-GRP", "tv").revision.version == 1


def test_hdr_and_dolby_vision_are_flags_not_tiers() -> None:
    plain = parse_quality("Some.Movie.2020.2160p.WEB-DL.H.265-GRP", "movie")
    hdr = parse_quality("Some.Movie.2020.2160p.WEB-DL.HDR10.H.265-GRP", "movie")
    dv = parse_quality("Some.Movie.2020.2160p.WEB-DL.DV.HDR.H.265-GRP", "movie")
    dovi = parse_quality("Some.Movie.2020.2160p.WEB-DL.Dolby.Vision.H.265-GRP", "movie")
    assert plain.quality == hdr.quality == dv.quality == dovi.quality == q.WEBDL_2160P
    assert (plain.hdr, plain.dolby_vision) == (False, False)
    assert (hdr.hdr, hdr.dolby_vision) == (True, False)
    assert (dv.hdr, dv.dolby_vision) == (True, True)
    assert dovi.dolby_vision is True


def test_a_german_bluray_with_a_video_codec_is_a_remux_without_the_word() -> None:
    name = "Some.Movie.2020.German.DL.1080p.BluRay.AVC-GRP"
    assert parse_quality(name, "movie").quality == q.REMUX_1080P


@pytest.mark.parametrize(
    ("name", "kind", "expected"),
    [
        ("Some.Movie.2020.UHD.BluRay.x265-GRP", "movie", q.BLURAY_2160P),
        ("Some.Show.S01E01.[4K].WEB-DL-GRP", "tv", q.WEBDL_2160P),
        ("Quiet.Orchard.2019.4K.WEB-DL-GRP", "movie", q.WEBDL_2160P),
    ],
)
def test_uhd_without_a_resolution_means_2160p(name: str, kind: str, expected: q.Quality) -> None:
    assert parse_quality(name, kind).quality == expected


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_a_name_over_the_length_cap_is_refused_fast(kind: str) -> None:
    hostile = "Title (" * 800
    start = time.perf_counter()
    parsed = parse_quality(hostile, kind)
    assert time.perf_counter() - start < 0.1
    assert parsed.quality == q.UNKNOWN
