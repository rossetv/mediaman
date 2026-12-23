"""Release quality: what a release is (source, resolution, modifier) and where it sits on a ladder.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
Qualities/Quality.cs and Qualities/Revision.cs, Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

A ladder is a tuple of tiers, worst first. A tier holds the qualities that count as the same
step, which is how WEBRip and WEB-DL stay interchangeable. Raw-HD and BR-DISK are on no ladder:
a release of either is never taken.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal

Kind = Literal["tv", "movie"]


class Source(Enum):
    UNKNOWN = auto()
    CAM = auto()
    TELESYNC = auto()
    TELECINE = auto()
    WORKPRINT = auto()
    DVD = auto()
    TV = auto()
    WEBDL = auto()
    WEBRIP = auto()
    BLURAY = auto()


class Modifier(Enum):
    NONE = auto()
    REGIONAL = auto()
    SCREENER = auto()
    RAWHD = auto()
    BRDISK = auto()
    REMUX = auto()


@dataclass(frozen=True)
class Quality:
    name: str
    source: Source
    resolution: int
    modifier: Modifier = Modifier.NONE

    @property
    def always_rejected(self) -> bool:
        return self.modifier in (Modifier.RAWHD, Modifier.BRDISK)

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, order=True)
class Revision:
    """A later release of the same quality; ``real`` outranks ``version``."""

    real: int = 0
    version: int = 1
    is_repack: bool = field(default=False, compare=False)


def _q(name: str, source: Source, resolution: int, modifier: Modifier = Modifier.NONE) -> Quality:
    return Quality(name, source, resolution, modifier)


UNKNOWN = _q("Unknown", Source.UNKNOWN, 0)
WORKPRINT = _q("WORKPRINT", Source.WORKPRINT, 0)
CAM = _q("CAM", Source.CAM, 0)
TELESYNC = _q("TELESYNC", Source.TELESYNC, 0)
TELECINE = _q("TELECINE", Source.TELECINE, 0)
DVDSCR = _q("DVDSCR", Source.DVD, 480, Modifier.SCREENER)
REGIONAL = _q("REGIONAL", Source.DVD, 480, Modifier.REGIONAL)
SDTV = _q("SDTV", Source.TV, 480)
DVD = _q("DVD", Source.DVD, 480)
DVDR = _q("DVD-R", Source.DVD, 480, Modifier.REMUX)
HDTV_720P = _q("HDTV-720p", Source.TV, 720)
HDTV_1080P = _q("HDTV-1080p", Source.TV, 1080)
HDTV_2160P = _q("HDTV-2160p", Source.TV, 2160)
WEBDL_480P = _q("WEBDL-480p", Source.WEBDL, 480)
WEBDL_720P = _q("WEBDL-720p", Source.WEBDL, 720)
WEBDL_1080P = _q("WEBDL-1080p", Source.WEBDL, 1080)
WEBDL_2160P = _q("WEBDL-2160p", Source.WEBDL, 2160)
WEBRIP_480P = _q("WEBRip-480p", Source.WEBRIP, 480)
WEBRIP_720P = _q("WEBRip-720p", Source.WEBRIP, 720)
WEBRIP_1080P = _q("WEBRip-1080p", Source.WEBRIP, 1080)
WEBRIP_2160P = _q("WEBRip-2160p", Source.WEBRIP, 2160)
BLURAY_480P = _q("Bluray-480p", Source.BLURAY, 480)
BLURAY_576P = _q("Bluray-576p", Source.BLURAY, 576)
BLURAY_720P = _q("Bluray-720p", Source.BLURAY, 720)
BLURAY_1080P = _q("Bluray-1080p", Source.BLURAY, 1080)
BLURAY_2160P = _q("Bluray-2160p", Source.BLURAY, 2160)
REMUX_1080P = _q("Remux-1080p", Source.BLURAY, 1080, Modifier.REMUX)
REMUX_2160P = _q("Remux-2160p", Source.BLURAY, 2160, Modifier.REMUX)
BRDISK = _q("BR-DISK", Source.BLURAY, 1080, Modifier.BRDISK)
RAWHD = _q("Raw-HD", Source.TV, 1080, Modifier.RAWHD)

#: Filmed or copied in a cinema, or a cut from before the film was finished.
CINEMA_SOURCES = frozenset({Source.CAM, Source.TELESYNC, Source.TELECINE, Source.WORKPRINT})

Ladder = tuple[tuple[Quality, ...], ...]

# Sonarr's default weights.
TV_LADDER: Ladder = (
    (UNKNOWN,),
    (SDTV,),
    (WEBRIP_480P, WEBDL_480P),
    (DVD,),
    (BLURAY_480P,),
    (BLURAY_576P,),
    (HDTV_720P,),
    (HDTV_1080P,),
    (WEBRIP_720P, WEBDL_720P),
    (BLURAY_720P,),
    (WEBRIP_1080P, WEBDL_1080P),
    (BLURAY_1080P,),
    (REMUX_1080P,),
    (HDTV_2160P,),
    (WEBRIP_2160P, WEBDL_2160P),
    (BLURAY_2160P,),
    (REMUX_2160P,),
)

# Radarr's default weights, including the cam era.
MOVIE_LADDER: Ladder = (
    (UNKNOWN,),
    (WORKPRINT,),
    (CAM,),
    (TELESYNC,),
    (TELECINE,),
    (REGIONAL,),
    (DVDSCR,),
    (SDTV,),
    (DVD,),
    (DVDR,),
    (WEBRIP_480P, WEBDL_480P),
    (BLURAY_480P,),
    (BLURAY_576P,),
    (HDTV_720P,),
    (WEBRIP_720P, WEBDL_720P),
    (BLURAY_720P,),
    (HDTV_1080P,),
    (WEBRIP_1080P, WEBDL_1080P),
    (BLURAY_1080P,),
    (REMUX_1080P,),
    (HDTV_2160P,),
    (WEBRIP_2160P, WEBDL_2160P),
    (BLURAY_2160P,),
    (REMUX_2160P,),
)

_LADDERS: dict[str, Ladder] = {"tv": TV_LADDER, "movie": MOVIE_LADDER}


def ladder(kind: Kind) -> Ladder:
    return _LADDERS[kind]


def rank(kind: Kind, quality: Quality) -> int | None:
    """The tier of ``quality`` on the ladder for ``kind``, or None when it is on none."""
    for index, tier in enumerate(_LADDERS[kind]):
        if quality in tier:
            return index
    return None
