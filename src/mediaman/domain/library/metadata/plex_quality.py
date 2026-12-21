"""The player's quality choices for one Plex item, and which of them a request gets.

Rows are plain JSON-ready dicts, best first: Original, the source's video as it is, which every
title offers, Automatic, then the conversions the source is good enough for. An item Plex gives
no media details for gets the three basic choices.

A TV's Original is the source's video as it is, where what the TV says it decodes takes it:
``tv_copy`` says whether, and how Plex is to package it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict

from mediaman.domain.library.metadata.plex_watch import PlexItem, PlexMedia

QualityId = Literal[
    "auto",
    "original",
    "1080p-20000",
    "1080p-12000",
    "1080p-10000",
    "1080p-8000",
    "1080p-5000",
    "720p-4000",
    "720p-3000",
    "720p-2000",
    "480p-1500",
    "best",
    "medium",
    "low",
]

#: What a TV may be sent: its source's own video, or a conversion within H.264 level 4.1.
TvQuality = Literal["original", "auto", "best", "1080p-5000", "medium", "720p-2000", "low"]

#: The source's own video, repackaged and not converted.
ORIGINAL = "original"

_BOXES = {1080: "1920x1080", 720: "1280x720", 480: "854x480"}

#: ``(height, kbps)`` of each conversion, best first.
_STEPS: dict[str, tuple[int, int]] = {
    "1080p-20000": (1080, 20000),
    "1080p-12000": (1080, 12000),
    "1080p-10000": (1080, 10000),
    "1080p-8000": (1080, 8000),
    "720p-4000": (720, 4000),
    "720p-3000": (720, 3000),
    "720p-2000": (720, 2000),
    "480p-1500": (480, 1500),
}

_BASIC: dict[str, tuple[int, int]] = {
    "best": (1080, 8000),
    "medium": (720, 4000),
    "low": (480, 1500),
}

# Only a TV is offered this step, so it stays out of _STEPS, which the browser player's rows use.
_TV_ONLY: dict[str, tuple[int, int]] = {"1080p-5000": (1080, 5000)}

#: ``(videoResolution, maxVideoBitrate kbps)``; Plex keeps the aspect ratio within the box.
QUALITY_PRESETS: dict[str, tuple[str, int]] = {
    name: (_BOXES[height], kbps)
    for name, (height, kbps) in {**_STEPS, **_BASIC, **_TV_ONLY}.items()
}


class LadderStep(TypedDict):
    id: str
    label: str
    height: int
    kbps: int


def _ladder_step(name: str, label: str) -> LadderStep:
    height, kbps = {**_STEPS, **_BASIC, **_TV_ONLY}[name]
    return {"id": name, "label": label, "height": height, "kbps": kbps}


#: The steps a TV on Automatic moves between, best first.
TV_LADDER: tuple[LadderStep, ...] = (
    _ladder_step("best", "1080p · 8 Mbps"),
    _ladder_step("1080p-5000", "1080p · 5 Mbps"),
    _ladder_step("medium", "720p · 4 Mbps"),
    _ladder_step("720p-2000", "720p · 2 Mbps"),
    _ladder_step("low", "480p · 1.5 Mbps"),
)

_CLASSES = (2160, 1440, 1080, 720, 480)
# A crop or an encoder's rounding leaves a picture a little short of its class.
_CLASS_TOLERANCE = 0.9
_RESOLUTION_CLASSES = {"4k": 2160, "1440": 1440, "1080": 1080, "720": 720, "480": 480, "sd": 480}

_AUTO_MAX_KBPS = 8000
#: A segment whose sound is levelled is held whole; one that is not is passed on as it comes.
LEVELLED_SEGMENT_MAX_BYTES = 96 * 1024 * 1024
# Segments of a copied video are as long as its keyframe spacing, ten seconds at the most in
# what Plex sends; a higher bitrate would run past the cap of a levelled one.
_LEVELLED_ORIGINAL_MAX_KBPS = LEVELLED_SEGMENT_MAX_BYTES * 8 // 1000 // 10


class QualityRow(TypedDict):
    id: str
    kind: Literal["auto", "original", "convert"]
    label: str
    detail: str
    height: int | None
    bitrate_kbps: int | None
    #: Of Original: what sets its picture apart, "Dolby Vision" or "HDR"; empty for plain SDR.
    picture: NotRequired[str]


def _picture(media: PlexMedia) -> str:
    # Plex's colour transfer only says HDR10 and HLG apart by name, which is not kept here.
    return "Dolby Vision" if media.dovi_profile else "HDR" if media.hdr else ""


def _height_class(media: PlexMedia) -> int | None:
    if media.width and media.height:
        # A wide picture is cropped in height only, so its width says what it is.
        height = max(media.height, media.width * 9 / 16)
        return next((c for c in _CLASSES if height >= c * _CLASS_TOLERANCE), 480)
    return _RESOLUTION_CLASSES.get(media.resolution)


def _mbps(kbps: int) -> str:
    return f"{round(kbps / 1000, 1):g} Mbps"


def _convert_row(name: str) -> QualityRow:
    height, kbps = _STEPS[name]
    return {
        "id": name,
        "kind": "convert",
        "label": f"{height}p",
        "detail": _mbps(kbps),
        "height": height,
        "bitrate_kbps": kbps,
    }


def _basic_rows() -> list[QualityRow]:
    """The choices where Plex gave no size or bitrate: Original, which the start decides, and
    the basic three."""
    rows: list[QualityRow] = [
        {
            "id": ORIGINAL,
            "kind": "original",
            "label": "Original",
            "detail": "",
            "height": None,
            "bitrate_kbps": None,
        }
    ]
    for name, (height, kbps) in _BASIC.items():
        rows.append(
            {
                "id": name,
                "kind": "convert",
                "label": name.capitalize(),
                "detail": f"{height}p",
                "height": height,
                "bitrate_kbps": kbps,
            }
        )
    return rows


def bitrate_kbps(item: PlexItem) -> int | None:
    """*item*'s bitrate: Plex's, or its file's size over its length where Plex's is far below
    that; None where Plex gives none."""
    media = item.media
    if media is None or not media.bitrate_kbps:
        return None
    seconds = (media.part_duration_ms or item.duration_s * 1000) / 1000
    if not media.part_size.isdigit() or seconds <= 0:
        return media.bitrate_kbps
    # Plex reports some files' bitrate many times below what they hold.
    measured = round(int(media.part_size) * 8 / 1000 / seconds)
    return measured if measured > 2 * media.bitrate_kbps else media.bitrate_kbps


def too_big_to_level(item: PlexItem) -> bool:
    """Whether *item*'s video, sent as it is, is too big for its sound to be levelled."""
    return (bitrate_kbps(item) or 0) > _LEVELLED_ORIGINAL_MAX_KBPS


