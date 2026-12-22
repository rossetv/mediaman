"""The copies of a title that Sonarr or Radarr, or the download engine, find with an audio
language: each release that would be taken, with the languages it names, best first. And the
copy to take in place of a Dolby Vision file that cannot play or be converted."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

from mediaman.domain.engine.api import Release
from mediaman.domain.tv.cast.tracks import LANGUAGES, normalise_language

COPIES_MAX = 12
_GUID_MAX = 2048
_TEXT_MAX = 120

# Servarr's names that are not a language's English name in ``LANGUAGES``.
_ALIASES = {"flemish": "nl", "spanish (latino)": "es", "portuguese (brazil)": "pt"}
_BY_NAME = {name.lower(): code for code, name in LANGUAGES.items()} | _ALIASES


@dataclass(frozen=True)
class Copy:
    guid: str
    indexer_id: int
    languages: tuple[str, ...]
    quality: str
    size_bytes: int | None
    age_days: int | None
    indexer: str
    score: int
    season_pack: bool


def language_code(name: object) -> str | None:
    """The ISO 639 code of a language as Sonarr or Radarr name it; None for "Unknown",
    "Original" and any it does not know."""
    if not isinstance(name, str):
        return None
    lowered = name.strip().lower()
    code = _BY_NAME.get(lowered) or _BY_NAME.get(re.sub(r"\s*\(.*\)$", "", lowered))
    return normalise_language(code)


def _languages(release: Mapping[str, Any]) -> tuple[str, ...]:
    named = release.get("languages")
    codes: list[str] = []
    for entry in named if isinstance(named, list) else []:
        code = language_code(entry.get("name") if isinstance(entry, dict) else None)
        if code and code not in codes:
            codes.append(code)
    return tuple(codes)


def _quality(release: Mapping[str, Any]) -> str:
    quality = release.get("quality")
    inner = quality.get("quality") if isinstance(quality, dict) else None
    name = inner.get("name") if isinstance(inner, dict) else None
    return name[:_TEXT_MAX] if isinstance(name, str) else ""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _copy(release: Mapping[str, Any]) -> Copy | None:
    """The release as a copy; None where the service would not download it, or its guid or
    indexer is not one to send back."""
    guid, indexer_id = release.get("guid"), _int(release.get("indexerId"))
    if (
        release.get("downloadAllowed") is False
        or not isinstance(guid, str)
        or not 0 < len(guid) <= _GUID_MAX
        or indexer_id is None
    ):
        return None
    indexer = release.get("indexer")
    score = release.get("customFormatScore")
    return Copy(
        guid=guid,
        indexer_id=indexer_id,
        languages=_languages(release),
        quality=_quality(release),
        size_bytes=_int(release.get("size")),
        age_days=_int(release.get("age")),
        indexer=indexer[:_TEXT_MAX] if isinstance(indexer, str) else "",
        score=score if isinstance(score, int) and not isinstance(score, bool) else 0,
        season_pack=release.get("fullSeason") is True,
    )


def copies_with(releases: Iterable[Mapping[str, Any]], language: str) -> list[Copy]:
    """The releases that name *language* among their audio, best first. One the service
    rejects is left out: it would not take its place, as an upgrade, once downloaded."""
    found: list[Copy] = []
    for release in releases:
        if release.get("rejected") is True or language not in _languages(release):
            continue
        copy = _copy(release)
        if copy is not None:
            found.append(copy)
    found.sort(key=lambda c: (-c.score, -len(c.languages), c.age_days or 0))
    return found[:COPIES_MAX]


_DOLBY_VISION_RE = re.compile(r"\b(?:DV|DoVi|Dolby[ ._-]?Vision)\b", re.IGNORECASE)
# A rejection for the file there now: the copy is taken in its place all the same.
_FOR_THE_FILE_THERE_RE = re.compile(r"existing file|cutoff|upgrade", re.IGNORECASE)


def _names_dolby_vision(release: Mapping[str, Any]) -> bool:
    formats = release.get("customFormats")
    names = [release.get("title"), _quality(release)] + [
        f.get("name") for f in (formats if isinstance(formats, list) else []) if isinstance(f, dict)
    ]
    return any(isinstance(n, str) and _DOLBY_VISION_RE.search(n) for n in names)


def _height(release: Mapping[str, Any]) -> int | None:
    quality = release.get("quality")
    inner = quality.get("quality") if isinstance(quality, dict) else None
    return _int(inner.get("resolution")) if isinstance(inner, dict) else None


def _takeable(release: Mapping[str, Any]) -> bool:
    if release.get("rejected") is not True:
        return True
    rejections = release.get("rejections")
    return (
        isinstance(rejections, list)
        and bool(rejections)
        and all(isinstance(r, str) and _FOR_THE_FILE_THERE_RE.search(r) for r in rejections)
    )


def in_place_of(
    releases: Iterable[Mapping[str, Any]], height: int | None, *, refuse_dolby_vision: bool
) -> Copy | None:
    """The release to download in place of a file *height* lines high that cannot play: the
    first in the service's own order at that height, else at 1080p; one that names Dolby Vision
    is passed over where *refuse_dolby_vision*."""
    wanted = [None] if height is None else list(dict.fromkeys([height, 1080]))
    found: dict[int | None, Copy] = {}
    for release in releases:
        at = None if height is None else _height(release)
        if at not in wanted or at in found:
            continue
        if (refuse_dolby_vision and _names_dolby_vision(release)) or not _takeable(release):
            continue
        copy = _copy(release)
        if copy is not None:
            found[at] = copy
    return next((found[h] for h in wanted if h in found), None)


# ── The engine's releases ──


def audio_languages(release: Release) -> tuple[str, ...]:
    """The audio languages the release names, as mediaman's codes; without the engine's
    "unknown" and "multi", which name none."""
    return tuple(code for code in release.languages if code in LANGUAGES)


def engine_copies_with(releases: Iterable[Release], language: str) -> list[Release]:
    """The releases that name *language* among their audio and that the engine takes in place
    of the file there, in the engine's own order, best first."""
    found = [
        r for r in releases if language in audio_languages(r) and r.takeable(replace_existing=True)
    ]
    return found[:COPIES_MAX]


@cache
def _heights() -> dict[str, int]:
    from mediaman.domain.engine.release import quality

    return {q.name: q.resolution for q in vars(quality).values() if isinstance(q, quality.Quality)}


def engine_in_place_of(
    releases: Iterable[Release], height: int | None, *, refuse_dolby_vision: bool
) -> list[Release]:
    """The releases to try in place of a file *height* lines high that cannot play, best
    first: those at that height in the engine's own order, then those at 1080p. One that has or
    names Dolby Vision is passed over where *refuse_dolby_vision*."""
    wanted = [None] if height is None else list(dict.fromkeys([height, 1080]))
    found: dict[int | None, list[Release]] = {h: [] for h in wanted}
    for release in releases:
        at = None if height is None else _heights().get(release.quality)
        if at not in found or not release.takeable(replace_existing=True):
            continue
        if refuse_dolby_vision and (
            release.dolby_vision or _DOLBY_VISION_RE.search(f"{release.name} {release.quality}")
        ):
            continue
        found[at].append(release)
    return [r for h in wanted for r in found[h]]
