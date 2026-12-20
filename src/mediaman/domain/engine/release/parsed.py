"""One call that reads everything a release name says: title, episodes or year, quality, languages."""

from __future__ import annotations

import re
from dataclasses import dataclass

from mediaman.domain.engine.release.entities import unescape_entities
from mediaman.domain.engine.release.language import parse_languages
from mediaman.domain.engine.release.parse_movie import ParsedMovie, parse_movie
from mediaman.domain.engine.release.parse_tv import MAX_NAME_LENGTH, ParsedSeries, parse_series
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


def _title_end(name: str, title: str) -> int:
    """Where the title ends in the raw name, or 0 when it cannot be found."""
    words = re.findall(r"[^\W_]+", title)
    if not words:
        return 0
    rx = re.compile(r"(?<![^\W_])" + r"[\W_]+".join(map(re.escape, words)) + r"(?![^\W_])", re.I)
    m = rx.search(name)
    return m.end() if m else 0


def parse_release(name: str, kind: Kind, series_type: str = "standard") -> ParsedRelease:
    # Over the cap the parsers refuse the name; decoding it first would only cost time.
    if len(name) <= MAX_NAME_LENGTH:
        name = unescape_entities(name)
    if kind == "anime":  # type: ignore[comparison-overlap]
        kind, series_type = "tv", "anime"
    quality = parse_quality(name, kind)
    series = parse_series(name, series_type) if kind == "tv" else None
    movie = None if kind == "tv" else parse_movie(name)
    parsed = series or movie
    title = parsed.title if parsed and not parsed.unparsed else ""
    common = {
        "name": name,
        "kind": kind,
        "quality": quality.quality,
        "revision": quality.revision,
        "hdr": quality.hdr,
        "dolby_vision": quality.dolby_vision,
        "languages": parse_languages(name, _title_end(name, title)),
    }
    return ParsedRelease(**common, series=series, movie=movie)  # type: ignore[arg-type]
