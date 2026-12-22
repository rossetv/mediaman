"""Whose a release or a file is, where shows share a name.

One rule for every way a release or a file gets to a show: a search, the feed, a person's pick, an
import and what a library holds already. It goes by proof, in this order: an id the indexer
sends, a year in the name, the episode's title in the name, and, once there is a video, how long
it runs. A name that proves nothing is still taken for the show it was looked for: old shows are
mostly posted with no year and no title.

A year after the episode's number is often the year it aired, so it speaks against a show only
when it fits neither the show's year nor its dates. A name that says two things at once says
nothing.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum, auto
from math import log

from mediaman.domain.engine.release.language import is_release_word, names_a_language
from mediaman.domain.engine.release.parse_tv import ParsedSeries, normalize_title
from mediaman.domain.engine.release.quality_parse import is_release_tag

#: A season and the number of an episode in it.
Place = tuple[int, int]

#: How long a video runs against the whole of what it is taken for, before that speaks against it.
_SHORT, _LONG = 0.65, 1.5
#: The same against the other show, before it fits that.
_FITS = (0.7, 1.2)
#: Shows whose episodes differ in length by less than this are not told apart by it.
_ALIKE = 1.3
#: An episode may be posted this long before the date a source gives for it.
_EARLY = timedelta(days=2)

_IN_BRACKETS = re.compile(r"\s*[(\[](?:(?:19|20)\d{2}|[A-Z]{2,3})[)\]]\s*$")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_WORD = re.compile(r"[^\W_]+")
_UNTITLED = re.compile(r"\s*tb[ad]\s*", re.I)
_LEFT_OUT = frozenset({"a", "an", "the", "and", "of", "or"})
#: Titles that many shows give an episode, which say nothing of whose it is.
_COMMON_TITLE = re.compile(
    r"(?:pilot|(?:season |series |grand |semi )?(?:finale?|premiere)|reunion|tb[ad]"
    r"|(?:(?:episode|chapter|part|week|day) )?"
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|[ivx]+))"
)


@dataclass(frozen=True)
class Told:
    """What a source tells of one episode."""

    title: str | None = None
    #: The day it aired, as an ISO 8601 date or time.
    aired: str | None = None
    minutes: int | None = None


@dataclass(frozen=True)
class Show:
    title: str
    year: int | None = None
    #: What an episode runs whose own length is not known.
    minutes: int | None = None
    episodes: Mapping[Place, Told] = field(default_factory=dict)
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    #: The engine's row; None for a show that is not in the library.
    series_id: int | None = None

    @property
    def label(self) -> str:
        """Its name with its year, as a person is told of it."""
        name = plain_name(self.title)
        return f"{name} ({self.year})" if self.year else name

    def runs(self, places: Collection[Place]) -> int | None:
        """The minutes the episodes at *places* run together; None when one's are not known. A
        special runs any length, so the show's says nothing of it."""
        each = [
            self.episodes.get(place, Told()).minutes or (self.minutes if place[0] else None)
            for place in places
        ]
        return sum(m for m in each if m) if each and all(each) else None

    def _years(self, seasons: Collection[int]) -> set[int]:
        dates = (told.aired for (season, _), told in self.episodes.items() if season in seasons)
        return {int(d[:4]) for d in dates if d and _YEAR.match(d)}

    def _may_have(
        self, places: Collection[Place], seasons: Collection[int], posted: date | None
    ) -> bool:
        """Whether a release posted then may be of its episodes there. All it is known to lack, or
        that had yet to air, cannot be."""
        if not self.episodes:
            return True
        found = [
            told
            for place, told in self.episodes.items()
            if (place in places if places else place[0] in seasons)
        ]
        return any(not posted or not (at := _day(t.aired)) or posted >= at - _EARLY for t in found)


class Says(Enum):
    OURS = auto()
    #: Another show of the same name.
    OTHER = auto()
    #: Its year fits nothing of the show, nor of another known by its name.
    WRONG_YEAR = auto()
    #: It may be of the show, or of another of the same name.
    NOTHING = auto()


@dataclass(frozen=True)
class Whose:
    says: Says = Says.OURS
    #: The other show, for OTHER; for NOTHING the first it may be of.
    other: Show | None = None


def plain_name(title: str) -> str:
    """*title* without a year or a country in brackets at its end."""
    return _IN_BRACKETS.sub("", title) or title