def may_copy(item: PlexItem, *, level: bool = False) -> bool:
    """True when the item's video could be sent as it is to a browser, its sound levelled with
    *level*; Plex's own decision has the last word. A subtitle Plex has selected plays no part:
    mediaman names its own, or none."""
    media = item.media
    if media is None or not media.plain_h264 or not media.bitrate_kbps:
        return False
    height = _height_class(media)
    return height is not None and height <= 1080 and not (level and too_big_to_level(item))


def quality_rows(item: PlexItem) -> list[QualityRow]:
    """The choices for *item*, Original among them whatever its video; whether that plays on a
    device is for the start to say."""
    media = item.media
    height = _height_class(media) if media is not None else None
    kbps = bitrate_kbps(item)
    if media is None or height is None or not kbps:
        return _basic_rows()
    rows: list[QualityRow] = [
        {
            "id": ORIGINAL,
            "kind": "original",
            "label": f"Original ({f'{height}p' if height >= 720 else 'SD'})",
            "detail": _mbps(kbps),
            "height": height,
            "bitrate_kbps": kbps,
            "picture": _picture(media),
        },
        {
            "id": "auto",
            "kind": "auto",
            "label": "Automatic",
            "detail": "",
            "height": None,
            "bitrate_kbps": None,
        },
    ]
    own = min(height, 1080)
    names = [n for n, (h, step) in _STEPS.items() if h <= own and step < kbps]
    if not any(_STEPS[n][0] == own for n in names):
        # An efficient codec's bitrate can be below every step of its class; the class stays.
        names.insert(0, [n for n, (h, _) in _STEPS.items() if h == own][-1])
    return rows + [_convert_row(n) for n in names]


