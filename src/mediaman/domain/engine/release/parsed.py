"""One call that reads everything a release name says: title, episodes or year, quality, languages,
and what makes it something other than the picture asked for."""

from __future__ import annotations

import re
from dataclasses import dataclass

from mediaman.domain.engine.release.entities import unescape_entities
from mediaman.domain.engine.release.language import (
    names_a_language,
    parse_languages,
    reads_as_title_word,
)
from mediaman.domain.engine.release.parse_movie import ParsedMovie, parse_movie
from mediaman.domain.engine.release.parse_tv import (
    BESIDE,
    MAX_NAME_LENGTH,
    ParsedSeries,
    parse_series,
)
from mediaman.domain.engine.release.quality import Kind, Quality, Revision
from mediaman.domain.engine.release.quality_parse import parse_quality, picture_flags


def _tags(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", re.I)


_HARDCODED = _tags(r"hc|korsubs?|hard[-_. ]?(?:subs?|subbed|coded)")
_THREE_D = _tags(
    r"3d|bd3d|3dbd|hsbs|hou|(?:half|h)[-_. ]sbs|half[-_. ]?(?:sbs|ou)|(?:full|f)[-_. ]?(?:sbs|ou)"
)
_SUBTITLE_PACK = _tags(r"sub(?:s|title)?[-_. ]?pack|subspack")
# A pack too, unless it says which subtitles a release carries ("Forced.Subs.Only", "[Sub Only]").
_SUBS_ONLY = _tags(r"sub(?:s|titles?)?[-_. ]?only")
_EXTRAS = _tags(
    r"trailers?|teaser|extras?|featurettes?|bonus(?:[-_. ]dis[ck])?|bloopers?|gag[-_. ]reels?"
    r"|interviews?|behind[-_. ]the[-_. ]scenes|deleted[-_. ]scenes|making[-_. ]of"
    r"|special[-_. ]features"
)
# A release that says these is nothing else, wherever it says them.
_ONLY_THAT = re.compile(r"trailers?|teaser|bonus[-_. ]dis[ck]", re.I)
# Once these have described the film or season, extras named after them come with it.
_DESCRIBED = _tags(
    r"\d{3,4}[pi]|4k|uhd|blu-?ray|web(?:-?dl|-?rip)?|hdtv|bdrip|brrip|dvdrip|remux|[xh]\.?26[45]"
    r"|hevc|avc|dts(?:-?hd)?|ddp?(?:\d\.\d)?|aac(?:\d\.\d)?|ac3|truehd|atmos|flac|edition"
)
_WORD_BEFORE = re.compile(r"([a-z0-9]+)[-_. ]+$", re.I)
_INCLUDED = re.compile(r"[-_. ]*incl", re.I)
# Not "PT.5.1", which is Portuguese audio.
_PART_OF_SEASON = _tags(
    r"(?:part|vol(?:ume)?|cour|pt(?![-_. ]?\d\.\d(?!\d)))[-_. ]?(?:\d{1,2}|one|two|three|four|i{1,3}|iv)"
    r"|s\d{1,2}[-_. ]p\d"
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


def _is_subtitle_pack(tail: str) -> bool:
    if _SUBTITLE_PACK.search(tail):
        return True
    for tag in _SUBS_ONLY.finditer(tail):
        before = _WORD_BEFORE.search(tail, 0, tag.start())
        word = before[1].lower() if before else ""
        bracketed = tail[: tag.start()].endswith(("[", "("))
        if not (bracketed or word == "forced" or names_a_language(word)):
            return True
    return False


def _in_episode_title(tail: str, tag: re.Match[str], *, may_end_one: bool) -> bool:
    """Whether a tag is a word of the episode's title: one goes on after it ("3D Printing"),
    or, for a word titles end on, leads up to it ("Life in 3D")."""
    following = _NEXT_WORD.match(tail, tag.end())
    if following and reads_as_title_word(following[1].lower()):
        return True
    before = _WORD_BEFORE.search(tail, 0, tag.start())
    return may_end_one and before is not None and reads_as_title_word(before[1].lower())


def _is_extras(tail: str) -> bool:
    # Only the first tag is asked: "Plus Bonus Features and Trailers" is one list.
    extra = _EXTRAS.search(tail)
    if not extra or BESIDE.search(tail, 0, extra.start()) or _INCLUDED.match(tail, extra.end()):
        return False
    return bool(_ONLY_THAT.fullmatch(extra[0])) or not _DESCRIBED.search(tail, 0, extra.start())


def _unfit(tail: str, series: ParsedSeries | None) -> str | None:
    episode = series is not None and not series.is_full_season
    if _is_subtitle_pack(tail):
        return "it is a subtitle pack"
    for pattern, why, may_end_one in (
        (_HARDCODED, "it has hardcoded subtitles", False),
        (_THREE_D, "it is a 3D copy", True),
    ):
        for tag in pattern.finditer(tail):
            if not (episode and _in_episode_title(tail, tag, may_end_one=may_end_one)):
                return why
    if episode:
        return None
    if _is_extras(tail):
        return "it holds extras, not the film or the season"
    if series is not None and _PART_OF_SEASON.search(tail):
        return "it is only part of a season"
    return None


def unfit_after(release: ParsedRelease, title: str) -> str | None:
    """Why *release* is not the picture asked for, judged by what follows *title* in its name."""
    end = _title_end(release.name, title)
    if not end:
        return None
    return _unfit(_after_title(release.name, end, release.release_group), release.series)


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
