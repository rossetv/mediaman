"""Which quality choices a title gets, and which one a request is given."""

from __future__ import annotations

import pytest

from mediaman.domain.library.metadata.plex_quality import (
    QUALITY_PRESETS,
    Decodes,
    may_copy,
    quality_rows,
    resolve_quality,
    tv_copy,
    without_original,
)
from mediaman.domain.library.metadata.plex_watch import PlexItem, PlexMedia

BASIC = ["best", "medium", "low"]
TOP = ["1080p-20000", "1080p-12000", "1080p-10000", "1080p-8000"]
MID = ["720p-4000", "720p-3000", "720p-2000"]


def _item(media: PlexMedia | None, *, subtitle: bool = False) -> PlexItem:
    return PlexItem("movie", "7", "Film", "", 2020, 6000, "1", None, subtitle, media=media)


def _media(width=1920, height=1080, kbps=11000, plain=True) -> PlexMedia:
    return PlexMedia(width, height, "", kbps, plain)


def _ids(media: PlexMedia | None) -> list[str]:
    return [r["id"] for r in without_original(quality_rows(_item(media)))]


@pytest.mark.parametrize(
    ("media", "expected"),
    [
        (_media(), ["1080p-10000", "1080p-8000", *MID, "480p-1500"]),
        (_media(3840, 2160, 60000, False), [*TOP, *MID, "480p-1500"]),
        (_media(1920, 800), ["1080p-10000", "1080p-8000", *MID, "480p-1500"]),
        (_media(1440, 1080, 9000), ["1080p-8000", *MID, "480p-1500"]),
        (_media(kbps=10000), ["1080p-8000", *MID, "480p-1500"]),
        (_media(1280, 536, 3500), ["720p-3000", "720p-2000", "480p-1500"]),
        (_media(720, 576, 3000), ["480p-1500"]),
        (PlexMedia(resolution="4k", bitrate_kbps=60000), [*TOP, *MID, "480p-1500"]),
    ],
    ids=[
        "1080p",
        "4K",
        "cropped 1080p",
        "4:3 1080p",
        "exactly a step",
        "cropped 720p",
        "576p",
        "class only",
    ],
)
def test_conversions_stay_at_or_below_the_source(media, expected):
    assert _ids(media) == ["auto", *expected]


@pytest.mark.parametrize(
    ("media", "expected"),
    [
        (_media(1920, 1080, 3500, False), ["1080p-8000", "720p-3000", "720p-2000", "480p-1500"]),
        (_media(1280, 720, 1800, False), ["720p-2000", "480p-1500"]),
        (_media(640, 360, 700), ["480p-1500"]),
    ],
)
def test_a_low_bitrate_source_keeps_its_own_resolution(media, expected):
    assert _ids(media) == ["auto", *expected]


@pytest.mark.parametrize(
    "media",
    [None, PlexMedia(), _media(kbps=None), _media(kbps=0), PlexMedia(bitrate_kbps=9000)],
    ids=["no media", "empty", "no bitrate", "zero bitrate", "no size"],
)
def test_without_media_details_the_basic_three_are_offered(media):
    assert _ids(media) == BASIC
    converts = [r for r in quality_rows(_item(media)) if r["kind"] == "convert"]
    assert [r["detail"] for r in converts] == ["1080p", "720p", "480p"]


@pytest.mark.parametrize(
    "media",
    [None, PlexMedia(), _media(kbps=None), _media(kbps=0), PlexMedia(bitrate_kbps=9000)],
    ids=["no media", "empty", "no bitrate", "zero bitrate", "no size"],
)
def test_original_is_offered_first_and_plain_without_media_details(media):
    first = quality_rows(_item(media))[0]
    assert (first["id"], first["kind"], first["label"], first["detail"]) == (
        "original",
        "original",
        "Original",
        "",
    )


def test_original_comes_first():
    rows = quality_rows(_item(_media(1920, 800, 10840)))
    assert [r["kind"] for r in rows[:3]] == ["original", "auto", "convert"]
    assert (rows[0]["label"], rows[0]["detail"]) == ("Original (1080p)", "10.8 Mbps")


@pytest.mark.parametrize(
    ("media", "picture"),
    [
        (
            PlexMedia(3840, 2160, "", 45000, False, video_codec="hevc", dovi_profile=5),
            "Dolby Vision",
        ),
        (PlexMedia(3840, 2160, "", 60000, False, video_codec="hevc", hdr=True), "HDR"),
        (PlexMedia(1920, 1080, "", 9000, True, video_codec="h264"), ""),
    ],
    ids=["Dolby Vision", "HDR", "plain SDR"],
)
def test_original_names_the_picture_format_where_it_is_not_plain_sdr(media, picture):
    assert quality_rows(_item(media))[0].get("picture") == picture