def resolve_quality(rows: list[QualityRow], asked: str) -> str:
    """The quality to play for *asked*: itself when the rows have it, else the nearest lower one.

    Original is the choice of all who never chose, so one the rows lack plays as Automatic. The
    basic three always stand for themselves, so a page loaded earlier keeps working.
    """
    converts = [r for r in rows if r["kind"] == "convert"]
    if asked in _BASIC:
        return asked
    if any(r["id"] == asked for r in rows) and asked != "auto":
        return asked
    if asked in ("auto", ORIGINAL):
        return next(
            (r["id"] for r in converts if (r["bitrate_kbps"] or 0) <= _AUTO_MAX_KBPS),
            converts[-1]["id"],
        )
    wanted = {**_STEPS, **_TV_ONLY}[asked]
    return next(
        (r["id"] for r in converts if (r["height"] or 0, r["bitrate_kbps"] or 0) <= wanted),
        converts[-1]["id"],
    )


def without_original(rows: list[QualityRow]) -> list[QualityRow]:
    return [r for r in rows if r["kind"] != "original"]


@dataclass(frozen=True)
class Decodes:
    """What a TV's browser says it decodes, less what it found it could not play."""

    #: The highest H.264 level, times ten.
    h264_level: int = 41
    #: HEVC in MPEG-TS segments, and in fragmented MP4 ones.
    hevc_ts: bool = False
    hevc_mp4: bool = False
    main10: bool = False
    uhd: bool = False
    hdr: bool = False
    #: Dolby Vision profile 5, which has no HDR10 picture under it.
    dv5: bool = False
    #: Dolby Digital and Dolby Digital Plus in MPEG-TS segments, and Dolby Digital Plus in
    #: fragmented MP4 ones.
    ac3: bool = False
    eac3: bool = False
    eac3_fmp4: bool = False
    #: Of a TV: it draws a text subtitle over the picture itself, so that none need be burned in.
    text_subtitles: bool = False
    #: ``TvCopy.kind`` of the copies that did not play on it.
    failed: frozenset[str] = field(default_factory=frozenset)

    def surround(self, container: str) -> tuple[str, ...]:
        """The Dolby codecs, as Plex names them, decoded in segments packaged in *container*."""
        if container == "mp4":
            return ("eac3",) if self.eac3_fmp4 else ()
        return tuple(codec for codec in ("eac3", "ac3") if getattr(self, codec))


@dataclass(frozen=True)
class TvCopy:
    #: How Plex packages the segments: "mpegts" or "mp4".
    container: str
    #: What sort of video it is, as the TV remembers one it could not play.
    kind: str


def tv_copy(
    item: PlexItem, decodes: Decodes, *, level: bool, mp4_first: bool = False
) -> TvCopy | None:
    """How *item*'s video goes to a TV as it is, or None where the TV is not known to play it.

    HEVC goes in MPEG-TS segments where they play, or with *mp4_first* in MP4 ones where they
    play unless *level* needs MPEG-TS, the only segments whose sound can be levelled.
    """
    media = item.media
    if media is None or not media.bitrate_kbps or (level and too_big_to_level(item)):
        return None
    height = _height_class(media)
    if height is None or (height > 1080 and not decodes.uhd):
        return None
    big = "-4k" if height > 1080 else ""
    if media.video_codec == "h264":
        if not media.plain_h264 or (media.video_level or 41) > decodes.h264_level:
            return None
        copy = TvCopy("mpegts", "h264" + big)
    elif media.video_codec == "hevc":
        bits = media.bit_depth or 8
        mp4 = decodes.hevc_mp4 and not level and (mp4_first or not decodes.hevc_ts)
        container = "mp4" if mp4 else "mpegts" if decodes.hevc_ts else None
        if (
            container is None
            or bits > 10
            or (bits == 10 and not decodes.main10)
            or (media.hdr and not decodes.hdr)
            or (media.dovi_profile == 5 and not decodes.dv5)
        ):
            return None
        kind = "hevc" + ("-10" if bits == 10 else "") + ("-hdr" if media.hdr else "")
        kind += ("-dv5" if media.dovi_profile == 5 else "") + big
        copy = TvCopy(container, kind + ("-mp4" if container == "mp4" else ""))
    else:
        return None
    return None if copy.kind in decodes.failed else copy
