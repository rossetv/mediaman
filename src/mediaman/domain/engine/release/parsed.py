"""One call that reads everything a release name says: title, episodes or year, quality, languages."""

from __future__ import annotations

from dataclasses import dataclass

from mediaman.domain.engine.release.language import parse_languages
from mediaman.domain.engine.release.parse_movie import ParsedMovie, parse_movie
from mediaman.domain.engine.release.parse_tv import ParsedSeries, parse_series
from mediaman.domain.engine.release.quality import Kind, Quality, Revision
from mediaman.domain.engine.release.quality_parse import parse_quality


@dataclass(frozen=True)
class ParsedRelease:
    name: str
    kind: Kind
    quality: Quality
    revision: Revision
    hdr: bool
    dolby_vision: bool
    languages: list[str]
    #: Set for a TV release; the other is None.
    series: ParsedSeries | None = None
    movie: ParsedMovie | None = None

    @property
    def title(self) -> str:
        parsed = self.series or self.movie
        return parsed.title if parsed else ""

    @property
    def release_group(self) -> str | None:
        parsed = self.series or self.movie
        return (parsed.release_group or None) if parsed else None

    @property
    def unparsed(self) -> bool:
        parsed = self.series or self.movie
        return parsed is None or parsed.unparsed


def parse_release(name: str, kind: Kind, series_type: str = "standard") -> ParsedRelease:
    quality = parse_quality(name, kind)
    common = {
        "name": name,
        "kind": kind,
        "quality": quality.quality,
        "revision": quality.revision,
        "hdr": quality.hdr,
        "dolby_vision": quality.dolby_vision,
        "languages": parse_languages(name),
    }
    if kind == "tv":
        return ParsedRelease(**common, series=parse_series(name, series_type))  # type: ignore[arg-type]
    return ParsedRelease(**common, movie=parse_movie(name))  # type: ignore[arg-type]
