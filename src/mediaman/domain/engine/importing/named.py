"""What a file's own name says of the title it holds, against the title asked for.

A name speaks only when it is plain: a file that is scrambled, abbreviated or cut short says
nothing, and nor does a note of who made it. It is another title's when both have readable words
the other lacks, when its year is not the title's, and, for a film, when it is another part of a
series or numbers an episode. One that merely adds words to the title is a doubt.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from difflib import SequenceMatcher
from enum import Enum, auto
from typing import NamedTuple

from mediaman.domain.engine.decide.whose import (
    _common,
    _folded,
    _tag,
    _title_keys,
    _titled,
    _words,
)
from mediaman.domain.engine.release.parse_movie import parse_movie

_NUMBER_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_ROMAN = (
    "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x",
    "xi", "xii", "xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx",
)  # fmt: skip
#: The highest number taken for a film's place in a series.
_LAST_PART = len(_ROMAN)
_PART_WORDS = frozenset({"chapter", "episode", "part", "pt", "vol", "volume"})
#: Words that name a cut of a film, not the film.
_CUTS = frozenset(
    {
        "anniversary", "cut", "director", "directors", "edition", "extended", "final", "imax",
        "remastered", "restored", "special", "theatrical", "ultimate", "uncut", "unrated", "version",
    }
)  # fmt: skip
#: Words that name any video, or an extra beside one.
_ANY_VIDEO = _PART_WORDS | {
    "cd", "complete", "deleted", "disc", "disk", "dvd", "extra", "extras", "feature", "featurette",
    "file", "film", "folder", "full", "interview", "main", "movie", "new", "sample", "scene", "season",
    "series", "show", "title", "track", "trailer", "untitled", "video",
}  # fmt: skip
#: What a release of several films says of itself.
_PACK = re.compile(
    r"\b(?:duology|trilogy|quadrilogy|tetralogy|pentalogy|hexalogy|anthology|collection|saga"
    r"|box[ ._-]?set|(?:19|20)\d\d[ ._]?-[ ._]?(?:19|20)\d\d)\b",
    re.IGNORECASE,
)
#: The number of its place in a folder, before a title.
_PLACE = re.compile(r"^\d{1,2}[\s._)-]+")
#: A word as people write one, or a number.
_WRITTEN = re.compile(r"[a-z]+|[A-Z]+|(?:[A-Z][a-z]+)+|\d+")
#: Letters no word has side by side.
_UNSAID = re.compile(
    r"q(?!u)|[jvz][bcdfgjkmnpqstwx]|x[bdfgjkmnqsvwxz]|[bcdfghjkmpqstwz][jx]"
    r"|hh|ii|jj|kk|uu|vv|ww|yy|[^aeiouy]{5}"
)
#: What consonants a syllable may start with, at the end of a run of them.
_ONSET = re.compile(
    r"(?:^[^aeiouy]|[bcfgkp]l|[bcdfgkptw]r|[cgkprstwz]h|[gkps]n|dw|ps|s[ckmpqtvw]|sl|t[sw]|qu"
    r"|sch|shr|sp[lr]|s[ct]r|thr)$"
)
#: The number of an episode in its season: S01E01, 1x01.
_EPISODE = re.compile(
    r"(?<![a-z0-9])(?:s\d{1,2}[ ._-]?(?:e\d{1,3})+|\d{1,2}x(?!26[456])\d{2,3})(?![a-z0-9])",
    re.IGNORECASE,
)
#: What a name says of who made or posted the file, and not of what it is.
_NOTE = re.compile(
    r"\b(?:encoded|ripped|uploaded|posted|shared|released|brought[\W_]+to[\W_]+you)[\W_]+by\b"
    r"|\bdownloaded[\W_]+from\b",
    re.IGNORECASE,
)
_BRACKETS = re.compile(r"\[[^\]]*\]")
#: What stands for the title of an episode that has none yet.
_UNTITLED = re.compile(r"(?:(?:episode|chapter|part|week|day)\W*)?\d+|tb[ad]", re.IGNORECASE)
#: How alike two spellings of one word are.
_ALIKE = 0.75


class Named(Enum):
    NOTHING = auto()
    #: The very title asked for.
    OURS = auto()
    #: That title with words fewer, or cut short: it may be ours.
    LIKE = auto()
    #: That title with more words, or words that may be no title: no proof against a file, and
    #: not enough to replace a good one.
    DOUBT = auto()
    #: Other words. They may be the title in a language it is not known in.
    OTHER = auto()
    #: Another part of a film, another year's, or an episode of a show: ours by no name.
    APART = auto()


class Said(NamedTuple):
    named: Named
    #: What the name calls it, for a person.
    title: str = ""
    #: The name has the title's year, or the next to it.
    dated: bool = False


def number(word: str) -> str | None:
    """The number *word* writes in figures, words or roman numerals; None for any other."""
    if word.isdigit():
        return str(int(word)) if int(word) else None
    for names in (_NUMBER_WORDS, _ROMAN):
        if word in names:
            return str(names.index(word) + 1)
    return None


def is_pack(release: str, titles: Iterable[str]) -> bool:
    """Whether *release* says it holds several films, by more than one of the film's *titles*."""
    said = _PACK.search(release.replace("_", " "))
    return said is not None and not any(_folded(said[0]) in _folded(t) for t in titles)


