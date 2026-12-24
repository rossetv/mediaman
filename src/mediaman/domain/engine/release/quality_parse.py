"""Read the quality, revision and HDR flags out of a release name. Pure: no I/O.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
Parser/QualityParser.cs, Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

The two upstream parsers share most of their rules. Radarr's extras (the cam era, DVD-R,
BR-DISK) are read only for ``kind="movie"``, since in a TV name tags like ``TC`` or ``WP`` mean
something else. Left out: the file-extension fallback, which needs a file name, not a release name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import quality as q
from .quality import Kind, Quality, Revision

_I = re.IGNORECASE

MAX_NAME_LENGTH = 512

_SOURCE_COMMON_HEAD = (
    r"(?P<bluray>BluRay|Blu-Ray|MBluRay|UHD2?BD|HD-?DVD|BDMux|BD(?!$))",
    r"(?P<webdl>WEB[-_. ]DL(?:mux)?|WEBDL|AmazonHD|AmazonSD|iTunesHD|MaxdomeHD|NetflixU?HD|WebHD"
    r"|HBOMaxHD|DisneyHD|[. ]WEB[. ](?:[xh][ .]?26[456]|AVC|HEVC|EAC3|DDP?[ .]?5[. ]1|DV|DoVi|HDR)"
    r"|[. ](?-i:WEB)$|(?:720|1080|2160)p[-. ]WEB[-. ]|[-. ]WEB[-. ](?:720|1080|2160)p"
    r"|\b\s/\sWEB\s/\s\b|(?:AMZN|ATVP|DP|NF)[. -]WEB[. -](?!Rip))",
    r"(?P<webrip>WebRip|Web-Rip|WEBMux)",
    r"(?P<hdtv>HDTV)",
)
_SOURCE_TV = (
    r"(?P<bdrip>BDRip|BDLight)",
    r"(?P<brrip>BRRip)",
    r"(?P<dvd>DVD|DVDRip|NTSC|PAL|xvidvd)",
    r"(?P<dsr>WS[-_. ]DSR|DSR)",
)
_SOURCE_MOVIE = (
    r"(?P<bdrip>BDRip|BDLight|HD[-_. ]?DVDRip|UHDBDRip)",
    r"(?P<brrip>BRRip)",
    r"(?P<dvdr>\d?x?M?DVD-?[R59])",
    r"(?P<dvd>DVD(?!-R)|DVDRip|xvidvd)",
    r"(?P<dsr>WS[-_. ]DSR|DSR)",
    r"(?P<regional>R[0-9]{1}|REGIONAL)",
    r"(?P<scr>SCR|SCREENER|DVDSCR|DVDSCREENER)",
    r"(?P<ts>TS[-_. ]|TELESYNCH?|HD-TS|HDTS|PDVD|TSRip|HDTSRip)",
    r"(?P<tc>TC|TELECINE|HD-TC|HDTC)",
    r"(?P<cam>CAMRIP|(?:NEW)?CAM|HD-?CAM(?:Rip)?|HQCAM)",
    r"(?P<wp>WORKPRINT|WP)",
)
_SOURCE_TAIL = (r"(?P<pdtv>PDTV)", r"(?P<sdtv>SDTV)", r"(?P<tvrip>TVRip)")


def _source_regex(middle: tuple[str, ...]) -> re.Pattern[str]:
    parts = _SOURCE_COMMON_HEAD + middle + _SOURCE_TAIL
    return re.compile(r"\b(?:" + "|".join(parts) + r")(?:\b|$|[ .])", _I)


_SOURCE = {"tv": _source_regex(_SOURCE_TV), "movie": _source_regex(_SOURCE_MOVIE)}

_RAWHD = re.compile(r"\b(?:RawHD|Raw[-_. ]HD)\b", _I)
_MPEG2 = re.compile(r"\bMPEG[-_. ]?2\b")
# The raw disc patterns backtrack several deep on a long name, so they are asked only of one
# that holds a word they need.
_DISC_WORDS = re.compile(r"blu[-_. ]?ray|bd|hd[-_. ]?dvd|disk|uhd", _I)
_BLURAY_WORD = re.compile(r"blu-?ray", _I)
_HD_CODEC = re.compile(r"\b(?:AVC|HEVC|VC[-_. ]?1|MVC|MPEG[-_. ]?2)\b", _I)
_FOUR_DIGITS = re.compile(r"\d{4}")
_YEAR_WORD = re.compile(r"\d{4}\b")
_GERMAN = re.compile(r"german", _I)
# Python cannot look behind for alternatives of two lengths, so (?<!HD[._ -]|HD) is two lookbehinds.
_BRDISK = re.compile(
    r"^(?!.*\b((?<!HD[._ -])(?<!HD)DVD|BDRip|720p|MKV|XviD|WMV|d3g|(BD)?REMUX"
    r"|^(?=.*1080p)(?=.*HEVC)|[xh][-_. ]?26[456]|German.*[DM]L)\b)"
    r"(((?=.*\b(Blu[-_. ]?ray|BD|HD[-_. ]?DVD)\b)(?=.*\b(AVC|HEVC|VC[-_. ]?1|MVC|MPEG[-_. ]?2|BDMV|ISO)\b))"
    r"|^((?=.*\b(((?=.*\b(COMPLETE|Dis[ck])\b)(?=.*(Blu[-_. ]?ray|HD[-_. ]?DVD)))"
    r"|3D[-_. ]?BD|BR[-_. ]?DISK|Full[-_. ]?Blu[-_. ]?ray"
    r"|^((?=.*((BD|UHD)[-_. ]?(25|50|66|100|ISO)))))))).*",
    _I,
)
# What tells a show's disc set from an encode where the film rule would not: a bare "BD" is how
# anime encodes are tagged, any season pack may say "Complete" (a disc set says it before
# "Bluray"), and no Blu-ray holds FLAC, AAC or 10-bit AVC.
_LOOSE_DISC_WORD = re.compile(r"\bBD\b|\bCOMPLETE\b(?![-. ]+(?:UHD[-. ]+)?Blu-?ray)", _I)
_COMPLETE_DISC = re.compile(r"\bCOMPLETE[-. ]+(?:UHD[-. ]+)?Blu-?ray\b", _I)
_DISC_IMAGE = re.compile(r"\b(?:BDMV|ISO)\b", _I)
_ENCODE_ONLY = re.compile(r"\b(?:FLAC|AAC|Hi10P?)(?![a-z])", _I)
_PROPER = re.compile(r"\bproper\b", _I)
_REPACK = re.compile(r"\b(?:repack\d?|rerip\d?)\b", _I)
_VERSION = re.compile(
    r"\d[-._ ]?v(\d)[-._ ]|\[v(\d)\]|repack(\d)|rerip(\d)|(?:480|576|720|1080|2160)p[._ ]v(\d)", _I
)
_REAL = re.compile(r"\bREAL\b")
_RESOLUTION = re.compile(
    r"\b(?:(?P<r360>360p)|(?P<r480>480p|480i|640x480|848x480)|(?P<r540>540p)|(?P<r576>576p)"
    r"|(?P<r720>720p|1280x720|960p)|(?P<r1080>1080p|1920x1080|1440p|FHD|1080i|4kto1080p)"
    r"|(?P<r2160>2160p|3840x2160|4k[-_. ](?:UHD|HEVC|BD|H\.?26[56])|(?:UHD|HEVC|BD|H\.?26[56])[-_. ]4k))\b",
    _I,
)
# No resolution in the name: UHD or a bare 4K means 2160p.
_RESOLUTION_ALT = re.compile(r"\bUHD\b|\b4K\b", _I)
_CODEC = re.compile(r"\b(?:(?P<x264>x264)|(?P<xvid>X-?vid)|(?P<divx>divx))\b", _I)
_OTHER_SOURCE = re.compile(r"(?P<hdtv>HD[-_. ]TV)|(?P<sdtv>SD[-_. ]TV)", _I)
_ANIME_BLURAY = re.compile(r"bd(?:720|1080|2160)|(?<=[-_. (\[])bd(?=[-_. )\]])", _I)
_ANIME_WEBDL = re.compile(r"\[WEB\]|[\[\(]WEB[ .]", _I)
_HIGH_DEF_PDTV = re.compile(r"hr[-_. ]ws", _I)
_REMUX = re.compile(
    r"(?:[_. \[]|\d{4}p-|\bHybrid-)(?:(?:BD|UHD)[-_. ]?)?Remux\b|(?:(?:BD|UHD)[-_. ]?)?Remux[_. ]\d{4}p",
    _I,
)
_EDGE = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"
# Dolby Vision with its profile ("DV8", "DVP8", "dvhe.08"), and either written as one word with
# HDR ("DVHDR", "HDR10DV").
_DV = r"(?:DVHE(?:\.0[4578])?|DVP?[4578]|DV|DoVi[4578]?|Dolby[-_. ]?Vision)"
_HDR_TAG = r"(?:HDR10(?:\+|P(?:lus)?)?|HDR)"
_HDR = re.compile(_EDGE[0] + rf"(?:{_DV}?{_HDR_TAG}{_DV}?|HLG)" + _EDGE[1], _I)
_DOLBY_VISION = re.compile(_EDGE[0] + rf"{_HDR_TAG}?{_DV}{_HDR_TAG}?" + _EDGE[1], _I)
# Tags written with a hyphen, whose second half is not a release group.
_HYPHENATED = re.compile(
    _EDGE[0]
    + rf"(?:{_DV}-{_HDR_TAG}|{_HDR_TAG}-{_DV}|(?:Half|Full|H|F)-(?:SBS|OU)|3D-H?(?:SBS|OU))"
    + _EDGE[1],
    _I,
)

_RESOLUTION_VALUES = {
    "r360": 360,
    "r480": 480,
    "r540": 540,
    "r576": 576,
    "r720": 720,
    "r1080": 1080,
    "r2160": 2160,
}
_SD = {360, 480, 540, 576}


@dataclass(frozen=True)
class ParsedQuality:
    quality: Quality
    revision: Revision
    hdr: bool
    dolby_vision: bool


def parse_quality(name: str, kind: Kind, *, anime: bool = False) -> ParsedQuality:
    """The quality, revision and HDR flags of a release name.

    An *anime* name with a resolution and no source is a web copy, as its groups post those.

    A name over ``MAX_NAME_LENGTH`` characters is refused as unknown: indexer titles are
    untrusted and some patterns here are quadratic on long input.
    """
    if len(name) > MAX_NAME_LENGTH:
        return ParsedQuality(q.UNKNOWN, Revision(), hdr=False, dolby_vision=False)
    name = name.strip()
    hdr, dolby_vision = picture_flags(name)
    flags = {"hdr": hdr, "dolby_vision": dolby_vision}
    if not name:
        return ParsedQuality(q.UNKNOWN, Revision(), **flags)
    return ParsedQuality(_quality(name, kind, anime), _revision(name), **flags)


def join_tags(name: str) -> str:
    """*name*, its length kept, with no hyphen inside a picture or 3D tag ("HDR-DV", "Half-SBS"):
    what a release group is read from."""
    return _HYPHENATED.sub(lambda tag: tag[0].replace("-", "."), name)


# Whole-word tags the patterns above do not match standing alone, and audio and subtitle ones.
_OTHER_TAG = re.compile(
    r"(?:bd|uhd)?-?remux|bd|v\d|(?:multi-?)?sub(?:s|bed)?"
    r"|(?:dd[p+]?|e-?ac-?3|ac3|aac|flac|opus|dts(?:-?hd)?|truehd|atmos)(?:\d\d)?",
    _I,
)


def is_release_tag(word: str) -> bool:
    """Whether *word*, the whole of it, tags a resolution, source, codec, picture, audio or
    revision."""
    patterns = (
        _RESOLUTION,
        _SOURCE["tv"],
        _CODEC,
        _HD_CODEC,
        _HDR,
        _DOLBY_VISION,
        _PROPER,
        _REPACK,
        _OTHER_TAG,
    )
    return any(rx.fullmatch(word) for rx in patterns)


def picture_flags(text: str) -> tuple[bool, bool]:
    """Whether *text* tags HDR, and Dolby Vision."""
    return bool(_HDR.search(text)), bool(_DOLBY_VISION.search(text))


def _revision(name: str) -> Revision:
    normalized = name.replace("_", " ")
    match = _VERSION.search(normalized)
    found = int(next(g for g in match.groups() if g)) if match else None
    version = found or 1
    if _PROPER.search(normalized):
        version = found + 1 if found else 2
    is_repack = bool(_REPACK.search(normalized))
    if is_repack:
        version = found + 1 if found else 2
    # Said once or more: it is stored as a flag, and a file never scores below its own release.
    return Revision(real=int(bool(_REAL.search(name))), version=version, is_repack=is_repack)


def _resolution(name: str) -> int:
    match = _RESOLUTION.search(name)
    if match and match.lastgroup:
        return _RESOLUTION_VALUES[match.lastgroup]
    return 2160 if _RESOLUTION_ALT.search(name) else 0


def _bluray(resolution: int, remux: bool) -> Quality:
    """Bluray at a resolution, a remux where one exists; an unknown resolution is 720p."""
    if resolution == 2160:
        return q.REMUX_2160P if remux else q.BLURAY_2160P
    if resolution == 1080:
        return q.REMUX_1080P if remux else q.BLURAY_1080P
    if resolution == 576:
        return q.BLURAY_576P
    if resolution in _SD:
        return q.BLURAY_480P
    # A remux with no resolution is 1080p; a 720p one stays plain 720p.
    if remux and resolution != 720:
        return q.REMUX_1080P
    return q.BLURAY_720P


def _web(resolution: int, dl: bool) -> Quality:
    table = {
        2160: (q.WEBDL_2160P, q.WEBRIP_2160P),
        1080: (q.WEBDL_1080P, q.WEBRIP_1080P),
        720: (q.WEBDL_720P, q.WEBRIP_720P),
    }
    pair = table.get(resolution, (q.WEBDL_480P, q.WEBRIP_480P))
    return pair[0] if dl else pair[1]


def _hdtv(resolution: int) -> Quality:
    return {2160: q.HDTV_2160P, 1080: q.HDTV_1080P, 720: q.HDTV_720P}.get(resolution, q.SDTV)


def _german_disc_from(name: str, after: re.Pattern[str]) -> int | None:
    """Where "German" ends when it follows *after* and an HD video codec comes later: how a
    German remux or disc is named."""
    year = after.search(name)
    german = year and _GERMAN.search(name, year.end())
    return german.end() if german and _HD_CODEC.search(name, german.end()) else None


def _is_brdisk(name: str) -> bool:
    return _german_disc_from(name, _YEAR_WORD) is None and bool(
        _DISC_WORDS.search(name) and _BRDISK.search(name)
    )


def is_show_disc(name: str) -> bool:
    """Whether a release of a show that names no episode is a raw Blu-ray's, by Radarr's BR-DISK
    rule. The quality of a show's name never says so: a file there may be named as a disc is."""
    name = name.replace("_", " ")
    complete = _COMPLETE_DISC.search(name)
    # A group in brackets signs an encode, which names its video codec as a disc does.
    if name.lstrip().startswith("[") and not (complete or _DISC_IMAGE.search(name)):
        return False
    # "German DL" marks an encode to the film rule, which a set calling itself complete is not.
    if complete:
        name = _GERMAN.sub(" ", name)
    return not _ENCODE_ONLY.search(name) and _is_brdisk(_LOOSE_DISC_WORD.sub(" ", name))


