"""Series type of a title: how its releases are named and numbered."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from mediaman.domain.engine.metadata.types import SeriesInfo

SeriesType = Literal["standard", "anime"]


def library_type(library: Mapping[str, Any] | None) -> SeriesType:
    """The type the settings of a library give every show in it."""
    held = () if library is None else (library["kind"], library["series_type_default"])
    return "anime" if "anime" in held else "standard"


def series_type_of(info: SeriesInfo, library: Mapping[str, Any] | None) -> SeriesType:
    """The type of a show, the same however it comes to the library: anime where TMDB's own
    record says so, or where its *library* has all in it as anime."""
    return "anime" if info.anime else library_type(library)