def name_of(title: str) -> str:
    """The form in which two shows' names are the same."""
    return normalize_title(plain_name(title))


#: Who a year or a title in a name may be of: this show, the namesake at that place less one, or
#: no show known by the name.
_OURS, _NO_ONE = 0, -1


def whose_name(
    parsed: ParsedSeries,
    ours: Show,
    places: Collection[Place],
    namesakes: Sequence[Show],
    *,
    posted: str | None = None,
) -> Whose:
    """Whose a release or file of that name is: of *ours*, where it holds *places*, or of one of
    *namesakes*. *posted* is when it was posted, an ISO 8601 time."""
    words = _words(parsed.after)
    if not namesakes and not parsed.year and not any(_YEAR.fullmatch(w) for w, _ in words):
        return Whose()
    single, day = not parsed.is_full_season, _day(posted)
    seasons = set(parsed.seasons) | {season for season, _ in places}
    # A namesake is numbered as the name says, this show as its episodes were found.
    numbered = {(s, n) for s in parsed.seasons for n in parsed.episodes} or set(places)
    here = [n for n in namesakes if n._may_have(numbered if single else (), seasons, day)]
    shows = [ours, *here]
    titles = [
        [show.episodes.get(p, Told()).title for p in sorted(held)] if single else []
        for show, held in zip(shows, [places, *([numbered] * len(here))], strict=True)
    ]
    by_title, end, start = _by_title(words, titles)
    year, sure = _year(words, end, start, [t for them in titles for t in them], day)
    if parsed.year:
        # The number a show's own name ends on is no year ("Example Show 2099").
        in_name = normalize_title(f"{parsed.title} {parsed.year}") == normalize_title(ours.title)
        year, sure = (0 if in_name and parsed.year != ours.year else parsed.year), True
    by_year = _by_year(year, sure, shows, seasons, titles[_OURS]) if year else set()

    said = by_title & by_year
    # A disc of a show may carry the year it came out; any other two that differ are a doubt.
    if not said and (not by_title or by_year <= {_NO_ONE}):
        said = by_title or by_year
    if said == {_NO_ONE}:
        return Whose(Says.WRONG_YEAR)
    if said and _OURS not in said:
        return Whose(Says.OTHER, shows[min(said)])
    if said == {_OURS} or not here:
        return Whose()
    return Whose(Says.NOTHING, here[0])


def _by_title(
    words: Sequence[tuple[str, str]], titles: Sequence[Sequence[str | None]]
) -> tuple[set[int], int, int]:
    """Which shows have an episode there titled as the name says, none for a title many shows give
    one, where that title ends in it, and where the tags before it do."""
    tags = 0
    while tags < len(words) and not _YEAR.fullmatch(words[tags][0]) and _tag(words[tags]):
        tags += 1
    # A title may itself start with what reads as a tag.
    for start in range(tags + 1):
        ends = [_titled(words, start, them) for them in titles]
        if end := max(ends):
            common = _common(" ".join(raw for raw, _ in words[start:end]))
            return set() if common else {i for i, at in enumerate(ends) if at == end}, end, tags
    return ({_OURS} if _mostly(words, titles[_OURS]) else set()), 0, tags


def _year(
    words: Sequence[tuple[str, str]],
    title_end: int,
    tags_end: int,
    titles: Sequence[str | None],
    posted: date | None,
) -> tuple[int, bool]:
    """The year in *words* before the quality, 0 for none, and whether it is sure to be one: with
    words nobody knows around it, it may belong to an episode's title."""
    for at in range(title_end, len(words)):
        word = words[at][0]
        if _YEAR.fullmatch(word) and not (posted and int(word) > posted.year + 1):
            ends = at + 1 == len(words) or _tag(words[at + 1]) or _titled(words, at + 1, titles)
            return int(word), at in (title_end, tags_end) and bool(ends)
        if is_release_tag(word):
            break
    return 0, False