def _quality(name: str, kind: Kind, anime: bool) -> Quality:
    normalized = name.replace("_", " ").strip()
    movie = kind == "movie"
    brdisk = movie and _is_brdisk(normalized)

    if _RAWHD.search(normalized) and not brdisk:
        return q.RAWHD

    matches = list(_SOURCE[kind].finditer(normalized))
    source = matches[-1] if matches else None
    resolution = _resolution(normalized)
    codec = _CODEC.search(normalized)
    german = _german_disc_from(normalized, _FOUR_DIGITS)
    remux = bool(_REMUX.search(normalized)) or (
        german is not None and bool(_BLURAY_WORD.search(normalized, german))
    )
    lowered = normalized.lower()

    if source:
        group = source.lastgroup
        if group == "bluray":
            if brdisk:
                return q.BRDISK
            if codec and (codec.lastgroup in ("xvid", "divx")):
                return q.BLURAY_480P
            return _bluray(resolution, remux)
        if group in ("webdl", "webrip"):
            if group == "webdl" and resolution not in (720, 1080, 2160) and "[WEBDL]" in name:
                return q.WEBDL_720P
            return _web(resolution, dl=group == "webdl")
        cam_era = {
            "scr": q.DVDSCR,
            "cam": q.CAM,
            "ts": q.TELESYNC,
            "tc": q.TELECINE,
            "wp": q.WORKPRINT,
            "regional": q.REGIONAL,
            "dvdr": q.DVDR,
            "dvd": q.DVD,
        }
        if group in cam_era:
            return cam_era[group]
        if group == "hdtv":
            if _MPEG2.search(normalized):
                return q.RAWHD
            if resolution not in (720, 1080, 2160) and "[HDTV]" in name:
                return q.HDTV_720P
            return _hdtv(resolution)
        if group in ("bdrip", "brrip"):
            if resolution == 576 and movie:
                return q.BLURAY_576P
            return {720: q.BLURAY_720P, 1080: q.BLURAY_1080P, 2160: q.BLURAY_2160P}.get(
                resolution, q.BLURAY_480P
            )
        # pdtv, sdtv, dsr, tvrip
        if resolution == 1080 or "1080p" in lowered:
            return q.HDTV_1080P
        if resolution == 720 or "720p" in lowered or _HIGH_DEF_PDTV.search(normalized):
            return q.HDTV_720P
        return q.SDTV

    if remux and resolution:
        if resolution == 480:
            return q.BLURAY_480P
        if resolution == 720:
            return q.BLURAY_720P
        if resolution == 2160:
            return q.REMUX_2160P
        if resolution == 1080:
            return q.REMUX_1080P

    if _ANIME_BLURAY.search(normalized):
        if resolution in _SD or "480p" in lowered:
            return q.DVD
        if resolution == 1080 or "1080p" in lowered:
            return q.REMUX_1080P if remux else q.BLURAY_1080P
        if resolution == 2160 or "2160p" in lowered:
            return q.REMUX_2160P if remux else q.BLURAY_2160P
        return q.REMUX_1080P if remux and resolution != 720 else q.BLURAY_720P

    if _ANIME_WEBDL.search(normalized):
        if resolution in _SD or "480p" in lowered:
            return q.WEBDL_480P
        if resolution == 1080 or "1080p" in lowered:
            return q.WEBDL_1080P
        if resolution == 2160 or "2160p" in lowered:
            return q.WEBDL_2160P
        return q.WEBDL_720P

    if resolution:
        # A remux here had no source and no usable resolution, so only plain resolution is left.
        if resolution in _SD:
            return q.SDTV
        return _web(resolution, dl=True) if anime else _hdtv(resolution)

    if codec and codec.lastgroup == "x264":
        return q.SDTV
    if "848x480" in lowered:
        if "dvd" in normalized:
            return q.DVD
        return q.BLURAY_480P if "bluray" in lowered else q.SDTV
    for tag, bluray_q, other_q in (
        ("1280x720", q.BLURAY_720P, q.HDTV_720P),
        ("1920x1080", q.BLURAY_1080P, q.HDTV_1080P),
    ):
        if tag in lowered:
            return bluray_q if "bluray" in lowered else other_q
    for tag, quality in (
        ("bluray720p", q.BLURAY_720P),
        ("bluray1080p", q.BLURAY_1080P),
        ("bluray2160p", q.BLURAY_2160P),
    ):
        if tag in lowered:
            return quality
    other = _OTHER_SOURCE.search(normalized)
    if other:
        return q.SDTV if other.lastgroup == "sdtv" else q.HDTV_720P
    return q.UNKNOWN
