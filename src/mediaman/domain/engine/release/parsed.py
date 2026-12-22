"""One call that reads everything a release name says: title, episodes or year, quality, languages,
and what makes it something other than the picture asked for."""

from __future__ import annotations

import re
from dataclasses import dataclass

from mediaman.domain.engine.release.entities import unescape_entities
from mediaman.domain.engine.release.language import parse_languages, reads_as_title_word
from mediaman.domain.engine.release.parse_movie import ParsedMovie, parse_movie
from mediaman.domain.engine.release.parse_tv import MAX_NAME_LENGTH, ParsedSeries, parse_series
from mediaman.domain.engine.release.quality import Kind, Quality, Revision
from mediaman.domain.engine.release.quality_parse import parse_quality, picture_flags


def _tags(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", re.I)


_HARDCODED = _tags(r"hc|korsubs?|hard[-_. ]?(?:subs?|subbed|coded)")
_THREE_D = _tags(
    r"3d|bd3d|3dbd|hsbs|hou|(?:half|h)[-_. ]sbs|half[-_. ]?(?:sbs|ou)|(?:full|f)[-_. ]?sbs"
)
_SUBTITLE_PACK = _tags(r"sub(?:s|title)?[-_. ]?pack|subspack|sub(?:s|titles?)?[-_. ]?only")
_EXTRAS = _tags(
    r"trailers?|teaser|extras|featurettes?|bonus|behind[-_. ]the[-_. ]scenes|deleted[-_. ]scenes"
    r"|making[-_. ]of|special[-_. ]features"
)
# "Plus Extras", "Incl. Bonus Features" and "Extras Included" are the thing with its extras.
_BESIDE = re.compile(r"(?:\+|&|(?<![a-z])(?:incl(?:uding)?|with|plus|and|w))[-_. /]*$", re.I)
_INCLUDED = re.compile(r"[-_. ]*incl", re.I)
# Not "PT.5.1", which is Portuguese audio.
_PART_OF_SEASON = _tags(
    r"(?:part|vol(?:ume)?|cour|pt(?![-_. ]?\d\.\d(?!\d)))[-_. ]?(?:\d{1,2}|one|two|three|four|i{1,3}|iv)"
)
_NEXT_WORD = re.compile(r"[-_. ]+([a-z0-9]+)", re.I)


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
    #: Why it is not the picture asked for ("it is a 3D copy"), else None.
    unfit: str | None = None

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


def _after_title(name: str, title_end: int, group: str | None) -> str:
    """The tags after the title, without the release group: where a word is a tag, not a name."""
    tail = name[title_end:]
    if group and not (_EXTRAS.fullmatch(group) or _SUBTITLE_PACK.fullmatch(group)):
        tail = re.sub(rf"-{re.escape(group)}(?![a-z0-9]).*$", "", tail, flags=re.I)
    return tail


def _unfit(tail: str, series: ParsedSeries | None) -> str | None:
    episode = series is not None and not series.is_full_season
    if _SUBTITLE_PACK.search(tail):
        return "it is a subtitle pack"
    for pattern, why in ((_HARDCODED, "it has hardcoded subtitles"), (_THREE_D, "it is a 3D copy")):
        for tag in pattern.finditer(tail):
            # An episode may be called "3D Printing": a word follows, not a release tag.
            following = _NEXT_WORD.match(tail, tag.end())
            if not (episode and following and reads_as_title_word(following[1].lower())):
                return why
    if episode:
        return None
    # Only the first tag is asked: "Plus Bonus Features and Trailers" is one list.
    extra = _EXTRAS.search(tail)
    if extra and not (_BESIDE.search(tail, 0, extra.start()) or _INCLUDED.match(tail, extra.end())):
        return "it holds extras, not the film or the season"
    if series is not None and _PART_OF_SEASON.search(tail):
        return "it is only part of a season"
    return None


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
    title_end = _title_end(name, title)
    group = parsed.release_group if parsed else None
    tail = _after_title(name, title_end, group)
    hdr, dolby_vision = picture_flags(tail)
    common = {
        "name": name,
        "kind": kind,
        "quality": quality.quality,
        "revision": quality.revision,
        "hdr": hdr,
        "dolby_vision": dolby_vision,
        "languages": parse_languages(name, title_end),
        # With no title found there is no telling a tag from a word of it.
        "unfit": _unfit(tail, series) if title_end else None,
    }
    return ParsedRelease(**common, series=series, movie=movie)  # type: ignore[arg-type]