def _by_year(
    year: int,
    sure: bool,
    shows: Sequence[Show],
    seasons: Collection[int],
    titles: Sequence[str | None],
) -> set[int]:
    """Which of *shows*, this one first, *year* may be of: it is their own or one their season
    aired in, give or take one. Empty where that says nothing."""

    def off(show: Show) -> int:
        years = show._years(seasons) | ({show.year} if show.year else set())
        return min((abs(year - y) for y in years), default=2)

    mine, *others = map(off, shows)
    nearest = min(others, default=2)
    if mine < 2:
        close = {who for who, far in enumerate(others, 1) if far <= mine}
        return {_OURS, *close} if sure or (mine == 0 and not close) else set()
    if nearest < 2:
        # Beside words nobody knows, only the very year is no chance, and only where this
        # episode has a title those words are not.
        close = {who for who, far in enumerate(others, 1) if far == nearest}
        return close if sure or (nearest == 0 and not any(map(_common, titles))) else set()
    # With no date or title to go by, it may be the year this aired, or this episode's title.
    known = shows[_OURS]._years(seasons) and all(t and not _UNTITLED.fullmatch(t) for t in titles)
    return {_NO_ONE} if sure and known else set()


def runs_as(seconds: float | None, ours: Show, places: Collection[Place], other: Show,
            theirs: Collection[Place] = ()) -> Says:  # fmt: skip
    """Whose a video is by how long it runs: OTHER for one far longer or shorter than what it is
    taken for that runs as the other show's episode does, OURS the other way round, and NOTHING
    where a length is not known or the two shows run alike."""
    expected, rival = ours.runs(places), other.runs(theirs or places)
    if not seconds or not expected or not rival:
        return Says.NOTHING
    minutes = seconds / 60
    fits_ours = _SHORT <= minutes / expected <= _LONG
    fits_other = _FITS[0] <= minutes / rival <= _FITS[1]
    if fits_ours == fits_other or alike(ours, places, other, theirs):
        return Says.NOTHING
    nearer_ours = abs(log(minutes / expected)) < abs(log(minutes / rival))
    if fits_ours:
        return Says.OURS if nearer_ours else Says.NOTHING
    return Says.NOTHING if nearer_ours else Says.OTHER


def alike(
    ours: Show, places: Collection[Place], other: Show, theirs: Collection[Place] = ()
) -> bool:
    """Whether no video's length would tell the two shows' episodes apart."""
    expected, rival = ours.runs(places), other.runs(theirs or places)
    if not expected or not rival:
        return True
    return max(expected, rival) < _ALIKE * min(expected, rival)


# --- Words of a name -------------------------------------------------------


def _folded(text: str) -> str:
    plain = unicodedata.normalize("NFKD", re.sub(r"['’`]", "", text))
    return "".join(c for c in plain if not unicodedata.combining(c)).lower()


def _words(text: str) -> list[tuple[str, str]]:
    """The words of *text* that count, each as it stands and folded."""
    text = re.sub(r"['’`]", "", text)
    return [(w, f) for w in _WORD.findall(text) if (f := _folded(w)) not in _LEFT_OUT]


def _tag(word: tuple[str, str]) -> bool:
    raw, folded = word
    return is_release_tag(raw) or is_release_word(folded) or names_a_language(folded)


def _titled(words: Sequence[tuple[str, str]], start: int, titles: Iterable[str | None]) -> int:
    """Where the longest of *titles* ends that stands whole at *start* of *words*, with a year, a
    tag or nothing after it; 0 for none."""
    keys = {"".join(f for _, f in _words(title)) for title in titles if title} - {""}
    best, so_far = 0, ""
    longest = max(map(len, keys), default=0)
    for at in range(start, len(words)):
        so_far += words[at][1]
        if len(so_far) > longest:
            break
        after = words[at + 1] if at + 1 < len(words) else None
        if so_far in keys and (after is None or _YEAR.fullmatch(after[0]) or _tag(after)):
            best = at + 1
    return best


def _mostly(words: Sequence[tuple[str, str]], titles: Iterable[str | None]) -> bool:
    """Whether every word of one of *titles*, of two at least, stands before the first tag, which
    is how a title comes that numbers its part elsewhere."""

    def named() -> Iterator[str]:
        for raw, folded in words:
            if is_release_tag(raw):
                return
            yield folded

    there = set(named())
    wanted = ({f for _, f in _words(t) if not f.isdigit()} for t in titles if t)
    return any(len(w) > 1 and w <= there for w in wanted)


def _common(title: str | None) -> bool:
    words = _words(title or "")
    return (
        not words
        or all(map(_tag, words))
        or _COMMON_TITLE.fullmatch(" ".join(f for _, f in words)) is not None
    )


def _day(when: str | None) -> date | None:
    try:
        return date.fromisoformat(when[:10]) if when else None
    except ValueError:
        return None
