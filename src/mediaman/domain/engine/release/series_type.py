"""Series type of a title: how its releases are named and numbered."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from mediaman.domain.library.metadata.anime_detect import JP_STUDIOS

SeriesType = Literal["standard", "anime"]
SERIES_TYPES: tuple[SeriesType, ...] = ("standard", "anime")


def resolve_series_type(title_override: str | None, library_default: str) -> SeriesType:
    """The per-title choice when set, else the library's default; anything unknown is standard."""
    for value in (title_override, library_default):
        if value in SERIES_TYPES:
            return value
    return "standard"


def suggest_series_type(
    *,
    library_kind: str,
    genres: Iterable[str] = (),
    original_language: str | None = None,
    studio: str | None = None,
) -> SeriesType:
    """The type to prefill for a new title; the person can change it per title.

    Same rule as ``anime_detect.is_anime`` (an Anime genre, or Animation plus a Japanese
    studio), also counting Animation plus Japanese as the original language. An anime
    library makes everything in it anime; a film library has no series type.
    """
    if library_kind in ("movie", "movies"):
        return "standard"
    if library_kind == "anime":
        return "anime"
    tags = {g.lower() for g in genres}
    if "anime" in tags:
        return "anime"
    if "animation" in tags and (
        (studio or "").lower() in JP_STUDIOS or (original_language or "").lower() == "ja"
    ):
        return "anime"
    return "standard"