def film_named(path: str, known: Collection[str], years: Collection[int], group: str = "") -> Said:
    """What the file at *path* below its download, or else the folders it is in, say of a film
    of *years* that goes by *known*. *group* posted it."""
    name, *folders = reversed(path.split("/"))
    for at, text in enumerate((name.rpartition(".")[0], *folders)):
        if _NOTE.search(text):
            continue
        found = parse_movie(f"{text}.mkv")
        titles, year = [found.title, *found.alternative_titles], found.year
        bare = ""
        if found.unparsed or not year:
            # A folder with no year may be called anything.
            bare = _before_tags(_BRACKETS.sub(" ", text))
            if at or not (cut := bare or _before_tags(text)):
                continue
            titles, year = [cut], 0
        elif at and is_pack(text, known):
            continue
        titles += [_PLACE.sub("", t) for t in titles]
        said = _best(_against(t, k, group, film=True) for t in titles for k in known)
        # One word with no year after it may be anything: a group, a name cut short.
        if said is Named.OTHER and not year and " " not in bare:
            continue
        weighed = _by_year(said, titles, year, text, known, years)
        if weighed.named is not Named.NOTHING:
            return weighed
    return Said(Named.NOTHING)


def episode_in(path: str, known: Iterable[str]) -> str:
    """The episode of a show that *path*, in the download of a film, names; empty for none."""
    if not any(map(_EPISODE.search, known)):
        for text in reversed(path.split("/")):
            if found := _EPISODE.search(text):
                return " ".join(re.findall(r"[^\W_]+", text[: found.end()]))
    return ""


def show_named(
    title: str, year: int | None, known: Collection[str], years: Collection[int], group: str = ""
) -> Said:
    """What *title* and *year*, which stand before the numbers in a file's name, say of a show
    that goes by *known* and began, or aired what was asked for, in *years*."""
    if _NOTE.search(title):
        return Said(Named.NOTHING)
    said = _best(_against(title, k, group) for k in known)
    return _by_year(said, [title], year or 0, title, known, years)


def _by_year(
    said: Named,
    titles: Sequence[str],
    year: int,
    text: str,
    known: Iterable[str],
    years: Collection[int],
) -> Said:
    """*said* of *titles*, weighed with the *year* beside them in *text*, 0 for none."""
    title = f"{titles[0]} ({year})" if year else titles[0]
    if year and any(_same(f"{t} {year}", k) for t in titles for k in known):
        return Said(Named.OURS)
    if said is Named.NOTHING:
        return Said(said)
    if year and years and all(abs(year - y) > 1 and str(y) not in text for y in years):
        return Said(Named.APART, title)
    # A film may go by its number in the series too, and then its year is right.
    if said is Named.APART and year in years:
        said = Named.LIKE
    if said is Named.DOUBT and year and years:
        said = Named.LIKE if year in years else Named.OTHER
    return Said(said, title, dated=bool(year and years))


def titled_as(
    names: Iterable[str],
    titles: Mapping[int, str | None],
    held: Collection[int],
    known: Collection[str],
    *,
    numbered: bool,
) -> int | None:
    """The episode that alone has the title one of *names* gives, with a name of *known* before it
    or not, of a season whose *titles* are by any key; None where that is one of those *held*, or
    proves nothing. *numbered* says the file numbers its episode as well."""
    if numbered and any(_UNTITLED.fullmatch(titles.get(e) or "0") for e in held):
        return None  # nothing says the title is not that episode's
    keys = {e: _title_keys(t) for e, t in titles.items() if e in held or not _common(t)}
    every = set().union(*keys.values())
    for name in names:
        words = _words(_BRACKETS.sub(" ", name))
        for start in range(len(words)):
            before = " ".join(raw for raw, _ in words[:start] if not raw.isdigit())
            if before and not any(_same(before, k) for k in known):
                continue
            end = _titled(words, start, every)
            said = "".join(folded for _raw, folded in words[start:end])
            if said and not any(_same(said, k) for k in known):
                having = [e for e, own in keys.items() if said in own]
                return having[0] if len(having) == 1 and having[0] not in held else None
    return None


def is_titled(title: str | None) -> bool:
    """Whether an episode's *title* is one, and not what stands for it until it has one."""
    return bool(title) and not _UNTITLED.fullmatch(title or "")


def _before_tags(text: str) -> str:
    """The words of *text* before its first tag."""
    words = _words(text)
    end = next((i for i, word in enumerate(words) if _tag(word)), len(words))
    return " ".join(raw for raw, _folded in words[:end])


