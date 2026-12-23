"""Whose a release or a file is, where shows share a name.

One rule for every way a release or a file gets to a show: a search, the feed, a person's pick, an
import and what a library holds already. It goes by proof, in this order: an id the indexer
sends, a year in the name, the episode's title in the name, and, once there is a video, how long
it runs. A name that proves nothing is still taken for the show it was looked for: old shows are
mostly posted with no year and no title.

The title of the very episode in the name is the surest: where one show of the name alone calls it
so, it goes before a length (``Whose.titled``). Many titles say too little for that
(``_is_telling``). Where the guide of the show it speaks against has none for the episode, it is a
sign alone (``Whose.sign``), and with other words after it less (``Whose.loose``). One this show
gives another of its episodes may be that one, numbered otherwise. Signs that contradict each other,
as a title and a year of two shows, prove nothing (``Whose.torn``).

A year after the episode's number is often the year it aired, or the year a disc of it came out, so
only one that fits another show of the name speaks for that show; one that fits none makes the name
doubtful, no more. A name that says two things at once says nothing. A name alone refuses a release,
which costs a search; no file is given up for one (``runs_as``).

Two titles share a name where one is known by it and the other is too, by an alias of either as by
its own title, so what counts is the name a release goes by (``going_by``). Two films of one name
and year are told apart by an id and their length alone.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum, auto
from functools import cached_property
from typing import NamedTuple

from mediaman.domain.engine.release.language import is_release_word, names_a_language
from mediaman.domain.engine.release.parse_movie import LATIN_SPELT, normalise_title
from mediaman.domain.engine.release.parse_tv import ParsedSeries, normalize_title
from mediaman.domain.engine.release.parsed import after_show, extra_beside, is_only_extra
from mediaman.domain.engine.release.quality_parse import is_release_tag

#: A season and the number of an episode in it.
Place = tuple[int, int]

#: How long a video runs against the whole of what it is taken for, before that speaks against it.
_SHORT, _LONG = 0.65, 1.5
#: The same against the other show, before it fits that.
_FITS = (0.8, 1.2)
#: How many times an episode's length a file runs that holds it and the next.
_TWICE = (1.8, 2.2)
#: How far the length of a film's video is from the film's, as a share of it, to be that film, and
#: not to be another: one sped up for television runs 4% shorter.
_FILM, _FILM_APART = 0.03, 0.05
#: An episode may be posted this long before the date a source gives for it.
_EARLY = timedelta(days=2)

_IN_BRACKETS = re.compile(r"\s*[(\[](?:(?:19|20)\d{2}|[A-Z]{2,3})[)\]]\s*$")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_ACRONYM = re.compile(r"\b(?:[^\W\d_]\.){2,}(?:[^\W\d_]\b)?")
_WORD = re.compile(r"[^\W_]+")
#: Letters parted only by asterisks or dots, which posts may write as one word.
_PARTED = re.compile(r"(?<![^\W_])(?:[^\W\d_][*.])+[^\W\d_](?![^\W_])")
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"})
#: The number of its part at the end of an episode's title.
_PART = re.compile(
    r"[\s,:-]*(?:\((?:\d+|[ivx]+)\)|\b(?:part|pt)\.?\s*(?:\d+|[ivx]+|one|two))\s*$", re.I
)
#: A name that ends in the release group alone after its numbers.
_GROUP_ONLY = re.compile(r"\s*-[^\W_]+\s*")
_LEFT_OUT = frozenset({"a", "an", "the", "and", "of", "or"})
#: What may stand with "special" before a special's own title.
_SPECIAL_WORDS = frozenset(
    {"special", "christmas", "xmas", "holiday", "halloween", "easter", "new", "years", "eve"}
)
#: Titles that many shows give an episode, which say nothing of whose it is.
_COMMON_TITLE = re.compile(
    r"(?:(?:(?:season|series)(?: \d+)?|grand|semi|quarter|mid|live|christmas|holiday|halloween|easter"
    r"|new years?(?: eve)?|summer|winter|reunion) )*"
    r"(?:pilot|finale?s?|semi ?finals?|quarter ?finals?|premiere|reunion|specials?|auditions?|christmas"
    r"|tell all|behind scenes|highlights?|recap|results?|tb[ad]|(?:episode|chapter|part|week|day)(?= ))?"
    r"(?: ?(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|[ivx]+))?"
)
#: What an episode is called.
_EPISODE = frozenset(
    {"part", "pt", "серия", "эпизод", "επεισοδιο", "第", "話", "话", "集", "回", "화", "회"}
    | {"episode", "episodio", "episodi", "epizoda", "epizod", "episod", "ep", "folge", "aflevering"}
    | {"capitulo", "chapitre", "avsnitt", "afsnit", "bolum", "odcinek", "jakso", "dil"}
)
#: What dates and other numbers are written with.
_DATED = _EPISODE | frozenset(
    {"january", "february", "march", "april", "may", "june", "july", "august", "september"}
    | {"october", "november", "december", "season", "series", "week", "day", "part", "chapter"}
)
_WEEKDAYS = frozenset(
    {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
)
#: The number of a part, however it is written: "Part 2", "Pt. II" and "(2)" are one.
_PART_NUMBER = re.compile(
    r"(?:\b(?:part|pt)\b[\s.:-]*(\d{1,2}|[ivx]+|one|two|three|four)\b|\((\d{1,2}|[ivx]+)\))", re.I
)


@dataclass(frozen=True)
class Told:
    """What a source tells of one episode."""

    title: str | None = None
    #: The day it aired, as an ISO 8601 date or time.
    aired: str | None = None
    minutes: int | None = None
    #: Whether that is the very day where it was shown, and not one that may be a day off.
    sure: bool = True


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
    #: What else it is known by.
    names: tuple[str, ...] = ()
    #: A film, which *minutes* is the length of, and which has no episodes.
    film: bool = False
    #: No episode is still to be listed.
    ended: bool = False

    @property
    def label(self) -> str:
        """Its name with its year, as a person is told of it, and a film's length, which may be
        all that tells it from another of its name and year."""
        name = plain_name(self.title)
        told = [str(self.year)] if self.year else []
        if self.film and self.minutes:
            told.append(f"{self.minutes} minutes")
        return f"{name} ({', '.join(told)})" if told else name

    @cached_property
    def _called(self) -> frozenset[str]:
        names = (self.title, *self.names)
        return frozenset().union(*(forms_of(n, self.year, film=self.film) for n in names))

    def _fold(self, name: str) -> str:
        return film_name_of(name) if self.film else name_of(name)

    def goes_by(self, names: Iterable[str]) -> bool:
        """Whether it is known by one of *names*."""
        return not self._called.isdisjoint(map(self._fold, names))

    def near(self, year: int, seasons: Collection[int] = ()) -> bool:
        """Whether *year* is its own or one its episodes of *seasons* aired in, give or take one."""
        own = self._years(seasons) | ({self.year} if self.year else set())
        return not own or min(abs(year - y) for y in own) < 2

    def runs(self, places: Collection[Place]) -> int | None:
        """The minutes the episodes at *places*, or the film, run together; None when one's are not
        known. A special runs any length, so the show's says nothing of it."""
        if self.film:
            return self.minutes
        each = [
            self.episodes.get(place, Told()).minutes or (self.minutes if place[0] else None)
            for place in places
        ]
        return sum(m for m in each if m) if each and all(each) else None

    def _keys(self, places: Iterable[Place]) -> frozenset[str]:
        """The titles of the episodes at *places*, as ``_titled`` looks for them."""
        return frozenset().union(
            *(_title_keys(self.episodes[p].title) for p in places if p in self.episodes)
        )

    def _long_keys(self, places: Iterable[Place]) -> frozenset[str]:
        """Those of ``_keys`` that are long enough to be known with other words after them."""
        titles = (self.episodes[p].title for p in places if p in self.episodes)
        return frozenset().union(*(_title_keys(t) for t in titles if _is_long(t)))

    @cached_property
    def _all_keys(self) -> frozenset[str]:
        return self._keys(self.episodes)

    @cached_property
    def _all_long_keys(self) -> frozenset[str]:
        return self._long_keys(self.episodes)

    @cached_property
    def _real_titles(self) -> dict[Place, set[str]]:
        """The titles, as ``_titled`` compares them, that say anything of an episode."""
        return {
            place: _title_keys(told.title)
            for place, told in self.episodes.items()
            if not _common(told.title) and not _is_stand_in(told.title)
        }

    def _is_whole(self, said: str, places: Iterable[Place]) -> bool:
        """Whether *said*, as ``_titled`` compares titles, is all of the title of one at *places*."""
        titles = (self.episodes[p].title or "" for p in places if p in self.episodes)
        return any(said == "".join(folded for _, folded in _words(t)) for t in titles)

    def names_a_language(self, places: Iterable[Place]) -> bool:
        """Whether the title of one of its episodes at *places* has the word of a language in it."""
        titles = (self.episodes[p].title for p in places if p in self.episodes)
        return any(names_a_language(f) for title in titles for _, f in _words(title or ""))

    def _lacks_title(self, places: Iterable[Place]) -> bool:
        """Whether it is not known what it calls one of its episodes at *places*."""
        return any(_is_stand_in(self.episodes[p].title) for p in places if p in self.episodes)

    @cached_property
    def _keys_of_each(self) -> dict[Place, tuple[frozenset[str], frozenset[str]]]:
        return {place: (self._keys([place]), self._long_keys([place])) for place in self.episodes}

    def _years(self, seasons: Collection[int]) -> set[int]:
        dates = (told.aired for (season, _), told in self.episodes.items() if season in seasons)
        return {int(d[:4]) for d in dates if d and _YEAR.match(d)}

    def on_day(self, day: date) -> set[Place]:
        """Its episodes that aired that day, or a day off it: many are posted under the next."""
        aired = {place: _day(told.aired) for place, told in self.episodes.items()}
        return {place for place, at in aired.items() if at and abs((at - day).days) <= 1}

    def night(self, day: date) -> frozenset[Place]:
        """The one of ``on_day`` that aired nearest that day."""
        aired = {p: at for p in self.on_day(day) if (at := _day(self.episodes[p].aired))}
        nearest = min(aired, key=lambda p: (abs((aired[p] - day).days), p), default=None)
        return frozenset() if nearest is None else frozenset({nearest})

    def never_has(self, places: Collection[Place]) -> bool:
        """Whether it surely has no episode at any of *places*: those listed so far may be some of
        a season still going on, and nothing is said of a show with none."""
        if not self.episodes or any(place in self.episodes for place in places):
            return False
        last = max(season for season, _ in self.episodes)
        return self.ended or all(0 < season < last for season, _ in places)

    def may_have(
        self,
        places: Collection[Place],
        seasons: Collection[int] = (),
        posted: date | None = None,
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
    #: It may be of the show, or of another of the same name.
    NOTHING = auto()
    #: The same, and its year fits none of them: a disc's, or a show nobody knows of.
    WRONG_YEAR = auto()


@dataclass(frozen=True)
class Whose:
    says: Says = Says.OURS
    #: The other show, for OTHER. Where nothing is proved, the one whose episode there has the title
    #: the name gives, which this show gives another of its own.
    other: Show | None = None
    #: The other shows it may be of, where nothing is proved.
    among: tuple[Show, ...] = ()
    #: The name has the title of that very episode of this one show, or of the *other*, alone.
    titled: bool = False
    #: The same title, though a guide it speaks against may only lack its own: a person says before
    #: anything is done for it. Where it is this show's, *among* are those whose guides lack theirs.
    sign: bool = False
    #: A sign by a title that many shows use: it counts beside others alone.
    common: bool = False
    #: It starts with a title of the *other*, and other words follow: how long it runs goes first.
    loose: bool = False
    #: The other show that some of what is said is for, where the rest is against it. With *titled*
    #: no length settles it.
    torn: Show | None = None


def plain_name(title: str) -> str:
    """*title* without a year or a country in brackets at its end."""
    return _IN_BRACKETS.sub("", title) or title


def dated_name(title: str, year: int | None) -> str:
    """*title* with its *year*, which tells it from another of its name, unless it ends in it."""
    return f"{title} ({year})" if year and not title.endswith(f"({year})") else title


def bare_name(name: str, year: int | None) -> str:
    """*name* without the country and the title's own *year* it may end in. Another year at its
    end is a word of it."""
    if name[-1:].isalpha():
        return name  # as most are, and a library has thousands
    bare = plain_name(name)
    return plain_name(re.sub(rf"\W+{year}\W*$", "", bare)) if year else bare


def name_of(title: str) -> str:
    """The form in which two shows' names are the same."""
    return normalize_title(plain_name(title))


def film_name_of(title: str) -> str:
    """The same for films."""
    return normalise_title(plain_name(title))


def as_posted(name: str, language: str | None, *, dotted: bool = True) -> str:
    """*name* with its parted letters as one word, those parted by dots alone only if *dotted*,
    and, of a title in German, its umlauts written out, as German posts write them."""
    name = unicodedata.normalize("NFC", name)
    if language == "de":
        name = name.translate(_UMLAUTS)
    return _PARTED.sub(
        lambda run: re.sub(r"[*.]", "", run[0]) if dotted or "*" in run[0] else run[0], name
    )


def forms_of(name: str, year: int | None, *, film: bool = False) -> frozenset[str]:
    """The forms a title of that *year* is known in by *name*: whole, country and all, and without
    the country and the year."""
    whole, fold = (normalise_title, film_name_of) if film else (normalize_title, name_of)
    return frozenset({whole(name), fold(name), fold(bare_name(name, year))}) - {""}


def going_by(names: Collection[str], ours: Show, others: Iterable[Show]) -> tuple[Show, ...]:
    """Those of *others* that a release named one of *names* may be of. Only a name *ours* is known
    by and another is not says that it is not the other's."""
    known = ours.goes_by(names)
    return tuple(o for o in others if not known or o.goes_by(names))


def goes_by_own_name(title: str, ours: Show, other: Show) -> bool:
    """Whether *title* is the show's own, and not the *other*'s, which only goes by it as well."""
    own = forms_of(ours.title, ours.year)
    return name_of(title) in own and own.isdisjoint(forms_of(other.title, other.year))


def places_in(
    other: Show, names: Iterable[ParsedSeries], places: Collection[Place]
) -> Collection[Place]:
    """Where *other* has what the first of *names* that says so gives, by its numbers or by the day
    it aired; at *places*, where this show has it, when none does."""
    for parsed in names:
        if numbered := {(s, n) for s in parsed.seasons for n in parsed.episodes}:
            return numbered
        if parsed.air_date and other.episodes:
            return other.night(parsed.air_date)
    return places


def titled(text: str, titles: Sequence[str | None]) -> int | None:
    """Which of *titles* the words *text*, after an episode's numbers, give; None where none or
    several do, as where the words name an extra of it."""
    keys = [
        set() if not t or is_only_extra(t) or extra_beside(text, t) else _title_keys(t)
        for t in titles
    ]
    found = _by_title(_words(text), keys)
    return next(iter(found.who)) if len(found.who) == 1 else None


def named_by_title(
    name: str, shows: Iterable[str], titles: Sequence[tuple[str | None, int | None]]
) -> tuple[str, int] | None:
    """For a *name* with no number: the show's name as it has it, and which of *titles*, each with
    the year it aired, it gives after that. Before the title only years and the words for a special
    may stand, a year said must be that one, and a title many shows give needs it said. A title of
    one word is too little to go by."""
    words = _words(name)
    keys = [
        set() if _is_stand_in(t) or len(_words(t or "")) < 2 else _title_keys(t) for t, _ in titles
    ]
    for show in shows:
        lead = [f for _, f in _words(show)]
        if not lead or [f for _, f in words[: len(lead)]] != lead:
            continue
        # Those that tell an episode, then those that many shows give.
        found: tuple[set[int], set[int]] = (set(), set())
        for start in range(len(lead), len(words)):
            between = [f for _, f in words[len(lead) : start]]
            years = {int(f) for f in between if _YEAR.fullmatch(f)}
            other = [f for f in between if not _YEAR.fullmatch(f)]
            if other and ("special" not in other or not _SPECIAL_WORDS.issuperset(other)):
                continue
            for at, known in enumerate(keys):
                if not (end := _titled(words, start, known)):
                    continue
                after = words[end][1] if end < len(words) else ""
                said = years | ({int(after)} if _YEAR.fullmatch(after) else set())
                common = _common(" ".join(raw for raw, _ in words[start:end]))
                if titles[at][1] in said if said else not common:
                    found[common].add(at)
        posted = " ".join(raw for raw, _ in words[: len(lead)])
        rest = after_show(name, posted)
        if len(which := found[0] or found[1]) == 1 and not extra_beside(
            rest, titles[min(which)][0] or ""
        ):
            return posted, min(which)
    return None


def places_titled(parsed: ParsedSeries, show: Show, *, loose: bool = False) -> frozenset[Place]:
    """The episodes of *show* that have the title the name gives, or *loose* a long one with other
    words after it; none for a title many shows give one."""
    places, each = list(show._keys_of_each), show._keys_of_each.values()
    long = [long for _, long in each] if loose else []
    found = _by_title(_words(parsed.after), [keys for keys, _ in each], long)
    return frozenset(places[i] for i in found.who)


def partly_titled(
    parsed: ParsedSeries, ours: Show, places: Collection[Place], others: Iterable[Show]
) -> Show | None:
    """The one of *others* whose title for the very episode the name has much of, where this show's
    guide has none for what it holds at *places*: "Nine Cooks Compete Part 1" of "Nine Cooks
    Compete". The whole title counts, of two words or more, or two at least of the words that tell
    it and half of them."""
    told = [ours.episodes.get(place, Told()).title for place in places]
    words = _words(parsed.after)
    if parsed.is_full_season or not told or not all(map(_names_no_episode, told)):
        return None
    tags = (at for at, word in enumerate(words) if _tag(word))
    said = [f for _, f in words[: next(tags, len(words))]]
    if _GROUP_ONLY.fullmatch(parsed.after) or not said:
        return None
    others = list(others)
    named = {f for s in (ours, *others) for n in (s.title, *s.names) for _, f in _words(n)}
    has = _telling(said, named)
    for other in others:
        if _share_titles(ours, other):
            continue  # a remake's own episode is called so too
        for place in places_in(other, (parsed,), places):
            title = other.episodes.get(place, Told()).title or ""
            whole = [f for _, f in _words(_PART.sub("", title))]
            tells = _telling(whole, named)
            shared = tells & has
            if not shared or _names_no_episode(title):
                continue
            if len(shared) > 1 and len(shared) * 2 >= len(tells):
                return other
            if shared == tells and len(whole) > 1 and _stands_in(whole, said):
                return other
    return None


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
    if ours.film:
        return Whose(Says.NOTHING, among=tuple(namesakes))
    namesakes = going_by((parsed.title,), ours, namesakes)
    words = [] if _GROUP_ONLY.fullmatch(parsed.after) else _words(parsed.after)
    if not namesakes and not any(_YEAR.fullmatch(w) for w, _ in words):
        return Whose()
    single, day = not parsed.is_full_season, _day(posted)
    seasons = set(parsed.seasons) | {season for season, _ in places}
    # A namesake is numbered as the name says, this show as its episodes were found.
    numbered = {(s, n) for s in parsed.seasons for n in parsed.episodes} or set(places)
    aired = parsed.air_date

    def there(other: Show) -> set[Place]:
        return other.on_day(aired) if aired else numbered

    here = tuple(
        n
        for n in namesakes
        if not (aired and n.episodes and not there(n))
        and n.may_have(there(n) if single else (), seasons, day)
    )
    shows = [ours, *here]
    at = [places, *(there(n) for n in here)] if single else []
    keys = [show._keys(its) for show, its in zip(shows, at, strict=False)]
    long = [show._long_keys(its) for show, its in zip(shows, at, strict=False)]
    found = _by_title(words, keys, long)
    by_title, end = found.who, found.end
    exact = not found.loose
    tells = _is_telling(found.title(words), shows)
    common = None
    if exact and not tells and len(found.alike) == 1 and not _is_stand_in(found.title(words)):
        [who] = found.alike
        whole = "".join(folded for _, folded in words[found.begin : end])
        if who != _OURS and ours._lacks_title(places) and shows[who]._is_whole(whole, at[who]):
            common = who
    if single and (not end or found.loose) and _mostly(words, ours, places):
        # The words of both say nothing; of ours alone they do.
        by_title, exact, tells = {*by_title, _OURS}, False, True
    leans = None
    elsewhere = _Found()
    if single and _OURS not in by_title:
        elsewhere = _by_title(words, [ours._all_keys], [ours._all_long_keys] if found.loose else [])
    if elsewhere.who and by_title and elsewhere.end >= end:
        # This show gives that title to another episode, and may have been numbered otherwise.
        leans, by_title = shows[min(by_title)] if tells else None, set()
    elif elsewhere.who and not end:
        by_title, end, exact = {_OURS}, elsewhere.end, False
        tells = _is_telling(elsewhere.title(words), shows)
    if not tells and _OURS not in by_title:
        by_title = set()
    year, sure = _year(words, end, found.tags, frozenset().union(*keys), day)
    if parsed.year:
        # The number a show's own name ends on is no year ("Example Show 2099").
        in_name = normalize_title(f"{parsed.title} {parsed.year}") == normalize_title(ours.title)
        year, sure = (0 if in_name and parsed.year != ours.year else parsed.year), True
    titled = not single or not any(_common(ours.episodes.get(p, Told()).title) for p in places)
    by_year = _by_year(year, sure, shows, seasons, titled=titled) if year else set()

    # Those whose guides leave open that they call it so too.
    lacking = tuple(
        show
        for who, show in enumerate(shows)
        if single and who not in by_title and show._lacks_title(at[who])
    )
    known = by_year - {_NO_ONE}
    if common is not None and not _share_titles(ours, shows[common]):
        if known and common not in known:
            return Whose(Says.NOTHING, among=here, torn=shows[common])
        return Whose(Says.OTHER, shows[common], sign=True, common=True)
    if by_title and known and not by_title & known:
        if tells:
            other = shows[min(by_title - {_OURS} or known - {_OURS})]
            proof = exact and len(by_title) == 1 and not lacking
            return Whose(Says.NOTHING, among=here, titled=proof, torn=other)
        by_title = set()
    if tells and len(by_title) == 1:
        [who] = by_title
        if who != _OURS:
            # By the day it aired it may be one of several, which are not all known.
            if exact and ours not in lacking and not shows[who]._lacks_title(at[who]):
                return Whose(Says.OTHER, shows[who], titled=True)
            if exact and not _share_titles(ours, shows[who]):
                return Whose(Says.OTHER, shows[who], sign=True)
            if who not in known:
                return Whose(Says.OTHER, shows[who], here, loose=True)
        elif exact and not lacking:
            return Whose(titled=True)
        elif _OURS not in known and (lacking or found.loose):
            return Whose(among=lacking or here, sign=True)
    said = by_title & by_year
    # A disc of a show may carry the year it came out.
    if not said:
        said = by_title or by_year
    if said == {_NO_ONE}:
        return Whose(Says.WRONG_YEAR, leans, here)
    if said and _OURS not in said:
        return Whose(Says.OTHER, shows[min(said)])
    if said == {_OURS} or not here:
        return Whose()
    return Whose(Says.NOTHING, leans, here)


def together(release: Whose, own: Whose) -> Whose:
    """What the name of a release and that of a file of it say together of the file. The file's own
    goes first, but where either has an episode's title the two must not contradict each other."""
    if release.torn or own.torn:
        return release if release.torn else own
    said = [name for name in (own, release) if name.says in (Says.OURS, Says.OTHER)]
    if len(said) == 2 and own.other != release.other:
        exact = [name for name in said if name.titled or (name.sign and not name.common)]
        if len(exact) == 1 and any(name.loose or name.common for name in said):
            return exact[0]
        if exact or any(name.loose or name.common for name in said):
            other = own.other or release.other
            among = release.among or own.among or ((other,) if other else ())
            titled = own.titled or release.titled
            return Whose(Says.NOTHING, among=among, titled=titled, torn=other)
    if said:
        # Of this show's, a year is worth more than a sign: it speaks against every other.
        return max(said, key=lambda name: (name.titled, name.sign == (name.other is not None)))
    return own if own.other and not release.other else release


def whose_film(names: Collection[str], year: int, ours: Show, namesakes: Iterable[Show]) -> Whose:
    """Whose a film's release of *names* and *year*, 0 for none, is, by them: of *ours*, or of one
    of *namesakes* as well. A film is posted under the year of any of its releases, so one a year
    off may be meant too."""
    among = tuple(o for o in going_by(names, ours, namesakes) if not year or o.near(year))
    return Whose(Says.NOTHING, among=among) if among else Whose()


#: What many a title is called with, which says nothing of which it is, and what a pack is.
_SMALL = frozenset(
    {"for", "with", "from", "der", "die", "das", "den", "des", "und", "les", "los"}
    | {"las", "una", "uno", "del", "von", "que"}
)
#: The same of an episode's title.
_LITTLE = _SMALL | frozenset(
    {"this", "that", "these", "those", "what", "when", "where", "who", "why", "how", "you", "your"}
    | {"our", "his", "her", "its", "their", "they", "them", "she", "was", "are", "were", "has"}
    | {"have", "not", "all", "but", "into", "onto", "over", "out", "off", "too", "very"}
)
_COUNTRIES = frozenset({"us", "usa", "uk", "au", "nz", "ca"})
#: Who a title is posted with the name of before it, and no other title by itself.
_MAKERS = frozenset(
    {"abc", "amazon", "amc", "bbc", "cbs", "dc", "dcs", "disney", "hbo", "hulu", "itv", "marvel"}
    | {"marvels", "nbc", "netflix", "nhk", "pbs"}
)
_PACKS = frozenset(
    {"duology", "trilogy", "quadrilogy", "tetralogy", "anthology", "collection", "boxset"}
)
_NUMBERS = {
    word: str(number)
    for words in (
        [
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
        ],
        ["", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"],
    )
    for number, word in enumerate(words, 1)
    if word
}


def _name_words(name: str) -> frozenset[str]:
    """The words of a title that tell it from others, its numbers as figures."""
    whole = _ACRONYM.sub(lambda found: found[0].replace(".", "") + " ", plain_name(name))
    words = frozenset(_NUMBERS.get(f, f) for _, f in _words(whole))
    return words - _COUNTRIES or words


#: What is written in two ways on the two sides of the ocean, in longer words.
_SPELLINGS = tuple(
    (re.compile(one), other)
    for one, other in (
        ("our", "or"), ("grey", "gray"), ("(?<=[bt])re(?=s?$)", "er"), ("ise", "ize"), ("yse", "yze"),
        ("ogue", "og"), ("ence$", "ense"), ("ll", "l"), ("ae", "e"),
    )
)  # fmt: skip


def _spelled(words: Iterable[str]) -> frozenset[str]:
    """*words* with those spelled in two ways, or of one thing and several, as one."""

    def one(word: str) -> str:
        for pattern, other in _SPELLINGS if len(word) > 3 else ():
            word = pattern.sub(other, word)
        return re.sub(r"(?<=[^\Ws]{3})s$", "", word)

    return frozenset(map(one, words))


def same_words(titles: Iterable[str], names: Iterable[str]) -> bool:
    """Whether one of *titles* is one of *names* but for a country or an article."""
    return not {_name_words(t) for t in titles}.isdisjoint(map(_name_words, names))


def names_another(title: str, names: Iterable[str], *, dated: bool, foreign: bool) -> bool:
    """Whether *title*, which a release tagged with a title's id goes by, is another's than the one
    known by *names*: a sequel, a pack, or a title that only has a word in common with it. Not one
    spelled otherwise, cut short, or with who made it before it, nor one that has nothing in common, which may be its name in
    another language; and with the title's year, which *dated* says the release has, not one with
    more words or a number after the name. *foreign* says that it is in another language."""
    theirs = _name_words(title)
    theirs, ours = _spelled(theirs - _MAKERS or theirs), [_spelled(_name_words(n)) for n in names]
    known = frozenset().union(*ours)
    if theirs & _PACKS - known:
        return True

    def numbers(words: frozenset[str]) -> set[str]:
        return {w for w in words if w.isdigit()}

    if theirs - known <= numbers(theirs) and dated:
        return False
    if numbers(theirs) not in map(numbers, ours) and not dated:
        return True
    if any(theirs <= o for o in ours):
        return False
    # All of the name with more words after it is mostly the same title, posted in full.
    longer = any(o and o <= theirs for o in ours)
    kin = longer or any(len(w) > 2 and w not in _SMALL for w in theirs & known)
    return kin and not (dated and (longer or foreign))


class _Found(NamedTuple):
    """An episode's title in the words of a name."""

    #: Which shows have it; none for a title many shows give one.
    who: set[int] = set()
    #: Which have it, whatever it is.
    alike: set[int] = set()
    begin: int = 0
    end: int = 0
    #: Where the tags before it end.
    tags: int = 0
    #: Other words follow it.
    loose: bool = False

    def title(self, words: Sequence[tuple[str, str]]) -> str:
        return " ".join(raw for raw, _ in words[self.begin : self.end])


def _by_title(
    words: Sequence[tuple[str, str]],
    keys: Sequence[Collection[str]],
    long: Sequence[Collection[str]] = (),
) -> _Found:
    """The title in the name of an episode, by the *keys* of the titles each show has there, or else
    one of the *long* ones with other words after it."""
    tags = 0
    while tags < len(words) and not _YEAR.fullmatch(words[tags][0]) and _tag(words[tags]):
        tags += 1
    for loose, theirs in ((False, keys), (True, long)):
        # A title may itself start with what reads as a tag.
        for start in range(tags + 1) if theirs else ():
            ends = [_titled(words, start, them, loose=loose) for them in theirs]
            if end := max(ends):
                who = {i for i, at in enumerate(ends) if at == end}
                found = _Found(who, who, start, end, tags, loose)
                return found._replace(who=set()) if _common(found.title(words)) else found
    return _Found(tags=tags)


def _share_titles(one: Show, other: Show) -> bool:
    """Whether the two call many of the same episodes alike, as a show and its remake do."""
    both = one._real_titles.keys() & other._real_titles.keys()
    same = sum(not one._real_titles[p].isdisjoint(other._real_titles[p]) for p in both)
    return same > 1 and same * 4 >= len(both)  # one may be by chance


def _is_stand_in(title: str | None) -> bool:
    """Whether the whole of *title* is only what a guide writes while it has none for an episode, in
    any language: nothing, a number, or what an episode is called, with its number or without."""
    parts = re.findall(r"\d+|[^\W\d_]+", _folded(title or ""))
    words = {part for part in parts if not part.isdigit() and part not in _NUMBERS}
    return len(parts) - len(words) < 2 and (words <= _EPISODE or words in ({"tba"}, {"tbd"}))


def _names_no_episode(title: str | None) -> bool:
    """Whether a guide's *title* only stands for one: a number, a date or a word like "TBA"."""
    return _is_stand_in(title) or all(
        f in _DATED or f in _NUMBERS or f in _WEEKDAYS or re.fullmatch(r"\d+(?:st|nd|rd|th)?", f)
        for _, f in _words(title or "")
    )


def _telling(words: Iterable[str], names: Collection[str]) -> frozenset[str]:
    """Those of *words* that tell one episode from another, however they are spelled: no number or
    small word, none many shows call one by, and none of the shows' own *names*."""
    return _spelled(
        w
        for w in words
        if len(w) > 2
        and not (w[0].isdigit() or w in _LITTLE or w in _DATED or w in _NUMBERS or w in names)
        and not (_COMMON_TITLE.fullmatch(w) or _COMMON_TITLE.fullmatch(f"{w} final"))
    )


def _stands_in(title: Sequence[str], said: Sequence[str]) -> bool:
    """Whether the words of *title* stand one after another in *said*."""
    size = len(title)
    return any(list(said[at : at + size]) == list(title) for at in range(len(said) - size + 1))


def _is_telling(title: str, shows: Iterable[Show]) -> bool:
    """Whether an episode's *title* tells whose it is: no number, date or word that many shows give
    one, none very short, and none that beside the shows' name is no more than that."""
    words = _words(title)
    said = {folded for _, folded in words}
    if sum(map(len, said)) < 4:
        return False
    if all(word.isdigit() or word in _DATED or word in _NUMBERS for word in said):
        return False
    names = {
        frozenset(f for _, f in _words(n)) for show in shows for n in (show.title, *show.names)
    }
    return not any(_common(" ".join(raw for raw, f in words if f not in name)) for name in names)


def _is_long(title: str | None) -> bool:
    """Whether a title is known by its words though others follow it: three at least."""
    words = _WORD.findall(re.sub(r"['’`]", "", _PART.sub("", title or "")))
    return sum(not word.isdigit() for word in words) > 2 and not _common(title)


def _year(
    words: Sequence[tuple[str, str]],
    title_end: int,
    tags_end: int,
    titles: Collection[str],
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
    *,
    titled: bool,
) -> set[int]:
    """Which of *shows*, this one first, *year* may be of: it is their own or one their season
    aired in, give or take one. Empty where that says nothing. *titled* says this show's episode
    has a title of its own, so that other words are not of it."""

    def off(show: Show) -> int:
        years = show._years(seasons) | ({show.year} if show.year else set())
        return min((abs(year - y) for y in years), default=2)

    mine, *others = map(off, shows)
    nearest = min(others, default=2)
    if mine < 2:
        close = {who for who, far in enumerate(others, 1) if far <= mine}
        return {_OURS, *close} if sure or (mine == 0 and not close) else set()
    if nearest < 2:
        # Beside words nobody knows, only the very year is no chance.
        close = {who for who, far in enumerate(others, 1) if far == nearest}
        return close if sure or (nearest == 0 and titled) else set()
    return {_NO_ONE} if sure and shows[_OURS]._years(seasons) else set()


def runs_as(
    seconds: float | None,
    ours: Show,
    places: Collection[Place],
    other: Show,
    theirs: Collection[Place] | None = None,
    *,
    named: bool = False,
) -> Says:
    """Whose a video is by how long it runs: OTHER for one far longer or shorter than what it is
    taken for that runs as the other show's episode does, OURS the other way round, and NOTHING
    where a length is not known or fits both or neither.

    One twice as long as an episode may hold the next one too. That is OTHER only where its name is
    the other show's as well (*named*). A film's length is known to the minute, so little tells it
    from another film's; one that is neither's, as another cut is, says nothing."""
    there = places if theirs is None else theirs
    expected, rival = ours.runs(places), other.runs(there)
    if not seconds or not expected or not rival:
        return Says.NOTHING
    minutes = seconds / 60
    if ours.film:
        for one, two, says in ((expected, rival, Says.OURS), (rival, expected, Says.OTHER)):
            if _off(minutes, one) <= _FILM and _off(minutes, two) > _FILM_APART:
                return says
        return Says.NOTHING
    fits_ours = _SHORT <= minutes / expected <= _LONG
    fits_other = fits(seconds, other, there)
    if fits_ours == fits_other:
        return Says.NOTHING
    if fits_ours:
        return Says.OURS
    return Says.OTHER if named or not twice(seconds, ours, places) else Says.NOTHING


def _off(minutes: float, whole: int) -> float:
    return abs(minutes - whole) / whole


def fits(seconds: float | None, show: Show, places: Collection[Place]) -> bool:
    """Whether a video runs about as long as the show's episodes at *places*."""
    whole = show.runs(places)
    return bool(seconds and whole) and _FITS[0] <= (seconds or 0) / 60 / (whole or 1) <= _FITS[1]


def twice(seconds: float | None, ours: Show, places: Collection[Place]) -> bool:
    """Whether a video taken for one episode runs about as long as two."""
    expected = ours.runs(places)
    if not seconds or not expected or len(places) != 1:
        return False
    return _TWICE[0] <= seconds / 60 / expected <= _TWICE[1]


def length_would_tell(
    ours: Show, places: Collection[Place], others: Iterable[Show], aired: date | None = None
) -> bool:
    """Whether a video of any of *others* would be known for one by how long it runs, whichever of
    the episodes at *places* it were taken for, or for the film. One named by the day it *aired*
    is any of what the other aired then."""
    return all(
        runs_as((other.runs([there]) or 0) * 60.0, ours, [place], other, [there]) is Says.OTHER
        for other in others
        for place in ([(1, 1)] if ours.film else places)
        for there in (aired and other.on_day(aired)) or [place]
    )


# --- Words of a name -------------------------------------------------------


def _folded(text: str) -> str:
    plain = unicodedata.normalize("NFKD", re.sub(r"['’`]", "", text))
    return "".join(c for c in plain if not unicodedata.combining(c)).translate(LATIN_SPELT).lower()


def _words(text: str) -> list[tuple[str, str]]:
    """The words of *text* that count, each as it stands and folded."""
    text = re.sub(r"['’`]", "", text.replace("_", " "))
    text = _PART_NUMBER.sub(_as_figure, text)
    return [(w, f) for w in _WORD.findall(text) if (f := _folded(w)) not in _LEFT_OUT]


def _as_figure(part: re.Match[str]) -> str:
    number = (part[1] or part[2]).lower()
    return f" {_NUMBERS.get(number, '1' if number == 'i' else number)} "


def _tag(word: tuple[str, str]) -> bool:
    raw, folded = word
    return is_release_tag(raw) or is_release_word(folded) or names_a_language(folded)


def _title_keys(title: str | None) -> set[str]:
    """*title* as ``_titled`` compares titles, with and without the number of its part."""
    whole = title or ""
    return {"".join(f for _, f in _words(t)) for t in (whole, _PART.sub("", whole))} - {""}


def _titled(
    words: Sequence[tuple[str, str]], start: int, keys: Collection[str], *, loose: bool = False
) -> int:
    """Where the longest title of *keys* ends that stands whole at *start* of *words*, with a year,
    a tag or nothing after it, or *loose* any word; 0 for none."""
    best, so_far = 0, ""
    longest = max(map(len, keys), default=0)
    for at in range(start, len(words)):
        so_far += words[at][1]
        if len(so_far) > longest:
            break
        after = words[at + 1] if at + 1 < len(words) else None
        if so_far in keys and (loose or after is None or _YEAR.fullmatch(after[0]) or _tag(after)):
            best = at + 1
    return best


def _mostly(words: Sequence[tuple[str, str]], show: Show, places: Collection[Place]) -> bool:
    """Whether every word of the title of an episode at *places*, of two at least, stands before the
    first tag, which is how a title comes that numbers its part elsewhere."""

    def named() -> Iterator[str]:
        for raw, folded in words:
            if is_release_tag(raw):
                return
            yield folded

    there = set(named())
    titles = (show.episodes.get(p, Told()).title or "" for p in places)
    wanted = ({f for _, f in _words(t) if not f.isdigit()} for t in titles)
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