@pytest.mark.parametrize(
    "item",
    [
        _item(_media(3840, 2160, 60000, False)),
        _item(PlexMedia(3840, 2160, "", 61500, False, video_codec="hevc", bit_depth=10, hdr=True)),
        _item(PlexMedia(3840, 2160, "", 45000, False, video_codec="hevc", dovi_profile=5)),
        _item(PlexMedia(1920, 1080, "", 9000, False, video_codec="av1")),
    ],
    ids=["4K", "10-bit HDR", "Dolby Vision 5", "AV1"],
)
def test_original_is_offered_whatever_the_video(item):
    assert quality_rows(item)[0]["id"] == "original"


@pytest.mark.parametrize(
    ("media", "subtitle"),
    [
        (None, False),
        (_media(plain=False), False),
        (_media(3840, 2160), False),
        (_media(kbps=None), False),
    ],
    ids=["no media", "not plain h264", "4K", "no bitrate"],
)
def test_original_is_not_offered_for(media, subtitle):
    assert may_copy(_item(media, subtitle=subtitle)) is False


def test_a_subtitle_plex_has_selected_does_not_withhold_original():
    assert may_copy(_item(_media(), subtitle=True)) is True


@pytest.mark.parametrize(
    ("media", "asked", "given"),
    [
        (_media(), "1080p-10000", "1080p-10000"),
        (_media(), "1080p-20000", "1080p-10000"),
        (_media(1280, 720, 3500), "1080p-8000", "720p-3000"),
        (_media(1920, 1080, 3500), "720p-4000", "720p-3000"),
        (_media(1280, 720, 3500), "1080p-5000", "720p-3000"),
        (_media(640, 360, 700), "720p-2000", "480p-1500"),
        # Original is everyone's default: where it is not to be had, Automatic plays.
        (_media(), "original", "1080p-8000"),
        (_media(3840, 2160, 60000, False), "auto", "1080p-8000"),
        (_media(1280, 720, 3500), "auto", "720p-3000"),
        (_media(1280, 720, 3500), "best", "best"),
        (None, "auto", "best"),
        (None, "original", "best"),
        (None, "1080p-20000", "best"),
        (None, "720p-3000", "low"),
        (None, "480p-1500", "low"),
    ],
)
def test_a_choice_the_title_lacks_becomes_the_nearest_lower_one(media, asked, given):
    rows = without_original(quality_rows(_item(media)))
    assert resolve_quality(rows, asked) == given
    assert given in QUALITY_PRESETS


def test_original_is_given_when_it_is_on_offer():
    rows = quality_rows(_item(_media()))
    assert resolve_quality(rows, "original") == "original"


def _video(
    codec="hevc", *, width=1920, height=1080, kbps=9000, bits=8, hdr=False, dv=None, level=41
):
    plain = codec == "h264" and bits == 8 and not hdr and dv is None
    return _item(
        PlexMedia(
            width,
            height,
            "",
            kbps,
            plain,
            video_codec=codec,
            bit_depth=bits,
            hdr=hdr,
            dovi_profile=dv,
            video_level=level,
        )
    )


H264 = Decodes()
HEVC_TS = Decodes(hevc_ts=True)
HEVC_MP4 = Decodes(hevc_mp4=True)
EVERYTHING = Decodes(
    h264_level=52, hevc_ts=True, hevc_mp4=True, main10=True, uhd=True, hdr=True, dv5=True
)
UHD = {"width": 3840, "height": 2160}


@pytest.mark.parametrize(
    ("item", "decodes", "level", "copy"),
    [
        # What every TV plays goes as it is.
        (_video("h264"), H264, False, ("mpegts", "h264")),
        (_video("h264", level=51), H264, False, None),
        (_video("h264", level=51), EVERYTHING, False, ("mpegts", "h264")),
        (_video("h264", **UHD, level=51), Decodes(h264_level=51), False, None),
        (_video("h264", **UHD, level=51, kbps=18000), EVERYTHING, False, ("mpegts", "h264-4k")),
        # HEVC only where the TV says it decodes it, in segments it plays.
        (_video(), H264, False, None),
        (_video(), HEVC_TS, False, ("mpegts", "hevc")),
        (_video(), HEVC_MP4, False, ("mp4", "hevc-mp4")),
        # Only MPEG-TS sound can be levelled.
        (_video(), HEVC_MP4, True, None),
        (_video(), HEVC_TS, True, ("mpegts", "hevc")),
        (_video(bits=10), HEVC_TS, False, None),
        (_video(bits=10, hdr=True), Decodes(hevc_ts=True, main10=True), False, None),
        (_video(**UHD, bits=10, hdr=True), EVERYTHING, False, ("mpegts", "hevc-10-hdr-4k")),
        # Dolby Vision 5 has no HDR10 picture to fall back on.
        (
            _video(bits=10, hdr=True, dv=5),
            Decodes(hevc_ts=True, main10=True, hdr=True),
            False,
            None,
        ),
        (_video(bits=10, hdr=True, dv=5), EVERYTHING, False, ("mpegts", "hevc-10-hdr-dv5")),
        (
            _video(bits=10, hdr=True, dv=8),
            Decodes(hevc_ts=True, main10=True, hdr=True),
            False,
            ("mpegts", "hevc-10-hdr"),
        ),
        # A levelled segment is held whole: past what fits, the sound of a copy cannot be levelled.
        (_video(**UHD, kbps=80000), EVERYTHING, False, ("mpegts", "hevc-4k")),
        (_video(**UHD, kbps=80000), EVERYTHING, True, ("mpegts", "hevc-4k")),
        (_video(**UHD, kbps=81000), EVERYTHING, True, None),
        (_video(**UHD, kbps=200000), EVERYTHING, False, ("mpegts", "hevc-4k")),
        (_video("av1"), EVERYTHING, False, None),
        (_item(None), EVERYTHING, False, None),
    ],
)
def test_a_tv_is_sent_the_original_only_where_it_says_it_plays_it(item, decodes, level, copy):
    found = tv_copy(item, decodes, level=level)
    assert (found and (found.container, found.kind)) == copy