def _best(said: Iterable[Named | None]) -> Named:
    found = set(said)
    order = (Named.OURS, Named.APART, Named.LIKE, Named.DOUBT, Named.OTHER)
    return next((n for n in order if n in found), Named.NOTHING)


def _same(one: str, other: str) -> bool:
    return _joined(one) == _joined(other) != ""


def _joined(title: str) -> str:
    return "".join(_numbered([folded for _raw, folded in _words(title)]))


def _numbered(words: Sequence[str]) -> list[str]:
    """*words* with those that write a number in figures. One letter does only at the end, or
    after "part": elsewhere it is a word of its own, or one of an acronym's."""
    return [
        (number(word) if len(word) > 1 or at + 1 == len(words) or before in _PART_WORDS else None)
        or word
        for at, (before, word) in enumerate(zip(("", *words), words, strict=False))
    ]


def _against(title: str, known: str, group: str, *, film: bool = False) -> Named | None:
    """What *title* says of a title that goes by *known*; None for nothing."""
    called = [folded for _raw, folded in _words(known)]
    theirs = _numbered(called)
    written = [
        (raw, folded)
        for raw, folded in _words(title)
        if folded in called
        or not (folded in _CUTS or folded == _folded(group) or _tag((raw, folded)))
    ]
    numbered = _numbered([folded for _raw, folded in written])
    words = [(raw, word) for (raw, _), word in zip(written, numbered, strict=True)]
    mine = [word for _raw, word in words]
    if not mine or not theirs or not "".join(theirs).isascii():
        return None
    if "".join(mine) == "".join(theirs):
        return Named.OURS
    if film and (part := _part(mine)) and (of := _part(theirs) or ("".join(theirs), 1)):
        if part == of:
            return Named.OURS
        if part[0] == of[0]:
            return Named.APART
    extra = [(raw, word) for raw, word in words if not _explained(word, theirs)]
    lacking = [word for word in theirs if not _explained(word, mine)]
    if _abbreviates(title, mine, known) or _shortens(
        "".join(word for _raw, word in extra), "".join(lacking)
    ):
        return Named.LIKE
    # An article makes a name of one short word.
    bare = len(re.findall(r"[^\W_]+", title)) == len(_words(title))
    plain = _plain(extra, alone=len(mine) == 1 and bare)
    if len(extra) == len(mine) and not plain:
        return None
    if not plain:
        return Named.LIKE
    return Named.OTHER if lacking else Named.DOUBT


def _part(words: Sequence[str]) -> tuple[str, int] | None:
    """The series a film's title names and its place in it; None where it ends in no number."""
    if len(words) == 1 and (joined := re.fullmatch(r"(.*[a-z])(\d{1,2})", words[0])):
        words = joined.groups()
    *series, last = words
    if not last.isdigit() or int(last) > _LAST_PART:
        return None
    while series and series[-1] in _PART_WORDS:
        series.pop()
    return ("".join(series), int(last)) if series else None


def _explained(word: str, others: Sequence[str]) -> bool:
    """Whether *word* is one of *others*, spelled or spaced otherwise."""
    if word in others or (len(word) > 4 and word in "".join(others)):
        return True
    return len(word) > 3 and any(
        word.startswith(o) or o.startswith(word) or SequenceMatcher(None, word, o).ratio() >= _ALIKE
        for o in others
        if len(o) > 3
    )


def _abbreviates(title: str, words: Sequence[str], known: str) -> bool:
    """Whether *title* is *known* cut down to some of its letters, a group's name before it or
    not."""
    if len(words) != 1 and not (len(words) == 2 and "-" in title):
        return False
    whole = "".join(re.findall(r"[^\W_]+", _folded(known)))
    plain = "".join(folded for _raw, folded in _words(known))
    return any(_shortens(words[-1], of) for of in (whole, plain))


def _shortens(word: str, of: str) -> bool:
    if not 1 < len(word) < len(of) or word[0] != of[0]:
        return False
    letters = iter(of)
    return all(letter in letters for letter in word)


def _plain(words: Sequence[tuple[str, str]], *, alone: bool) -> bool:
    """Whether *words* are of a title a person would read, and not a scrambled name: one word
    *alone* must look the more like one."""
    telling = [(raw, word) for raw, word in words if word not in _ANY_VIDEO]
    if not all(_WRITTEN.fullmatch(raw) for raw, _word in telling):
        return False
    long = [word for _raw, word in telling if len(word) > 2 and not word.isdigit()]
    readable = [word for word in long if _readable(word)]
    return len(readable) * 3 > len(long) * 2 and max(map(len, readable)) > (4 if alone else 3)


def _readable(word: str) -> bool:
    """Whether *word* can be said aloud, as letters thrown together mostly cannot."""
    vowels = sum(letter in "aeiouy" for letter in word)
    return (
        vowels * 6 >= len(word)
        and not _UNSAID.search(word)
        and all(
            _ONSET.search(run) for run in re.findall(r"^[^aeiouy]{2,}|[^aeiouy]{4,}(?=.)", word)
        )
    )