@pytest.mark.parametrize(
    ("mp4_first", "level", "copy"),
    [
        (True, False, ("mp4", "hevc-mp4")),
        (True, True, ("mpegts", "hevc")),
        (False, False, ("mpegts", "hevc")),
    ],
)
def test_hevc_goes_in_mp4_where_both_play_only_when_asked_and_its_sound_is_not_levelled(
    mp4_first, level, copy
):
    both = Decodes(hevc_ts=True, hevc_mp4=True)
    found = tv_copy(_video(), both, level=level, mp4_first=mp4_first)
    assert (found and (found.container, found.kind)) == copy


def test_a_sort_of_video_that_did_not_play_on_the_tv_is_not_sent_as_it_is_again():
    failed = Decodes(hevc_ts=True, failed=frozenset({"hevc"}))
    assert tv_copy(_video(), failed, level=False) is None
    assert tv_copy(_video("h264"), failed, level=False) is not None


def test_an_original_too_big_to_level_may_not_be_sent_while_sound_is_levelled():
    item = _item(_media(kbps=90000))
    assert may_copy(item) and not may_copy(item, level=True)


def _sized(kbps: int, size: str, duration_ms: int | None = 6_874_750) -> PlexItem:
    return _item(
        PlexMedia(
            3840,
            1920,
            "",
            kbps,
            False,
            part_size=size,
            part_duration_ms=duration_ms,
            video_codec="hevc",
        )
    )


@pytest.mark.parametrize(
    ("item", "kbps"),
    [
        # 12,785,955,926 bytes over 6,874.75 s is some 14.9 Mbps, where Plex said 0.66.
        (_sized(664, "12785955926"), 14879),
        # Within reach of the file's own figure, Plex's stands.
        (_sized(16000, "12785955926"), 16000),
        (_sized(664, ""), 664),
        # A part with no length of its own is measured over the title's 6,000 s.
        (_sized(664, "12785955926", None), 17048),
    ],
    ids=["far below", "plausible", "no size", "the title's length"],
)
def test_a_bitrate_plex_reports_far_below_the_files_size_is_taken_from_its_size(item, kbps):
    assert quality_rows(item)[0]["bitrate_kbps"] == kbps


def test_conversions_and_levelling_are_judged_on_the_files_own_bitrate():
    rows = quality_rows(_sized(664, "12785955926"))
    assert rows[0]["detail"] == "14.9 Mbps"
    assert [r["id"] for r in rows[1:4]] == ["auto", "1080p-12000", "1080p-10000"]
    # Some 93 Mbps by its size: too big to level, whatever Plex said.
    huge = _sized(664, "80000000000")
    assert tv_copy(huge, EVERYTHING, level=False) is not None
    assert tv_copy(huge, EVERYTHING, level=True) is None


def test_the_tv_ladder_runs_best_first_and_matches_the_presets():
    from mediaman.domain.library.metadata.plex_quality import TV_LADDER

    assert [s["id"] for s in TV_LADDER] == ["best", "1080p-5000", "medium", "720p-2000", "low"]
    assert [(s["height"], s["kbps"]) for s in TV_LADDER] == [
        (1080, 8000),
        (1080, 5000),
        (720, 4000),
        (720, 2000),
        (480, 1500),
    ]
    for step in TV_LADDER:
        assert QUALITY_PRESETS[step["id"]][1] == step["kbps"]


def test_the_tv_only_step_never_reaches_the_browser_rows():
    rows = quality_rows(_item(_media(kbps=20000)))
    assert "1080p-5000" not in [r["id"] for r in rows]
    assert [r["id"] for r in rows] == [
        "original",
        "auto",
        "1080p-12000",
        "1080p-10000",
        "1080p-8000",
        "720p-4000",
        "720p-3000",
        "720p-2000",
        "480p-1500",
    ]
